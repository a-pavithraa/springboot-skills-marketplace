"""Judges comments with TypeSafe's Jev, a model that answers narrow yes-or-no questions with a probability.

assess.py calls it only with --judge jev and TYPESAFE_API_KEY set, since it sends each one-line comment and the line of
code it sits on, with its string literals masked, to api.typesafe.ai; a line with a configuration value isn't sent. Answers are cached by the comment and its code, so a rerun sends only what changed.
"""

import hashlib
import json
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ENDPOINT = "https://api.typesafe.ai/v1/systemone"
MODEL = "jev-latest"
# A category is reported at this probability or above. shortcut: one threshold for all four, set by reasoning, not
# calibrated; label a sample of a real codebase's comments and set one per category from the result.
THRESHOLD = 0.8
QUESTIONS = {
    "tautology-comment": "Does `comment` only restate what `code` already says, so deleting it would lose nothing?",
    "workaround-comment": "Does `comment` admit that the code takes a shortcut or does less than it should, such as a "
                          "temporary fix, a known gap or work left for later?",
    "stale-comment": "Does `comment` describe something `code` no longer does, or name a value, type or behaviour "
                     "that `code` contradicts?",
    "decision": "Does `comment` give a reason for a choice in `code` that the code itself can't show, which would be "
                "lost if the comment were deleted?",
}


def key_of(candidate: dict) -> str:
    return hashlib.sha1(f"{candidate['comment']}\n{candidate['code']}".encode("utf-8")).hexdigest()[:16]


def ask(candidate: dict, api_key: str, attempts: int = 4) -> dict[str, float]:
    """The probability of yes for each question about one comment. Retries a rate limit or an overload with backoff."""
    body = json.dumps({"model": MODEL, "state": {"comment": candidate["comment"], "code": candidate["code"],
                                                  "file": candidate["path"]},
                       "questions": {name: {"type": "noul", "instructions": text} for name, text in QUESTIONS.items()}})
    request = urllib.request.Request(ENDPOINT, data=body.encode("utf-8"), method="POST", headers={
        "Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                answers = json.loads(response.read().decode("utf-8"))["answers"]
            return {name: float(answers[name]["noul"]) for name in QUESTIONS}
        except urllib.error.HTTPError as error:
            if error.code not in (429, 529) or attempt == attempts - 1:
                raise
            time.sleep(2 ** attempt)
    raise RuntimeError("unreachable")


def judge(candidates: list[dict], api_key: str, cache: Path, workers: int = 8) -> dict[str, dict[str, float]]:
    """Each candidate's probabilities, keyed by key_of, from the cache where it has them and from Jev otherwise."""
    known = json.loads(cache.read_text(encoding="utf-8")) if cache.is_file() else {}
    wanted = {key_of(candidate): candidate for candidate in candidates}
    missing = [key for key in wanted if key not in known]
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for key, answer in zip(missing, pool.map(lambda key: ask(wanted[key], api_key), missing)):
                known[key] = answer
    finally:  # what was answered before a failure is paid for: keep it for the rerun
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(known, indent=1, sort_keys=True), encoding="utf-8")
    return {key: known[key] for key in wanted}
