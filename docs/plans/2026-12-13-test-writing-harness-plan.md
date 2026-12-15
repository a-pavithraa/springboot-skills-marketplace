# Test-writing rules in the team harness: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make agent-written Spring Boot tests use the right slice, share Spring contexts, run against the production database, wait for asynchronous work with a deadline, and (opt-in) run unit tests in parallel beside sequential Spring tests. Each of these is checked by a build gate wherever a rule can decide it from bytecode or build files, and reaches the assessment report, `/fix-audit` and `--check` like every other gate.

**Architecture:** Nine new ArchUnit rules go in the existing `CodeRulesTests` under the `tests` area, and three new rules in `BuildSetupTests`. `assess.py` learns to run `BuildSetupTests` so its failures become findings, reports failures of the rules it never records, gets one new signal (background work no test references) with a new `cover` action, and `--check` warns when a fix adds Spring test configurations. `apply_harness.py` seeds a shared `@IntegrationTest` / `@PersistenceTest` / `TestcontainersConfiguration` once on projects that have none, and gains an opt-in `--parallel-tests`. What no rule can decide (what a test must protect, which scope is the smallest that still exposes the defect, whether an async test waits for the right outcome, which mocks belong in the shared annotation) goes in the `AGENTS.md` template, the `writing-springboot-tests` skill and `/fix-audit`: the agent decides those and shows its evidence; an agent's verdict never switches a gate off.

**Tech Stack:** Java 21+ ArchUnit 1.5.1 rules (the version `assets/pom/rules-dependencies.xml` pins) rendered from `assets/tests/*.java`; Python 3 scripts with `unittest`; bash end-to-end checks in `tests/harness-sample/`; Spring Boot 4.1, Spring Framework 7, the JUnit Jupiter version Boot 4.1's BOM manages (Task 0 Step 3 records it), Testcontainers 2, Awaitility.

**Spec:** `docs/plans/2026-12-13-test-writing-harness-research.md` (recommendations 1 to 8), `docs/plans/2026-12-13-test-harness-open-questions-research.md` (answers to its open questions from JUnit, Spring, Boot, Modulith, Awaitility, Mockito, WireMock and ArchUnit sources; its "Still open" list is what Task 0 and Task 13 settle by running), `docs/plans/2026-12-13-context-pausing-and-surefire-executions-research.md` (context pausing under the lock is safe with conditions; a tag split into two executions is more fragile than the lock; folded into Tasks 0 and 13), `docs/plans/2026-12-13-test-writing-harness-review.md` (a review of this plan: blockers B1 to B4 and risks R1 to R6 are folded into the tasks named below; its Phase 2A, trimmed, into Task 11), and the findings from two real codebases written entirely by agents, summarised under "What the two codebases showed" below. Each task names the finding it closes.

## What the two codebases showed

Neither codebase had the harness applied. Both were written by coding agents. Counts are from reading the test sources, not from a run.

| # | Finding | Codebase A (Postgres) | Codebase B (MySQL) |
| --- | --- | --- | --- |
| F1 | `@SpringBootTest` + `@AutoConfigureMockMvc` with the controller's services `@MockitoBean`: a web slice that starts the whole app | 21 classes | 0 |
| F2 | Each `@SpringBootTest` class declares its own `@MockitoBean` set, `properties`, `@ActiveProfiles`, `@Import`: about 20 distinct contexts in A | 29 classes | 1 class |
| F3 | `@Testcontainers` + `static @Container` + `@DynamicPropertySource` per Spring test class: a container and a context per class | 8 classes | 1 class |
| F4 | `MockMvcBuilders.standaloneSetup(controller)`: security filters, Boot's Jackson setup and argument resolvers never run | 2 | 6 (of 80 controllers) |
| F5 | Repository slices on H2 in MySQL mode with `ddl-auto: create-drop` and Flyway off, while production runs MySQL with Flyway | no | 15 classes |
| F6 | No shared base class or composed annotation | yes | yes |
| F7 | A test sleeps to let a time window pass; a test blocks on `CountDownLatch.await()` with no deadline | 0 / 0 | 1 / 1 |
| F8 | `@Async`, listener and `@Scheduled` code with no test that runs it | 6 classes, 1 test | 36 classes, ~1 test |
| F9 | Tests using `OutputCaptureExtension`, which captures `System.out` for the whole JVM | 4 | 0 |

The harness today catches only the sleep in F7 (`testsWaitForWhatTheyNeed`) and the `ddl-auto` part of F5 (`schemaComesFromMigrations` reads `src/test/resources`). `assess.py` estimates the number of distinct test configurations (`test_contexts()`) but turns none of it into a finding, so nothing reaches `/fix-audit`.

## Deterministic where possible

| Concern | Gate (decided from bytecode or build files) | Signal (assessment only) | Guidance (`AGENTS.md`, skills) |
| --- | --- | --- | --- |
| Right slice for a controller | F1 `webTestsLoadOnlyTheWebLayer`, F4 `controllerTestsGoThroughSpringMvc`, `webSlicesUseTheAppsSecurity` | | Which slice for which layer; import the security config into a web slice |
| Context reuse | F2 `springBootTestsShareOneConfiguration`, F3 `springTestsTakeContainersFromTheContext`, `testsLeaveTheContextClean`, `testJvmsAreReused` | Distinct configurations per class on the Tests tab; `--check` warns on a rise and names the added shapes | Change the shared annotation with the user, not the test class; justify a new shape |
| Production database | F5 `testsRunOnTheProductionDatabase` | Same finding, through `BuildSetupTests` in the assessment | Containers come from `TestcontainersConfiguration` |
| Waiting | F7 `testsWaitWithADeadline` (plus the existing sleep rule) | | Awaitility `atMost` or Modulith `Scenario`; AssertJ `succeedsWithin` |
| Async coverage | none: a rule can't tell whether a test waits for the right outcome | F8 `async-code-without-test-reference`, action `cover` | How to test `@Async`, listeners and jobs; recognise a workflow test that already proves the outcome |
| Parallel unit tests | `springTestsHoldTheContextLock`, `testsThatChangeGlobalStateHoldItsLock` (active only with `--parallel-tests`), `parallelSettingsLiveInOneFile` | Readiness counts on the Tests tab; failures of these never-recorded rules as findings | When to turn it on, how to prove it is safe |
| Test scope and assertions | only the cases above | | Contract first, smallest scope that exposes the defect, evidence a fix kept the coverage (Task 11) |

## Global Constraints

- This repository is public. Name no client, client project or client data in code, docs, commits or pull requests; write `a real codebase`. Pull-request evidence from the two codebases gives counts only, never their paths, package names or class names.
- Every new `CodeRulesTests` rule is wrapped in `frozenIfRecorded(...)`, so `baseline.py` records existing violations, except `springTestsHoldTheContextLock` and `testsThatChangeGlobalStateHoldItsLock`: a recorded race is still a race, so they are never recorded.
- Don't change the description of any existing rule: `archunit_store/stored.rules` keys the record on it, and a changed description un-records a team's tolerated violations.
- Each rule's `.because(...)` says what to do instead, in plain words, as the existing rules do. The texts below are the copy to use.
- Every new `CodeRulesTests` rule name is added to `TEST_RULES` in `apply_harness.py`, so `--areas` without `tests` leaves it out and `assess.py` files it under tests.
- Rerunning `apply_harness.py` on an applied project changes nothing (`tests/harness-sample/check.sh`, `test_second_run_changes_nothing`).
- `tests/scripts/test_docs.py` stays green; every new script test is described in `tests/README.md`; `README.md`, `SKILL.md`, `references/gates.md` and `references/pieces.md` name every new gate and asset.
- Boot 4 names: `org.springframework.test.context.bean.override.mockito.MockitoBean`, `org.springframework.boot.webmvc.test.autoconfigure.WebMvcTest`, `org.springframework.boot.testcontainers.service.connection.ServiceConnection`, `org.testcontainers.postgresql.PostgreSQLContainer` (Testcontainers 2 packages).
- Work on a new branch from `main` (`harness/test-writing-rules`), not on `harness/prove-verdicts`. Commit steps run only when the user has asked for commits.
- Script tests: `python -m unittest tests.scripts.<module>`; end to end: `tests/harness-sample/check-in-docker.sh all` and `check-gradle-in-docker.sh groovy` on Windows.

## Review Focus

1. A Spring test recognised only through a superclass, an enclosing class of a `@Nested` class, or a composed annotation must still be seen by every rule that targets Spring tests; a plain Mockito test must not. (Task 1 helper, pinned in Task 1's check.)
2. A blocking call inside a lambda or a helper method of the test class (`CompletableFuture.join()` in an `assertAll` lambda) must be reported, and every timed overload (`await(1, SECONDS)`, `get(1, SECONDS)`, `join(1000)`) must pass. (Task 3.)
3. A project that already has its own shared test annotation or `TestcontainersConfiguration`, in any package, must get no second one, and a seeded file the team edited is never rewritten. (Task 6.)
4. A project recorded by `baseline.py` before these rules existed: the new rules fail on its old tests until `baseline.py` runs again, and after that rerun only new violations fail. (Task 1 Step 6, so it ships with the first rules.)
5. `--areas` without `tests` installs none of the new rules, seeds nothing and adds none of the new `AGENTS.md` lines; the two new `BuildSetupTests` rules follow the same areas, while the existing `BuildSetupTests` rules stay installed under any areas and never make a rerun infer an area the team didn't choose. (Task 4 and Task 6.)

## Delivery

Three pull requests, each green on its own:

1. The two research notes, the review and this plan, Task 0, Phase 1 (Tasks 1 to 4, with the upgrade-from-an-old-baseline check) and Task 5: rules that need no shared configuration, and `BuildSetupTests` and never-recorded rules in the assessment.
2. Phase 2 (Tasks 6 to 11): the shared configuration, the two context rules, the Tests tab and `--check`, the guidance.
3. Phase 3 and Phase 4 (Tasks 12 and 13), then Task 14.

Task 14 Steps 3 and 4 need local read access to the two codebases and Docker; they run outside this repository and nothing from them is committed.

---

## Phase 0: settle what the research left open

### Task 0: Confirm by running what the rules rest on

**Files:**
- Create (scratch, not committed): a copy of `tests/harness-sample/project` in the session scratchpad

The open-questions note answers these from source, read on the projects' `main` branches. Confirm them on the versions the harness pins, since a rule built on a wrong one fails silently:

- [ ] **Step 1:** In the copy, add `spring-boot-starter-webmvc`, `spring-boot-starter-webmvc-test`, `spring-boot-testcontainers` and `org.testcontainers:testcontainers-junit-jupiter` (test). Write a one-off ArchUnit test that prints, for `@SpringBootTest`, `@WebMvcTest`, `@DataJdbcTest` and `@ApplicationModuleTest` test classes, whether `isMetaAnnotatedWith("org.springframework.test.context.BootstrapWith")` is true. Expected: true for all four (`@ApplicationModuleTest` is meta-annotated with `@SpringBootTest`, note §10). Also print `isMetaAnnotatedWith("org.springframework.boot.test.context.SpringBootTest")` for the `@ApplicationModuleTest` class: expected true, which is why Tasks 7 and 8 exempt it by name.
- [ ] **Step 2:** With `junit.jupiter.execution.parallel.enabled=true`, `mode.default=same_thread`, `mode.classes.default=concurrent`, write a composed annotation carrying `@ResourceLock("spring-context")` on two classes that each record `System.nanoTime()` at start and end of a 300 ms method, plus a third plain class. Expected (note §1 and §2): the two locked classes never overlap; the plain one overlaps them. Run it on Maven and on the Gradle copy of the sample, which also settles whether Gradle's launcher reads `junit-platform.properties` (note "Still open"). Then give the two locked classes different contexts and count `ContextPausedEvent`/`ContextRestartedEvent` (an `ApplicationListener` in the test configuration): expected, the pause runs on a Spring class's thread only, and two neighbours on the same context pause nothing (pausing note §1).
- [ ] **Step 3:** From `./mvnw dependency:tree`, record whether `org.awaitility:awaitility` comes with `spring-boot-starter-test` in Boot 4.1 (Task 3's message names the dependency only if it does not) and which `junit-jupiter` and `spring-test` versions the BOM manages (Task 13's property keys are checked against that JUnit's user guide; the `spring-test` version says whether the pause bugs in the pausing note's table are fixed there).
- [ ] **Step 3c:** Compile the Task 3 predicate on ArchUnit 1.5.1: `DescribedPredicate<JavaMethodCall> WAITS_FOREVER` passed straight to `noClasses().should().callMethodWhere(WAITS_FOREVER)`, as `timeComesFromAClock` passes `READS_THE_SYSTEM_CLOCK` (review B1: `JavaCall.Predicates.target(...)` takes a predicate over the call target, not the call, so the planned `target(WAITS_FOREVER)` does not compile). Check it reports an untimed `get()` called through a `Future<?>` variable and through a `CompletableFuture<?>` variable, inside a lambda and inside a private helper, and passes `get(1, SECONDS)` on both.
- [ ] **Step 3a:** Write a composed annotation `@SharedMocks` meta-annotated with `@MockitoBean(types = Clock.class)`, put it on two `@SpringBootTest` classes, `@Autowired Clock clock` in each, and stub it in one. Expected: `Mockito.mockingDetails(clock).isMock()` is true in both, the stubbing is reset between tests, and the cache log at `DEBUG` shows one context for the two classes. If the type-level form is not honoured on a composed annotation, Task 8's because-text and Task 11's skill section name an abstract base class with the `@MockitoBean` fields as the shared place instead.
- [ ] **Step 3b:** Run one `@SpringBootTest` class twice in one build with `LOGGING_LEVEL_ORG_SPRINGFRAMEWORK_TEST_CONTEXT_CACHE=DEBUG` and copy two real `Spring test ApplicationContext cache statistics:` lines into `tests/scripts/fixtures/context-cache.txt`; do the same on the Gradle copy and keep two of its `build/test-results/test/TEST-*.xml` files, trimmed to the statistics lines, as `tests/scripts/fixtures/context-cache-gradle/`. Task 10's parser is tested on that fixture, not on the format derived from `ToStringCreator` (note §7: spacing not captured from a run).
- [ ] **Step 4:** Write the answers into the "Still open" list of `docs/plans/2026-12-13-test-harness-open-questions-research.md` as settled, with the command run and what it printed. Delete the scratch copy.

---

## Phase 1: rules that need no shared configuration

### Task 1: Spring tests don't break the cache themselves (`@DirtiesContext`, per-class containers)

Closes F3 and research recommendation 4 (first two bullets).

**Files:**
- Modify: `plugins/springboot-architecture/skills/spring-boot-team-harness/assets/tests/CodeRulesTests.java` (new rules after `unitTestsRunTheirOwnModulesServices`; new helpers beside `notSleep()`)
- Modify: `plugins/springboot-architecture/skills/spring-boot-team-harness/scripts/apply_harness.py:68` (`TEST_RULES`)
- Modify: `plugins/springboot-architecture/skills/spring-boot-team-harness/scripts/assess.py:~190` (plain-language rule titles)
- Modify: `tests/harness-sample/check.sh` (new block after the hygiene block, ~line 1148)
- Test: `tests/scripts/test_apply_harness.py`

**Interfaces:**
- Produces, in `CodeRulesTests`: `private static final DescribedPredicate<JavaClass> SPRING_TESTS` ("are Spring tests"): the class is not an annotation or interface, and it, a superclass (`getAllRawSuperclasses()`), or an enclosing class (`getEnclosingClass()`, recursively) is meta-annotated with `org.springframework.test.context.BootstrapWith` (ArchUnit's `isMetaAnnotatedWith` is recursive and matches direct annotations too, note §8). Tasks 7, 7a, 8 and 13 use it. Also produces `private static final String MODULE_TEST = "org.springframework.modulith.test.ApplicationModuleTest"`.
- Produces rule methods `testsLeaveTheContextClean()` and `springTestsTakeContainersFromTheContext()`.

- [ ] **Step 1: Plant the mistakes in `check.sh`.** New block "test-writing rules, one build": add test-scope `spring-boot-testcontainers` and `org.testcontainers:testcontainers-junit-jupiter` to the copy's pom, then write in `src/test/java/com/acme/shop/orders/`:
  - `DirtyTests`: `@SpringBootTest class DirtyTests` with `@DirtiesContext` on the class; a method `@Test @DirtiesContext void dirties()`.
  - `OwnContainerTests`: `@SpringBootTest @Testcontainers class OwnContainerTests { @Container static GenericContainer<?> box = new GenericContainer<>("alpine:3"); }`
  - `InheritedContainerTests extends AbstractSpringBase` where `@SpringBootTest abstract class AbstractSpringBase {}` and the subclass declares the `@Container` field: must be reported (Review Focus 1).
  - Healthy: `PlainContainerTests`, a plain JUnit class (no Spring) with `@Testcontainers` and a `@Container` field: must not be reported.
  Run `"$MVN" -B test -Dtest=CodeRulesTests -Dsurefire.failIfNoSpecifiedTests=false > out.log`, then `pass`/`fail` on: `CodeRulesTests.testsLeaveTheContextClean`, `CodeRulesTests.springTestsTakeContainersFromTheContext`, `"DirtyTests> is annotated with @DirtiesContext"`, `"Field <com.acme.shop.orders.OwnContainerTests.box> is a @Container"`, `"InheritedContainerTests.box"`, and that `PlainContainerTests` does not appear.

- [ ] **Step 2: Run it to see it fail.** `tests/harness-sample/check-in-docker.sh all 2>&1 | grep -E "test-writing|testsLeave|springTestsTake"`. Expected: `FAIL CodeRulesTests.testsLeaveTheContextClean did not fail`.

- [ ] **Step 3: Write the failing script test** in `test_apply_harness.py`: `test_areas_without_tests_leave_out_the_test_writing_rules`: apply with `--areas design,correctness`; assert `void testsLeaveTheContextClean` and `void springTestsTakeContainersFromTheContext` are absent from the written `CodeRulesTests.java`; apply with all areas; assert both present.

- [ ] **Step 4: Implement.** In `CodeRulesTests`:
  - `testsLeaveTheContextClean()`: `noClasses().should().beMetaAnnotatedWith("org.springframework.test.annotation.DirtiesContext")` and the same for `noMethods()`, both `frozenIfRecorded`, `.check(TESTS)`. Because-text: *"@DirtiesContext throws the Spring context away, so the next test class builds the whole application again. Leave the context as you found it: roll back, delete what the test wrote, or reset the bean it changed. Enabling JMX in a test is the one case Spring documents for it"*.
  - `springTestsTakeContainersFromTheContext()`: `classes().that(SPRING_TESTS).should(notDeclareTheirOwnContainers())`, where the condition reports `@Testcontainers` on the class (meta) and each field annotated `org.testcontainers.junit.jupiter.Container`, as `"<field> is a @Container"`. Because-text: *"a container the test class starts stops when the class ends, while Spring keeps the context that points at it cached, and every such class builds its own context. Declare the container once as a @Bean @ServiceConnection in TestcontainersConfiguration and import that (writing-springboot-tests: testcontainers-configuration.java). Boot also accepts a static @Container field with @ServiceConnection. A bean container lives as long as its context, so each cached context starts its own: keep the configurations few"*. (Corrected 2026-12-13: an earlier draft claimed one container serves every cached context; a `@Bean` container belongs to its context.)
  Add both names to `TEST_RULES`, and plain titles to `assess.py`'s rule-title table: `"Tests throw the Spring context away"`, `"A Spring test starts its own containers"`.

- [ ] **Step 5: Run the checks.** `python -m unittest tests.scripts.test_apply_harness` → OK. `tests/harness-sample/check-in-docker.sh all` → every `test-writing` line `ok`, no new `FAIL`.

- [ ] **Step 6: Upgrade from an old baseline** (Review Focus 4, review: ships with the first new rules). In `check.sh`'s baseline scenario: record with the `CodeRulesTests.java` from `main`, plant a `@DirtiesContext` class, copy in the new `CodeRulesTests.java`; expect `testsLeaveTheContextClean` to fail naming it; rerun `baseline.py`; expect `verify` green; add a second `@DirtiesContext` class; expect a failure naming only the second.

- [ ] **Step 7: Docs.** Add both rules to the `CodeRulesTests` row of `assets/project/AGENTS.md` ("a Spring test uses `@DirtiesContext` or starts its own containers"), to `references/gates.md`, and the new `check.sh` cases to `tests/harness-sample/README.md`.

- [ ] **Step 8: Commit** `CodeRulesTests.java apply_harness.py assess.py check.sh test_apply_harness.py AGENTS.md gates.md README.md`: "Fail Spring tests that throw away the context or start their own containers".

### Task 2: Controller tests go through Spring MVC

Closes F4.

**Files:**
- Modify: `assets/tests/CodeRulesTests.java`, `scripts/apply_harness.py` (`TEST_RULES`), `scripts/assess.py` (title), `tests/harness-sample/check.sh` (same block as Task 1)

**Interfaces:**
- Produces rule `controllerTestsGoThroughSpringMvc()`.

- [ ] **Step 1: Plant in `check.sh`.** Add `spring-boot-starter-webmvc` and test-scope `spring-boot-starter-webmvc-test` to the copy's pom; add `src/main/java/com/acme/shop/orders/OrderController.java` (`@RestController` with one `@GetMapping("/orders/count")`). Test classes:
  - `StandaloneTests`: `MockMvcBuilders.standaloneSetup(new OrderController(...)).build()` in a `@BeforeEach`.
  - `StandaloneTesterTests`: `MockMvcTester.of(new OrderController(...))`.
  - Healthy: `OrderControllerTests`, `@WebMvcTest(OrderController.class)` with an autowired `MockMvcTester`; `ContextTesterTests`, which builds `MockMvcTester.from(context)` from an autowired `WebApplicationContext` and `MockMvcTester.create(mockMvc)` from an autowired `MockMvc`.
  Expect `CodeRulesTests.controllerTestsGoThroughSpringMvc`, `"StandaloneTests.setUp()> calls method <org.springframework.test.web.servlet.setup.MockMvcBuilders.standaloneSetup"`, `"StandaloneTesterTests"`; `OrderControllerTests` not reported.
- [ ] **Step 2:** Run; expect `FAIL ... controllerTestsGoThroughSpringMvc did not fail`.
- [ ] **Step 3: Implement** `controllerTestsGoThroughSpringMvc()`: `noClasses().should().callMethodWhere(...)` targeting `MockMvcBuilders.standaloneSetup`, both `MockMvcTester.of` overloads (never `from` or `create`), `RestTestClient.bindToController` and `WebTestClient.bindToController`, `frozenIfRecorded`, `.check(TESTS)`. Because-text: *"a standalone MockMvc calls the controller without the security filters, Boot's JSON settings, validation setup and argument resolvers production uses, so a broken route, a 401 or a date format passes. Use @WebMvcTest(TheController.class) and @MockitoBean the layer below; import the security configuration when the app has one"*. Add to `TEST_RULES`; title `"A controller test bypasses Spring MVC"`.
- [ ] **Step 4:** Run `check-in-docker.sh all` → `ok` lines; `python -m unittest tests.scripts.test_apply_harness` → OK.
- [ ] **Step 5: Docs + commit**: AGENTS.md row ("a controller test uses a standalone `MockMvc`"), `gates.md`, sample README. "Fail controller tests that bypass Spring MVC".

### Task 3: Tests wait with a deadline

Closes F7 (the latch) and the "Awaitility with a timeout" requirement. The existing `testsWaitForWhatTheyNeed` stays as it is (its description is a store key).

**Files:**
- Modify: `assets/tests/CodeRulesTests.java`, `scripts/apply_harness.py`, `scripts/assess.py` (title; add the rule to `SLOW_TEST_RULES` so it shows under slow or flaky tests), `tests/harness-sample/check.sh` (extend the hygiene block's `HygieneTests` rather than a new build)

**Interfaces:**
- Produces rule `testsWaitWithADeadline()` and predicate `WAITS_FOREVER` (`DescribedPredicate<JavaMethodCall>`).

- [ ] **Step 1: Plant in `check.sh`** (add `org.awaitility:awaitility` test-scope if Task 0 Step 3 said it is not in the starter). In `HygieneTests`, add:
  - `waitsOnALatch()`: `new CountDownLatch(1).await()`
  - `waitsOnAFuture()`: `CompletableFuture.supplyAsync(() -> 1).get()`
  - `joinsInALambda()`: `assertAll(() -> CompletableFuture.completedFuture(1).join())` (Review Focus 2)
  - `waitsThroughAHelper()`: calls a private `static Object result(Future<?> future)` that returns `future.get()` (an interface receiver)
  - `waitsForever()`: `await().forever().until(() -> true)`
  - Healthy, in the same class: `latch.await(1, SECONDS)`, `future.get(1, SECONDS)`, `thread.join(1000)`, `assertThat(future).succeedsWithin(Duration.ofSeconds(1))`, `await().atMost(Duration.ofSeconds(1)).until(() -> true)`, and a plain `await().until(() -> true)`.
  Expect `CodeRulesTests.testsWaitWithADeadline` and one line per planted call naming `java.util.concurrent.CountDownLatch.await()`, `java.util.concurrent.CompletableFuture.get()`, `java.util.concurrent.CompletableFuture.join()`, `java.util.concurrent.Future.get()`, `org.awaitility.core.ConditionFactory.forever()`; no line for the healthy calls (match on `await(long, java.util.concurrent.TimeUnit)` etc. not appearing).
- [ ] **Step 2:** Run; expect the rule did not fail.
- [ ] **Step 3: Implement.** `WAITS_FOREVER` matches a call whose target has no parameters and is one of: `CountDownLatch.await`, `CyclicBarrier.await`, `Semaphore.acquire`, `Thread.join`, `Object.wait`, `BlockingQueue.take` (owner assignable to `java.util.concurrent.BlockingQueue`), `Future.get` (owner assignable to `java.util.concurrent.Future`), `CompletableFuture.join`; or any call to `org.awaitility.core.ConditionFactory.forever` or `org.awaitility.Awaitility.setDefaultTimeout`. Rule: `noClasses().should().callMethodWhere(WAITS_FOREVER)` on `TESTS` (the predicate goes in directly, as Task 0 Step 3c compiled it), so calls from lambdas and helpers of the class count (ArchUnit attributes a lambda body's calls to the enclosing method and marks them `isDeclaredInLambda()`, note §8), `frozenIfRecorded`. Because-text: *"a test that waits with no deadline hangs the build when the work never finishes, and CI kills it with no message. Give every wait a limit: latch.await(5, SECONDS), future.get(5, SECONDS), thread.join(5000), queue.poll(5, SECONDS), assertThat(future).succeedsWithin(Duration.ofSeconds(5)), or Awaitility's await().atMost(...).until(...) for a state the code reaches later. Awaitility's own default limit is 10 seconds; don't raise it globally"*. A plain `await()` passes: its default `atMost` is 10 seconds (note §3). `setDefaultTimeout` is gated because it changes a JVM-wide static that tests running side by side share.
- [ ] **Step 4:** Run `check-in-docker.sh all` → `ok`; script tests OK.
- [ ] **Step 5: Docs + commit**: AGENTS.md row ("a test sleeps, or waits with no deadline" replaces "sleeps" in the `CodeRulesTests` row), `gates.md`, sample README. "Fail tests that wait with no deadline".

### Task 4: `BuildSetupTests`: forked JVMs are reused, and tests run on the production database

Closes F5 and research recommendation 3. `BuildSetupTests` has no violation record, so these fail on day one; on an existing codebase the assessment shows them first (Task 5).

**Files:**
- Modify: `assets/tests/BuildSetupTests.java`
- Modify: `assets/gradle/harness.gradle` (export test-task fork settings next to `harnessDeclaredDependencies`)
- Modify: `scripts/apply_harness.py`: `RULE_TEST_FILES` gains `BuildSetupTests.java` so `keep_rules` drops the two new rules with `--areas` without `tests`; `TEST_RULES` gains both. Every existing `BuildSetupTests` rule gets the area `"always"` (`AREA_OF_CLASS["BuildSetupTests"] = "always"`): `keep_rules` keeps a rule whose area is `always` under any areas, and `installed_rule_areas` leaves `always` out, so a rerun can't infer an area the team didn't choose (review B2: mapping them to `correctness` dropped all eight under `--areas design` in a simulation). Task 13's `parallelSettingsLiveInOneFile` is `always` too. The Boot 3 exclusions of `BuildSetupTests` rules stay as they are.
- Modify: `tests/harness-sample/check.sh` (`build_setup()` cases), `tests/harness-sample/check-gradle.sh` (one fork case)
- Test: `tests/scripts/test_apply_harness.py`

**Interfaces:**
- Produces `BuildSetupTests.testJvmsAreReused()` and `BuildSetupTests.testsRunOnTheProductionDatabase()`.
- Produces Gradle task `harnessTestForks` writing `build/harness/test-forks.txt`, one line per `Test` task: `<task> forkEvery=<n> maxParallelForks=<n>`; `BuildSetupTests` reads it when `DECLARED != null`.

- [ ] **Step 1: Plant in `check.sh`**, each with `build_setup` and a `reset` between:
  - Surefire `<reuseForks>false</reuseForks>` → expect `testJvmsAreReused` and `"reuseForks=false"` in the message.
  - Test-scope `com.h2database:h2` with runtime `org.postgresql:postgresql` → expect `testsRunOnTheProductionDatabase` naming `h2`.
  - A migration `src/main/resources/db/migration/V1__init.sql` and `spring.flyway.enabled=false` in `src/test/resources/application-test.properties` → expect the same rule naming `spring.flyway.enabled`.
  - Healthy: runtime `h2` with no server driver (an H2-only app), and `forkCount=2` with `reuseForks=true`: no failure.
  In `check-gradle.sh`: `tasks.named("test") { forkEvery = 1 }` → expect `testJvmsAreReused`.
- [ ] **Step 2:** Run; expect both rules missing.
- [ ] **Step 3: Write failing script tests**: `test_areas_without_tests_leave_out_the_build_setup_test_rules` (as Task 1 Step 3, for `BuildSetupTests.java`); `test_build_setup_keeps_its_other_rules_with_any_areas`: for each of a fresh apply, an upgrade over a project applied by `main`'s script, and a reapply, with `--areas design`, `--areas tests` and all areas, assert the exact set of `BuildSetupTests` methods written (every existing one always; the two new ones only with `tests`), the areas `installed_rule_areas` infers afterwards (never `correctness` unless chosen), and that a second run changes nothing; `test_boot3_still_leaves_out_its_build_setup_rules`.
- [ ] **Step 4: Implement.**
  - `testJvmsAreReused()`: Maven: a `maven-surefire-plugin` or `maven-failsafe-plugin` configuration with `reuseForks` `false` or `forkMode` `always`/`pertest`; Gradle: any `forkEvery` above 0 in `test-forks.txt`. Message per problem: *"<build file>: <setting> starts a new JVM for every test class, so Spring can't reuse a context between classes and every class starts the application and its containers again. Remove it; to run tests side by side, keep one JVM and use JUnit's parallel execution"*. Task 13 changes this sentence to name `--parallel-tests` when that option ships.
  - `testsRunOnTheProductionDatabase()`: a problem when a server JDBC driver (`org.postgresql:postgresql`, `com.mysql:mysql-connector-j`, `org.mariadb.jdbc:mariadb-java-client`, `com.oracle.database.jdbc:ojdbc*`, `com.microsoft.sqlserver:mssql-jdbc`) is declared outside test scope and an embedded one (`com.h2database:h2`, `org.hsqldb:hsqldb`, `org.apache.derby:derby*`) in test scope; or when migrations exist (`db/migration`, `db/changelog`) and a `src/test/resources` config file sets `spring.flyway.enabled` or `spring.liquibase.enabled` to `false`. Message: *"<file>: the tests run on <H2 | no migrations> while production runs <driver> with its migrations, so SQL, types, constraints and the schema the tests pass with are not production's. Run them on the production database in a container: TestcontainersConfiguration with @ServiceConnection (writing-springboot-tests), with the migrations on"*.
  - `harness.gradle`: `harnessTestForks` collects `tasks.withType(Test)` `forkEvery`/`maxParallelForks`, and the `BuildSetupTests` test task depends on it as it does on `harnessDeclaredDependencies`.
- [ ] **Step 5:** Run `python -m unittest tests.scripts.test_apply_harness`, `check-in-docker.sh all`, `check-gradle-in-docker.sh groovy` → all `ok`.
- [ ] **Step 6: Docs + commit**: AGENTS.md `BuildSetupTests` row ("tests run on another database than production, or with its migrations off; the build starts a JVM per test class"), `gates.md`, `apply-options.md` (`--areas tests` now also drops these two), sample READMEs. "Check the test JVM policy and the test database in BuildSetupTests".

### Task 5: The assessment reports `BuildSetupTests` and rules it never records

Today `assess.py` runs only the rules `baseline.py` records, so a `BuildSetupTests` failure (F5 among them) never reaches the report or `/fix-audit`. And `baseline.py` exits when a rule test fails while recording, so a failing never-recorded rule (Task 13's two lock rules) would leave the assessment marked incomplete with no finding to act on (review R1).

**Files:**
- Modify: `scripts/assess.py` (run `BuildSetupTests` after the baseline run in the worktree; parse; findings with `kind: "gate"`, action `fix`; never-recorded failures; run status)
- Modify: `scripts/baseline.py` (`NEVER_RECORDED`)
- Test: `tests/scripts/test_assess.py`, `tests/scripts/test_baseline.py`

**Interfaces:**
- Produces `build_setup_findings(log: str, project: Path, base: str) -> list[dict]`: one finding per problem line of each failed `BuildSetupTests` method. A failed `assertThat(problems).isEmpty()` prints `Expecting empty but was: [<problem>, <problem>]`; a failed `.as(<text>).isTrue()` prints `[<text>]`. Rule `BuildSetupTests.<method>`; module from the file the problem starts with (`module_of_path`), else `(build)`; finding id from `finding_id(rule, path, problem)`, stable across reruns.
- Produces `NEVER_RECORDED: frozenset[str]` in `baseline.py` (empty here; Task 13 adds its two rules). When the rule-test run fails only in rules named there, `baseline.py` records the rest and exits 0, printing `Not recorded (fix these): <rule>, ...`; any other failure still exits as today.
- Produces `unrecorded_findings(log: str, base: str) -> list[dict]` in `assess.py`: one finding per violation line of each `Architecture Violation ... Rule '<description>' was violated` block whose rule is in `NEVER_RECORDED`; id `finding_id(test_class, rule, violation)`, as `gate_findings` builds it, so the same violation keeps its id.
- The report's `gates` gains `"status"`: `"complete"` (every expected rule test ran; zero findings is a real zero), `"incomplete"` (compile failure, or a rule test with no result in the log), with the reason. `check()` already fails when the build didn't finish; it also fails when `status` is `incomplete`, so a fix can't pass by breaking the run.

- [ ] **Step 1: Failing tests** in `GateFindingTests`: `test_build_setup_failures_are_findings_one_per_problem` (a log with two problems in `testsRunOnTheProductionDatabase` and one `.as(...)` failure in `flywayMigrationsRun` gives three findings with those rules, action `fix`); `test_a_passing_build_setup_run_has_no_findings`; `test_a_never_recorded_rule_failure_is_a_finding_with_a_stable_id` (a log with a fake `NEVER_RECORDED` rule's violation block, parsed twice, same ids); `test_a_run_with_a_missing_rule_test_result_is_incomplete_not_zero`; in `test_baseline.py`, `test_a_failure_only_in_never_recorded_rules_records_the_rest`; and in `CheckTests`, `test_check_passes_a_build_setup_item_once_its_problem_is_gone`, `test_check_fails_while_a_never_recorded_finding_is_present`, `test_check_fails_an_incomplete_run`.
- [ ] **Step 2:** Run `python -m unittest tests.scripts.test_assess tests.scripts.test_baseline` → the new tests fail.
- [ ] **Step 3: Implement** `NEVER_RECORDED`, `unrecorded_findings`, the `status` field, and `build_setup_findings`, called after the rule run: Maven `-Dtest=BuildSetupTests -Dsurefire.failIfNoSpecifiedTests=false`, Gradle `test --tests *.BuildSetupTests`, with the same skip-format flags `baseline.py` uses; its output goes to `build-setup.log` in the report folder. The page names these findings "build rule" like the others.
- [ ] **Step 4:** Tests pass; `check-in-docker.sh all` still passes the `assess.py` case (its report now has a `build-setup.log`).
- [ ] **Step 5: Docs + commit**: `references/assess.md` (what it runs), `tests/README.md`. "Report BuildSetupTests failures in the assessment".

---

## Phase 2: one shared Spring configuration

### Task 6: Seed the shared annotations and container configuration

Closes F6. A composed annotation, not a base class, is the default: it has no single-inheritance limit and is Spring's documented remedy for duplicated test configuration (research §2). The rules in Tasks 7 and 8 accept an abstract base class too.

**Files:**
- Create: `plugins/springboot-architecture/skills/writing-springboot-tests/assets/integration-test-annotation.java`, `assets/persistence-test-annotation.java`
- Modify: `plugins/springboot-architecture/skills/writing-springboot-tests/assets/testcontainers-configuration.java` (`{{DATABASE_CONTAINER}}` placeholders), `api-integration-test.java` and `repository-slice-test.java` (use the composed annotations; drop the out-of-date `replace = NONE` comment, research finding 9)
- Modify: `scripts/apply_harness.py` (`seed_test_configuration(project, changes, render, build_text) -> None`)
- Modify: `assets/pom/` (a test-dependency block for the containers and the test modules the annotations need, added only when seeding)
- Modify: `tests/harness-sample/check.sh`, `check-gradle.sh` (a seeding block on a copy with a JDBC driver)
- Test: `tests/scripts/test_apply_harness.py`

**Interfaces:**
- Produces, in the project's test base package: `@IntegrationTest` (`@SpringBootTest(webEnvironment = RANDOM_PORT)` + `@AutoConfigureRestTestClient` when a web starter is declared, else `@SpringBootTest`; `@Import(TestcontainersConfiguration.class)`; `@ActiveProfiles("test")` when `src/test/resources/application-test.*` exists; `@ResourceLock("spring-context")` if Task 0 Step 2 confirmed it), `@PersistenceTest` (`@DataJpaTest` with `spring-boot-starter-data-jpa`, else `@DataJdbcTest` with data-jdbc, else `@JdbcTest`; same `@Import`, lock), and `TestcontainersConfiguration` with one `@Bean @ServiceConnection` container for the detected driver.
- `DATABASE_CONTAINERS: dict[str, tuple[str, str, str]]` in `apply_harness.py`: driver artifact → (container class, Testcontainers module, default image): `postgresql` → (`org.testcontainers.postgresql.PostgreSQLContainer`, `testcontainers-postgresql`, `postgres:18-alpine`); `mysql-connector-j` → (`org.testcontainers.mysql.MySQLContainer`, `testcontainers-mysql`, `mysql:8.4`); `mariadb-java-client` → (`org.testcontainers.mariadb.MariaDBContainer`, `testcontainers-mariadb`, `mariadb:11.4`). The image comes from the first `image: <name>:<tag>` of that database in `compose.yaml`/`docker-compose.yml` when there is one.
- `TEST_MODULES: dict[str, str]`: the test dependency each generated annotation needs, added in test scope when the build declares neither it nor a starter that brings it (review B3; `code-reviewer/references/testing/boot4-test-toolkit.md`): `@DataJpaTest` → `spring-boot-starter-data-jpa-test`; `@DataJdbcTest` → `spring-boot-starter-data-jdbc-test`; `@JdbcTest` → `spring-boot-starter-jdbc-test`; `@AutoConfigureRestTestClient` → `spring-boot-resttestclient`; always `spring-boot-testcontainers` and the Testcontainers module. Task 0 Step 1's copy confirms each name resolves on Boot 4.1.

- [ ] **Step 1: Failing tests**:
  - `test_a_postgres_project_gets_the_shared_test_configuration_once`: a pom with `spring-boot-starter-data-jpa`, `spring-boot-starter-webmvc` and `org.postgresql:postgresql`; after apply, the three files exist under `src/test/java/<base>/`, `IntegrationTest.java` contains `@Import(TestcontainersConfiguration.class)` and `RANDOM_PORT`, the pom has `testcontainers-postgresql` in test scope; a second apply changes nothing; a seeded file the test then edits is not rewritten by a third apply.
  - `test_the_compose_image_is_the_container_image`: `compose.yaml` with `image: postgres:16.4` gives `postgres:16.4`.
  - `test_a_project_with_its_own_shared_annotation_gets_none` (Review Focus 3): a test source `@Retention(RUNTIME) @SpringBootTest public @interface AppTest {}` in another package → nothing seeded, and the apply output names `AppTest` as the shared annotation the rules will accept.
  - `test_a_project_with_its_own_testcontainers_configuration_gets_no_second_one`.
  - `test_no_server_driver_seeds_nothing`, `test_areas_without_tests_seed_nothing` and `test_boot3_seeds_nothing` (`--boot3`, which `assess.py` passes for a Boot 3 project).
  - `test_each_annotation_brings_its_test_module`: a JDBC-only pom gets `@JdbcTest` and `spring-boot-starter-jdbc-test`; a data-jpa pom that already has `spring-boot-starter-data-jpa-test` gets no second copy.
  - `test_a_file_name_taken_by_the_team_is_not_overwritten`: an existing `src/test/java/<base>/IntegrationTest.java` that is a plain class → nothing seeded, the output names the collision. Likewise a `@PersistenceTest`-like annotation (meta-annotated with `@DataJpaTest`, `@DataJdbcTest` or `@JdbcTest`) or an abstract base class meta-annotated with `@SpringBootTest` counts as the team's own shared place.
  - `test_gradle_gets_the_container_dependencies_in_its_build_file`: on a Groovy and a Kotlin build, the build file gains one `dependencies { testImplementation("...") }` block (parenthesised, double-quoted, valid in both DSLs) with the three test dependencies, and a rerun adds nothing. The block goes in the project's build file, not `harness.gradle`, because the driver is the project's.
- [ ] **Step 2:** Run → fail.
- [ ] **Step 3: Implement** `seed_test_configuration`: writes with `changes.write(..., "added")` (team-owned from then on, not in `harness.lock`), skips, before writing anything, when any test source declares an `@interface` or abstract class meta-annotated with `@SpringBootTest` or a persistence slice, a class named `TestcontainersConfiguration` or any class with a `@Bean` returning a `Container`, or a file at a path it would write; skips under `--boot3`. Renders from the `writing-springboot-tests` assets, so the skill and the seeded files can't drift.
- [ ] **Step 4: End to end.** New block in `check.sh` on a copy with `spring-boot-starter-data-jpa`, `spring-boot-starter-webmvc` and `org.postgresql:postgresql`, and the same in `check-gradle.sh` on Groovy and Kotlin: apply; the generated sources compile with only the dependencies the apply added; a `@PersistenceTest` that runs `select version()` sees PostgreSQL and finds the table of a `V1__init.sql` migration; two `@IntegrationTest` classes run with `LOGGING_LEVEL_ORG_SPRINGFRAMEWORK_TEST_CONTEXT_CACHE=DEBUG` and the last statistics line shows `missCount = 1` for them; edit `IntegrationTest.java`, reapply, the edit survives. Needs Docker, as the other container cases do.
- [ ] **Step 5:** Tests pass; `check-in-docker.sh all` → the clean sample (no JDBC) seeds nothing and still passes `verify`.
- [ ] **Step 6: Docs + commit**: `apply-options.md` ("What the script adds"), `pieces.md`, `writing-springboot-tests/SKILL.md` template table (the two annotation assets), `README.md`. "Seed one shared test configuration on projects that have none".

### Task 6a: Each test starts from a known database state

Sharing a context shares its database, and running tests one at a time doesn't stop one test's rows from reaching the next: a duplicate unique key, an updated stock level, a deleted reference row, a `count()` that includes another test's insert. The principle: share the infrastructure, isolate the mutable state, and prove the tests are independent. Phase 4's lock rule keeps Spring tests from running at the same time on one database; this task makes them independent when they run one after another. Raised in review on 2026-12-13.

Isolation by transaction boundary (what the rule, the template and the skill section encode):

| Test | Isolation |
|---|---|
| Unit test, `@WebMvcTest` | No database |
| `@PersistenceTest` (`@DataJpaTest`, `@DataJdbcTest`, `@JdbcTest`) | The slice's own transaction, rolled back |
| `@SpringBootTest` with MockMvc on the test thread | Rollback works only for writes that join the test's transaction; `REQUIRES_NEW`, `@Async` and after-commit listeners commit on their own |
| `@IntegrationTest` (`RANDOM_PORT`) | A reset before each test, run in its own transaction; the server commits on its own thread, so `@Transactional` on the test rolls back nothing |
| Async work | Wait for the effect before the test ends, so the next test's reset doesn't race it |
| A test that really needs its own database | A second composed annotation, agreed with the user; not a container per class |

**Files:**
- Modify: `plugins/springboot-architecture/skills/writing-springboot-tests/assets/integration-test-annotation.java` (the reset), `api-integration-test.java`, `event-publication-test.java`, `message-listener-test.java`, `async-work-test.java`, `two-instances-test.java` (drop their own `reset.sql`, keep their data scripts), `creating-springboot-projects/assets/resttestclient-test.java` and `testcontainers-test.java`
- Create: `plugins/springboot-architecture/skills/writing-springboot-tests/assets/reset.sql` (Postgres template)
- Modify: `scripts/apply_harness.py` (`seed_test_configuration` also seeds `src/test/resources/sql/reset.sql`)
- Modify: `assets/tests/CodeRulesTests.java` (`integrationTestsCleanUpInsteadOfRollingBack()`), `scripts/assess.py` (`test-counts-the-whole-table` signal), `writing-springboot-tests/SKILL.md` ("Test data" section), `code-reviewer/references/testing/traps.md`, `assets/project/AGENTS.md` (shared-tests block)
- Modify: `tests/harness-sample/check.sh` (plants for the rule; a Docker block for the independence cases)
- Test: `tests/scripts/test_apply_harness.py`, `tests/scripts/test_assess.py`

**Interfaces:**
- `@IntegrationTest` gains two `@Sql(scripts = "/sql/reset.sql", config = @SqlConfig(transactionMode = ISOLATED))`, one with `executionPhase = BEFORE_TEST_CLASS` (what a killed run left) and one with `AFTER_TEST_METHOD` (runs even when the test fails). Not `BEFORE_TEST_METHOD`: Step 0 showed Spring runs a test class's own `@Sql` before the annotation's, so a before-method reset would wipe the class's fixture rows.
- Seeded `reset.sql` (Postgres only, when Flyway or Liquibase migrations exist under `src/main/resources/db/`): a guard first, `DO $$ BEGIN IF current_database() <> 'test' THEN RAISE EXCEPTION 'reset.sql runs only on the test database, not %', current_database(); END IF; END $$;` (`test` is the database `PostgreSQLContainer` creates), then one `TRUNCATE TABLE <tables> RESTART IDENTITY CASCADE;` over the tables the migrations create. Left out: `flyway_schema_history`, `databasechangelog`, `databasechangeloglock`, the event publication table, and every table a migration also `INSERT`s into (reference data), each named in the apply note so the team can check it. Other databases, or no migrations: the annotation is seeded without the `@Sql` line, and the note says to add a reset for the project's database.
- `integrationTestsCleanUpInsteadOfRollingBack()`: a `SPRING_TESTS` class whose chain is meta-annotated `@SpringBootTest` with `webEnvironment` `RANDOM_PORT` or `DEFINED_PORT` (read through composed annotations), and that is, or has a test method, meta-annotated `org.springframework.transaction.annotation.Transactional` or `jakarta.transaction.Transactional`. Reported as `"<class or method> rolls back a transaction the server never joined"`. Because-text: *"over a real port the server handles each request on its own thread and commits it, so rolling back the test's transaction removes nothing and the next test sees this one's rows. Drop @Transactional; @IntegrationTest resets the database before each test (sql/reset.sql). Assert on the rows this test created, found by their id, not on table counts"*. Title `"A real-port test that expects a rollback"`. `frozenIfRecorded`, in `TEST_RULES`.
- Signal `test-counts-the-whole-table` (area `tests`, action `strengthen`): in a Spring test, `assertThat(<x>.count())` or `assertEquals(<n>, <x>.count())` on a repository, or `count(*)` with no `where` in a JdbcClient or `@Sql` assertion. Another test's rows change the answer; assert on the record the test created.

- [x] **Step 0: Settled** (2026-12-13, `TestContextAnnotationUtils.getMergedRepeatableAnnotations` on spring-test 7.0.9, which `SqlScriptsTestExecutionListener` reads): a class with its own `@Sql("/sql/products.sql")` and a composed annotation carrying `@Sql("/sql/reset.sql")` gets both, in the order `[products.sql, reset.sql]`; `@SqlMergeMode(MERGE)` on the annotation doesn't change it. Hence the class and after-method phases above.
- [ ] **Step 1: Failing tests**:
  - `test_a_postgres_project_with_migrations_gets_a_guarded_reset`: Flyway `V1__orders.sql` creating `orders` and `order_items`, `V2__countries.sql` creating and inserting into `countries` → `reset.sql` starts with the guard, truncates `orders, order_items` with `RESTART IDENTITY CASCADE`, leaves out `countries` and `flyway_schema_history`, and the apply note names `countries`.
  - `test_a_project_without_migrations_gets_no_reset` and `test_a_mysql_project_gets_no_reset`: the annotation has no `@Sql` line; the note says so.
  - `test_a_whole_table_count_in_a_spring_test_is_a_signal`: `assertThat(orders.count()).isEqualTo(1)` in an `@IntegrationTest` class → one finding; `orders.findById(id)` → none; the same count in a plain JUnit test → none.
  - `check.sh` plants: `RollbackApiTests` (`@SpringBootTest(webEnvironment = RANDOM_PORT) @Transactional`) and `RollbackMethodTests` (`@IntegrationTest`, `@Transactional` on one method) reported; `RepositoryRollbackTests` (`@PersistenceTest`, transactional by the slice) and `MockMvcTransactionalTests` (`@SpringBootTest @AutoConfigureMockMvc @Transactional`) pass.
- [ ] **Step 2:** Run → fail.
- [ ] **Step 3: Implement** the reset asset and seeding, the rule, the signal, and the template migration.
- [ ] **Step 4: Independence, with Docker** (a `check.sh` block on the seeded copy, run with `check-in-docker.sh`): two `@IntegrationTest` classes each `POST` an order with the same unique business key and both pass; one updates a product's stock and the next asserts the seeded stock; one deletes a product and the next still reads its fixture; an `@Async` write is awaited and is gone in the next test; the suite passes run alone, together, and with `junit.jupiter.testclass.order.default=org.junit.jupiter.api.ClassOrderer$Random` and `junit.jupiter.testmethod.order.default=org.junit.jupiter.api.MethodOrderer$Random`; `flyway_schema_history` keeps its rows after the run; and `reset.sql` run against a database not named `test` raises.
- [ ] **Step 5:** Tests pass; `check-in-docker.sh all`.
- [ ] **Step 6: Docs + commit**: the `writing-springboot-tests` "Test data" section (the table above; find the transaction boundary first: what the test thread, the server thread, `REQUIRES_NEW`, `@Async` and after-commit listeners each commit; reuse the project's cleanup when it has one; keep migration history and reference rows; assert on the test's own records), `traps.md` (`REQUIRES_NEW` and after-commit writes survive a test's rollback), the AGENTS.md shared-tests bullet ("a test of the whole app starts from the reset `@IntegrationTest` runs; don't add `@Transactional` to it, and assert on the rows the test created"), `gates.md`, `pieces.md`, sample README. "Start every test from a known database state".

### Task 7: A `@SpringBootTest` that mocks the layer below a controller is a web slice

Closes F1.

**Files:**
- Modify: `assets/tests/CodeRulesTests.java`, `scripts/apply_harness.py`, `scripts/assess.py`, `tests/harness-sample/check.sh` (the Task 1 block)

**Interfaces:**
- Consumes `SPRING_TESTS` (Task 1).
- Produces `webTestsLoadOnlyTheWebLayer()` and `private static boolean mocksTheLayerBelowAController(JavaClass test)`, which Task 8 uses to skip the same classes. False for a class meta-annotated with `MODULE_TEST`: a module test's context is per module and mode by design, and mocking other modules' services there is Spring Modulith's documented pattern (note §10). Otherwise true when the class (with superclasses and enclosing classes) is meta-annotated with `SpringBootTest`, is meta-annotated with `AutoConfigureMockMvc` or has a field of type `MockMvc`, `MockMvcTester`, `RestTestClient` or `WebTestClient`, and mocks at least one type of this project that a `MAIN` `@Controller`/`@RestController` takes as a constructor parameter (the controller's direct collaborator: with it mocked, nothing below the controller runs on that path). Mocking a type no controller takes directly, such as a notification sender under a real service, leaves the test alone: it can still exercise real persistence and rollback (review R3). Mocked types are the `@MockitoBean`/`@MockitoSpyBean` fields of the class and its superclasses, and the `types` of a type-level `@MockitoBean` on the class, its superclasses and their annotations.

- [ ] **Step 1: Plant** (with `OrderController` taking `Orders` in its constructor, and `Orders` calling a `Notifier`): `MockedWebTests` (`@SpringBootTest @AutoConfigureMockMvc`, `@MockitoBean Orders orders`, `@Autowired MockMvcTester mvc`) → reported. Healthy: `GatewayMockTests`, the same but mocking a type outside `com.acme.shop` (an external client); `RollbackTests`, the same but mocking only `Notifier` and asserting the order is not saved when the request fails: neither reported by this rule.
- [ ] **Step 2:** Run → missing.
- [ ] **Step 3: Implement** with `classes().that(SPRING_TESTS).should(notMockTheLayerBelowAController())`, `frozenIfRecorded`. Because-text: *"this test starts the whole application and then replaces the services under the controller with mocks, so it costs a full context and still tests only the web layer; each different set of mocks is one more context. Use @WebMvcTest(TheController.class) with the same @MockitoBean fields and the app's security configuration imported. A test that needs the real services and database is an @IntegrationTest with nothing mocked but other systems"*. Title `"A full-application test that mocks the services under a controller"`.
- [ ] **Step 4:** Run checks → `ok`.
- [ ] **Step 5: Docs + commit**: AGENTS.md row, `gates.md`, sample README. "Fail full-app tests that only test the web layer".

### Task 7a: Web slices run the app's security

A `@WebMvcTest` scans `SecurityFilterChain` *types*, so a `@Configuration` class that declares a `SecurityFilterChain` `@Bean` is not loaded; the slice then runs Boot's default security and a `@WithMockUser` test passes against rules production doesn't have (note §9, Boot how-to). Decidable from annotations, so it is a gate.

**Files:**
- Modify: `assets/tests/CodeRulesTests.java`, `scripts/apply_harness.py`, `scripts/assess.py`, `tests/harness-sample/check.sh` (the Task 1 block; add `spring-boot-starter-security` and test-scope `spring-boot-starter-security-test`)

**Interfaces:**
- Produces `webSlicesUseTheAppsSecurity()`. The security configurations are the `MAIN` classes with a method annotated `@Bean` whose raw return type is `org.springframework.security.web.SecurityFilterChain`. When there are any, every class meta-annotated with `org.springframework.boot.webmvc.test.autoconfigure.WebMvcTest` (with superclasses and enclosing classes) must name one of them in an `@Import` `value` (read as `JavaClass[]` through `JavaAnnotation.get("value")`) on itself, a superclass or one of its annotations. With none, the rule passes. The rule verifies that import and nothing more: with two or more chains it can't tell which one matches the controller's routes, so it accepts any of them, and the skill (Task 11) says to import the chain whose `securityMatcher` covers the route and to test one allowed and one denied request (review R3).

- [ ] **Step 1: Plant**: `src/main/java/com/acme/shop/SecurityConfig.java` (`@Configuration` with a `@Bean SecurityFilterChain`); `UnsecuredSliceTests` (`@WebMvcTest(OrderController.class)`, no import) → reported; healthy `SecuredSliceTests` (`@Import(SecurityConfig.class)`) and `ComposedSliceTests` (through a composed annotation carrying the import).
- [ ] **Step 2:** Run → missing.
- [ ] **Step 3: Implement**, `frozenIfRecorded`. Because-text: *"a @WebMvcTest loads SecurityFilterChain types but not the @Configuration class that declares the app's chain, so this test runs Boot's default security, not the app's: a route open to everyone or closed to a role passes either way. @Import the class that declares the SecurityFilterChain bean for this controller's routes; when the chain uses oauth2Login, also give the test a ClientRegistrationRepository (@MockitoBean, or the personas-oidc template)"*. Title `"A web slice without the app's security"`.
- [ ] **Step 4:** Run checks → `ok`; the sample's other `@WebMvcTest` cases (Task 2, Task 7) now import `SecurityConfig` or the block plants it after them.
- [ ] **Step 5: Docs + commit**: AGENTS.md row ("a `@WebMvcTest` doesn't import the app's security configuration"), `gates.md`, sample README. "Fail web slices that run without the app's security".

### Task 8: Every `@SpringBootTest` takes its configuration from one shared place

Closes F2 and research recommendation 4 (third bullet).

**Files:**
- Modify: `assets/tests/CodeRulesTests.java`, `scripts/apply_harness.py`, `scripts/assess.py`, `tests/harness-sample/check.sh`

**Interfaces:**
- Consumes `SPRING_TESTS`, `MODULE_TEST` (Task 1), `mocksTheLayerBelowAController` (Task 7).
- Produces `springBootTestsShareOneConfiguration()`.

The rule checks each concrete (non-abstract) class meta-annotated with `SpringBootTest` through itself, a superclass, an enclosing class or an annotation, that `mocksTheLayerBelowAController` does not already report and that is not meta-annotated with `MODULE_TEST` (one context per module and bootstrap mode is Spring Modulith's design, note §10). The class itself must declare none of the settings in Spring's cache key (research §1): `@MockitoBean`, `@MockitoSpyBean` or `@TestBean` fields or type-level annotations; `@TestPropertySource`, `@ActiveProfiles`, `@Import`, `@ContextConfiguration`, `@ContextHierarchy`, `@EnableWireMock` (its customizer keys on the list of servers, note §4); an `@AutoConfigure*` annotation from a `org.springframework.boot` package; a `@DynamicPropertySource` method; or a directly declared `@SpringBootTest` with any attribute set. A bare `@SpringBootTest` passes (it has the default key), as do settings on an abstract base class or a composed annotation, which are the shared place. A `@Nested` class that adds any of them is reported: it builds its own context.

- [ ] **Step 1: Plant**:
  - Reported: `OwnSettingsTests` (`@SpringBootTest @ActiveProfiles("x")`), `OwnPropertiesTests` (`@SpringBootTest(properties = "a=b")`), `OwnMockTests extends SharedBase` adding a `@MockitoBean Clock clock` field, `Outer.Inner` (`@Nested` adding `@TestPropertySource(properties = "c=d")`).
  - Healthy: `BareTests` (`@SpringBootTest`), `SharedAnnotationTests` using a composed `@ShopTest` declared in the block (`@SpringBootTest @ActiveProfiles("x") @MockitoBean(types = Clock.class)`), `BaseTests extends SharedBase` where `@SpringBootTest @ActiveProfiles("x") abstract class SharedBase` declares the settings, `MockedWebTests` (reported by Task 7's rule, not this one), and the sample's own `OrdersModuleTests` with a `@MockitoBean` of a `catalog` type added (a module test).
- [ ] **Step 2:** Run → missing.
- [ ] **Step 3: Implement**, `frozenIfRecorded`. Because-text: *"Spring keeps one application context per distinct test configuration, so each setting a test class adds for itself starts the whole application again for that class. Put shared settings in the project's shared test annotation (@IntegrationTest) or base class, and change that with the user; mock other systems there, once, with @MockitoBean(types = ...), and @Autowired the mock in the test. If a group of tests needs different settings, declare a second composed annotation for that group"*. Title `"A Spring test with its own context settings"`.
- [ ] **Step 4:** Run checks → `ok`.
- [ ] **Step 5: Docs + commit**: AGENTS.md row ("a `@SpringBootTest` mocks the layer below a controller or declares its own context settings"), `gates.md`, sample README. "Fail Spring Boot tests that build their own context".

### Task 9: The assessment shows which classes share a context, and `--check` warns about more of them

**Files:**
- Modify: `scripts/assess.py` (`test_contexts()`, the Tests tab, `check()`)
- Test: `tests/scripts/test_assess.py`

**Interfaces:**
- `test_contexts(project) -> dict` gains `"shapes": [{"classes": [<relative path>, ...], "settings": [<annotation or mock>, ...]}]`, largest first. Existing keys unchanged.
- `test_contexts(project)` also gains `"full_contexts"`: the number of distinct shapes that contain `@SpringBootTest`, directly or through a composed annotation declared in the test sources. Slices are left out: a `@WebMvcTest` per controller is a context per controller by design, and a `cover` fix (Task 12) or a new controller test adds one legitimately.
- `check()` adds `WARN full-application test configurations rose from <n> to <m>`, followed by each added shape's classes and the settings that differ from the nearest existing shape, when `full_contexts` exceeds the previous report's. A warning, not a failure (review R2): a first integration test or a second composed annotation for a group (Task 8) adds one legitimately, and the count is a regex estimate. `/fix-audit` asks the agent to justify each added shape in its conclusion. No line when the previous report has no `full_contexts`. A budget that fails the check can come later, once Task 14 compares estimates with measured runs.

- [ ] **Step 1: Failing tests**: extend `test_each_distinct_test_configuration_is_a_context` to assert `shapes` groups `ATests`/`BTests` together; `test_check_warns_and_names_the_shape_a_fix_adds` (the check still passes); `test_a_first_integration_test_warns_but_passes`; `test_inherited_and_composed_settings_that_are_equal_are_one_shape`; `test_check_says_nothing_about_a_web_slice`; `test_check_says_nothing_when_the_previous_report_lacks_the_count`.
- [ ] **Step 2:** Run → fail.
- [ ] **Step 3: Implement**; on the Tests tab's slow-or-flaky section, list the configurations with more than one class first, then the singletons, each with its class names (collapsed beyond 5).
- [ ] **Step 4:** Tests pass.
- [ ] **Step 5: Docs + commit**: `references/assess.md` (Tests tab, `--check`), `fix-audit/SKILL.md` step 6 (a fix that adds a configuration gets a warning; say in the conclusion why the new shape is needed or fold it into the shared annotation). "Show shared and lone Spring test configurations; warn when a fix adds one".

### Task 10: Measure real context counts on request

The regex count is an estimate. Spring's cache statistics, logged at `DEBUG` on `org.springframework.test.context.cache`, give the real count but need the whole suite with Docker.

**Files:**
- Modify: `scripts/assess.py` (`--measure-contexts`; `context_statistics(sources: list[tuple[str, str]]) -> dict | None`)
- Test: `tests/scripts/test_assess.py`, fixtures `tests/scripts/fixtures/context-cache.txt` (Maven console) and `tests/scripts/fixtures/context-cache-gradle/` (Gradle result XML)

**Interfaces:**
- Where the lines are: on Maven, the console of the run (Surefire forks print test output there by default); on Gradle, the `<system-out>` of each `build/test-results/<task>/TEST-*.xml`, because the harness's `testLogging` shows only failed events on the console (review R5). `sources` is a list of `(origin, text)`: `("console", log)` on Maven, `("<task>", xml system-out)` per file on Gradle.
- `context_statistics` reads every `Spring test ApplicationContext cache statistics: DefaultContextCache@<hex>[...]` line. Spring logs one after every context lookup, hits included, so there is one line per test class and more, not one per context (note §7). Lines are grouped by (origin's task or execution, `@<hex>` cache identity); per group the line with the highest `(missCount, hitCount)` wins, so equal misses with more hits keep the later counters; the result sums across groups: `{"status": "complete" | "partial", "cache_misses": int, "hits": int, "caches": int, "note": str}`. `cache_misses` is labelled "contexts built (cache misses)". `note` says that one test JVM's identity hash can repeat in another and then two caches count as one. `None` when no line is found.
- `report["test_contexts"]["measured"]` holds it, with `status: "partial"` when the test run failed, or `{"not_run": "<reason>"}` when no line was found or Docker was missing. The page never shows a missing measurement as 0.

- [ ] **Step 1: Failing tests**: `test_context_statistics_reads_the_real_maven_log` (Task 0 Step 3b's fixture), `test_context_statistics_reads_the_real_gradle_results` (the Gradle fixture, captured in Task 0 Step 3b on the Gradle copy), `test_context_statistics_takes_the_highest_counts_per_cache_and_sums_the_caches` (two identities, interleaved lines), `test_equal_misses_keep_the_latest_hits`, `test_a_hash_seen_in_two_tasks_is_two_caches`, `test_a_failed_run_is_partial`, `test_no_statistics_line_is_not_measured`.
- [ ] **Step 2:** Run → fail.
- [ ] **Step 3: Implement** `--measure-contexts`: in the worktree, the full test run (`./mvnw -B test` or `./gradlew test`) with the environment variable `LOGGING_LEVEL_ORG_SPRINGFRAMEWORK_TEST_CONTEXT_CACHE=DEBUG`, which Surefire forks and Gradle test workers both inherit (a `-D` on the Gradle command line doesn't reach the worker), after the gate runs; a failed or Docker-less run records why. The Tests tab shows `cache_misses` as "contexts built (cache misses)" beside the estimate, with the status.
- [ ] **Step 4:** Tests pass.
- [ ] **Step 5: Docs + commit**: `references/assess.md`. "Measure context counts with --measure-contexts".

### Task 11: Guidance where no rule can decide

**Files:**
- Modify: `assets/project/AGENTS.md` (a "Tests that start Spring" bullet in "How to work here", between `<!-- shared-tests:begin -->` / `<!-- shared-tests:end -->` markers that `apply_harness.py` drops with `--areas` without `tests`)
- Modify: `plugins/springboot-architecture/skills/writing-springboot-tests/SKILL.md` (new section "Spring contexts and waiting", before "Templates", and a one-line link to the new reference)
- Create: `plugins/springboot-architecture/skills/writing-springboot-tests/references/test-design.md` (review Phase 2A, in one file: the contract-first workflow, the scope table, async coverage beyond class names, selective proof)
- Modify: `assets/project-skills/fix-audit/SKILL.md` (the evidence each fix needs), `references/assess.md` (test verdict examples)
- Create: `plugins/springboot-architecture/skills/writing-springboot-tests/assets/async-work-test.java` (`@Async` method, `@TransactionalEventListener` and `@Scheduled` job tested by waiting with `await().atMost(...)`, and a Modulith `Scenario` variant)
- Modify: `assets/webmvc-slice-test.java` (`@Import` of the class declaring the `SecurityFilterChain`, a `ClientRegistrationRepository` `@MockitoBean` when the chain uses `oauth2Login`, `@WithMockUser` from `spring-boot-starter-security-test`), `assets/api-integration-test.java` (the suite's `@EnableWireMock` moves to the shared annotation, listing every provider, no fixed port), `code-reviewer/references/testing/traps.md` (mock field name is in the cache key; an `ImportSelector` import makes every annotation part of it; `Replace.NON_TEST` keeps a `@ServiceConnection` database; a standalone `MockMvc` skips security; H2 in "MySQL mode" is not MySQL)
- Test: `tests/scripts/test_apply_harness.py`, `tests/scripts/test_docs.py`

The `AGENTS.md` text (copy):

> - Tests that start Spring: a controller test is `@WebMvcTest(TheController.class)`, a repository test `@PersistenceTest`, a test of the whole app `@IntegrationTest`. Don't add `@MockitoBean`, `@TestPropertySource`, `@ActiveProfiles`, `@Import`, `@DynamicPropertySource` or `@DirtiesContext` to a test class: each makes it start its own copy of the app. Change the shared annotation with the user instead.
> - Code that runs later (`@Async`, event listeners, `@Scheduled` jobs, message listeners) is tested by waiting for what it does: Awaitility's `await().atMost(...)` or Spring Modulith's `Scenario`, never a sleep, and every wait has a limit.

The skill section says, in at most twelve lines: which slice for which layer; the shared annotation and why (one context per configuration, field names included), with mocks declared there as `@MockitoBean(types = ...)` and `@Autowired` in the test, and a second composed annotation for a group that needs other settings; containers only from `TestcontainersConfiguration`; how to wait (Awaitility `atMost`; its default limit is 10 seconds with a 100 ms poll, and `Scenario` uses that default unless `andWaitAtMost(...)` or a `ScenarioCustomizer` sets one; `succeedsWithin` for a future); the `missCount` check (`--measure-contexts`, or `LOGGING_LEVEL_ORG_SPRINGFRAMEWORK_TEST_CONTEXT_CACHE=DEBUG` on a local run); with more than one `SecurityFilterChain`, import the one whose `securityMatcher` covers the route and test one allowed and one denied request.

`references/test-design.md` holds, from the review's Phase 2A:
- The workflow: name the contract (what a caller observes, which defect breaks it) from the code, callers and neighbouring tests; find the scenarios the code supports (boundaries, rejection, rollback, side effects, recovery), inventing no business rule; pick the smallest scope that still exposes the defect; reuse the project's annotations, fixtures, containers and WireMock declarations; run the focused test, and for a consequential change show a representative defect fails it.
- The scope table: domain calculation → plain JUnit; orchestration → JUnit with selective Mockito; HTTP validation, serialisation or authorisation → web slice with the app's security; query or constraint → persistence slice on the production engine; rollback or a whole workflow → `@IntegrationTest`; between modules → module test; external HTTP → client test or WireMock.
- Async coverage: trace entry point → transaction → publisher → listener → effect; a direct handler test and an end-to-end delivery test prove different things; a workflow test that already waits for the effect is coverage even if it never names the listener; a reference in an import or a mock is not.
- Selective proof: the review's experiment table (boundary flip, access decision, dropped predicate, suppressed side effect, cache statistics, repeated run), used for regressions and risky changes only.

`fix-audit` gains a table of the evidence each decision needs before it counts as done, under the existing actions (`fix`, `strengthen`, Task 12's `cover`), not new report actions: strengthen → an assertion on a caller-visible value, state change or failure; cover → a named test and its focused run; reduce scope → the original behavioural assertions still hold, including security, filters, serialisation and exception handling; consolidate → the shared settings keep the semantics and the affected tests pass together; stabilise → a clock, a bounded wait or isolated state replaces the nondeterminism. It reports the mechanical check and the behavioural evidence separately: a finding that disappeared is not by itself coverage. `references/assess.md` gets one worked verdict per test finding kind (`real`, `guarded` with the test and assertion cited, `false-positive`, `unknown` when the run failed for infrastructure reasons).

- [ ] **Step 1: Failing tests**: `test_areas_without_tests_leave_out_the_shared_test_guidance` (the markers' text absent with `--areas design`); `test_docs.py` already fails when a new asset is unnamed in the skill: run it after adding the asset to confirm; if it doesn't check that a skill links every file under its `references/`, add `test_every_skill_reference_is_linked_from_its_skill`.
- [ ] **Step 2:** Run → fail.
- [ ] **Step 3: Implement** the text and the marker handling (same mechanism as the `modules:begin` markers).
- [ ] **Step 4:** `python -m unittest tests.scripts.test_apply_harness tests.scripts.test_docs` → OK.
- [ ] **Step 5: Commit**: "Tell agents which test to write, and how to wait".

---

## Phase 3: background work no test runs

### Task 12: `async-code-without-test-reference` signal and the `cover` action

Closes F8. No rule can tell whether a test waits for the right outcome, so this is a signal that starts a review, and the fix is guided by the skill. The name says what it detects (review R4): no test refers to the class. A test can refer to it and prove nothing, or prove the outcome without naming it.

**Files:**
- Modify: `scripts/assess.py` (`async_signals(project: Path, base: str) -> list[dict]`; `action_of`; `ACTION_LABEL["cover"] = "write the test"`; the action filter)
- Modify: `assets/project-skills/fix-audit/SKILL.md` (the `cover` action)
- Test: `tests/scripts/test_assess.py`

**Interfaces:**
- `async_signals`: one finding (`signal("async-code-without-test-reference", module, path, line, "<Class>.<method>() runs <annotation>")`) per main-source method annotated `@Async`, `@EventListener`, `@TransactionalEventListener`, `@ApplicationModuleListener`, `@Scheduled`, `@KafkaListener`, `@RabbitListener`, `@JmsListener` or `@SqsListener`, whose class's simple name appears as a word in no file under `src/test/java` once comments, string literals and `import` lines are removed. Area `tests`, action `cover`.
- `check()` for a `cover` item: passes when a test method was added or changed in a file that now refers to the class, and no test method was lost; or when the item's conclusion in `conclusions.json` is `guarded`, citing an existing test and its assertion (an indirect workflow test), even though the signal remains. A comment-only edit passes neither.

- [ ] **Step 1: Failing tests**: `test_background_work_no_test_refers_to_is_a_signal` (a listener class named by no test → one finding; the same class used in a test's code → none; named only in a comment, a string or an import → still a finding); `test_cover_is_the_action_for_background_work_without_a_test_reference`; `CheckTests.test_check_passes_a_cover_item_once_a_test_method_refers_to_the_class`, `test_check_fails_a_cover_item_resolved_by_a_comment`, `test_check_passes_a_guarded_cover_item_that_cites_an_indirect_test`, `test_check_fails_a_cover_item_when_tests_were_deleted`.
- [ ] **Step 2:** Run → fail.
- [ ] **Step 3: Implement.** `fix-audit`'s new action text: *"**cover**: each finding is code that runs later, on another thread or a schedule, and no test refers to its class. First look for a test that already proves its outcome without naming it (a workflow test that commits and waits for the effect); if one does, conclude `guarded`, cite the test and the assertion, and write nothing. Otherwise write the test with `writing-springboot-tests` (`async-work-test.java`, or the message-listener and event templates): trigger the work the way production does, wait for its outcome with `await().atMost(...)` or `Scenario`, and assert what a caller relies on. A test that calls a listener method directly is fine when the threading isn't the point; say which you wrote. A test that returns before the work it started finishes leaks that work into a later test class."*
- [ ] **Step 4:** Tests pass.
- [ ] **Step 5: Docs + commit**: `references/assess.md` (signals list), `tests/README.md`. "Report background work no test runs".

---

## Phase 4: parallel unit tests, sequential Spring tests (opt-in)

### Task 13: `--parallel-tests`, its two rules and `LogLeakCheck` under parallel runs

Off by default (research recommendation 8). Spring's guidance rules out running `@MockitoBean` and database-writing tests concurrently, so every Spring test holds one lock and the rest run side by side in one JVM. The lock serialises only its holders, so unit tests still run beside a Spring test, and `LogLeakCheck` must attribute log events to the right test. Context pausing is safe under the lock (pausing note §1): only a Spring class pauses or restarts a context, on its own thread, inside Spring's JVM-wide cache lock.

**Files:**
- Modify: `scripts/apply_harness.py` (`--parallel-tests`; saved in `harness.lock` like `--observability`; writes to `src/test/resources/junit-platform.properties`)
- Modify: `assets/tests/CodeRulesTests.java` (two rules, never recorded, active only when the test classpath's `junit-platform.properties` sets `junit.jupiter.execution.parallel.enabled=true`)
- Modify: `assets/observability/LogLeakCheck.java` (under parallel execution, attribute events by thread; see Interfaces)
- Modify: `scripts/baseline.py` (`NEVER_RECORDED` gains the two lock rules, so Task 5 reports them)
- Modify: `tests/harness-sample/check.sh` (a parallel block), `scripts/assess.py` (readiness counts on the Tests tab)
- Test: `tests/scripts/test_apply_harness.py`, `tests/scripts/test_assess.py`

**Interfaces:**
- Properties written: `junit.jupiter.execution.parallel.enabled=true`, `junit.jupiter.execution.parallel.mode.default=same_thread`, `junit.jupiter.execution.parallel.mode.classes.default=concurrent` (note §2: classes run concurrently, methods of a class in its thread, in order; a class-level `READ_WRITE` lock serialises only the classes holding the same key). Don't write `junit.jupiter.execution.parallel.config.executor-service`: it doesn't exist before JUnit 6.1. Leave `spring.test.context.cache.pause` at its default (`on_context_switch`); never write `always`.
- `apply-options.md` names `spring.test.context.cache.pause=never` (system property, or in `src/test/resources/spring.properties`) as the first thing to try on pause-related symptoms, and lists them (pausing note §1): JUL or Tomcat log output lost once a second context is cached (Boot before 4.0.9), parked `scheduling-N` threads and heap growing across evicted contexts (Framework before 7.0.10), a management context that stops or changes port when `management.server.port` is separate (Boot PR #52518, open when read).
- `LogLeakCheck` under parallel execution: an event logged on the test's own thread is that test's. An event from a thread that is not a JUnit worker (request handlers, executors, listeners, schedulers) is checked by the test holding `@ResourceLock("spring-context")` or `@Isolated` that is running at that moment, since those run one at a time and those threads mostly belong to their context; the failure names the thread and says it may be background work of another test. Events from another test's JUnit worker thread are ignored. Background events checked by no test (none holding the lock was running) are checked once in a suite-level `CloseableResource` in the root store, whose failure names the thread (review R6: a pure own-thread filter drops request-handler and executor logs). Step 3 first confirms, on Maven and Gradle, that an exception from a root-store `CloseableResource` fails the build; if either ignores it, those events fail the next locked test instead, naming the thread.
- `apply_harness.py --parallel-tests` stops, naming the setting, when the pom's Surefire/Failsafe `<configurationParameters>` or a Gradle `systemProperty` already sets a `junit.jupiter.execution.parallel.*` key: those win over `junit-platform.properties` (note §11c), so the rules would read the wrong value.
- `BuildSetupTests.parallelSettingsLiveInOneFile()`: fails on the same build-file settings, so a later edit can't switch parallel on where the two rules don't look. Gradle's `harnessTestForks` export (Task 4) gains the `junit.jupiter.execution.parallel.*` system properties of each `Test` task.
- `springTestsHoldTheContextLock()`: every `SPRING_TESTS` class holds `@ResourceLock("spring-context")` (meta, superclass or enclosing) or `@Isolated`, and none is `@Execution(CONCURRENT)`.
- `testsThatChangeGlobalStateHoldItsLock()`: a test class that calls `System.setProperty`/`clearProperty`/`setProperties` holds `Resources.SYSTEM_PROPERTIES`; `System.setOut`/`setErr`, `@ExtendWith` with `OutputCaptureExtension` (meta), or a method with a `CapturedOutput` parameter, needs `@Isolated`, because capture replaces `System.out` for the whole JVM and a `SYSTEM_OUT` lock protects only tests that also take it (note §5); `Locale.setDefault` holds `Resources.LOCALE`; `TimeZone.setDefault` holds `Resources.TIME_ZONE`; `@Isolated` satisfies all. Lock on the class or the calling method.

- [ ] **Step 1: Failing script tests**: `test_parallel_tests_write_the_junit_settings_and_a_rerun_keeps_them`; `test_parallel_tests_never_write_the_pause_mode`; `test_the_lock_rules_are_never_recorded` (`test_baseline.py`); `test_parallel_tests_keep_extension_autodetection`; `test_parallel_tests_stop_when_the_build_file_sets_parallel_keys`; `test_assess_counts_spring_tests_without_the_lock`.
- [ ] **Step 2: Plant in `check.sh`** on a copy applied with `--parallel-tests`: `UnlockedTests` (`@SpringBootTest`, no lock) → `springTestsHoldTheContextLock`; `LockedTests` (via `@IntegrationTest`) passes; `PropertyTests` calling `System.setProperty` without a lock → `testsThatChangeGlobalStateHoldItsLock`; with `@ResourceLock(Resources.SYSTEM_PROPERTIES)` passes; and the same planted classes on a copy without `--parallel-tests` → neither rule fails. `CaptureTests` with `@ExtendWith(OutputCaptureExtension.class)` and `@ResourceLock(Resources.SYSTEM_OUT)` → still reported (needs `@Isolated`); with `@Isolated` passes; a pom with `<configurationParameters>junit.jupiter.execution.parallel.enabled=true</configurationParameters>` → `parallelSettingsLiveInOneFile`. In `check-gradle.sh`, apply with `--parallel-tests` and expect `UnlockedTests` reported.
  The sample's own `OrdersTests`, `CatalogModuleTests` and `OrdersModuleTests` hold no lock (review B4): first expect `springTestsHoldTheContextLock` to name all three, then give them `@ResourceLock("spring-context")` in the parallel copy (the seeding of Task 6 skips this sample), remove the planted mistakes, and run the full `verify` three times; expect all three green. Run it once more with `junit.jupiter.execution.parallel.enabled=false` as the control.
  `LogLeakCheck`: two overlapping tests, a unit test and a locked Spring test whose executor logs a planted sensitive value → the Spring test fails naming the executor thread, the unit test passes; a harmless executor log passes; the same pair with parallel off still fails the Spring test.
  `assess.py` on the parallel copy with `UnlockedTests` planted: the report has a `springTestsHoldTheContextLock` finding and `status: "complete"`, `/fix-audit`'s work items include it, `--check` fails while it is there and passes once the lock is added. The same on the Gradle copy.
- [ ] **Step 3:** Run → fail.
- [ ] **Step 4: Implement.** Because-texts: *"tests run side by side in this project (junit-platform.properties), and Spring tests share cached contexts, mocks and the database, so they must run one at a time; a Spring test running beside another can also have its context paused under it, because Spring registers a class's use of a context only after handing it out. Use the shared test annotation, which holds @ResourceLock(\"spring-context\"), or add that lock"*; *"<call> changes state every test in the JVM sees, and tests run side by side here, so another test reads your value. Hold @ResourceLock(Resources.<X>) on the class or method, or inject what you set (a Clock, a Locale, a property) instead"*. `LogLeakCheck` reads `junit.jupiter.execution.parallel.enabled` from `ExtensionContext.getConfigurationParameter` and, when true, attributes events as the Interfaces block says.
- [ ] **Step 5:** Run script tests and `check-in-docker.sh all` → `ok`.
- [ ] **Step 6: Docs + commit**: change `testJvmsAreReused`'s last sentence to name `--parallel-tests`; `SKILL.md` (the option, ask the user like `--observability`), `apply-options.md` (when to turn it on: after the two rules have no violations; prove it with three full runs; one JVM, no `forkCount` above 1), `references/assess.md`, `gates.md`, AGENTS.md (a `parallel-tests` marker block naming the two rules). "Run unit tests side by side, Spring tests one at a time, on request".

---

## Phase 5: prove it on the codebases that showed the problems

### Task 14: End-to-end and the two real codebases

**Files:**
- Modify: `README.md`, `tests/README.md` as needed

- [ ] **Step 1:** Extend Task 1 Step 6's old-baseline case to the rules added since (one planted violation each of Tasks 2, 3, 7, 7a and 8), so an upgrade over a project recorded by `main` is proven for every recorded rule.
- [ ] **Step 2:** Run the whole suite: `python -m unittest discover -s tests/scripts` (about four minutes) → OK; `tests/harness-sample/check-in-docker.sh all` and `marked` → no `FAIL`; `check-gradle-in-docker.sh groovy` and `kotlin` → no `FAIL`.
- [ ] **Step 3:** Outside this repository, run `assess.py` on each of the two codebases, with `--measure-contexts` where Docker is available. Expected: findings for F1 to F5 and F7 under the new rules, `async-code-without-test-reference` for F8, and measured cache misses beside the estimates. Record only counts per rule, the estimate and the measured cache misses in the pull request, never names or paths; the gap between estimate and measurement decides whether Task 9's warning can become a budget later.
- [ ] **Step 4:** On one of them, in a worktree, take one F1 cause through `/fix-audit` and `--check` to show a full-app test turned into a `@WebMvcTest` passes the check with the same test methods. Record the command and its output (counts only).
- [ ] **Step 5: Commit** and write the pull request with the `pr` skill; the evidence lists each command above and what it printed.

## Not in this plan

- A rule that every database-writing Spring test has an isolation strategy, or a signal for every `REQUIRES_NEW`: neither can tell from the code whether the data leaks. Task 6a's reset, rule and count signal cover the common cases; the skill tells the agent to trace the rest.
- An `@IsolatedDatabaseTest` with a database per test: a second composed annotation does that when a real case needs it.
- A rule on Mockito `mockStatic`/`mockConstruction`: their mocks are thread-local (note §6), so they are no hazard to parallel classes, and Mockito itself fails a second registration on the same thread.
- A rule that every Awaitility wait names `atMost`: a plain `await()` already stops at 10 seconds (note §3), and telling a chain with `atMost` from one without needs call ordering ArchUnit doesn't give. `forever()` and `setDefaultTimeout` are gated (Task 3).
- Leaving the context lock to whoever declares it, as the open-questions note suggests: Spring's guidance rules out running `@MockitoBean` and database-writing tests concurrently, and JUnit serialises only declared locks, so an undeclared Spring test would run beside the others. Task 13's gate stays.

- A rule that two classes mocking the same bean use the same field name (research recommendation 4, fourth bullet): the shared annotation covers the common case; revisit if Task 14 finds it.
- The Spring Test Profiler (research recommendation 5): a single-vendor prototype; `--measure-contexts` gives the count from Spring itself.
- A shared `@WebMvcTest` composed annotation: a web slice's context is per controller anyway (research §1).
- Splitting unit and Spring tests into two build executions by `@Tag`: it needs the same every-Spring-test gate as the lock, adds Surefire and Gradle build surface, a second JVM and context cache, and a `-Dtest` interaction (pausing note §2). The lock keeps one JVM and one cache with no build change; the composed annotations can carry a tag later if the Stop hook should run unit tests alone.
- From the review's Phase 2A: six separate reference files (one `test-design.md` holds the content) and a ten-fixture agent evaluation suite. Evals are costly to run and keep; add scenarios to the plugin's existing evals once Task 14 shows which test decisions agents get wrong.
- A new report action per test decision (reduce scope, consolidate, stabilise): they are evidence requirements under `fix`, `strengthen` and `cover` (Task 11), so the report schema doesn't grow.
- Raising `spring.test.context.cache.maxSize`, `forkCount` or `maxParallelForks` by default (research: hides the cause, multiplies contexts and containers).
