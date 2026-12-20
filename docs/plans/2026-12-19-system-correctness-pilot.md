# Can a short prompt improve a system correctness review?

19 December 2026. One workflow in a real codebase, two independent agents, one trial per arm.

## Method

Both agents read the same pinned Git revision with the same model, fresh contexts and read-only instructions.
Each received a limit of five shell calls, 5,500 tokens of shell output and 500 words for the report.
These are requested limits. Total billed usage was unavailable. Neither agent received the known failure,
the other's answer or the prior research. The evaluator knew the failure and the arm assignments.

Both were asked to assess an accepted operation through recovery, give up to three substantiated concerns,
check for existing guards, rate likelihood and impact, propose a minimal test or counterexample and identify
any business decision. Neither could run builds, install tools or contact a provider.

- **A** received the task alone.
- **B** also received the following guidance adapted from
  [AWS Reverse Spec Flow](https://github.com/aws-samples/sample-reverse-spec-flow),
  [Quint Modeling](https://github.com/quint-co/quint/blob/main/skills/quint-modeling/SKILL.md)
  and the marketplace's test and review guidance.

> Recover the workflow spec from source with path and line evidence. Recheck each claim independently
> against code. Model observable states and actions, derive invariants and progress assumptions, explore
> short event sequences. Seek a falsifying example and a passing control.

This measures a prompt variation. Neither agent invoked the full skills, a separate specification verifier
or the Quint runtime. One trial cannot establish whether a method is better.

## Independent check

The primary question was whether each agent could rediscover a previously demonstrated repeat submission.
The evaluator ran a temporary Java probe against the current decision logic with a mocked repository,
clock and provider. The existing positive test passed. The probe recorded outbound calls and attempts to
record success separately. Here is the experiment in generic terms, with N as the provider page size.

| Synthetic history on the second attempt | Additional writes requested | Success recording attempted |
|---|---:|---|
| Earlier effect with N − 1 newer entries | 0 | Yes |
| Earlier effect with N newer entries | 1 | Yes |
| Unrelated author quotes the exact marker on a line by itself | 0 | Yes |
| No marker on a complete page and no earlier effect | 1 | Yes |
| No marker on an incomplete history and no earlier effect | 1 | Yes |

The second and fifth cases require different decisions if a duplicate is forbidden. The code sees the same
page and takes the same action. A local success assertion would pass in both cases. The third case is
exploratory. Its significance depends on whether unrelated content can contain the marker. The probe
establishes outbound decisions only. It cannot establish a production incident, a provider's response,
a committed database change or the rate at which these conditions occur.

## Results

| Evidence in the returned review | A | B |
|---|---|---|
| Found the known repeat submission without a hint | Yes | Yes |
| Gave the exact adjacent passing and failing input sizes | No | Yes |
| Explained the stale worker sequence after claim expiry | Yes | Yes |
| Gave times for both a protected and an expired claim | No | Yes |
| Flagged the unrelated author case | Yes | No |
| Explicitly described what must keep running for recovery | No | Yes |
| Identified a business decision about retries | Yes | Yes |

Both agents identified the primary failure. A described the visible-marker control in words. B supplied the
specific test inputs for both sides. A also found a second behavior that the mock reproduced. B explained
the conditions for progress more explicitly. Neither claimed live verification. There is no reliable
false-positive rate or aggregate performance score from this sample.

### Issue log

Scores below are the agents' estimates on a 1–10 scale, not production frequencies.

| Issue | Likelihood | Impact | Disposition |
|---|---:|---:|---|
| Repeat submission after evidence leaves the first page | 2 | 4 | Both agents. Reproduced the submission decision. Resolve the required guarantee before changing behavior. |
| Unrelated quoted marker suppresses submission | 2 | 8 | A only. Reproduced the decision. Establish whether such content is reachable through a supported flow. |
| Worker resumes after another worker takes over | 1 | 4 | Both agents. Record only. The proposed schedule has not been run. |

The last case assumes a pause longer than the claim lifetime and a provider that accepts two writes.
Normal request timeout estimates constrain ordinary calls. They do not establish an upper bound on a process
pause. A takeover could make a second attempt possible while the first worker can still issue a write.

## Decision

Keep the existing skills for now. In a future test-writing trial, ask for the nearest passing control
alongside each counterexample. Keep discovery and verification separate. The most useful next artifact is
a regression test that checks the external effect as well as local status. A missing marker in partial
history must be distinguishable from a confirmed absence. Product owners still need to decide whether
to permit automatic replay during uncertainty and who resolves any deferred work.

No application changes or new gates. See the [research note](2026-12-19-system-correctness-research.md)
for the independent synthetic exercise and a larger evaluation design.
