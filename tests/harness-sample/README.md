# Harness sample

A small Spring Boot 4.1.1 project with two modules (`catalog`, marked `@NullMarked`, and `orders`), each with an `@ApplicationModuleTest`. `check.sh` copies it to a temporary folder, applies `spring-boot-team-harness`, and checks that:

- `verify` passes on the clean project;
- NullAway fails on a `return null` (in both modules, or with `marked` only in `catalog`);
- `CodeRulesTests` fails on `System.out`, and each of its other recent rules fails on a mistake planted for it (one build for all of them); `ConfigurationKeysTests` on a misspelt key and on a stand-in placeholder default outside a local profile, `ModuleBoundariesTests` on use of another module's internal package and on an allowed dependency nothing uses (but not on one used only through a constant), `BuildSetupTests` on two `@Scheduled` jobs on Boot's one scheduler thread (but not with a pool above 1, virtual threads and no `fixedDelay` job, the project's own `TaskScheduler` bean, or a `@Scheduled` in a comment), and Spotless on unformatted code.
- the rules learnt from a real codebase's fix history each fail on their planted mistake in one build (a `@RequestBody` and a `@ConfigurationProperties` with constraints that never run, a record whose generated `toString` prints an API key, an `AtomicInteger` and a `volatile boolean` in a `@Service`, a mutable static, a bare `@Transactional` beside two `DataSource` beans, a `@Scheduled` job without `@SchedulerLock` while ShedLock is on the classpath, no `await-termination`, and constraints with no validator), a `@Transactional` that names its manager passes, a `jakarta.transaction.Transactional` beside two `DataSource` beans is reported with Spring's annotation as the fix, the same code with each mistake fixed passes `CodeRulesTests`, `BuildSetupTests` and `ConfigurationKeysTests` together with healthy code the rules must not touch (a `@Value` field, a field set in the constructor, a `boolean passwordExpired`, a job that takes the lock in the method), and a `@Scheduled` job passes when Spring Integration is on the classpath but no lock bean is declared;
- each `DesignRulesTests` rule fails on its planted mistake in one build (a `@Service` built with `new`, mail sent inside `@Transactional`, an `@Async @EventListener`, a checked exception, an `Optional` field and parameter, `Executors.newFixedThreadPool`, a method and a bean constructor with 8 parameters, a `model` record that depends on a `service` type, a `repository` class that depends on a controller, a controller on `JdbcClient`, and a fake S3 client used from two modules), each on the intended class, while two entities in a `persistence` package that refer to each other, an `@Async` listener on `ApplicationReadyEvent` and a `newVirtualThreadPerTaskExecutor` fan-out pass; and `ModuleBoundariesTests` fails on an `OPEN` module with a controller that depends on a closed module, two layer-named interfaces, a `::*` allowance, three interfaces of one module and a module that publishes all 12 of its types, while an `OPEN` module of one record and a dependent that lists two interfaces pass;
- the hygiene rules each fail on their planted mistake in one build (a test method that sleeps, a `@Mock` of its own module's service, `@Timed` on a controller method and on a `@KafkaListener`, and a service that only passes calls on), while a polling helper that sleeps, a `@Mock` of another module's service, `@Timed` on a component method, a pass-through that implements an interface and a service that does its own work pass;
- `UnusedCodeTests` lets through a setter only a test calls, and `BuildSetupTests` a test-only HTTP client starter unless main code builds a client with it;
- `ConfigurationKeysTests` fails on Actuator endpoints exposed on the public port, `LogLeakCheck` on a logged email address, and `CodeRulesTests` on `printStackTrace` and a hand-built OpenTelemetry bean;
- `HandledFailureFilter` logs sync and async handled failures on a real server, and its test fails on a filter that skips async dispatches;
- `assess.py`, run on a commit with a test that sleeps, a `System.out` and a `TODO`, reports all three in the `orders` module from a worktree, and leaves the checkout, its uncommitted change and its worktrees as they were, and its `--check` passes the sleep item once the test waits without sleeping and fails it when the test is deleted instead;
- rerunning `apply_harness.py` changes nothing;
- on a copy that formats with Spring Java Format, the harness adds no Spotless and `verify` passes;
- the Stop hook, on a real build, blocks a class that calls its own `@Async` method and lets the fixed code through;
- on code that broke the rules before the harness, `baseline.py` marks and records it (including a module-boundary violation in `modulith_store`), `verify` passes, a recorded boundary violation moved down a line still passes, a new violation of either kind still fails, and the integrity check refuses a pull request that adds to the freeze record or to `modulith_store`.

```bash
tests/harness-sample/check.sh all      # or: marked
```

`check-gradle.sh` does the same on a Gradle build of the sample, in Groovy or Kotlin DSL: the build applies `gradle/harness.gradle` and passes clean; NullAway, `CodeRulesTests`, `ConfigurationKeysTests`, `ModuleBoundariesTests`, `BuildSetupTests` (reading the Gradle build's declared dependencies), `LogLeakCheck` and Spotless each fail on their planted mistake; a rerun changes nothing; the Stop hook formats only the session's files, blocks a self-invoked `@Async` method and lets the fix through; `baseline.py` records legacy code and new violations still fail; the integrity check refuses a change to `gradle/harness.gradle`; and the `move-code` skill's OpenRewrite init script previews a move.

```bash
tests/harness-sample/check-gradle.sh groovy      # or: kotlin
```

It needs JDK 25, Gradle 9 and Python 3; on Windows, run `tests/harness-sample/check-gradle-in-docker.sh groovy`.

`check.sh` needs JDK 21.0.8 or later, Maven and Python 3, on Linux or macOS. On Windows, run `tests/harness-sample/check-in-docker.sh all` from Git Bash instead; it runs the same check in a Linux container. CI runs it on JDK 21 and 25 in both NullAway modes (`.github/workflows/harness-build.yml`).
