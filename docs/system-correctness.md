# Verifying recovery in Spring Boot

A warehouse asks a carrier to book one pickup. The carrier accepts the request and the reply
never arrives. After a retry the warehouse shows **Confirmed**. How many pickups did the
carrier book?

The answer requires evidence from both sides of the operation. This guide shows how to
obtain it and how to report what remains uncertain.

## Run the example

From the repository root with Python 3.10+, Git, Maven 3.9+ and JDK 21 or later, run

```sh
python tests/correctness-sample/check.py
```

| Run | Expected observation | What this establishes |
|---|---|---|
| Conventional | 3 passed | The sample accepts work, handles ordinary polling and allows distinct intents |
| Planted | 6 passed, 3 expected failures | Each failure has a passing control. The runner checks the assertion messages and values |
| Corrected | 9 passed | The same observations hold after the reference correction for these schedules |

The runner exits zero only when the experiment matches those expectations. The planted
code stays in place. A direct Maven invocation of the recovery tests on that code should fail.
See the [sample instructions](../tests/correctness-sample/README.md) for commands for each pair,
the [test cases](../tests/correctness-sample/src/test/java/example/pickup/RecoveryScenarios.java)
for event order and the [patch](../tests/correctness-sample/reference.patch) for the changes.
The experiment adds no build gate or dependency to a project that installs the skills.

## Apply it to an existing workflow

Use one supported action where an incorrect outcome matters to a user. Prefer an action that
crosses a transaction, worker or provider. Reuse the project's own vocabulary and system map.

### 1. Review the promise

Example request for [code-reviewer](../plugins/springboot-architecture/skills/code-reviewer/references/recovery-assumptions.md)

> Review one accepted operation through recovery. Cite the requirement and the code that
> implements it. Find a sequence that could violate it and the strongest guard against
> that sequence. State which outcome is still a product decision. Leave the source unchanged.

Separate a written requirement from an inference. The existence of a retry button tells you
that a user can repeat a request. It cannot tell you whether the user accepts a duplicate.

| Question | Example for a pickup |
|---|---|
| What identifies the user's intent? | A stable pickup ID, reused on retries. A second order has a different ID |
| What must never happen? | Two bookings for one intent, or a late error undoing a confirmed booking |
| What progress is promised? | A worker that runs without contention picks the oldest eligible row on its tick |
| Which assumptions matter? | The carrier atomically remembers each key across the retry horizon. A worker may outlive its claim |
| What is still undecided? | Who resolves an uncertain booking if the provider forgets keys before the last retry? |

For time-based guarantees, record the clock, when it starts, the deadline, and which
dependencies must be healthy. State exactly what one observed delay can establish.

### 2. Challenge one assumption at a time

Example request for [writing-springboot-tests](../plugins/springboot-architecture/skills/writing-springboot-tests/references/recovery-tests.md)

> Write a failing case and the closest passing control. Run them against the same
> implementation in isolation. Check the accepted external effects and the local state
> independently. Record the command, the event order, and the first assertion that diverges.

For a lost reply, keep the provider's full ledger in the test. Let the application see only
the page it would receive in production. Commit the effect before raising the timeout.
Repeat the request with the same intent. Move exactly one more unrelated entry onto the page.
If the external count changes from one to two while the local status stays confirmed,
the test has exposed an assumption about history visibility.

For a worker takeover, pause the first worker at a named step. Advance a fixed clock across
the actual comparison in the claim query. Run the replacement, verify its result, then resume
the first worker. Try pausing before the remote write as well as after it. A conditional
database update may prevent a late failure while leaving the remote operation exposed.

For time-sensitive data, compare the original timestamp with the queue record, the final
ledger and the derived period. Use the production database engine and column definitions.
A direct write and a replay can agree with each other and still disagree with the input.

### 3. Record evidence and limits

Keep the following alongside the existing workflow description or regression test.

- **Origin.** Cite the rule. Label inferred behavior and decisions that still need an owner.
- **Control.** Record the input that passed and the one change that triggered failure.
- **Evidence.** Give the command, observed values and independent source of each value.
- **Scope.** Identify the real layers, the simulated dependencies and any unsupported assumptions.
- **Correction.** For an authorized change, rerun the unchanged pair and conventional suite.
  A failing setup, a skipped test or an unexecuted proposal cannot confirm a defect.

## What happened outside the sample

These are anonymized observations from two focused exercises. Application-specific fixtures,
source, identifiers and raw logs stay outside this repository. Only the pickup experiment
above is reproducible from this checkout.

| Exercise | Existing checks | Additional checks | What the checks established |
|---|---:|---:|---|
| External update on a real codebase | 86 passed | 4 passed, 3 failed | A limited history and a paused worker each allowed a second append. A seeded copy of an identifying line suppressed an append |
| Metering on a real codebase | 16 passed | 5 passed, 3 failed | Direct write and replay differed near a month boundary. Discarded work was counted as recorded |

**External update.** The worker and PostgreSQL repository were real. A stateful provider fake
accepted each append. The queue skipped a claimed row correctly and a late failure did not
undo success. The copied-line case depends on whether such content can occur through a supported
path. The experiment did not measure provider behavior or production incident rates.

**Metering.** With usage-date bucketing enabled, MySQL 8.4 rounded a fractional timestamp into
the next month. The direct counter used the incoming month. The replay counter used the stored
month. Preserving fractional seconds in both timestamp columns in a disposable schema changed
the result to seven passes and one failure. The remaining case seeded an obsolete event type.
Its removal was intentional. The reported count contradicted the method's description.
The exercise did not generate an invoice or establish deployment settings.

Six failing checks do not imply six distinct production bugs. Two checks shared a timestamp
cause. The exercises tested implementations under specific conditions. They did not measure
how much the new guidance helps an agent.

## Evaluating the skills

The [initial pilot](plans/2026-12-19-system-correctness-pilot.md) compared two short prompts in
one trial. Both agents found the known repeat submission. The guided agent supplied more exact
controls and the baseline agent raised an additional conditional concern.

For a blind follow-up, give each agent the same task, budget, starting commit and tools.
Expose only the sample contract, POM, main sources and conventional tests. Keep this guide,
the answer key, scenario tests and correction outside the agent's workspace. Compare discovery
alone, test guidance alone, both together and a baseline. Score the behavior of the submitted
tests against planted and corrected implementations. Record missed failures, unsupported claims,
regressions, time and cost across repetitions before promoting guidance into enforcement.

See the [research note](plans/2026-12-19-system-correctness-research.md) for sources and a
smaller standalone Python experiment.
