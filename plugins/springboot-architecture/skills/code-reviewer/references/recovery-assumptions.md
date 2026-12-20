# Challenging recovery assumptions

Use this when a change can affect an operation after the caller has handed it off.
Start with a real supported action. Follow its identity through acceptance, the worker,
the provider, storage and the result the user sees.

1. Find the rule in the requirements, decisions or tests. Separate what the code does
   today from what the team promised. An inferred retry policy needs confirmation
   before you treat a disagreement with it as a defect.
2. Write one forbidden outcome and one progress condition. Name the event that starts
   the clock, who must act and what counts as completion. Use a documented bound
   or a reachable sequence that can repeat indefinitely. A single delayed poll alone
   does not prove starvation.
3. Pick the assumption that would make the implementation correct. Try to disprove
   it with the shortest supported history. Check the strongest guard first.

| Assumption | Challenge | Evidence that could rule it out |
|---|---|---|
| A timeout means nothing happened | Commit externally, drop the reply, recover | Provider enforces the same intent key across the full retry period |
| No matching result means safe to resend | Compare identical visible results with and without an earlier effect | Authoritative lookup plus protection from a late write |
| An expired claim stops the old worker | Resume it after its replacement succeeds | A conditional update protects local state. Check remote writes separately |
| Every ready item gets a turn | Put a busy item ahead of ready work for a whole batch | Selection excludes busy items before applying the limit |
| Replay preserves the original event time | Store and reload a timestamp just before a period ends | Both the queue and final store preserve the precision and time zone the rule requires |
| Removed work means completed work | Follow an unsupported item through recovery | Report successful, deferred and discarded outcomes separately |

4. Change one event to get a passing control. For example, deliver a late response
   just before takeover and again just after. Identify what the caller sees, what the
   database holds and how many effects actually occurred.
5. Run a focused local reproduction where permitted. In a read-only review, use a
   disposable copy when allowed. Keep real providers out of fault injection.
   Cite the command, the first divergent observation and the guard that failed.
   If you only traced the code, say so. Drop paths ruled out by the contract or a guard.

If the outcome depends on an undecided trade-off, present the two observable consequences
and the decision needed. Keep that question separate from confirmed defects.
