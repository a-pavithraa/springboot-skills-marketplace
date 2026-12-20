# Replaying recovery failures

Start from an accepted operation. Identify its stable business identity, the external
effect and the state visible to the caller. Take the expected result from the contract.
Never assume that every retry must complete automatically.

## Build the smallest replay

- Use the application's normal entry point. Commit the initial write before a second
  worker reads it. An enclosing test transaction can hide both the row and the defect.
- Let a stateful fake record accepted effects. Keep its complete ledger separate from
  the response the application can read. Implement only documented provider guarantees,
  including the lifetime and scope of any deduplication key.
- Set the clock explicitly. Place a one-shot callback between two observable events
  to run another worker. For true overlapping transactions use independent connections,
  bounded barriers and the production database engine. Release waits in cleanup.
- Change one input or scheduled event per pair. Start both runs from fresh state.

| Question | Passing control | Challenge |
|---|---|---|
| Can a repeat create a second effect? | Original receipt is the last visible entry | One more unrelated entry pushes it off the page before retry |
| Can an older outcome undo completion? | Return the original timeout while its lease is valid | Let a second worker confirm after expiry, then return the timeout |
| Does ready work progress on the promised tick? | First row has completed | First row still has a valid claim, second row is ready |
| Does replay preserve the accounting period? | Write an event near the end of a month directly | Replay the same input through the queue in a fresh database. Compare both persisted times and totals with the source month |
| Does a success count reflect completed work? | Retry an item already committed | Include an item the worker rejects. Compare reported successes with actual effects and remaining work |

Assert intermediate facts so the test proves it reached the intended schedule.
For example, check that the provider committed before losing the reply and that the
replacement worker completed before the old worker resumed. Then assert the final
external count, persisted result and caller view separately. Include a legitimate
second intent so refusing all repeats cannot pass.

## Keep the evidence

Record the command, event order or seed, expected and observed result, and the
closest passing control. An exception during setup is not a reproduced defect.
For an authorized fix, rerun the unchanged pair and the conventional suite.
If the original already passes, temporarily break the relevant guard in an isolated
copy and verify that the intended assertion fails. State what remains untested,
especially provider behavior, process restarts and actual lock contention.
