"""Runs the script tests in several processes at once. Most of their time is spent waiting on the git and bash
processes they start, which costs most on Windows.

usage: python tests/run_script_tests.py [--jobs N]

Each process runs every Nth test of the same sorted discovery, so together they run each test once, and a slow class
is spread over all of them. `python -m unittest discover -s tests/scripts` still runs them one by one.
"""
import argparse
import os
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent / "scripts"
SUMMARY = re.compile(r"^SHARD (\d+) ran=(\d+) failures=(\d+) errors=(\d+) skipped=(\d+)$", re.M)


def flatten(suite: unittest.TestSuite) -> list[unittest.TestCase]:
    tests = []
    for item in suite:
        tests += flatten(item) if isinstance(item, unittest.TestSuite) else [item]
    return tests


def discovered() -> list[unittest.TestCase]:
    return sorted(flatten(unittest.defaultTestLoader.discover(str(TESTS))), key=lambda test: test.id())


def run_shard(shard: int, shards: int) -> int:
    tests = discovered()[shard::shards]
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=1).run(unittest.TestSuite(tests))
    print(f"SHARD {shard} ran={result.testsRun} failures={len(result.failures)} errors={len(result.errors)} "
          f"skipped={len(result.skipped)}")
    return 0 if result.wasSuccessful() else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    parser.add_argument("--shard", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.shard is not None:
        return run_shard(args.shard, args.jobs)

    started = time.monotonic()
    environment = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    processes = [subprocess.Popen([sys.executable, __file__, "--jobs", str(args.jobs), "--shard", str(shard)],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=environment,
                                  encoding="utf-8", errors="replace") for shard in range(args.jobs)]
    outputs = [process.communicate()[0] for process in processes]
    totals = [0, 0, 0, 0]
    for shard, (process, output) in enumerate(zip(processes, outputs)):
        print(f"--- shard {shard + 1} of {args.jobs} ---\n{output.rstrip()}")
        summary = SUMMARY.search(output)
        if summary:
            totals = [total + int(count) for total, count in zip(totals, summary.groups()[1:])]
    ran, failures, errors, skipped = totals
    expected = len(discovered())
    print(f"Ran {ran} of {expected} tests in {args.jobs} processes, {time.monotonic() - started:.1f}s: "
          f"{failures} failures, {errors} errors, {skipped} skipped")
    if ran != expected:
        print("Some tests didn't run: a process stopped early, see its output above.")
        return 1
    return 0 if all(process.returncode == 0 for process in processes) else 1


if __name__ == "__main__":
    sys.exit(main())
