# Test harness open questions: JUnit locks, Awaitility, WireMock, Boot slices, Modulith and build config

**Status:** Research only. Nothing in the harness or the skills changed. Not committed.

**Goal:** Answer the twelve open questions in the test-quality gates plan with primary sources, so the plan can state which gates are sound, which need a different mechanism, and which need a spike before they are trusted. The companion note `docs/plans/2026-12-13-test-writing-harness-research.md` already proves the Spring cache-key facts, the Spring parallel-execution guidance, the Testcontainers guidance and the Spring Test Profiler status. This note cites that note where it covers a point and does not repeat it.

**Sources:** Each claim links to the page or source it came from. "Opened" means the file was read in this session (raw file download or page fetch, read in full or in the relevant part). "Snippet" means a search summary only. "Not reached" means the URL could not be read. "Inferred" marks a conclusion drawn from opened sources rather than stated by them. Version notes: the JUnit, Awaitility, Mockito, WireMock, Spring Boot, Spring Framework, ArchUnit, Modulith and Surefire sources were read from their `main` branches (JUnit 6.2-dev, Boot and Framework development lines). Where the version matters, JUnit tags `r5.13.0`, `r6.0.0` and `r6.1.0` were read as well. Behaviour in the 1.4.x, 2.x and 4.1 releases pinned in the plan was not diffed against `main`; each answer that could differ is flagged.

---

## Answers at a glance

| # | Question | Answer | Basis |
|---|---|---|---|
| 1 | Does `@ResourceLock` (and `@Tag`, `@Execution`, `@Isolated`) work on a user's composed annotation? | Yes for all four. Each has a `@Target` that includes `TYPE`, which covers annotation interfaces, and the engine reads each one through a meta-present-aware lookup. | Opened |
| 2 | Do classes run concurrently with methods sequential? Does a class lock serialize only same-key classes? Does a lock force children? | Yes, yes, and yes. A class-level `READ_WRITE` lock forces its descendants onto the same thread; a `READ` class lock forces them only when a descendant writes. A method's lock is folded into the enclosing class node's lock set when the class holds a lock. The `executor-service` key did not exist in 6.0; it arrived in 6.1. | Opened |
| 3 | Awaitility defaults and forever | Timeout 10 s, poll interval 100 ms fixed, poll delay equal to the interval for fixed intervals. `until(...)` without `atMost` does not wait forever; it times out at 10 s. `forever()` and `atMost(AtMostWaitConstraint.FOREVER)` do wait forever. `setDefaultTimeout` is a JVM-wide static and is a risk under parallel classes. | Opened |
| 4 | Can `@EnableWireMock` be a meta-annotation, and does the context customizer key on the server list? | Yes to both. `@EnableWireMock` is found meta-present, and its customizer's `equals`/`hashCode` are over the list of `@ConfigureWireMock` annotations. A static port marks the context dirty, which evicts it. | Opened |
| 5 | Is `OutputCaptureExtension` capture global or per thread? Should a test hold `SYSTEM_OUT`? | Global: `System.setOut`/`setErr` are swapped for the whole JVM. Boot does not document parallel safety. A `SYSTEM_OUT` lock helps only if every test that prints also takes it; `@Isolated` is the simpler option. | Opened |
| 6 | Are `mockStatic` and `mockConstruction` thread-scoped? | Yes. Mockito's javadoc says each controller is "thread-local" and "remain[s] active on the current thread" until closed. | Opened (javadoc) |
| 7 | `DefaultContextCache.logStatistics()` text, level, caller | Text "Spring test ApplicationContext cache statistics: " plus `toString()`, at DEBUG, category `org.springframework.test.context.cache`. It runs in a `finally` after every `loadContext` call, so it is logged per test-instance preparation, including cache hits. It is not once per context load and not once per class. Parse `missCount` per cache identity and take the maximum. | Opened |
| 8 | ArchUnit 1.4: annotation rule, no-arg call detection, lambdas, field-typed `MockMvc` | (a) Yes. (b) Yes, through the call target's raw parameter types, with a caveat on the receiver's static type. (c) Lambda-body calls are attributed to the enclosing method and flagged `isDeclaredInLambda()`. (d) Yes, through the field's declared type; no data flow is needed. | Opened (main) |
| 9 | Boot 4.1 `@WebMvcTest` with Spring Security: included beans, how to import, OAuth2, `@WithMockUser` | Security auto-configurations are included by the module `.imports` files. `WebMvcTest` scans `WebSecurityConfigurer`, `WebSecurityCustomizer` and `SecurityFilterChain` types, so a `@Configuration` with a `@Bean SecurityFilterChain` is not picked up and must be imported. `oauth2Login` needs a `ClientRegistrationRepository` bean, which the slice does not supply without registration properties. `@WithMockUser` needs `spring-security-test`, which the starter brings. | Opened |
| 10 | Modulith `@ApplicationModuleTest`: context per module? Scenario waits? | Each module gets its own cache key: the module's base package plus the `@ModuleSlicing` annotation (which carries the bootstrap mode), layered on the usual `@SpringBootTest` key. Scenario waits through `Awaitility.await()` with no explicit `atMost`, so the Awaitility default applies. `andWaitAtMost(Duration)` sets the timeout for one scenario. | Opened |
| 11 | Surefire / Gradle / config precedence | (a) Surefire: yes, with two `<execution>`s and `groups`/`excludedGroups` mapped to tag expressions. Failsafe runs the same provider (inferred). (b) Gradle: yes, separate `Test` tasks with `includeTags`/`excludeTags`; `systemProperty` sets JVM properties. (c) Precedence: explicit request parameters (what Surefire's `configurationParameters` produces) > launcher configuration resources > parent > system properties > the first `junit-platform.properties` on the classpath. | Opened, with Gradle and Failsafe partly inferred |
| 12a | Spring `spring.test.context.cache.pause` under concurrent classes | No documented hazard specific to pause. The Spring parallel page names eviction and `@DirtiesContext` as the cause of "no longer active" failures. Whether pause can pause a context another thread is about to use is still open. | Opened |
| 12b | Does JUnit `@ResourceLock` interact with `SpringExtension` in documented ways? | No. Spring's parallel page does not mention `@ResourceLock`. JUnit's guide says a method's lock is acquired before `@BeforeEach` and released after `@AfterEach`, which is how the lock wraps Spring's injection and context load. | Opened |

---

## 1. `@ResourceLock`, `@Tag`, `@Execution`, `@Isolated` as meta-annotations

**Answer: yes, for all four.** The declarations are legal on a composed annotation and the engine reads each one in a way that sees meta-present annotations.

Evidence:

- `@ResourceLock` is declared `@Retention(RUNTIME)`, `@Target({TYPE, METHOD})`, `@Inherited`, `@Repeatable(ResourceLocks.class)` ([ResourceLock.java](https://raw.githubusercontent.com/junit-team/junit-framework/main/junit-jupiter-api/src/main/java/org/junit/jupiter/api/parallel/ResourceLock.java), opened). `ElementType.TYPE` is documented as "Class, interface (including annotation interface), enum, or record declaration" ([ElementType javadoc](https://docs.oracle.com/en/java/javase/25/docs/api/java.base/java/lang/annotation/ElementType.html), opened through a fetch summary). So an annotation interface can carry `@ResourceLock`, which is what a composed `@IntegrationTest` needs.
- The engine reads class-level and method-level locks with `AnnotationSupport.findRepeatableAnnotations(element, ResourceLock.class)` in `ExclusiveResourceCollector.from` ([ExclusiveResourceCollector.java](https://raw.githubusercontent.com/junit-team/junit-framework/main/junit-jupiter-engine/src/main/java/org/junit/jupiter/engine/descriptor/ExclusiveResourceCollector.java), opened). The javadoc of `findRepeatableAnnotations` says it finds annotations "declared stand-alone, in a container, or as a meta-annotation" ([AnnotationSupport.java](https://raw.githubusercontent.com/junit-team/junit-framework/main/junit-platform-commons/src/main/java/org/junit/platform/commons/support/AnnotationSupport.java), opened).
- `@Tag` is `@Target({TYPE, METHOD})`, `@Inherited`, `@Repeatable(Tags.class)`. Its values are read with `findRepeatableAnnotations(element, Tag.class)` in `JupiterTestDescriptor.getTags` ([JupiterTestDescriptor.java](https://raw.githubusercontent.com/junit-team/junit-framework/main/junit-jupiter-engine/src/main/java/org/junit/jupiter/engine/descriptor/JupiterTestDescriptor.java), opened). The launcher's `TagFilter` works on the resulting `TestTag`s, so a meta-tag also filters (inferred from the descriptor path).
- `@Execution` is `@Target({TYPE, METHOD})`, `@Inherited`. Its mode is read with `findAnnotation(element, Execution.class)` in `JupiterTestDescriptor.getExecutionModeFromAnnotation`, and `findAnnotation` also matches meta-present annotations per the `AnnotationSupport` javadoc (opened, same two files).
- `@Isolated` is `@Target(TYPE)`, `@Inherited`, and meta-annotated with `@ResourceLock(Resources.GLOBAL)` ([Isolated.java](https://raw.githubusercontent.com/junit-team/junit-framework/main/junit-jupiter-api/src/main/java/org/junit/jupiter/api/parallel/Isolated.java), opened). Because the engine reads `ResourceLock` as meta-present, `@Isolated` already works this way, which is evidence the composed form is the intended usage.

**Caveat (inferred):** the annotation's own `@Target` must include `TYPE` (or `ANNOTATION_TYPE`); a meta-annotation on a composed annotation whose target omits `TYPE` will not compile. The composed `@IntegrationTest` should declare `@Target({TYPE, METHOD})` or no `@Target`.

**What it means for the harness:** the composed `@IntegrationTest` pattern is sound for locks, tags and execution mode. A gate can check the composed annotation only through `ArchUnit` meta-annotation predicates (section 8).

---

## 2. Parallel execution: class and method semantics, lock coarsening, keys

**Answer: yes, yes and yes.** With `mode.default=same_thread` and `mode.classes.default=concurrent`, top-level classes run concurrently and each class's methods run in the class's thread, in sequence. A class-level `READ_WRITE` lock serializes only classes that share that key, and classes without the key still run concurrently, because they hold only the global read lock. A class-level lock does force its children, and the enforcement in the engine is more involved than the guide states.

Evidence for the schedule:

- The guide says the default execution mode is `SAME_THREAD`, that `mode.classes.default` overrides it for top-level classes, and it gives the exact `concurrent`/`same_thread` combination the plan asks for ([parallel-execution.adoc](https://raw.githubusercontent.com/junit-team/junit-framework/main/documentation/modules/ROOT/pages/writing-tests/parallel-execution.adoc), opened). The guide's own example: "run top-level classes in parallel but methods in the same thread".
- `DefaultJupiterConfiguration` uses `mode.default` as the fallback for `mode.classes.default` when the latter is unset ([DefaultJupiterConfiguration.java](https://raw.githubusercontent.com/junit-team/junit-framework/main/junit-jupiter-engine/src/main/java/org/junit/jupiter/engine/config/DefaultJupiterConfiguration.java), opened, lines 199-206).
- Methods of a `PER_CLASS` class and classes using a `@TestMethodOrder` are not concurrent unless `@Execution(CONCURRENT)` is present (guide, opened).

Evidence for the lock semantics (engine code, `main`; the same files exist in the `r5.13.0`, `r6.0.0` and `r6.1.0` tags, but the logic was not diffed between them):

- `NodeTreeWalker.walk` (opened, [NodeTreeWalker.java](https://raw.githubusercontent.com/junit-team/junit-framework/main/junit-platform-engine/src/main/java/org/junit/platform/engine/support/hierarchical/NodeTreeWalker.java)). If a node's own resources include a write, the walker calls `forceDescendantExecutionMode(node, SAME_THREAD)` and does the same for every direct child. For a read-only node it adds the children's resources, and if the set becomes non-read-only it forces the whole subtree to `SAME_THREAD` (`forceDescendantExecutionModeRecursively`).
- The same walk folds children's resources into the node's lock: `doForChildrenRecursively(testDescriptor, child -> allResources.addAll(getExclusiveResources(child)))`. This is the lock coarsening the plan asked about: a class-level write lock acquires its methods' resource keys too, and the methods themselves no longer get a lock of their own in that branch.
- Compatibility: `ResourceLock.isCompatible` returns false when either lock is exclusive, except for the global read lock (opened, [ResourceLock.java engine](https://raw.githubusercontent.com/junit-team/junit-framework/main/junit-platform-engine/src/main/java/org/junit/platform/engine/support/hierarchical/ResourceLock.java)). Two classes that share key `x` both need an exclusive lock on `x`, so they serialize. Classes without `x` need only the global read lock, which is compatible with itself, so they run concurrently.
- The lock is taken around the whole node execution: `NodeTestTask.execute()` calls `executeRecursively()`, which runs `before`, `execute`, and then `invokeAll(children)` ([NodeTestTask.java](https://raw.githubusercontent.com/junit-team/junit-framework/main/junit-platform-engine/src/main/java/org/junit/platform/engine/support/hierarchical/NodeTestTask.java), opened). Inferred: the lock is held across the children's execution, so a class-level lock covers its nested classes.
- `ResourceLockAware.determineExclusiveResources` (opened, [ResourceLockAware.java](https://raw.githubusercontent.com/junit-team/junit-framework/main/junit-jupiter-engine/src/main/java/org/junit/jupiter/engine/descriptor/ResourceLockAware.java)): a node gets its own `SELF` resources, the dynamic resources of its ancestors, and the `CHILDREN` resources of its immediate parent. A `CHILDREN` lock on a class is therefore applied to each direct method and nested class, and only to those. A `SELF` class lock is not copied onto methods; the methods are covered because the class node holds the lock while it runs.

**Keys and values** (`Constants.java`, `Defaults.java`, `Execution.java`, `DefaultParallelExecutionConfigurationStrategy.java`, all opened from `main`):

| Key | Values and default |
|---|---|
| `junit.jupiter.execution.parallel.enabled` | `true`/`false`, default `false` |
| `junit.jupiter.execution.parallel.mode.default` | `same_thread` (default) or `concurrent` |
| `junit.jupiter.execution.parallel.mode.classes.default` | `same_thread` or `concurrent`; if unset, falls back to `mode.default` |
| `junit.jupiter.execution.parallel.config.strategy` | `dynamic` (default), `fixed`, `custom` |
| `junit.jupiter.execution.parallel.config.dynamic.factor` | decimal, default `1.0` |
| `junit.jupiter.execution.parallel.config.dynamic.max-pool-size-factor` | decimal >= 1.0 |
| `junit.jupiter.execution.parallel.config.dynamic.saturate` | `true`/`false`, default `true`, fork-join only |
| `junit.jupiter.execution.parallel.config.fixed.parallelism` | positive integer (mandatory for `fixed`) |
| `junit.jupiter.execution.parallel.config.fixed.max-pool-size` | integer >= parallelism |
| `junit.jupiter.execution.parallel.config.fixed.saturate` | `true`/`false`, default `true`, fork-join only |
| `junit.jupiter.execution.parallel.config.custom.class` | fully qualified class name |
| `junit.jupiter.execution.parallel.config.executor-service` | `fork_join_pool` or `worker_thread_pool`. Introduced in 6.1 (see below) |

Executor history (JUnit tags read):

- `r6.0.0` has no `ParallelHierarchicalTestExecutorServiceFactory` and no `WorkerThreadPoolHierarchicalTestExecutorService`; the parallel executor is the fork-join one only (opened tree listing, [r6.0.0 tree](https://api.github.com/repos/junit-team/junit-framework/git/trees/r6.0.0?recursive=1)). Inferred: in 6.0 there is no `executor-service` key.
- `r6.1.0` release notes: "New parallel test executor implementation", "New `WorkerThreadPoolHierarchicalTestExecutorService` ... used for parallel test execution", and the new `junit.jupiter.execution.parallel.config.executor-service` key ([release-notes-6.1.0.adoc](https://raw.githubusercontent.com/junit-team/junit-framework/r6.1.0/documentation/modules/ROOT/partials/release-notes/release-notes-6.1.0.adoc), opened). In the `r6.1.0` factory the fallback is `orElse(ParallelExecutorServiceType.FORK_JOIN_POOL)`, so 6.1's default is fork-join (opened, [r6.1.0 factory](https://raw.githubusercontent.com/junit-team/junit-framework/r6.1.0/junit-platform-engine/src/main/java/org/junit/platform/engine/support/hierarchical/ParallelHierarchicalTestExecutorServiceFactory.java)).
- `main` has `EXECUTOR_SERVICE_DEFAULT = "worker_thread_pool"`, annotated `@since 6.2` (opened, [main factory](https://raw.githubusercontent.com/junit-team/junit-framework/main/junit-platform-engine/src/main/java/org/junit/platform/engine/support/hierarchical/ParallelHierarchicalTestExecutorServiceFactory.java)). So the default changes between 6.1 and 6.2.

Other version points (opened):

- `ResourceLocksProvider` and `ResourceLockTarget.CHILDREN` are `@since 5.12` ([ResourceLocksProvider.java](https://raw.githubusercontent.com/junit-team/junit-framework/main/junit-jupiter-api/src/main/java/org/junit/jupiter/api/parallel/ResourceLocksProvider.java), [ResourceLockTarget.java](https://raw.githubusercontent.com/junit-team/junit-framework/main/junit-jupiter-api/src/main/java/org/junit/jupiter/api/parallel/ResourceLockTarget.java)). `ResourceLockTarget` is `MAINTAINED` since `5.13.3`. `ExclusiveResourceCollector` and `ResourceLockAware` exist in `r5.13.0`.
- The `r5.13.0` release notes contain no parallel-execution entry beyond the resource-management store work. The `r6.0.0` release notes list "Setting an invalid value for ... `mode.default` or `mode.classes.default` ... now causes test discovery or execution to fail" as a breaking change ([release-notes-6.0.0.adoc](https://raw.githubusercontent.com/junit-team/junit-framework/r6.0.0/documentation/src/docs/asciidoc/release-notes/release-notes-6.0.0.adoc), opened). A typo in those keys now fails the build in 6.0.
- JUnit 6.0 raised the baseline to Java 17 (release notes, opened).

The user-guide meta-annotation section was not found in the guide's `main` source (`annotations.adoc` was read and has no section on meta-annotations). The docs.junit.org HTML pages were not reached (redirect and parse failure), so the repo `.adoc` sources were used instead.

**What it means for the harness:** the schedule the plan wants is achievable with the two mode keys. A `CHILDREN` or class-level lock does not make a class serial with respect to other classes that do not share the key. A gate that forbids `@ResourceLock` on a class with concurrent methods is not needed for correctness; the engine already forces them to `SAME_THREAD`. If the plan needs an `executor-service` setting, it is available only on 6.1 and later.

---

## 3. Awaitility defaults and `forever`

**Answer: the default timeout is 10 seconds, the default poll interval is 100 ms, and the default poll delay equals the poll interval for a fixed interval. `until(...)` without `atMost` does not wait forever. `forever()` and `atMost(Duration.FOREVER)` do.** All sources opened from the Awaitility `master` branch.

- Defaults: `DEFAULT_WAIT_CONSTRAINT = AtMostWaitConstraint.TEN_SECONDS.withMaxWaitTime(timeoutValue)` with `awaitility.defaultTimeout` read from the system property, default `TEN_SECONDS`; `DEFAULT_POLL_INTERVAL = new FixedPollInterval(pollIntervalValue)` with default `ONE_HUNDRED_MILLISECONDS`; `DEFAULT_POLL_DELAY` is `null` unless `awaitility.defaultPollDelay` is set ([Awaitility.java](https://raw.githubusercontent.com/awaitility/awaitility/master/awaitility/src/main/java/org/awaitility/Awaitility.java), opened, lines 133-142). `TEN_SECONDS` and `ONE_HUNDRED_MILLISECONDS` are in [Durations.java](https://raw.githubusercontent.com/awaitility/awaitility/master/awaitility/src/main/java/org/awaitility/Durations.java) (opened).
- Poll delay: when the user sets none, a fixed poll interval uses the interval as the delay; any other interval uses `Duration.ZERO` (`ConditionFactory.definePollDelay`, [ConditionFactory.java](https://raw.githubusercontent.com/awaitility/awaitility/master/awaitility/src/main/java/org/awaitility/core/ConditionFactory.java), opened).
- `forever()`: "Await forever until the condition is satisfied. Caution: You can block subsequent tests and the entire build can hang indefinitely, it's recommended to always use a timeout." It calls `atMost(AtMostWaitConstraint.FOREVER.getMaxWaitTime())` (ConditionFactory, opened). `AtMostWaitConstraint.FOREVER` is `ChronoUnit.FOREVER.getDuration()` (AtMostWaitConstraint.java, opened). `java.time.Duration` has no `FOREVER` constant, so the plan should not write `Duration.FOREVER`; the Awaitility constant is `AtMostWaitConstraint.FOREVER`.
- `until` without `atMost`: uses the default constraint, so it times out at the default (10 s) unless `awaitility.defaultTimeout` or `setDefaultTimeout` changed it (Awaitility.java, opened).

**Global defaults:** `Awaitility.setDefaultTimeout(...)`, `setDefaultPollInterval(...)`, `setDefaultPollDelay(...)` write `volatile static` fields, and `reset()` restores them (Awaitility.java, opened, lines 320-323, 460-510). The javadoc lists the same values as system properties in ISO-8601 form (`awaitility.defaultTimeout=PT10S`, etc.).

**Risk (inferred from the static fields):** a `setDefaultTimeout` call in one test class changes every later `await()` in that JVM, including those in concurrent classes. A `@BeforeAll` that sets it without a matching `@AfterAll reset()` leaks into other classes. A gate should either forbid `setDefault*` in test sources or require a `reset()` in an `@AfterAll`.

**What it means for the harness:** a gate can flag `await()` without `atMost` as a relaxed wait (the default 10 s is short for a real system and long for a unit test), and can flag `forever()` as a violation. Both are ArchUnit-checkable (section 8c).

---

## 4. `wiremock-spring-boot`: meta-annotation support and context keying

**Answer: yes to both.** `@EnableWireMock` can sit on a composed annotation, and the context customizer keys on the list of `@ConfigureWireMock` annotations, so classes with different server lists get different contexts. Source of `wiremock/wiremock-spring-boot` `main`, opened.

- `@EnableWireMock` is `@Inherited`, `@Target({TYPE})`, `@Retention(RUNTIME)`, `@Repeatable(EnableWireMocks.class)`, and it carries `@ExtendWith(WireMockSpringJunitExtension.class)` and `@ExtendWith(SpringExtension.class)` ([EnableWireMock.java](https://raw.githubusercontent.com/wiremock/wiremock-spring-boot/main/wiremock-spring-boot/src/main/java/org/wiremock/spring/EnableWireMock.java), opened). Boot's `SpringExtension` is therefore already implied by `@EnableWireMock`.
- `WireMockContextCustomizerFactory.createContextCustomizer` scans the test class with `AnnotationSupport.findRepeatableAnnotations(testClass, EnableWireMock.class)` and then the enclosing and superclass chain. The meta-present path is the same one the JUnit lookups use, so a composed `@IntegrationTest` carrying `@EnableWireMock` is found ([WireMockContextCustomizerFactory.java](https://raw.githubusercontent.com/wiremock/wiremock-spring-boot/main/wiremock-spring-boot/src/main/java/org/wiremock/spring/internal/WireMockContextCustomizerFactory.java), opened). Inferred: the composed form works the same way as the direct form.
- Keying: `WireMockContextCustomizer` holds `List<ConfigureWireMock>` and overrides `equals` as `Objects.equals(this.configuration, that.configuration)` and `hashCode` as `Objects.hash(this.configuration)` (WireMockContextCustomizer.java, opened, lines 68-92). Annotation `equals` compares every member, so two classes with different server lists or ports produce different customizers and different contexts. Order matters: the list is not sorted.
- Registration: `META-INF/spring.factories` registers `WireMockContextCustomizerFactory` as a `ContextCustomizerFactory` and `WireMockTestExecutionListener` as a `TestExecutionListener` (opened).
- Static ports: `WireMockContextCustomizer.customizeContext` calls `WireMockPortResolver.anyStaticPortWithDirtySpringContext` and, if true, logs "Will force dirty context because of static port" and calls `WireMockTestExecutionListener.markContextAsDirty()` (opened). A context with a static port is therefore evicted after its class. Under parallel execution this is the "no longer active" hazard the Spring parallel page describes (see the companion note, item 7).
- Each `ConfigureWireMock` default is `name = "wiremock"`, `port = 0` (random) (ConfigureWireMock.java, opened).

**What it means for the harness:** a composed `@IntegrationTest` that carries `@EnableWireMock` gets correct context sharing, provided every class that should share a context declares the same server list. The harness should not use a static port in the shared composed annotation, because it forces a dirty context after each class.

---

## 5. `OutputCapture` and parallel execution

**Answer: capture is global, not per thread.** `OutputCapture.push()` installs a `SystemCapture`, which calls `System.setOut(...)` and `System.setErr(...)`, so every thread writing to `System.out` during the test is captured. Boot does not document parallel safety for this. A `SYSTEM_OUT` lock protects only the tests that take it.

Evidence (Boot `main`, opened):

- `OutputCapture.push()` saves the ANSI state and calls `new SystemCapture(...)`. `SystemCapture`'s constructor wraps `System.out` and `System.err` in `PrintStreamCapture` and calls `System.setOut(this.out)` and `System.setErr(this.err)`. `release()` restores the parents ([OutputCapture.java](https://raw.githubusercontent.com/spring-projects/spring-boot/main/core/spring-boot-test/src/main/java/org/springframework/boot/test/system/OutputCapture.java), opened). The stack is a `Deque<SystemCapture>` on the instance, with no `ThreadLocal`.
- `OutputCaptureExtension` is a JUnit extension that registers an `OutputCapture` and a parameter resolver for `CapturedOutput` ([OutputCaptureExtension.java](https://raw.githubusercontent.com/spring-projects/spring-boot/main/core/spring-boot-test/src/main/java/org/springframework/boot/test/system/OutputCaptureExtension.java), opened). Neither file mentions threads or parallel execution, although the test `OutputCaptureTests` uses an executor (it tests stale reads while logging, not parallel tests).
- The Boot reference page for output capture says only that the extension "can be used to capture System.out and System.err output" and gives no parallel note ([test-utilities.adoc](https://raw.githubusercontent.com/spring-projects/spring-boot/main/documentation/spring-boot-docs/src/docs/antora/modules/reference/pages/testing/test-utilities.adoc), opened, 38 lines).
- JUnit's guide says capturing standard output "needs to be enabled separately" for parallel execution (parallel guide, opened). The `Resources.SYSTEM_OUT` constant is `java.lang.System.out` and is documented only as "Represents the standard output stream of the current process" ([Resources.java](https://raw.githubusercontent.com/junit-team/junit-framework/main/junit-jupiter-api/src/main/java/org/junit/jupiter/api/parallel/Resources.java), opened).

**Should a test hold the lock?** Yes, for the capture test, but it is not sufficient. A `@ResourceLock(Resources.SYSTEM_OUT)` serializes only tests that also declare that key. A concurrent test that prints without the key still writes into the captured stream. Options:

1. Put `@Isolated` on any class that uses `OutputCaptureExtension` (simplest and correct, since `@Isolated` runs the class with no other test concurrently).
2. Put `@ResourceLock(Resources.SYSTEM_OUT)` and `SYSTEM_ERR` on the capture class and on every class that prints. This needs a gate to find printing tests, which is hard.

**What it means for the harness:** a gate that requires `@Isolated` on classes that use `OutputCaptureExtension` is deterministic. A gate that only checks for the `SYSTEM_OUT` key is not enough.

---

## 6. Mockito `mockStatic` and `mockConstruction`: thread scope

**Answer: yes, both are thread-local.** Mockito's own javadoc says so for each variant, and the controller must be closed on the same test.

Evidence (opened, [Mockito.java](https://raw.githubusercontent.com/mockito/mockito/main/mockito-core/src/main/java/org/mockito/Mockito.java)):

- `mockStatic` family: "Creates a thread-local mock controller for all static methods of the given class or interface. The returned object's `MockedStatic#close()` method must be called upon completing the test or the mock will remain active on the current thread." (around line 2473). The spy variants say the same ("thread-local spy controller", around line 2675).
- `mockConstruction` family: "Creates a thread-local mock controller for all constructions of the given class" (around line 2831, with the same "must be called" wording).
- `mockSingleton` is described as thread-local too: "that instance only behaves as a mock on the current thread" (around line 1825).

**What it means for the harness:** `mockStatic` and `mockConstruction` must be opened and closed in the same test thread. Under JUnit concurrent methods, a static mock opened in one method thread is invisible to another thread; the Mockito javadoc does not state what happens to a static mock still open when its thread ends. A gate should require try-with-resources or `@AfterEach` close (ArchUnit can check for `MockedStatic.close` calls in the test class, inferred). Under the plan's `same_thread` method default this is safe, but a `CONCURRENT` method would not be.

---

## 7. `DefaultContextCache.logStatistics()`

**Answer: the line is emitted at DEBUG, with the text "Spring test ApplicationContext cache statistics: " followed by the cache's `toString()`, on every `loadContext` call (including cache hits), so it appears per test-instance preparation. It is neither once per context load nor once per class.**

Evidence (Spring Framework `main`, opened):

- `DefaultContextCache.logStatistics()`: `if (statsLogger.isDebugEnabled()) statsLogger.debug("Spring test ApplicationContext cache statistics: " + this);` ([DefaultContextCache.java](https://raw.githubusercontent.com/spring-projects/spring-framework/main/spring-test/src/main/java/org/springframework/test/context/cache/DefaultContextCache.java), line 433-437). The logger is `LogFactory.getLog(CONTEXT_CACHE_LOGGING_CATEGORY)`, and `CONTEXT_CACHE_LOGGING_CATEGORY = "org.springframework.test.context.cache"` ([ContextCache.java](https://raw.githubusercontent.com/spring-projects/spring-framework/main/spring-test/src/main/java/org/springframework/test/context/cache/ContextCache.java), opened, line 59).
- The only caller is `DefaultCacheAwareContextLoaderDelegate.loadContext`, which calls `this.contextCache.logStatistics()` in a `finally` after the `synchronized` block. Every return path runs the `finally`, including the cache-hit `return context` ([DefaultCacheAwareContextLoaderDelegate.java](https://raw.githubusercontent.com/spring-projects/spring-framework/main/spring-test/src/main/java/org/springframework/test/context/cache/DefaultCacheAwareContextLoaderDelegate.java), opened, lines 120-190).
- `DefaultTestContext.getApplicationContext()` calls `loadContext(mergedConfig)` on every call ([DefaultTestContext.java](https://raw.githubusercontent.com/spring-projects/spring-framework/main/spring-test/src/main/java/org/springframework/test/context/support/DefaultTestContext.java), opened, line 117).
- `DependencyInjectionTestExecutionListener.prepareTestInstance` injects dependencies, and `injectDependencies` calls `testContext.getApplicationContext()` (opened, lines 89-152). `TestContextManager.prepareTestInstance` is called per test instance ([TestContextManager.java](https://raw.githubusercontent.com/spring-projects/spring-framework/main/spring-test/src/main/java/org/springframework/test/context/TestContextManager.java), line 240). Under the default `PER_METHOD` lifecycle that means one line per test method, plus any other listener that asks for the context. Inferred from this call chain; the number of lines per class was not counted in a real run.
- The cache is a single `static final ContextCache defaultContextCache = new DefaultContextCache()` per JVM ([DefaultCacheAwareContextLoaderDelegate.java](https://raw.githubusercontent.com/spring-projects/spring-framework/main/spring-test/src/main/java/org/springframework/test/context/cache/DefaultCacheAwareContextLoaderDelegate.java), opened, line 65). Its hit and miss counts are `AtomicInteger`s that increase monotonically for the JVM's lifetime.
- The line's format comes from `ToStringCreator` and `DefaultToStringStyler`: `ClassShortName@identityHex[ field = value, field = value ...]`, fields separated by `,` and each field started by a space (opened, [ToStringCreator.java](https://raw.githubusercontent.com/spring-projects/spring-framework/main/spring-core/src/main/java/org/springframework/core/style/ToStringCreator.java) and [DefaultToStringStyler.java](https://raw.githubusercontent.com/spring-projects/spring-framework/main/spring-core/src/main/java/org/springframework/core/style/DefaultToStringStyler.java)). The fields are `size`, `maxSize`, `contextUsageCount`, `parentContextCount`, `hitCount`, `missCount`, `failureCount` (DefaultContextCache.java, `toString`, opened). So an example line is `Spring test ApplicationContext cache statistics: org.springframework...` with the class name shortened to `DefaultContextCache@<hex>[ size = 2, maxSize = 32, ..., missCount = 3, failureCount = 0]`. The exact spacing was derived from the styler code, not from a captured log (inferred).

**How a script reads `missCount` reliably:**

1. Enable the category at DEBUG: `logging.level.org.springframework.test.context.cache=DEBUG` in the test resources, or the equivalent for the logging backend in use. Without it, the line is never written, and the setting must reach the test JVM. Surefire forks a JVM per the default `forkCount`, so the setting must be in the test classpath, not the Maven JVM's command line.
2. Match `DefaultContextCache@([0-9a-f]+)\[.*missCount = (\d+)`.
3. Group by the identity hash (one hash per cache, since the cache is a static per JVM; each Surefire fork has its own).
4. Take the maximum `missCount` per group. Because the counter is monotonic, the largest value is the final count, even if lines from parallel classes interleave.
5. Verify on one real run before the gate trusts it: the counter is only as complete as the log lines that were printed.

**What it means for the harness:** the plan's "one line per class" assumption is wrong. A gate that counts lines would count test instances, not contexts. The gate must read `missCount` (the cache's own counter), not the number of lines.

---

## 8. ArchUnit 1.4: annotation rules, no-arg call detection, lambdas, field-typed `MockMvc`

Sources: ArchUnit `main` (the 1.4.x tags were not diffed). Opened: [JavaAnnotation.java](https://raw.githubusercontent.com/TNG/ArchUnit/main/archunit/src/main/java/com/tngtech/archunit/core/domain/JavaAnnotation.java), [JavaClass.java](https://raw.githubusercontent.com/TNG/ArchUnit/main/archunit/src/main/java/com/tngtech/archunit/core/domain/JavaClass.java), [CanBeAnnotated.java](https://raw.githubusercontent.com/TNG/ArchUnit/main/archunit/src/main/java/com/tngtech/archunit/core/domain/properties/CanBeAnnotated.java), [JavaAccess.java](https://raw.githubusercontent.com/TNG/ArchUnit/main/archunit/src/main/java/com/tngtech/archunit/core/domain/JavaAccess.java), [AccessTarget.java](https://raw.githubusercontent.com/TNG/ArchUnit/main/archunit/src/main/java/com/tngtech/archunit/core/domain/AccessTarget.java), [JavaCodeUnit.java](https://raw.githubusercontent.com/TNG/ArchUnit/main/archunit/src/main/java/com/tngtech/archunit/core/domain/JavaCodeUnit.java), and the importer test [ClassFileImporterLambdaDependenciesTest.java](https://raw.githubusercontent.com/TNG/ArchUnit/main/archunit/src/test/java/com/tngtech/archunit/core/importer/ClassFileImporterLambdaDependenciesTest.java).

**(a) Meta-annotation rule on `@ExtendWith(SpringExtension.class)`: yes.**

- `JavaClass.isMetaAnnotatedWith(DescribedPredicate<? super JavaAnnotation<?>>)` exists (JavaClass.java, opened, line 596).
- `CanBeAnnotated.Utils.isMetaAnnotatedWith` walks recursively: it tests the predicate on each annotation, then recurses into the annotation type's own annotations, with a visited set. It matches a direct `@ExtendWith(SpringExtension.class)` as well as a meta-annotated one (opened, lines 234-255). So the rule "class is annotated with, or meta-annotated with, `@ExtendWith` whose value includes `SpringExtension`" is one predicate.
- `JavaAnnotation.get("value")` returns `Class<?>[]` as `[JavaClass, ...]`, and `Optional<Object>` otherwise (JavaAnnotation.java, opened, lines 178-214 and 201).

Sketch (inferred, not compiled): `classes().that().areAnnotatedWith(...)` is not needed; use `JavaClass.isMetaAnnotatedWith(annotationOf(ExtendWith.class).and(value contains SpringExtension))`.

**(b) Detecting no-arg `Thread.sleep`, `CountDownLatch.await()`, `Future.get()`, `Thread.join()`, `CompletableFuture.join()`, Awaitility `forever()`: yes.**

- A `JavaMethodCall` is a `JavaCall<MethodCallTarget>`, and `MethodCallTarget` extends `CodeUnitCallTarget`, which extends `CodeUnitAccessTarget` (AccessTarget.java, opened, lines 344, 429, 571).
- `CodeUnitAccessTarget.getRawParameterTypes()` is public and returns the declared parameter types of the target (AccessTarget.java, opened, line 363). "No-arg" is `call.getTarget().getRawParameterTypes().isEmpty()`. Timed overloads such as `Thread.join(long)`, `CountDownLatch.await(long, TimeUnit)` and `Future.get(long, TimeUnit)` are then distinct.
- Caveat (inferred from javac behaviour): a call's target owner is the static type of the receiver as written in the source. `Future<?> f; f.get()` has owner `Future`; `CompletableFuture<?> f; f.get()` has owner `CompletableFuture`. A rule keyed on the interface misses calls made through a concrete type, so the rule should match the owner's supertypes (`callMethod` with a supertype predicate).
- Awaitility `forever()`: the call is on `ConditionFactory` (returned by `await()`), with no parameters. Matchable by owner name and method name.

**(c) Lambda bodies: yes, attributed to the enclosing method.**

- The importer test `imports_method_call_from_lambda_without_parameter` asserts that the call from `() -> target.target()` is "from" the enclosing `call` method: `assertThatCall(call).isFrom("call").isTo(Target.class, "target")` (opened). The test `does_not_add_synthetic_lambda_methods_to_classes` asserts that the class's members contain no `lambda$...` methods (opened, lines 445-464).
- `JavaAccess.isDeclaredInLambda()` reports whether the access sits inside a lambda (JavaAccess.java, opened, lines 43-49 and 96). The origin is the enclosing `JavaCodeUnit`, so a rule can find the test method directly and also see that the call is from a lambda.
- Consequence for the harness: a rule that bans `CompletableFuture.join()` in test methods will also see calls inside lambdas passed to `assertThatCode`, `await().until(...)`, etc., attributed to the test method. That is the intended behaviour for a gate.

**(d) Calls on a field of type `MockMvc` built with `MockMvcBuilders.standaloneSetup`: yes.**

- ArchUnit reads bytecode, not data flow. A call `mockMvc.perform(...)` on a field declared `MockMvc` is a call with owner `MockMvc` from the test method, whatever built the object. The construction call `MockMvcBuilders.standaloneSetup(...)` is also a visible call from the constructor or field initializer (inferred from the bytecode model: constructors are code units).
- A rule can therefore say "test classes must not call `MockMvc.perform` unless ...", but it cannot tell that a particular `MockMvc` instance is standalone. Use the construction call (`standaloneSetup`) as the signal.

**What it means for the harness:** all four ArchUnit shapes the plan needs are expressible with the public API. The one caution is (b): match on owner supertypes, not only the declared interface. The `@ExtendWith` rule should be written as a meta-annotation predicate, not a direct-annotation rule, or it will miss composed `@IntegrationTest`s.

---

## 9. Spring Boot 4.1 `@WebMvcTest` with Spring Security

Sources: Boot `main`. Test slice `.imports` files are opened from `module/spring-boot-security-test` and the oauth2 modules; the slices appendix is in `documentation/spring-boot-docs/src/docs/antora/modules/appendix/pages/test-auto-configuration/slices.adoc` (opened, but its table is generated and was not in the fetched text).

**Included security configuration (opened):**

- `module/spring-boot-security-test/src/main/resources/META-INF/spring/org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc.imports` lists `SecurityAutoConfiguration`, `UserDetailsServiceAutoConfiguration`, `SecurityFilterAutoConfiguration`, `ServletWebSecurityAutoConfiguration` and `SecurityMockMvcAutoConfiguration` ([imports](https://raw.githubusercontent.com/spring-projects/spring-boot/main/module/spring-boot-security-test/src/main/resources/META-INF/spring/org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc.imports)).
- `module/spring-boot-security-test/src/main/resources/META-INF/spring/org.springframework.boot.webmvc.test.autoconfigure.WebMvcTest.includes` lists `org.springframework.security.config.annotation.web.WebSecurityConfigurer`, `...WebSecurityCustomizer` and `org.springframework.security.web.SecurityFilterChain` as types the slice scans ([includes](https://raw.githubusercontent.com/spring-projects/spring-boot/main/module/spring-boot-security-test/src/main/resources/META-INF/spring/org.springframework.boot.webmvc.test.autoconfigure.WebMvcTest.includes)).
- The OAuth2 modules add their own `WebMvcTest.imports`: `spring-boot-security-oauth2-client` adds `OAuth2ClientAutoConfiguration` and `OAuth2ClientWebSecurityAutoConfiguration`; `spring-boot-security-oauth2-resource-server` adds `OAuth2ResourceServerAutoConfiguration` and `OAuth2ResourceServerWebSecurityAutoConfiguration`; `spring-boot-security-saml2` adds `Saml2RelyingPartyAutoConfiguration` (opened, the three module `.imports` files).

**Scanning and the `@Bean` gap (opened):**

- Boot's slice filter matches scanned classes by type, `isTypeOrAnnotated` over the default and component includes (`AnnotationCustomizableTypeExcludeFilter.java`, opened, lines 58-83). A `@Configuration` class is matched only if it is itself one of the included types.
- The Boot reference says that with Spring Security on the classpath `@WebMvcTest` "will also scan WebSecurityConfigurer beans", and recommends Spring Security's test support instead of disabling security ([spring-boot-applications.adoc](https://raw.githubusercontent.com/spring-projects/spring-boot/main/documentation/spring-boot-docs/src/docs/antora/modules/reference/pages/testing/spring-boot-applications.adoc), opened, around line 380).
- The how-to says: "For a `@WebMvcTest` ... you might expect to have the `SecurityFilterChain` ... However, `MyConfiguration` is not picked up by @WebMvcTest's component scanning filter because it doesn't match any of the types specified by the filter. You can include the configuration explicitly by annotating the test class with `@Import(MyConfiguration.class)`" ([howto testing.adoc](https://raw.githubusercontent.com/spring-projects/spring-boot/main/documentation/spring-boot-docs/src/docs/antora/modules/how-to/pages/testing.adoc), opened). The how-to recommends splitting the security configuration into its own class so that only it is imported.

**How a test imports the app's `SecurityFilterChain`:** annotate the test with `@Import(SecurityConfig.class)`, where `SecurityConfig` is the `@Configuration` that declares the `SecurityFilterChain` bean. This also pulls in whatever else that class declares, so keep security config in its own class.

**OAuth2 login in a slice (opened, Boot and Spring Security `main`):**

- `OAuth2ClientConfigurations.ClientRegistrationRepositoryConfiguration` is conditional on `@ConditionalOnOAuth2ClientRegistrationProperties`, so without `spring.security.oauth2.client.registration.*` properties no `ClientRegistrationRepository` bean is created (OAuth2ClientConfigurations.java, opened, line 31-36).
- Spring Security's `OAuth2ClientConfigurerUtils.getClientRegistrationRepositoryBean` calls `ApplicationContext.getBean(ClientRegistrationRepository.class)` and does not return null (opened, [OAuth2ClientConfigurerUtils.java](https://raw.githubusercontent.com/spring-projects/spring-security/main/config/src/main/java/org/springframework/security/config/annotation/web/configurers/oauth2/client/OAuth2ClientConfigurerUtils.java), lines 46-59). So a filter chain that calls `oauth2Login()` fails at context start with no such bean, unless the test provides a `ClientRegistrationRepository` (for example `@MockitoBean`) or the registration properties.
- `OAuth2ResourceServerAutoConfiguration` is conditional on `BearerTokenAuthenticationToken` on the classpath, and its decoders are conditional on their properties (opened, line 25-27). A resource-server chain without an issuer or JWK set property is a configuration choice the test must supply (inferred).

**`@WithMockUser`:** the annotation is in `org.springframework.security:spring-security-test`. `spring-boot-starter-security-test` declares it as `api` (opened, [starter build.gradle](https://raw.githubusercontent.com/spring-projects/spring-boot/main/starter/spring-boot-starter-security-test/build.gradle) and [module build.gradle](https://raw.githubusercontent.com/spring-projects/spring-boot/main/module/spring-boot-security-test/build.gradle)). A test needs that artifact on the test classpath; the starter provides it. The how-to section on "Testing With Spring Security" points to Spring Security's reference for the annotation (opened, howto testing.adoc).

**What it means for the harness:** the security gate has to be a template, not a rule. The template imports the app's `SecurityConfig` explicitly, supplies a `ClientRegistrationRepository` mock when the chain uses `oauth2Login`, and adds `spring-boot-starter-security-test` for `@WithMockUser`. An ArchUnit gate can check that a `@WebMvcTest` class with a security chain imports the configuration, since that is observable from annotations (inferred).

---

## 10. Spring Modulith 2.x: `@ApplicationModuleTest` and `Scenario`

Sources: Spring Modulith `main` (the 2.x release line was not diffed). Opened: [ApplicationModuleTest.java](https://raw.githubusercontent.com/spring-projects/spring-modulith/main/spring-modulith-test/src/main/java/org/springframework/modulith/test/ApplicationModuleTest.java), [ModuleContextCustomizerFactory.java](https://raw.githubusercontent.com/spring-projects/spring-modulith/main/spring-modulith-test/src/main/java/org/springframework/modulith/test/ModuleContextCustomizerFactory.java), [ModuleTestExecution.java](https://raw.githubusercontent.com/spring-projects/spring-modulith/main/spring-modulith-test/src/main/java/org/springframework/modulith/test/ModuleTestExecution.java), [Scenario.java](https://raw.githubusercontent.com/spring-projects/spring-modulith/main/spring-modulith-test/src/main/java/org/springframework/modulith/test/Scenario.java), [ScenarioCustomizer.java](https://raw.githubusercontent.com/spring-projects/spring-modulith/main/spring-modulith-test/src/main/java/org/springframework/modulith/test/ScenarioCustomizer.java).

**Context per module and mode (opened):**

- `@ApplicationModuleTest` is `@Target(TYPE)`, `@Inherited`, meta-annotated with `@ModuleSlicing` and `@SpringBootTest`. Its `value` and `mode` default to `BootstrapMode.STANDALONE`; `BootstrapMode` has `STANDALONE`, `DIRECT_DEPENDENCIES` and `ALL_DEPENDENCIES` (ApplicationModuleTest.java, opened, lines 40-52 and 99-130).
- `ModuleContextCustomizerFactory` adds a `ContextCustomizer` for any test class with `@ModuleSlicing` (found with `TestContextAnnotationUtils.findAnnotationDescriptor`), and the customizer registers the `ModuleTestExecution` as a singleton (ModuleContextCustomizerFactory.java, opened).
- The customizer's `equals` and `hashCode` are over `ModuleTestExecution`, and `ModuleTestExecution` `equals` is over its `Key`, a record of `(moduleBasePackage, annotation)` (opened, ModuleTestExecution.java line 329 and 263-273). So two test classes for the same module with the same `@ApplicationModuleTest` mode share one context. A different module, or a different mode, gets a different context. The usual `@SpringBootTest` key still applies on top (inferred: `@ApplicationModuleTest` is meta-annotated with `@SpringBootTest`).

**Scenario waits (opened, Scenario.java):**

- `andWaitForStateChange(Supplier, Predicate)` and `andWaitForEventOfType(Class)` both go through `Awaitility.await()` with the scenario's `customizer` applied: `customizer.apply(Awaitility.await()).until(supplier, condition)` (around line 420 and line 444). The event variant uses an `EventResult` whose `awaitAbsenceInternal` and wait paths use the same pattern.
- The default is the Awaitility default: no `atMost` is set, so the 10 s from section 3 applies (inferred from the absence of an explicit timeout).
- `When.andWaitAtMost(Duration)` sets `atMost` for one scenario (Scenario.java, opened, lines 295-299).
- `ScenarioCustomizer` is a JUnit `InvocationInterceptor` that supplies a default customizer for all `Scenario` instances in a test method (ScenarioCustomizer.java, opened). `EnableScenarios` exists in the same package for registration (listed in the tree, not opened).
- `Scenario.setDefaultCustomizer(...)` is package-private, so a public change of the default goes through `ScenarioCustomizer`.

**What it means for the harness:** event-driven outcomes can be asserted with `andWaitAtMost` on each scenario or a shared `ScenarioCustomizer`. The module-level context is cached per module and mode, so a gate that counts contexts for modulith tests should count per `(module, mode)`, not per class.

---

## 11. Build tools: Surefire, Gradle, and configuration precedence

### (a) Maven Surefire 3.5, two executions, tags

- Surefire's JUnit Platform provider maps `groups` to an include `TagFilter` and `excludedGroups` to an exclude `TagFilter` for tagged tests. JUnit 4 categories are handled separately (JUnitPlatformProvider.java, [source](https://raw.githubusercontent.com/apache/maven-surefire/master/surefire-providers/surefire-junit-platform/src/main/java/org/apache/maven/surefire/junitplatform/JUnitPlatformProvider.java), opened, lines 508-533).
- Surefire's `configurationParameters` property is merged into the provider's configuration parameters and passed to the launcher with `request().configurationParameters(...)` (same file, opened, lines 108, 145-146, 455-457). These are explicit parameters for the launcher, which is the highest-precedence source (section 11c).
- The Surefire JUnit Platform page shows `<groups>acceptance | !feature-a</groups>` and `<excludedGroups>integration, regression</excludedGroups>`, and the `<configurationParameters>` block with `junit.jupiter.execution.parallel.enabled = true` (page fetched, opened through a summary, [junit-platform.html](https://maven.apache.org/surefire/maven-surefire-plugin/examples/junit-platform.html)). The page does not describe multiple executions.
- Two `<execution>` blocks with different `<configurationParameters>` and `<groups>` are a standard Maven configuration; each execution is its own provider run, and Surefire forks per execution by default (inferred; the Maven plugin mechanics were not opened). Failsafe uses the same JUnit Platform provider (inferred).
- Override detail (inferred from section 11c): `junit-platform.properties` is on the test classpath and applies to both executions unless overridden. A second execution that needs parallel off must set `junit.jupiter.execution.parallel.enabled = false` explicitly, because an explicit parameter beats the file.

### (b) Gradle 9: second `Test` task, tags, and system properties

- `useJUnitPlatform { includeTags 'fast'; excludeTags 'slow' }` is the documented syntax ([java_testing.html](https://docs.gradle.org/current/userguide/java_testing.html), opened through a summary).
- The Gradle page says to "Create a separate `Test` task for each type of test instead", which supports two `Test` tasks with different tag filters (opened, summary; the page does not show the two-task example).
- Gradle's documentation does not say how JUnit configuration parameters are passed. Inferred: `systemProperty 'junit.jupiter.execution.parallel.enabled', 'true'` in a `Test` task sets a JVM system property in the test worker, so it is a "system property" in the precedence list below. Gradle has no separate configuration-parameter API in the page read. Gradle's own source was not reached.

### (c) Precedence

From the launcher code (opened, [LauncherConfigurationParameters.java](https://raw.githubusercontent.com/junit-team/junit-framework/main/junit-platform-launcher/src/main/java/org/junit/platform/launcher/core/LauncherConfigurationParameters.java), lines 79-86 and 136-155) and the request builder (opened, [LauncherDiscoveryRequestBuilder.java](https://raw.githubusercontent.com/junit-team/junit-framework/main/junit-platform-launcher/src/main/java/org/junit/platform/launcher/core/LauncherDiscoveryRequestBuilder.java), lines 222-411):

1. Explicit parameters set on the request (`configurationParameter`/`configurationParameters`). This is what Surefire's `<configurationParameters>` produces.
2. Configuration resources given with `configurationParametersResources`.
3. The parent configuration parameters, if set (for example a suite).
4. System properties (`System.getProperty`), when implicit providers are enabled.
5. The first `junit-platform.properties` found on the classpath, when implicit providers are enabled.

The first provider that has a value wins (`findFirst`). So: an explicit Surefire parameter beats a `-D` system property, which beats `junit-platform.properties`. The request javadoc says the same for explicit versus parent parameters.

**What it means for the harness:** the plan can set the default in `junit-platform.properties` (layer 5), and give each Surefire execution or Gradle task an explicit or system-property override that wins. Do not rely on a `-D` flag on the Maven command line, because it sets the Maven JVM's properties, not the forked test JVM's (inferred; the forked-JVM behaviour follows from Surefire passing only its own configured properties).

---

## 12. Additional items

### (a) `spring.test.context.cache.pause` under concurrent classes

- The Spring parallel page names the two causes of an "ApplicationContext is no longer active" failure: `@DirtiesContext` and eviction from the `ContextCache` in a different thread ([parallel-test-execution.adoc](https://raw.githubusercontent.com/spring-projects/spring-framework/main/framework-docs/modules/ROOT/pages/testing/testcontext-framework/parallel-test-execution.adoc), opened). The companion note (item 7) already cites this.
- `ContextCache`'s javadoc and `ContextCacheUtils.retrievePauseMode()` define the pause modes (`always`, `on_context_switch`, `never`) (ContextCache.java, opened, lines 27-94; companion note item 4).
- **Not answered:** no document read says whether `on_context_switch` can pause a context that another concurrently running class is about to use. The pause logic is in `DefaultContextCache` and its tests were not read. Treat as open (see "Still open").

### (b) JUnit `@ResourceLock` and Spring's `SpringExtension`

- Spring's parallel page does not mention `@ResourceLock` or `@Isolated` (opened, 46 lines). Spring's guidance names `@DirtiesContext`, `@MockitoBean`, `@MockitoSpyBean`, `@MockBean`, `@SpyBean` and `@TestMethodOrder`.
- JUnit's guide says the lock is "acquired before any `@BeforeEach` methods are executed and released after all `@AfterEach` methods have been executed" (parallel guide, opened). Spring's `SpringExtension` injects dependencies in `@BeforeEach`-equivalent callbacks (`prepareTestInstance` and `beforeTestMethod`, companion note and [DependencyInjectionTestExecutionListener.java](https://raw.githubusercontent.com/spring-projects/spring-framework/main/spring-test/src/main/java/org/springframework/test/context/support/DependencyInjectionTestExecutionListener.java), opened). So the context load and injection of a locked method happen inside the lock. This is an inference from the two documented orderings, not a documented interaction.

---

## What this means for the plan

- **Lock annotations on composed annotations:** the plan's `@IntegrationTest` with `@ResourceLock` is sound (section 1). Use `@ResourceLock` only where a real shared key exists. Do not add a gate that forces locks on every Spring test; the engine already serializes what is declared.
- **Parallel mode:** the schedule is achieved with `mode.default=same_thread` and `mode.classes.default=concurrent`. Check that the `executor-service` key is used only on JUnit 6.1 or later. For 6.0 the parallel executor is fork-join only.
- **Awaitility gate:** flag `forever()` and `await()` without `atMost` (defaults to 10 s); flag `setDefaultTimeout` in test sources unless paired with `reset()` in `@AfterAll`.
- **WireMock:** a composed `@IntegrationTest` carrying `@EnableWireMock` shares contexts correctly; avoid a static port in the shared annotation.
- **Output capture:** require `@Isolated` on classes using `OutputCaptureExtension`, rather than checking for a `SYSTEM_OUT` key.
- **Mockito:** require `mockStatic` and `mockConstruction` to be closed in the same test (try-with-resources or `@AfterEach`).
- **Context statistics:** read `missCount` from the `DefaultContextCache` log line, grouped by cache identity, taking the maximum. Do not count lines.
- **ArchUnit gates:** the four rule shapes in section 8 are expressible. Match owner supertypes for call rules, and use meta-annotation predicates for the `@ExtendWith` rule.
- **`@WebMvcTest` template:** import the app's security configuration explicitly, supply a `ClientRegistrationRepository` when `oauth2Login` is used, and include `spring-boot-starter-security-test`.
- **Modulith:** count contexts per module and mode; set `andWaitAtMost` or a `ScenarioCustomizer` for event waits.
- **Config precedence:** put defaults in `junit-platform.properties`; override per Surefire execution with `<configurationParameters>` (explicit, wins), and per Gradle task with `systemProperty`.

---

## Still open

- Gradle's own handling of JUnit configuration parameters: the Gradle source (`JUnitPlatformTestClassProcessor` and related) was not reached. Section 11b is inferred from the precedence list.
- Maven Surefire multiple executions and Failsafe: the Maven plugin source and the Failsafe provider were not opened; section 11a is inferred.
- Whether `spring.test.context.cache.pause=on_context_switch` can pause a context that a concurrent class is about to use: needs a read of `DefaultContextCache`'s pause code and a concurrent repro.
- Whether a `mockStatic` left open at thread exit leaks to other threads: Mockito's javadoc covers thread scope only; the `DetachedThreadLocal` path was not read.
- Exact context-count behaviour of the Modulith `Key` under `DIRECT_DEPENDENCIES` and `ALL_DEPENDENCIES`: the key was read, but how `ModuleSlicing`'s mode changes the set of beans and whether two modes ever share a context was not checked.
- The `oauth2Login` failure mode in a slice: the code path was read (`getBean` in `OAuth2ClientConfigurerUtils`) but no test run confirmed the exact startup error.
- ArchUnit 1.4.x versus `main`: lambda attribution, `isMetaAnnotatedWith` and `getRawParameterTypes` were read on `main`; the 1.4 behaviour was not diffed.
- JUnit user guide HTML (`docs.junit.org`): not reached; the repo `.adoc` sources were used instead.
- Spring Boot 4.1 and Spring Framework 7.0 tags: all Spring sources were read on `main`; the 4.1.x and 7.0.x tags were not diffed for the `DefaultContextCache` log call, `WebMvcTest.includes`, or the security `.imports` files.
- WireMock `wiremock-spring-boot` 4.x tag: read on `main`; not diffed against the 4.x release.
- Log line exact spacing: derived from `ToStringCreator`/`DefaultToStringStyler` code, not from a captured log. Verify once on a real run before a gate parses it.

## Settled by running (plan Task 0, 2026-12-13)

On a copy of `tests/harness-sample/project` with Boot 4.1.1, ArchUnit 1.5.1 and Spring Modulith 2.1.3: Maven 3.9.11 on JDK 25, and Gradle 9.8.2 (`gradle:9.8.2-jdk25` image) with the same dependencies.

- **Versions** (`mvn dependency:tree`): `spring-boot-starter-test` brings `org.awaitility:awaitility:4.3.0`, `org.junit.jupiter:junit-jupiter:6.0.3`, `org.springframework:spring-test:7.0.9`. `spring-boot-starter-data-jpa-test`, `spring-boot-starter-data-jdbc-test`, `spring-boot-starter-jdbc-test` and `spring-boot-resttestclient` resolve at 4.1.1. JUnit 6.0.3 has no `executor-service` key; spring-test 7.0.9 predates the executor-leak fix (#37406, 7.0.10).
- **Meta-annotations** (an ArchUnit test printing `isMetaAnnotatedWith`): `@SpringBootTest`, `@WebMvcTest`, `@DataJdbcTest` and `@ApplicationModuleTest` classes are all meta-annotated with `BootstrapWith`; only `@SpringBootTest` and `@ApplicationModuleTest` with `SpringBootTest`.
- **Call predicate:** a `DescribedPredicate<JavaMethodCall>` passed straight to `callMethodWhere` compiles on 1.5.1 and reports untimed `get()` through a `Future<?>` and a `CompletableFuture<?>` variable, inside a lambda (attributed to the enclosing method) and in a private helper; `get(1, SECONDS)` passes.
- **Composed `@ResourceLock`** (`@ResourceLock("spring-context")` on a composed annotation, `parallel.enabled=true`, `mode.default=same_thread`, `mode.classes.default=concurrent`): two locked 300 ms classes never overlapped, on Maven and on Gradle; a plain class ran while a locked class was loading its context. Gradle's launcher reads `junit-platform.properties` (classes ran on `ForkJoinPool-1-worker-N` threads). Settles the Gradle line above for the classpath file.
- **Context pausing under the lock:** with a `ContextPausedEvent` listener in each context, a pause happened only when the next locked class needed a different context, and on that class's own worker thread; a locked class following one on the same context paused nothing. Settles the `on_context_switch` line above for the locked case.
- **Composed `@MockitoBean(types = Clock.class)`:** on two `@SpringBootTest` classes through one composed annotation, `@Autowired Clock` is a mock in both, the same instance (one context), and a stubbing in one test is gone in the next test and in the other class.
- **Cache statistics line**, as logged (`LOGGING_LEVEL_ORG_SPRINGFRAMEWORK_TEST_CONTEXT_CACHE=DEBUG`): `Spring test ApplicationContext cache statistics: [DefaultContextCache@3dadba20 size = 3, maxSize = 32, contextUsageCount = 1, parentContextCount = 0, hitCount = 86, missCount = 3, failureCount = 0]`. The bracket comes before `DefaultContextCache`. One line per lookup: 89 lines for 3 contexts. On Gradle the lines are only in each `build/test-results/test/TEST-*.xml` `<system-out>`, attributed to the class running on that thread; the highest `missCount` across the files was 3. Fixtures: `tests/scripts/fixtures/context-cache.log`, `tests/scripts/fixtures/context-cache-gradle/`.
- **Suite-level failure:** an `AutoCloseable` in the root `ExtensionContext` store that throws on close fails the build on both tools (Surefire reports it under "JUnit Jupiter", Gradle as a failed test).

- `@Sql` on a class and on its composed annotation (plan Task 6a Step 0, 2026-12-13): both are found, the class's own first: `[/sql/products.sql, /sql/reset.sql]`, with or without `@SqlMergeMode(MERGE)` on the annotation (`TestContextAnnotationUtils.getMergedRepeatableAnnotations`, spring-test 7.0.9). A reset on the shared annotation therefore runs before each class and after each test, never before each test.
