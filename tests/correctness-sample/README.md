# Pickup recovery experiment

## Contract for a blind trial

A warehouse accepts one pickup per intent. A second intent deserves its own pickup.
The carrier remembers the first booking for each key atomically for the whole experiment.
Its activity page shows the newest two bookings. A reply can be lost after the carrier commits.

Each worker tick processes the oldest eligible pickup without contention. A claim lasts
60 seconds and expires at equality. Only the current worker may record failure.
Confirmation is final. A worker can pause long enough for a replacement to take over.

## Replay from the repository root

Use Python 3.10+, Git, Maven 3.9+ and JDK 21+ with JAVA_HOME set. No Docker or live carrier
is required. The first run may download Maven dependencies.

```sh
python tests/correctness-sample/check.py
```

The runner builds six fresh copies. It checks the test names, assertion messages and
values in Surefire XML. Missing tests, skips, errors and unexpected passes fail the replay.
The [CI job](../../.github/workflows/correctness-sample.yml) runs on changes to the sample or workflow.

| Copy | Pass | Expected failures | Which failures remain |
|---|---:|---:|---|
| Conventional tests only | 3 | 0 | None observed |
| Planted code with recovery tests | 6 | 4 | Duplicate, two stale failures, missed tick |
| [Stable key only](fixes/key.patch) | 7 | 3 | Two stale failures, missed tick |
| [Claim guard only](fixes/owner.patch) | 8 | 2 | Duplicate, missed tick |
| [Eligible rows only](fixes/queue.patch) | 7 | 3 | Duplicate, two stale failures |
| All three corrections | 10 | 0 | None observed |

## What each test changes

- **Lost reply.** One newer booking leaves the original visible. Two push it off the page.
  Count the full carrier ledger after retry. The correction reuses the intent key on every send.
- **Late failure.** At 59 seconds the replacement cannot claim. At 60 seconds it can confirm.
  A separate test seeds the row immediately after takeover while the replacement is still
  working. The old failure must change neither state. In this fixture each new deadline
  strictly increases, so it identifies the claim. A system that can reuse deadlines needs
  a distinct claim identifier.
- **Queue progress.** Change a completed first row into a leased row. The next eligible pickup
  must still run on the next tick. The query filters before limiting and rechecks on claim.

To isolate one pair, run inside this folder. The second command intentionally fails one case.

```sh
mvn test
mvn test "-Dtest=RecoveryScenarios#markerStillOnPage+markerOffPage"
```

[RecoveryScenarios](src/test/java/example/pickup/RecoveryScenarios.java) uses fixed clocks,
a one-shot callback and committed H2 statements. It checks selected schedules. It does not
exercise real lock contention, process restart or a live carrier. See the
[research and pilot results](../../docs/plans/2026-12-19-system-correctness-research.md).
