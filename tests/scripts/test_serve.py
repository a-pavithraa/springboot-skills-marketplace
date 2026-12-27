"""Regression tests for spring-boot-team-harness/scripts/serve.py.

Run from the repository root:
    python3 -m unittest discover -s tests/scripts -v
"""

import contextlib
import importlib.util
import io
import json
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import temp_folders  # removes the folders mkdtemp makes, at exit

SCRIPTS = Path(__file__).resolve().parents[2] / "plugins/springboot-architecture/skills/spring-boot-team-harness/scripts"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


assess = load("assess")
serve = load("serve")


def write_report(folder: Path) -> Path:
    findings = [{"id": "a1b2c3d4e5", "kind": "gate", "area": "tests", "module": "orders",
                 "rule": "CodeRulesTests.testsWaitForWhatTheyNeed", "detail": "Method <OrderTests.waits()> calls sleep"},
                {"id": "f6e5d4c3b2", "kind": "signal", "area": "comments", "module": "catalog",
                 "rule": "constraint-comment", "detail": "Catalog.java:4: do not remove"}]
    report = {"project": "shop", "commit": "abc", "base_package": "com.acme.shop", "generated": "now", "days": 90,
              "build_note": "", "report_path": str(folder / "report.json"),
              "test_contexts": {"spring_test_classes": 0, "distinct_contexts": 0, "dirties_context": 0},
              "modules": assess.summarise(findings, {"orders": 2}, {}, {"orders": 3}), "findings": findings,
              "work_items": assess.work_items(findings), "causes": assess.causes(findings)}
    (folder / "report.json").write_text(json.dumps(report), encoding="utf-8")
    page = folder / "report.html"
    page.write_text(assess.render(report), encoding="utf-8")
    return page


class ServeTest(unittest.TestCase):
    """The reader messages the agent from the assessment; poll hands it over; reply answers into the page."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.report = write_report(self.tmp)
        self.item = json.loads((self.tmp / "report.json").read_text(encoding="utf-8"))["work_items"][0]["id"]
        started = threading.Event()

        def ready(url, server, stop):
            self.url, self.server, self.stop = url, server, stop
            started.set()

        with contextlib.redirect_stdout(io.StringIO()):
            self.thread = threading.Thread(target=serve.start, args=(self.report,), kwargs={"ready": ready}, daemon=True)
            self.thread.start()
        self.assertTrue(started.wait(10))
        self.origin = self.url.split("/?")[0]
        self.token = parse_qs(urlsplit(self.url).query)["t"][0]

    def tearDown(self):
        self.stop.set()
        self.thread.join(10)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def request(self, path, body=None, **headers):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.origin + path, data=data, method="POST" if data else "GET")
        for name, value in {"Content-Type": "application/json", "Origin": self.origin, "X-Review-Token": self.token,
                            **headers}.items():
            if value is not None:
                req.add_header(name, value)
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.read().decode("utf-8")

    def poll(self, timeout=0.3):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = serve.poll(self.report, timeout=timeout, every=0.05)
        return code, json.loads(out.getvalue())

    def ask(self, intent="question", note="why?", about=None):
        return {"kind": "item", "about": about or self.item, "intent": intent, "note": note}

    def conversation(self):
        status, body = self.request("/conversation")
        self.assertEqual(200, status)
        return json.loads(body)

    def test_the_served_page_has_the_agent_panel_and_the_file_alone_does_not_show_it(self):
        status, page = self.request("/?t=" + self.token)
        self.assertEqual(200, status)
        self.assertIn("<script>window.REVIEW_AGENT = {", page)
        self.assertNotIn("<script>window.REVIEW_AGENT = {", self.report.read_text(encoding="utf-8"))
        self.assertIn('<aside id="agent-panel" aria-label="Conversation with the agent" hidden>', page)
        self.assertIn('data-intent="explain">Explain</button>', page)
        cause = json.loads((self.tmp / "report.json").read_text(encoding="utf-8"))["causes"][0]["id"]
        self.assertIn(f'data-about="{cause}"', page)
        self.assertIn('data-about="module:orders"', page)
        self.assertIn('class="ask-why" type="button" hidden data-quote="1 rule violation today, in orders.', page)
        self.assertIn('"STARTERS": ["Which of these findings point at a real bug, not style?"', page)
        self.assertIn('data-quote="Start with module orders: it changes most and breaks most rules"', page)
        self.assertEqual(403, self.request("/")[0])
        self.assertEqual(403, self.request("/?t=wrong")[0])
        self.assertEqual(403, self.request("/conversation", **{"X-Review-Token": "wrong"})[0])

    def test_a_message_reaches_the_agent_once_and_its_answer_reaches_the_page(self):
        sent = {"text": "  Start with the tests. ", "items": [self.ask(note="  Why is sleeping wrong here? "),
                                                             self.ask("fix", ""),
                                                             self.ask("prove", "", "module:orders"),
                                                             self.ask("explain", "", "f6e5d4c3b2")]}
        self.assertEqual(200, self.request("/send", sent)[0])
        [entry] = self.conversation()["entries"]
        self.assertEqual(0, self.conversation()["seen"])
        code, out = self.poll()
        self.assertEqual(0, code)
        [message] = out["messages"]
        self.assertEqual(("owner", "Start with the tests."), (message["from"], message["text"]))
        self.assertEqual([("question", "Why is sleeping wrong here?"), ("fix", ""), ("prove", ""), ("explain", "")],
                         [(i["intent"], i["note"]) for i in message["items"]])
        self.assertEqual("CodeRulesTests.testsWaitForWhatTheyNeed in orders (1)", message["items"][0]["title"])
        self.assertEqual("module orders", message["items"][2]["title"])
        self.assertIn("reply", out["reply"])
        self.assertEqual(entry["seq"], self.conversation()["seen"])
        self.assertEqual(3, self.poll()[0])
        with contextlib.redirect_stdout(io.StringIO()):
            serve.main(["reply", str(self.report), "--text", "The test guesses the timing.", "--to", str(entry["seq"])])
        answer = self.conversation()["entries"][-1]
        self.assertEqual(("agent", entry["seq"], "The test guesses the timing."),
                         (answer["from"], answer["to"], answer["text"]))
        self.assertEqual(3, self.poll()[0])
        with self.assertRaises(SystemExit):
            serve.reply(self.report, "to nothing", to=99)

    def test_selected_text_arrives_with_where_it_is_and_the_note(self):
        notes = [{"kind": "annotation", "quote": " Spring test" + chr(10) + " contexts ", "where": "shop", "about": "",
                  "note": " Why so many? "},
                 {"kind": "annotation", "quote": "calls sleep", "where": "Findings", "about": "a1b2c3d4e5",
                  "note": "Which test?"}]
        self.assertEqual(200, self.request("/send", {"text": "", "items": notes})[0])
        self.assertEqual([("Spring test contexts", "Why so many?", ""), ("calls sleep", "Which test?", "a1b2c3d4e5")],
                         [(i["quote"], i["note"], i["about"]) for i in self.poll()[1]["messages"][0]["items"]])
        for bad in ({**notes[0], "note": " "}, {**notes[0], "quote": ""}, {**notes[0], "quote": "x" * 1001},
                    {**notes[1], "about": "W-invented"}, {**notes[0], "run": "rm -rf src"}):
            with self.subTest(bad=str(bad)[:60]):
                self.assertEqual(400, self.request("/send", {"text": "", "items": [bad]})[0])

    def test_only_the_page_may_send_and_only_about_ids_in_the_report(self):
        good = {"text": "", "items": [self.ask()]}
        for body, headers, status in (
                (good, {"Origin": "http://evil.example"}, 403), (good, {"Origin": None}, 403),
                (good, {"X-Review-Token": "wrong"}, 403), (good, {"Host": "evil.example"}, 403),
                ({"text": "", "items": [self.ask(about="W-invented")]}, {}, 400),
                ({"text": "", "items": [self.ask(about="module:billing")]}, {}, 400),
                ({"text": "", "items": [self.ask(note=" ")]}, {}, 400), ({"text": " ", "items": []}, {}, 400),
                ({"text": "", "items": [{**self.ask(), "run": "git push --force"}]}, {}, 400),
                ({"text": "", "items": [self.ask("apply")]}, {}, 400),
                ({"text": "", "items": [{"kind": "decisions", "findings": []}]}, {}, 400),
                ({"text": "x", "items": [], "command": "git reset --hard"}, {}, 400),
                ({"text": "x", "items": [self.ask()] * 51}, {}, 400)):
            with self.subTest(body=str(body)[:60], headers=headers):
                self.assertEqual(status, self.request("/send", body, **headers)[0])
        self.assertEqual([], self.poll()[1]["messages"])

    def test_a_rule_card_or_a_cause_can_be_asked_about(self):
        known = serve.known_ids(self.report)
        cause = json.loads((self.tmp / "report.json").read_text(encoding="utf-8"))["causes"][0]["id"]
        self.assertEqual(known["rule:CodeRulesTests.testsWaitForWhatTheyNeed"],
                         "rule CodeRulesTests.testsWaitForWhatTheyNeed (1 findings)")
        self.assertIn(cause, known)
        self.assertNotIn("rule:CodeRulesTests.invented", known)

    def test_a_problem_the_agent_found_by_reading_can_be_asked_about(self):
        conclusions = self.tmp / "conclusions.json"
        conclusions.write_text(json.dumps({"found": [{"id": "D-1", "title": "Deleting loses pets",
                                                      "where": "src/Pet.java:39"}]}), encoding="utf-8")
        asked = {"kind": "item", "about": "D-1", "intent": "prove", "note": ""}
        self.assertEqual("Deleting loses pets (src/Pet.java:39)",
                         serve.check_item(asked, serve.known_ids(self.report))["title"])
        conclusions.write_text('{"found": [', encoding="utf-8")
        self.assertIn(self.item, serve.known_ids(self.report))

    def test_poll_says_when_the_report_is_not_served(self):
        self.stop.set()
        self.thread.join(10)
        code, out = self.poll(timeout=0)
        self.assertEqual((3, []), (code, out["messages"]))
        self.assertIn("not being served", out["why"])


if __name__ == "__main__":
    unittest.main()
