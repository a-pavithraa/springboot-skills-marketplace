# Test-writing harness: what the branch changed, what it found, and what it didn't prove

Written for review. It covers branch `harness/test-writing-rules` (all uncommitted on top of `2677dde`), the plan it implements (`2026-12-13-test-writing-harness-plan.md`) and what running it on two real codebases showed. Codebase A uses PostgreSQL, codebase B MySQL; both were written by coding agents. Counts only: no names, paths or classes from either codebase.

## 1. The question this branch tries to answer

Agent-written Spring Boot tests mostly pass. Reading both codebases showed they still cost and miss:

- They start the whole application far more often than needed (a full `@SpringBootTest` to test one controller).
- Each test class declares its own settings, so Spring's context cache can't share contexts between classes.
- Rows leak between tests that share one database container.
- Tests wait with no deadline, or sleep.
- Background code (`@Async`, listeners, `@Scheduled`) runs in no test.
- Controller tests skip Spring MVC, so security and Boot's JSON setup never run.

The branch adds gates (rules that fail the build), a shared test setup the harness seeds, an opt-in mode that runs unit tests side by side, assessment signals, and guidance for agents. This note is about the evidence.

## 2. What was built

| Part | What it does |
|---|---|
| 10 new `CodeRulesTests` rules | `@DirtiesContext`; per-class containers; standalone MockMvc; waits with no deadline; full-app tests that mock a controller's services; web slices without the app's security; per-class context settings; rollback on a real port; and, with parallel tests on (experimental), Spring tests without the context lock and tests that change JVM-wide state without its lock |
| 3 `BuildSetupTests` rules | a JVM per test class; tests on H2 (or with migrations off) while production runs a server database; JUnit parallel keys in the build file |
| Seeded test setup | `@IntegrationTest`, `@PersistenceTest`, `TestcontainersConfiguration`, and for Postgres a guarded `reset.sql` that empties the app's tables before each class and after each test |
| `--parallel-tests` (opt-in) | test classes side by side, Spring tests one at a time under one lock; `LogLeakCheck` attributes log lines to the right test |
| `assess.py` | the new rules as findings; the Tests tab groups classes by Spring configuration; `--check` warns when full-app configurations grow; `--measure-contexts` reads Spring's real cache statistics; signals for untested background code and whole-table counts |
| Guidance | parallel-safe unit tests by default, test-design reference, templates, reviewer traps, `AGENTS.md` sections |

Two of the ten rules come from the plan's inserted Tasks 6a and 7a. `integrationTestsCleanUpInsteadOfRollingBack` came in because a full-application test on a real port runs the request on the server's thread, so its `@Transactional` rolls back nothing the server wrote and the rows reach the next test; the seeded `reset.sql` is the fix it points to. `webSlicesUseTheAppsSecurity` came in because turning full-application web tests into slices (the fix for `webTestsLoadOnlyTheWebLayer`) silently swaps the app's `SecurityFilterChain` for Boot's default, so a slice passes a request the app would refuse. Two more rules, for tests in a fixed order and static state several test classes share, came from a talk's checklist in the second review and were removed before merge: neither had fired on either codebase, and `assess.py --random-order` finds the real order dependencies (on codebase A, one run with seed 20261214 found none).

Verification on the branch: script suite 486 OK; Maven end to end 237 checks in both NullAway modes; Gradle 24 checks each for Groovy and Kotlin; test isolation on a real Postgres (passes in any order; fails without the reset).

## 3. What the real codebases showed

### Findings the rules produced (counts)

| Rule or signal | A | B |
|---|---|---|
| Full-app test that mocks a controller's services | 9 | 0 |
| Spring test with its own context settings | 71 | 3 |
| Spring test starting its own containers | 8 | 2 |
| Standalone MockMvc (security never runs) | 2 | 6 |
| Tests on H2 while production runs MySQL, or migrations off | 0 | 2 |
| Schema from Hibernate instead of the migrations | 0 | 1 |
| Sleep in a test / wait with no deadline | 0 / 0 | 1 / 1 |
| Background code no test refers to | 0 | 19 |
| Spring test counting a whole table | 1 | 2 |
| Spring test classes / distinct configurations (estimated) | 24 / 18 | 16 / 3 |
| Contexts built, measured | 21 (run partial: some of A's own tests fail) | not measured |

These match the hand count in the plan's table where the commit and the reading agree. Two differ, and both are explained: A's commit has 3 background classes and tests mention each (the plan counted 6 from the working tree), and 9 of A's 18 full-app web tests mock only other systems, which the rule leaves alone on purpose.

### Fixing one rule's findings in A

All 9 full-app controller tests became `@WebMvcTest` slices in a worktree, importing the app's security configuration. All 82 test methods passed unchanged, and `assess.py --check` passed the items with no test lost.

| | Before | After |
|---|---|---|
| Full-app tests mocking a controller's services | 9 | 0 |
| Full-application configurations (estimated) | 16 | 7 |
| Distinct configurations (estimated) | 18 | 18 |
| Contexts built (measured) | 21 | 21 |
| Findings | 202 | 193 |

**This did not reduce the number of contexts.** Each slice names its own controller, so nine full-app contexts became nine web-only contexts. Each is smaller (no datasources, migrations or schedulers), but suite time was not measured, so the speedup is unproven.

## 4. Issues found, and where they came from

### Harness bugs that only real code exposed (all fixed, each with a test that failed first)

1. The harness seeded `spring-boot-resttestclient` in test scope, and its own `bootDependenciesAreNotTestOnly` failed the build on it: every seeded web project would have been red.
2. The assessment's `BuildSetupTests` run compiled with every Error Prone check on while `baseline.py` turns them off, so a codebase with Error Prone errors silently lost every build finding (codebase B lost its H2 finding this way).
3. `webTestsLoadOnlyTheWebLayer` listed mocked types in field order, which varies between runs, so a recorded violation came back as "new" (`--check` reported two false regressions).
4. Under parallel runs, Spring Boot's Logback reset detached `LogLeakCheck`'s shared appender, so a leak in a Spring test's background thread passed.
5. A Python edit on Windows wrote CRLF into `check.sh`, which killed every Docker run before any check (process, not product).

### Found by the fresh whole-branch review (six fixed, one kept)

| # | Finding | Status |
|---|---|---|
| 1 | Turning `--parallel-tests` on or off later never updated an existing `AGENTS.md` | fixed: the rerun names the lines to add or remove |
| 2 | `--parallel-tests` without the `tests` area ran tests side by side with no lock rules | fixed: refused |
| 3 | Tests run through `@SpringJUnitConfig` were invisible to every Spring-test rule | fixed |
| 4 | A shared annotation that mocks a controller's collaborator got its tests reported as full-app web tests, though that is the pattern the harness recommends | fixed: only the test's own mocks count |
| 5 | Global-state locks protected only tests that took them; Spring tests reading the locale ran beside a test changing it | fixed: shared Spring annotations hold read locks |
| 6 | `reset.sql` listed dropped, renamed and commented-out tables, so every integration test failed | fixed: follows migrations in Flyway order |
| 7 | New build rules can't be recorded, so a codebase breaking them fails CI on the first install | kept: no `BuildSetupTests` rule has ever been recordable, and the assessment lists them before adoption |

Thirteen minor findings are deferred (the ledger lists each): unstable text in one more message across commits, gaps in the wait and lock rules, `reset.sql` reuse on MySQL, compose images with extensions, and two small `LogLeakCheck` races that miss a leak rather than fail wrongly.

## 5. What is proven, and what isn't

**Proven**
- The rules find real, specific problems in agent-written code, and each failure message leads to a fix that keeps the tests.
- Data isolation: with the seeded reset, tests pass in any order; without it a leaked row fails a test.
- Rules shipped to a project recorded by the old harness fail only on new violations after `baseline.py` reruns.
- Running the harness on real code finds harness bugs the sample project doesn't.

**Not proven**
- **Speed beyond slicing.** Slicing A's controller tests saved about 20 s of 150 (section 7); merging configurations showed no gain above the noise.
- **That merging configurations pays**: tried for the 9 controller tests in A (section 7), contexts fell from 21 to 13 with no measurable time gain.
- **`--parallel-tests` on a real codebase.** Proven only on the sample project.
- **Gradle assessment end to end.** Unit-tested only.

## 6. How much more is there to gain

Section 7 holds the experiment that answers this. Its plan was: in A's worktree, merge the nine controller slices behind one shared slice annotation and one module's four full-app tests behind one shared set of mocks, then measure contexts and wall-clock suite time for A's commit, the slice version and the merged version, back to back.

Upper bound from the estimate: A has 18 distinct configurations for 24 Spring test classes. If the 9 controller slices became 1 and one module's 4 full-app tests 1, that is about 7 fewer contexts out of 21 measured. Whether that is minutes or seconds depends on what one context costs here, which only the timed run shows.

Decision rule for the context rules (`springBootTestsShareOneConfiguration`, the context counts and the `--check` warning):
- If merging cuts both contexts and suite time clearly, keep them as gates.
- If it cuts contexts but not time, demote them to assessment signals.
- Keep the correctness rules, data isolation and the background-code signal either way: they found real problems independent of speed.

Outcome (§7, §8): merging cut contexts but only seconds of time, yet `springBootTestsShareOneConfiguration` stays a gate. The decision rule above weighed only time; the rule's value is as a guardrail on new tests and against extra connection pools and background threads, which time doesn't measure.

## 7. Experiment: merged configurations in codebase A

Three commits in a worktree of A, each suite run whole (829 tests, all passing every time), one JVM, Spring's cache statistics at DEBUG, after a warm-up compile. Two rounds, back to back on an otherwise idle machine:

| Version | Round 1 | Round 2 | Contexts built | Reuses |
|---|---|---|---|---|
| A as it is: 9 controller tests start the whole application | 158 s | 144 s | 21 | 3477 |
| The 9 as separate `@WebMvcTest` slices | 137 s | 124 s | 21 | 3395 |
| The 9 sharing one slice annotation that mocks every controller's services | 132 s | 169 s | 13 | 3329 |

What it shows:

- **Slicing the controller tests is a steady gain**: about 20 s in both rounds (13 to 14%), with the same context count. The time came from lighter contexts (no datasources, migrations or schedulers), not fewer.
- **Merging the slices into one shared configuration is not a proven gain.** It cut contexts from 21 to 13, but the time was 5 s better in one round and 45 s worse in the other. Run-to-run noise here is at least 15 to 20 s, so two rounds can't separate it; the shared slice also loads every controller and 22 mocks, so each test class pays for a larger context.
- The "partial" status on the earlier `--measure-contexts` runs came from the harness's own rule tests failing in the assessed worktree, not from A's tests: A's suite passes as it is.

What it means for the rules:

- `webTestsLoadOnlyTheWebLayer` earns its place as a gate: its fix keeps every test and saves measurable time.
- This experiment does not test `springBootTestsShareOneConfiguration`: that rule covers only full-application `@SpringBootTest` classes, and these were web slices. It shows that slice contexts are cheap; §8 measures full-application ones.
- The context counts and the `--check` warning stay useful as information; the count alone is not a cost model, since one full-application context costs far more than one slice.
- How much more there is to gain in A is bounded by what remains full-application: 7 configurations, of which 4 are repository tests that start their own containers (`springTestsTakeContainersFromTheContext`) and 1 is a feature-off variant that must stay separate. Moving the repository tests onto one shared container configuration is the next candidate, worth timing the same way before any rule is tightened.

Limits: one codebase, two rounds, one machine. The noise is large enough that only the slicing result should be quoted as a number.

## 8. Experiment: repository tests on one shared container, and where the startup time goes

The next candidate from §7. Four repository tests in A each started their own Postgres with `@Container` and set its URL with `@DynamicPropertySource`, so each built its own context too. The change: one test configuration with a static container and a `DynamicPropertyRegistrar` bean, imported by all four (A reads its own datasource keys, so `@ServiceConnection` can't wire them). The four pass unchanged on the shared database: 90 test methods. Timed against the shared-slice commit from §7, alternating, two rounds, 829 tests passing every run. Startup is split by the log lines each part writes: Testcontainers' `Container ... started in`, Boot's `Started <TestClass> in N seconds` (one per context it builds) and Flyway's `Successfully applied`:

| | Before | After |
|---|---|---|
| Wall time, two rounds | 226 s, 198 s | 103 s, 140 s |
| Contexts built | 13 | 10 |
| Postgres containers started | 7 | 4 |
| Container start time | 18.8 s, 15.7 s | 7.6 s, 10.4 s |
| Context start time (Boot's lines) | 61.1 s, 55.5 s | 25.6 s, 35.1 s |
| Flyway | 2 to 3 s | under 1 s |

What it shows:

- **The reproducible saving is about 13 to 19 s per run, split evenly**: 3 containers not started (about 3 s each) and 3 contexts not built (2 to 3 s each). The two came together because each container had its own `@DynamicPropertySource`, which made its own context.
- **The rest of the drop is noise, not the change.** The first context of each run carries the JVM's warm-up and took anywhere from 10 s to 29 s across today's runs of the same code; most of the context-time and wall-time difference is that one context. The machine was also slower than in §7 (the same "before" commit took 132 to 169 s there).
- **Startup is not where A's time goes.** Every context and container after the first costs 30 to 45 s together, of a 124 to 169 s suite. Most of the run is the tests themselves, so no fix to configurations or containers can halve A's build.

What it means for the rules:

- `springTestsTakeContainersFromTheContext` stays a gate: each container a test starts costs a container start and a context, a few seconds each, and the fix keeps every test.
- `springBootTestsShareOneConfiguration` stays a gate, and the reason is not time. Its findings are recorded and never fail, so what it does is stop the next test from declaring its own settings, which both codebases showed agents doing by default; and each extra full-application context also holds its own connection pool against the shared database and its own background threads (at Hikari's default of 10, seven contexts hold 70 connections against Postgres's default limit of 100). Its because-text now says that, and that the shared annotation mocks only other systems: a mock there replaces the real bean in every test that uses it.
- The time it can still save in A is bounded, so merging the remaining configurations was not timed. After this commit the source holds 7 full-application configurations (one of 4 classes, the shared-container one of 4, and five of 1). In round 1 Boot logged 10 context starts, `Started <TestClass> in N seconds`, of 10.6, 2.3, 3.1, 1.3, 1.4, 1.8, 1.1, 1.2, 1.3 and 1.6 s; the first carries the JVM's warm-up. Merging all 7 into one removes at most 6 contexts: about 8 s at the median of 1.4 s, 19 s at the slowest 3.1 s, before containers, and one of the 7 is a feature-off variant that must stay separate.
- `assess.py --measure-contexts` now records each context's start time from Boot's line (`contexts`, `load_seconds`) and shows the three slowest on the Tests tab. It also records the containers started and their start time from Testcontainers' own line, leaving out its Ryuk reaper: on A's logs, 6 Postgres starts (17.2 s) before the shared container and 3 (6.4 s) after.

### The PragmaTech spring-test-profiler on A (assessment worktree only, then removed)

Version 0.5.2, added as a test dependency to the original commit; it activates itself and all 829 tests pass on Boot 4.1. What it reported, against Spring's and Boot's own lines from the same run (another build ran beside it, so its times are inflated in both columns):

- **Context count off by two:** 19 created plus two entries with 0 beans and 0 ms, where Spring's cache held 21 and Boot logged 21 starts.
- **Load time includes container start**, which Boot's line does not: 4 contexts of 10 to 31 s against 3 to 6 s for the rest. That is the useful part, and reading Testcontainers' line gets it without the dependency.
- **"Potential time savings" of 2.5 minutes (89%)** counts every context with a similar neighbour as removable; §7 and this section measured that merging saves seconds.
- **The nearest-context comparison explains little here:** for 14 of 19 contexts it shows no attribute differing from the nearest one, because it compares context customizers by class name and different `@MockitoBean` sets look the same. Its README's answer is a `ContextCustomizerExtension` per customizer type.

So the harness takes the measurement idea (time per context, containers included), not the library or a listener of our own.

## 9. Experiment: running A's test classes side by side

The minimum `--parallel-tests` needs, applied by hand to A's worktree on top of §8's commit: the three JUnit settings the harness writes (classes concurrent, a class's methods one after another), `@ResourceLock("spring-context")` on each of the 24 Spring test classes, and `@Isolated` on the 4 classes that capture output. A's own tests needed no other change. Alternating with the sequential commit, two rounds, 829 tests every run:

| Round | Sequential | Side by side |
|---|---|---|
| 1 | 142 s, all pass | 111 s, all pass |
| 2 | 97 s, 10 failures and 1 error | 77 s, all pass |

Both versions built 10 contexts, started 3 Postgres containers and held at most 10 contexts in the cache, so the gain is unit tests running beside the Spring tests, not fewer contexts: 31 s and 20 s, about a fifth, in both rounds. The machine's noise is larger than the gain between rounds (the same sequential commit took 142 s and 97 s), so two rounds show the direction, not the size.

The sequential round-2 failures were in the web-slice classes that share one slice annotation and its mocks, §7's merged-slice change rather than A's own code: tests found a stub missing that they expected. Every class took 20 to 48 s that round, under memory pressure, so the failures look timing-dependent, between classes that share one context and its mocks. That is the hazard of putting mocks on a shared annotation; it was not reproduced, so it is a lead, not a cause. The side-by-side runs, whose locks make those classes take turns, passed both rounds.

Not covered: A doesn't have the harness's `LogLeakCheck`, so leak detection side by side was checked on the sample project only; and codebase B wasn't run (it needs JDK 21 for its Lombok version).
