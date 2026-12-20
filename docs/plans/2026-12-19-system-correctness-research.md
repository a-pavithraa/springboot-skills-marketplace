# How a Spring Boot team can check that a change delivers the intended outcome

**Recommendation, 19 December 2026.** Pilot one workflow that can leave a user uncertain after a timeout.
Ask the person responsible for the outcome to approve what counts as success, what must never happen,
and what should happen by a deadline when the system cannot tell. Give the agent a command to run both
sides of the timeout and a way to inspect the resulting effects. Keep the exercise in the existing skills
until a trial shows which parts help.

## Why start here

The [team harness](../../plugins/springboot-architecture/skills/spring-boot-team-harness/SKILL.md)
already checks structural rules. The [review guide](../../plugins/springboot-architecture/skills/code-reviewer/references/architecture-patterns.md#outbound-webhooks-and-outbox-delivery)
already covers leases, retries and deduplication. The [test skill](../../plugins/springboot-architecture/skills/writing-springboot-tests/SKILL.md)
already teaches properties. A real codebase goes further with a system map, numbered invariants,
decisions, tests with two workers, a list of known gaps and checks in the running app.

One question still cuts across all of these. **Can two histories that look identical to our code require
different actions?** In a local experiment on a real codebase, a repeated operation took different paths
depending on whether evidence of the first effect still fit on one page. Both paths attempted to record
success. The experiment exercised Java decision logic with a mock adapter. It did not measure incidents
or observe a live provider. The independent warehouse example below illustrates the design problem.

[Marc Brooker's account](https://brooker.co.za/blog/2026/11/30/correctness.html) and the
[lease client](https://github.com/marcbrooker/lease-client#what-is-not-covered) suggest three useful habits.

1. Make the safe operation easy to call. Put timing and ownership checks inside the module whenever possible.
2. Name the assumptions each guarantee needs. Check the protocol and its implementation separately.
3. Try to break the evidence. Brooker reports that independent checking found two progress bugs.
   In one case the proof covered less than the agent claimed. Keep the limits beside the claim.

A business application needs one more decision. Who is harmed if the specification itself is wrong?
For example, a system can obey a rule that forbids editing a shipped order while leaving staff no way
to correct a delivery address. Walk through the exception with the person handling it.

## A runnable experiment

A warehouse asks a carrier for one pickup. The reply is lost. Either the carrier scheduled a pickup or
the request never arrived. Two unrelated bookings fill the recent activity page in both histories.
The employee sees the same screen. Resending can book twice. Declaring success can lose a pickup.
Waiting forever avoids duplicates but strands the employee.

Save the block as `pickup.py` and run `python pickup.py`. Only the checker sees the carrier's full history.
The last policy assumes an atomic carrier operation that remembers each request ID across all attempts.

```python
from itertools import product


def run(policy, landed, newer):
    ledger = ["pickup"] if landed else []
    ledger.extend(["other"] * newer)
    recent = ledger[-2:]
    if "pickup" in recent:
        state = "confirmed"
    elif policy == "resend":
        ledger.append("pickup")
        state = "confirmed"
    elif policy == "wait":
        state = "pending"
    elif policy == "escalate":
        state = "assigned for review"
    elif policy == "keyed":
        # The carrier alone has access to the complete ledger.
        if "pickup" not in ledger:
            ledger.append("pickup")
        state = "confirmed"
    else:
        raise ValueError(policy)
    return ledger.count("pickup"), state


for policy in ("resend", "wait", "escalate", "keyed"):
    duplicates = overdue = reviews = 0
    for landed, newer in product((False, True), range(3)):
        count, state = run(policy, landed, newer)
        duplicates += count > 1
        overdue += state == "pending"
        reviews += state == "assigned for review"
        assert state != "confirmed" or count >= 1
    print(policy, duplicates, overdue, reviews)
```

Each row counts six cases at the decision deadline. The columns count duplicates, unassigned pending work
and assigned reviews. The cases have no assigned probabilities.

```text
resend 1 0 0
wait 0 4 0
escalate 0 0 4
keyed 0 0 0
```

The review policy assumes a durable handoff. It makes four cases someone's responsibility and proves
nothing about eventual pickup. Check review age and resolution separately. The keyed policy assumes a
capability the carrier might lack. Remove its membership check and the duplicate reappears.
Even a complete scan cannot rule out an earlier request still in flight. A local lock cannot recall
a request already sent. See [AWS on request identity and late arrivals](https://aws.amazon.com/builders-library/making-retries-safe-with-idempotent-APIs/).

## What to put in the application

Extend the existing flow description. Give each important claim an ID and link to the narrowest test,
the operational check and the person who owns recovery. Keep implementation details in code.
Use this example only after a product owner agrees on the meaning of a pickup.

| Claim | Required assumption | Evidence to seek | Remaining question |
|---|---|---|---|
| S1. At most one booking per accepted intent | Carrier deduplicates the same immutable intent for the entire retry horizon | Count bookings in the carrier ledger after lost replies, restart and overlapping workers | What happens after key expiry or a changed address? |
| S2. Confirmed means a matching booking exists | Receipt identifies the intended shipment and revision | Compare receipt and request, then read the user view after restart | Can the carrier later cancel it? |
| L1. By deadline D every accepted intent has confirmation or a named reviewer | Durable acceptance, bounded backlog and an available review queue | Advance time with the worker stopped and check the independent overdue alarm and assignment | Who acts if the queue is down? |
| L2. Review ends in resolution or escalation by E | Staff coverage and access to provider evidence | Rehearse the runbook and measure oldest open review | What happens outside staffed hours? |

D and E are product decisions. Start both clocks from specified events, for example acceptance and assignment.
Track confirmed, assigned, overdue and unknown separately. A rejected request belongs in a separate measure.
Include a successful recovery as a positive control so an implementation that refuses everything fails.

### Make the interface carry the rule

- Accept a stable intent ID and immutable request. Reject reuse with changed content. Store the intent with
  the business change in one transaction. Reuse an existing durable record when it already serves that purpose.
- Move retry decisions into a small deterministic function of state, new evidence and time. Express lookup
  results as `Found`, `Absent` or `Unknown`. A truncated history yields `Unknown` when the marker is missing.
  Even `Absent` needs a separate guarantee against a late writer before a resend is safe.
- Keep the clock, storage and carrier behind the module's interface. Use a conditional write to reject stale
  local failures. Define how to reconcile late successes. Check local ownership and remote deduplication independently.
- Let the user see what was accepted, what completed and who can resolve uncertainty. Test that a second
  click or another worker cannot bypass that decision. Keep payloads out of telemetry.
- Check deployment assumptions against effective settings. Reject impossible local combinations at startup.
  For remote assumptions, record the last check and stop automatic replay when the guarantee expires.

### Build evidence in increasing order of cost

1. **Ordinary change.** Run an example through the public interface. Verify the observed result and one denial.
2. **Durable or external effect.** Drive the real Spring entry point with Postgres and a stateful HTTP fake.
   Have the fake persist the effect before dropping the response. Also drop a request before applying it.
   Restart the worker, then assert the ledger, database, user view and recovery queue independently.
   [Spring Modulith records listener completion](https://docs.spring.io/spring-modulith/reference/events.html).
   That record alone cannot establish what a remote provider did.
3. **Shared protocol.** Use a controllable clock and barriers. Pause worker A after sending, expire its claim,
   let B recover, then resume A. Reverse the replies. Include deadline equality, backlog and process death.
   Save the seed and event order. Remove one guard and show the relevant check fails for the expected reason.
4. **High consequence or complex concurrency.** Model two workers and one intent first. Explore reorderings,
   partitions and retries with a bounded state model. State bounds and fairness assumptions. Replay counterexamples
   through the implementation. Report separately what the model checked, what Java executed and what a sandbox confirmed.
5. **After deployment.** Reconcile accepted IDs against independent receipts. Alert on the oldest unresolved
   intent even when jobs report success. Exercise disabling sends, preserving pending work, reconciling and
   resuming without replaying confirmed effects. Turn an incident into a minimized regression scenario.

## What to put in this marketplace

| Order | Proposed change | Acceptance evidence |
|---|---|---|
| 1 | Add a synthetic pickup task to [baseline scenarios](../../tests/baseline-scenarios.md). Pin the initial app and keep the grader outside the agent's editable files. | Existing tests pass on a deliberately faulty solution. The independent check catches the duplicate and a second solution that waits forever. |
| 2 | Add a worked example under `writing-springboot-tests` and link it from the existing outbox review guidance. | One command prints the event order, external count, local state, user outcome and pending age. Replaying the same order reproduces the result. |
| 3 | In the team harness, point to the project's existing map, verification command and recovery instructions. Offer a short example only where missing. | An agent can find the owner and run the scenario from a clean checkout. Installation preserves existing guidance. |
| 4 | Trial an optional `assess.py` signal for an explicitly declared journey with a broken evidence link. Report missing declarations as unknown. | Fixtures cover moved tests, unsupported builds and intentionally absent links. A valid link establishes discoverability only. |

Run the baseline and treatment in fresh worktrees with the same model, tool permissions, prompt and budget.
Repeat and report raw passes per task, false success claims, unnecessary refusals, elapsed time and cost.
Hold back a late success and a legitimate second intent with identical payload. Include a simple unrelated change
to measure overhead. Keep the smallest intervention that improves outcomes. Follow [AGENTS.md](../../AGENTS.md)
and the [gate audit](2026-12-15-gate-audit-findings.md) before promoting any signal. This note installs no checks.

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
