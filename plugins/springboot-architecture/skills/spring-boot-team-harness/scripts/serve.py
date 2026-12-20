#!/usr/bin/env python3
"""A conversation between the reader of an assessment and the agent.

Usage:
    python3 serve.py start REPORT.html [--port N] [--hours 8]          serve the report on 127.0.0.1; prints the URL to open
    python3 serve.py poll REPORT.html [--timeout SECONDS]              wait for the reader's next message; print it as JSON
    python3 serve.py reply REPORT.html (--text TEXT | --file F) [--to N]   answer in the report's Agent panel

REPORT.html is what assess.py wrote; report.json beside it says which causes, work items, findings and modules exist.
Served this way, the report has an Agent panel. The reader adds causes or modules (Explain, Suggest a fix, Prove it, Ask) and text they select (Annotate), writes a message, and sends; the panel shows each message as sent, seen by
the agent, then answered. Everything lives in REPORT.conversation.jsonl, one entry a line: {seq, from: owner|agent,
at, text, items, to}. poll prints the reader's messages it has not printed before and exits, so run it as a background
command: it wakes the agent when the reader sends. Items: {kind: item, about: C-... | W-... | D-... | finding id | module:NAME | rule:RULE,
title, intent: explain|fix|prove|question, note} and {kind: annotation, quote, where, about (or ""), note}. Only ids in the
report or in conclusions.json's found are accepted, and no item is a command: Suggest a fix asks for a plan, which the reader confirms in chat.

Local only: it listens on 127.0.0.1, the page URL carries a random token every request must repeat, and a send must
come from the page itself (Host and Origin checked). Ported from aws-account-review's serve.py in
aws-serverless-skill, which keeps the same server; change both.
"""

import argparse
import json
import secrets
import sys
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

MAX_BODY = 256 * 1024
MAX_TEXT = 4000
MAX_ITEMS = 50
# what the reader asks about an item: explain it, propose the probable fix, settle it with a run, or a question
INTENTS = ("explain", "fix", "prove", "question")
BEAT_SECONDS = 15
STALE_SECONDS = 60  # a server that has not beaten this long is gone


def files(report):
    report = Path(report).resolve()
    return report.with_suffix(".conversation.jsonl"), report.with_suffix(".conversation.read"), report.with_suffix(".serve.json")


def known_ids(report):
    """{id: title} of every work item, finding and module in report.json beside the page, and of the problems the
    agent found by reading, which only conclusions.json holds."""
    data = json.loads(Path(report).with_suffix(".json").read_text(encoding="utf-8"))
    known = {item["id"]: f"{item['rule']} in {item['module']} ({item['count']})" for item in data["work_items"]}
    known |= {finding["id"]: f"{finding['rule']} in {finding['module']}: {finding['detail'][:160]}"
              for finding in data["findings"]}
    known |= {f"module:{row['module']}": f"module {row['module']}" for row in data["modules"]}
    # A rule card asks about all its findings: by its rule, or by the family a card groups (ErrorProne.X -> ErrorProne).
    rules = Counter(finding["rule"] for finding in data["findings"])
    rules.update(Counter(finding["rule"].split(".", 1)[0] for finding in data["findings"]
                         if finding["rule"].startswith("ErrorProne.")))
    known |= {f"rule:{rule}": f"rule {rule} ({count} findings)" for rule, count in rules.items()}
    known |= {entry["id"]: f"{entry['rule']}: {entry['cause']} ({entry['count']})" for entry in data.get("causes", [])}
    conclusions = Path(report).with_name("conclusions.json")
    if conclusions.is_file():
        try:
            found = json.loads(conclusions.read_text(encoding="utf-8")).get("found", [])
        except json.JSONDecodeError:  # the agent is rewriting it: only its own ids are refused until it is done
            found = []
        known |= {entry["id"]: f"{entry['title']} ({entry['where']})" for entry in found}
    return known


def check_item(item, known):
    if not isinstance(item, dict) or item.get("kind") not in ("item", "annotation"):
        raise ValueError("an item is an item or an annotation")
    if item["kind"] == "annotation":
        fields = {"kind", "quote", "where", "about", "note"}
        if set(item) != fields or not all(isinstance(item[k], str) for k in fields):
            raise ValueError(f"an annotation has exactly {sorted(fields)}")
        quote, note = " ".join(item["quote"].split()), item["note"].strip()
        if not quote or len(quote) > 1000 or not note or len(note) > MAX_TEXT or len(item["where"]) > 100:
            raise ValueError(f"an annotation needs a quote of at most 1000 characters and a note of at most {MAX_TEXT}")
        if item["about"] and item["about"] not in known:
            raise ValueError(f"not in this report: {item['about'][:200]}")
        return {"kind": "annotation", "quote": quote, "where": item["where"], "about": item["about"], "note": note}
    about, intent, note = item.get("about"), item.get("intent"), item.get("note")
    if set(item) != {"kind", "about", "intent", "note"} or not isinstance(about, str) or not isinstance(note, str):
        raise ValueError("an item has about, intent and note")
    if intent not in INTENTS:
        raise ValueError(f"intent must be one of {', '.join(INTENTS)}")
    if about not in known:
        raise ValueError(f"not in this report: {about[:200]}")
    if len(note) > MAX_TEXT or (intent == "question" and not note.strip()):
        raise ValueError(f"note: at most {MAX_TEXT} characters, and a question needs one")
    return {"kind": "item", "about": about, "title": known[about], "intent": intent, "note": note.strip()}


def check(message, known):
    """The reader's message as stored, or ValueError. The page is local, but whatever reaches the agent is checked here."""
    if not isinstance(message, dict) or set(message) != {"text", "items"}:
        raise ValueError("a message has text and items")
    text, items = message["text"], message["items"]
    if not isinstance(text, str) or len(text) > MAX_TEXT or not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ValueError(f"text of at most {MAX_TEXT} characters and at most {MAX_ITEMS} items")
    if not text.strip() and not items:
        raise ValueError("nothing to send")
    return {"text": text.strip(), "items": [check_item(item, known) for item in items]}


class Conversation:
    def __init__(self, report):
        self.report = Path(report).resolve()
        self.path, self.read, self.beat = files(report)
        self.lock = threading.Lock()

    def entries(self):
        if not self.path.is_file():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def add(self, author, message, to=None):
        """Append under a lock that spans processes too: reply runs apart from the server."""
        lock = self.path.with_suffix(".lock")
        with self.lock:
            for _ in range(200):
                try:
                    lock.touch(exist_ok=False)
                    break
                except FileExistsError:
                    time.sleep(0.025)
            else:
                raise SystemExit(f"{lock} stays locked: delete it if no serve.py is writing")
            try:
                seq = max((e["seq"] for e in self.entries()), default=0) + 1
                entry = {"seq": seq, "from": author, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                         **message, **({"to": to} if to else {})}
                with self.path.open("a", encoding="utf-8", newline="\n") as out:
                    out.write(json.dumps(entry, sort_keys=True) + "\n")
                return entry
            finally:
                lock.unlink(missing_ok=True)

    def seen(self):
        try:
            return int(self.read.read_text(encoding="utf-8") or 0)
        except (OSError, ValueError):
            return 0


def handler(talk, token, port):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, body, kind="application/json"):
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")  # the token is in the URL
            self.end_headers()
            self.wfile.write(data)

        def refuse(self, status, why):
            self.reply(status, json.dumps({"error": why}))

        def allowed(self):
            # Host: another site cannot reach this server through a DNS name it controls (DNS rebinding)
            return self.headers.get("Host") in hosts

        def do_GET(self):
            url = urlsplit(self.path)
            if not self.allowed():
                return self.refuse(403, "open the URL serve.py printed")
            if url.path == "/conversation":
                if not secrets.compare_digest(self.headers.get("X-Review-Token", ""), token):
                    return self.refuse(403, "only the served page may read the conversation")
                return self.reply(200, json.dumps({"entries": talk.entries(), "seen": talk.seen()}))
            if url.path != "/" or parse_qs(url.query).get("t") != [token]:
                return self.refuse(403, "open the URL serve.py printed")
            page = talk.report.read_text(encoding="utf-8")  # read each time: a new render shows on reload
            agent = f'<script>window.REVIEW_AGENT = {json.dumps({"token": token})};</script>'
            self.reply(200, page.replace("<head>", "<head>" + agent, 1), "text/html")

        def do_POST(self):
            size = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(size) if 0 < size <= MAX_BODY else b""  # read before refusing: the client is still sending
            if (not self.allowed() or urlsplit(self.path).path != "/send"
                    or self.headers.get("Origin") not in {f"http://{h}" for h in hosts}
                    or not secrets.compare_digest(self.headers.get("X-Review-Token", ""), token)):
                return self.refuse(403, "only the served page may send")
            if not self.headers.get("Content-Type", "").startswith("application/json") or not body:
                return self.refuse(400, "send JSON of at most 256 KB")
            try:
                message = check(json.loads(body), known_ids(talk.report))
            except ValueError as error:
                return self.refuse(400, str(error))
            self.reply(200, json.dumps(talk.add("owner", message)))

    return Handler


def start(report, port=0, hours=8.0, ready=None):
    talk = Conversation(report)
    if not talk.report.is_file():
        raise SystemExit(f"no report at {talk.report}: the page is drawn by assess.py --render once the agent has "
                         "written conclusions.json")
    token = secrets.token_urlsafe(24)
    server = ThreadingHTTPServer(("127.0.0.1", port), None)
    server.RequestHandlerClass = handler(talk, token, server.server_address[1])
    url = f"http://127.0.0.1:{server.server_address[1]}/?t={token}"
    stop = threading.Event()

    def beat():
        until = time.time() + hours * 3600
        while not stop.is_set() and time.time() < until:
            talk.beat.write_text(json.dumps({"url": url, "beat": time.time()}), encoding="utf-8")
            stop.wait(BEAT_SECONDS)
        server.shutdown()

    threading.Thread(target=beat, daemon=True).start()
    print(f"Open {url}\nThe conversation is kept in {talk.path}; stop with Ctrl+C. Stops by itself after {hours:g} h.",
          flush=True)
    if ready:
        ready(url, server, stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
        talk.beat.unlink(missing_ok=True)
    return 0


def serving(beat):
    try:
        return time.time() - json.loads(beat.read_text(encoding="utf-8"))["beat"] < STALE_SECONDS
    except (OSError, ValueError, KeyError):  # absent, or caught while the server rewrites it
        return beat.is_file()


def poll(report, timeout=0.0, every=1.0):
    """Wait for the owner's messages; print them and mark them seen, which the page shows. Exit 0 with messages, 3 when
    the server stopped or the timeout passed with none."""
    talk = Conversation(report)
    deadline = time.time() + timeout if timeout else None
    while True:
        seen = talk.seen()
        messages = [e for e in talk.entries() if e["from"] == "owner" and e["seq"] > seen]
        if messages:
            print(json.dumps({"report": str(talk.report), "messages": messages,
                              "reply": f'python3 "{Path(__file__).resolve()}" reply "{talk.report}" '
                                       f'--to {messages[-1]["seq"]} --file ANSWER.md'},
                             indent=1, sort_keys=True))
            talk.read.write_text(str(messages[-1]["seq"]), encoding="utf-8")
            return 0
        alive = serving(talk.beat)
        if not alive or (deadline and time.time() > deadline):
            print(json.dumps({"report": str(talk.report), "messages": [],
                              "why": "timeout" if alive else "the report is not being served: run serve.py start"}))
            return 3
        time.sleep(every)


def reply(report, text, to=None):
    talk = Conversation(report)
    if not text.strip() or len(text) > 64 * 1024:
        raise SystemExit("a reply needs text, at most 64 KB")
    if to and not any(e["seq"] == to and e["from"] == "owner" for e in talk.entries()):
        raise SystemExit(f"no message {to} from the owner")
    entry = talk.add("agent", {"text": text.strip(), "items": []}, to)
    print(f"Reply {entry['seq']} is in the report's Agent panel" + ("" if serving(talk.beat) else
          "; the report is not being served, so the owner sees it once it is"))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("start", help="serve the report with its Agent panel")
    serve.add_argument("report", type=Path)
    serve.add_argument("--port", type=int, default=0, help="default: any free port")
    serve.add_argument("--hours", type=float, default=8.0, help="stop after this long (default 8)")
    wait = commands.add_parser("poll", help="wait for the owner's next message, print it as JSON")
    wait.add_argument("report", type=Path)
    wait.add_argument("--timeout", type=float, default=0.0, help="seconds; default: until something arrives")
    answer = commands.add_parser("reply", help="answer in the report's Agent panel")
    answer.add_argument("report", type=Path)
    source = answer.add_mutually_exclusive_group(required=True)
    source.add_argument("--text")
    source.add_argument("--file", type=Path)
    answer.add_argument("--to", type=int, help="the seq of the owner's message this answers")
    args = parser.parse_args(argv)
    if args.command == "start":
        return start(args.report, args.port, args.hours)
    if args.command == "poll":
        return poll(args.report, args.timeout)
    return reply(args.report, args.text if args.text is not None else args.file.read_text(encoding="utf-8"), args.to)


if __name__ == "__main__":
    sys.exit(main())
