# Pickup recovery experiment

This small Spring Boot 4 application deliberately violates three rules. The default Maven suite
passes. A second suite challenges the assumptions behind those rules. A reference patch fixes
the three defects in a temporary copy. No agent session, Docker or live carrier is required.

## Replay

From the repository root, with Python 3.10+, Git, Maven 3.9+ and JDK 21 or later on the path, run

```sh
python tests/correctness-sample/check.py
```

Set `JAVA_HOME` to that JDK. The first Maven run may download dependencies. The runner copies
only the POM and sources into three fresh directories, checks Surefire XML and removes the copies.
It exits successfully only when the suite names and outcomes match the experiment, including the
three specific assertion messages. Any skipped case, setup error or unexpected pass fails the replay.

| Run | Passing | Expected failures |
|---|---:|---:|
| Conventional tests on planted code | 3 | 0 |
| Conventional tests and recovery scenarios on planted code | 6 | 3 |
| Same tests with [reference.patch](reference.patch) | 9 | 0 |

For a single failure, run inside this folder

```sh
mvn test
mvn test "-Dtest=RecoveryScenarios#markerStillOnPage+markerOffPage"
mvn test "-Dtest=RecoveryScenarios#lateFailureBeforeExpiry+lateFailureAfterTakeover"
mvn test "-Dtest=RecoveryScenarios#readyWorkBehindCompletedRow+readyWorkBehindLeasedRow"
```

The last three commands each intentionally fail one assertion. Surefire's default test naming
includes [DispatchTests](src/test/java/example/pickup/DispatchTests.java). The explicit selector
adds [RecoveryScenarios](src/test/java/example/pickup/RecoveryScenarios.java) for the chosen pair.

## Contract

A warehouse accepts each pickup intent once. Two intents may represent two legitimate pickups.
Each worker tick should process the oldest eligible intent when it can claim it without contention.
A claim lasts 60 seconds and expires at equality. The carrier deduplicates a key atomically for the
whole experiment. Its recent activity shows only the newest two bookings. It can commit a booking
and lose the response. A confirmed pickup must remain confirmed.

## What goes wrong

| Rule | Control | Counterexample | Correction |
|---|---|---|---|
| One booking per intent | One newer booking leaves the original visible | Two newer bookings hide it. Recovery uses a fresh key and books twice while reporting success | Use the intent as the carrier key across attempts |
| Confirmation is final | At 59 seconds worker B cannot take over | At 60 seconds B finds the booking and confirms. A then receives its lost-reply error and returns the row to retry | Make the failure write conditional on the row still being unconfirmed |
| An eligible pickup gets the next available tick | First row completed | First row is leased. The query picks it before checking eligibility. The second pickup gets zero bookings on that tick | Filter before limiting and retain the atomic claim check |

The last case demonstrates a missed tick under the stated contract. It does not establish indefinite
starvation. The second fix protects terminal success only. If workers can change payloads or cancel
requests, define which revision wins and guard writes accordingly.

## Evidence and limits

[Dispatch](src/main/java/example/pickup/Dispatch.java) uses committed JDBC statements against H2.
The scenarios call the same implementation with fixed clocks and a carrier that can run another worker
after a booking commits but before the first call returns. They inspect the carrier ledger and the
local confirmation independently. The callback reproduces one order of events without scheduling threads.
The example does not test database lock contention, durable restart, a real provider or its key retention.
Use a production database and a provider sandbox to verify those assumptions for a real application.

See [review guidance](../../plugins/springboot-architecture/skills/code-reviewer/references/recovery-assumptions.md)
and [testing guidance](../../plugins/springboot-architecture/skills/writing-springboot-tests/references/recovery-tests.md).
For a future blind trial, give the implementing agent only the POM, main sources, conventional tests
and contract. Keep the recovery scenarios, correction and answer key with the evaluator.
