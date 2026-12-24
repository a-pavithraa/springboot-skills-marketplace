# Making the test suite faster

Spring suites are slow because they start things: application contexts, containers, and a fresh read of every class for each ArchUnit test. The test methods themselves are often the small part. So measure what the suite starts, change the largest group, and measure again.

## Measure

```bash
python3 ${CLAUDE_SKILL_DIR}/scripts/assess.py . --measure-contexts --no-build --out <folder>
```

It runs the project's own suite on the last commit in a temporary worktree and prints the contexts built and reused, the time spent starting them and the containers, the slowest classes, the number of test methods and the time of the whole run. `report.json` has all of it under `test_contexts.measured`, and which classes share which settings under `test_contexts.shapes`.

Time the untouched and the changed version in turn, at least three runs of each with nothing else running, and compare the medians. On a developer machine two runs of the same commit can differ by a factor of two, so one fast run shows nothing. The contexts built and the containers started don't vary: when a change lowers neither, expect no saving.

## Where the time usually is

Take them in this order, largest measured group first. Skip any the numbers don't show.

1. **Classes with the same settings that each start their own container.** A `@Container` field and a `@DynamicPropertySource` method in the class make a context of its own, however alike the classes are. Look first for a base class or annotation the project already shares a container through, and move them onto it: the smallest change here, often only deleted lines. Check that each class cleans the tables it reads before each test, not only after its own, since the others now write to the same database.
2. **Repository tests that start the whole app.** When no shared whole-app context exists for them to join, move them to one shared slice, `@PersistenceTest` (`writing-springboot-tests`: `persistence-test-annotation.java`), so they share one small context and one database. Leave a class on the whole app when it needs a commit: after-commit listeners, two transactions at once, `REQUIRES_NEW`, or a constraint checked only at commit. The slice rolls each test back, so a query must flush first to see what the test saved.
3. **Spring tests that each set their own properties, imports or profiles.** Every distinct combination is another context. Move a setting into the shared annotation when it can hold for all of them. Don't move `@MockitoBean` there to save a context: a mock in the shared configuration replaces the real bean in every test that uses it, and those tests stop testing it. Test the class that needs the mock without Spring instead.
4. **More contexts than Spring's cache holds** (32 by default). Past that, Spring closes the least used and builds it again when asked: the misses then outnumber the distinct configurations. Items 1 to 3 fix the cause. Raising `spring.test.context.cache.maxSize` only trades memory for it.
5. **ArchUnit tests that each read the classes.** Reading takes seconds and the rules milliseconds. Give them one shared import held in a static field; after the harness is installed, `HarnessSupport.main()` and `all()` are that import, for the project's own ArchUnit tests too.
6. **Contexts that take seconds to close.** `spring.task.scheduling.shutdown.await-termination` on Framework 7.0.8 and 7.0.9 makes each closed context wait out its whole period. See the harness skill's section on rerunning before you remove it.
7. **Sleeps.** Replace each with a wait for the outcome that has a limit (`await().atMost(...)`).

Running tests side by side (`--parallel-tests`) comes after these, if at all: it hides the cost, and needs tests that share nothing.

## Keep a change only when it holds

One group per commit. For each:

- The same test methods run and pass: compare the counts in the two reports. A class that moved keeps its assertions word for word.
- It still catches a bug: break one line the moved tests guard (a query's `WHERE`, a mapping, a constraint in a migration), see the moved test fail, and put the line back.
- The time of the whole run fell by more than the noise. When it didn't, take the change back and say so in the result: a smaller number of contexts is not the goal.

When a moved class fails, read why before you add settings to the shared annotation to make it pass. Usually it depended on something the whole app did, which makes it a test of the workflow: leave it where it was.
