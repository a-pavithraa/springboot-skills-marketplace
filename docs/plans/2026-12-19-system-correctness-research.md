# What recovery tests establish

The [pickup sample](../../tests/correctness-sample/README.md) tests three failure modes
under fixed schedules. It demonstrates defects in code. It cannot tell us whether a new
skill would help agents discover them. No new skill, reference or build gate follows from this pilot.

## What the pilot measured

Two fresh agents inspected one workflow in a real codebase at the same revision. Both used
the same model, a read-only task, at most five shell calls, 5,500 tokens of shell output and
a 500-word report. Neither saw the known failure. The evaluator knew the assignments.

- A received the task alone. B also received a short prompt to cite the source, infer states
  and assumptions, challenge a guarantee and give a passing control.
- Both found a repeat submission after evidence left the visible page. Both identified the
  risk of an old worker resuming after its claim expired.
- B gave precise inputs for each side of the boundary. A raised an additional concern about
  copied text matching an identifier. Real-world reachability of that case remains unknown.

One run per arm with no builds or tools for formal reasoning gives no estimate of skill
effectiveness. Defer the two longer recovery references pending a blind trial.

## What execution added

| Exercise | Conventional tests | New observations |
|---|---|---|
| External update on a real codebase | 86 passed | Four controls passed. Two schedules caused an extra append. An unrelated quoted identifier suppressed an append. The database reported success in all three cases. |
| Usage recording on a real codebase | 16 passed | Five probes passed. Two failures traced to timestamp precision. A third counted an intentionally discarded item as recorded. |

The first exercise used PostgreSQL and a stateful provider fake. It checked calls accepted
by the fake. It did not establish live provider behavior or incident frequency.
The second used MySQL 8.4 with usage-date bucketing enabled. A direct write used the input
month for the counter while the ledger rounded into the next month. Replay used the rounded
month for both. Preserving fractional seconds in both timestamp columns in a disposable
schema made those two tests pass. The discard-count discrepancy remained. No invoice was generated.

These observations support five questions in the existing outbox checklist. The pickup
sample exercises the first three. The time and count observations come from the second
exercise only. Private test sources and raw logs stay outside the public repository.

## Limits and next trial

[Brooker?s lease client](https://brooker.co.za/blog/2026/11/30/correctness.html) combines
simulation, mutation testing and proofs. Independent checking found progress defects even
after extensive verification. [AWS Project C2](https://aws.amazon.com/ai/agentic-ai/c2/)
combines agent inference and automated reasoning about concurrency.
[Amazon?s technical account](https://www.aboutamazon.com/news/aws/aws-project-c2-finds-bugs-ai-models-miss)
describes proofs covering event orderings. We did not run C2. A passing replay covers the
chosen schedule. It cannot rule out a different interleaving.

Before proposing longer guidance, register a scenario in [baseline scenarios](../../tests/baseline-scenarios.md).
Give each agent only the contract, POM, main sources and conventional tests. Keep the recovery
tests, fixes, this note and scorer outside its workspace. Repeat the same task several times
per arm on fresh copies with the same model, tools and budget. Compare current skills against
the candidate references. Run submitted tests against the planted code, each individual fix
and the combined correction. Count a detection only when its assertion fails on the intended
behavior and passes after the relevant fix. Report raw detections, false reports and cost.
Keep the shorter checklist unless the extra guidance improves the result.

## What the evidence supports

**Separate two questions.** [NASA's Systems Engineering Handbook, §2.4](https://science.nasa.gov/wp-content/uploads/2023/04/nasa_systems_engineering_handbook_0.pdf#page=21)
distinguishes verification against written requirements from validation against stakeholder needs in the intended environment.
For a change that returns `202 Accepted`, a test can prove that the server accepted a request.
Who can tell whether the work finished, and what can they do if it never finishes?
Ask the person who depends on that result to define success and acceptable recovery before the agent writes its tests.

**Test interactions that can go wrong even when each part works.** [Leveson and Thomas, STPA Handbook, chapter 2](https://psas.mit.edu/get_file.php?name=STPA_handbook.pdf#page=40)
examine actions that are missing, occur in the wrong circumstances, arrive at the wrong time or in the wrong order,
or last the wrong length of time. Apply the timing question to a delayed completion after cancellation.
Have the team decide which outcome should win, what the user should see and who handles a conflicting external result.
This exercise borrows one technique from the handbook. It does not constitute a safety analysis.

**Observe the whole journey.** [Google's SRE Workbook, Implementing SLOs](https://sre.google/workbook/implementing-slos/)
describes measuring user actions across multiple steps. For example, count distinct accepted jobs that reach the correct
user-visible state by the agreed deadline, divided by all distinct accepted jobs whose deadlines have elapsed in the window.
Count unresolved jobs in the denominator. Measure failures before acceptance separately.
Keep forbidden outcomes such as disclosure to the wrong person outside any availability error budget.

**Test the value of agent guidance locally.** In [Evaluating AGENTS.md, tables 2 and 3](https://arxiv.org/pdf/2602.11988#page=6),
generated context files increased mean cost by 20% on SWE-bench Lite and 23% on CTXBench.
Neither comparison with no file showed a statistically significant change in resolution rate.
Developer-written files also showed no significant difference from no file on CTXBench (p = 0.21).
These were Python tasks. They do not establish how a Spring Boot team will perform.

**Give agents a way to check their work.** [OpenAI's harness engineering report](https://openai.com/index/harness-engineering/)
describes a short repository index, an isolated running application per worktree, browser access and local telemetry.
This is a team experience report. It cannot isolate the effect of any one practice.
Try a small experiment with the same task, model and budget, once with current guidance and once with a linked,
runnable scenario. Reserve a failure case as an independent check. Compare the final system state, time and cost.
