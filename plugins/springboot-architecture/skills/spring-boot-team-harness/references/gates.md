# Hooks and gates in detail

`SKILL.md` summarises each piece in one line. Read the section here when a team asks how a piece behaves, or when one blocks something it shouldn't.

## `.claude/hooks/verify-on-stop.sh`

SessionStart and Stop hook, for Claude Code and Codex. It records the code each session starts from. When a turn ends and the session has changed the code under `src` or `pom.xml`, committed or not, it formats the code and runs the gates that need no Docker (compile with NullAway, `CodeRulesTests`, `ConfigurationKeysTests`, `BuildSetupTests`, the module and ArchUnit tests, and the team's own `*ArchRuleTests`). It blocks the turn only on errors in files the session changed, so the agent fixes its own mistakes and never code it didn't touch; when the build fails only elsewhere, it tells the user the change couldn't be fully verified. A formatting failure blocks too. It skips code that already passed, and gives up after one failed retry on the same code. In a session with no recorded starting point, such as one that began before the hooks were installed, it tells the user the turn wasn't checked instead of passing it silently. A session that changes no code costs nothing; a check takes 25 to 75 s.

## `.claude/hooks/guard.sh`

PreToolUse hook, for Claude Code and Codex (which edits files with `apply_patch`; the hook reads each file the patch updates, deletes or moves to). Refuses `git push --force`, `git reset --hard`, `git clean -f`, edits to a Flyway migration that is already on the main branch, edits to the ArchUnit freeze record or `modulith_store`, any edit or shell write to a module's `package-info.java`, since telling a widening edit from a harmless one would take parsing Java (creating one for a new module passes), and edits to the rule tests (`CodeRulesTests`, `ConfigurationKeysTests`, `BuildSetupTests`, `ModuleBoundariesTests`, `LogLeakCheck`, the team's own `*ArchRuleTests`, and a project's own `ArchUnitTests` and `ModularityTests`). A developer changes a rule by hand. It also refuses Bash commands that write to those files and the Maven flags that record violations as accepted (`allowStoreCreation=true`, `freeze.refreeze=true`, `modulith.store.record=true`), and gate runs that skip checks: `verify` or `install` with `-DskipTests`, `-Dmaven.test.skip`, `-Djacoco.skip` or `-Denforcer.skip`, and Gradle `build` or `check` with `-x test`. Packaging without tests, as `./mvnw package -DskipTests`, passes. It is advisory, not a boundary: a command it doesn't recognise gets through, so `harness-integrity.yml` backs it up in CI.

## `scripts/report.py`

Both hooks append one line per run to `.git/harness/events.jsonl`, capped at 2000 lines. A line holds no paths, commands or file contents. `report.py` summarises that file.

## `ModuleBoundariesTests`

Spring Modulith's checks: no use of another module's internal types, no cycles, no dependency that a module's `allowedDependencies` leave out. It also fails on what `verify()` lets through: a published class whose public constructor takes an internal type, and an `allowedDependencies` entry no code uses (the guard hook stops an agent widening the list, but an unused entry is already open to it). An entry used only through a compile-time constant counts as used: javac copies the value in, but still names the constant's class in the class file.

It also fails on the ways around the boundary check. Spring Modulith's reference says `OPEN` is for code moving to the recommended layout and otherwise "hints at sub-optimal modularization": it switches the internal-type check off for the whole module. So an `OPEN` module must be a shared kernel (Evans, ch. 14): it may hold no controller, repository, `@Entity` or `@Scheduled` job, and may not depend on a closed module. A named interface may not be named after a layer (`service`, `dto`, `model`, `repository`, `internal`, `impl`, `config`, ...): that publishes the module's structure, not a capability. `allowedDependencies` may not use `::*` or `::**`, which admit every future interface without review. A module may list at most two interfaces of one other module (its top-level package and one named interface, or two named ones); more is the module open in all but name. And a module of 12 or more top-level types may publish at most two thirds of them (Ousterhout, *A Philosophy of Software Design*, ch. 4: a deep module hides more than it shows); smaller modules are left alone, since a module of a few records is all API by nature. Published means every type in the module's base package plus its named interfaces, which is what Spring Modulith lets other modules use; a flat module with no subpackages publishes all of its types, and the fix is to move the rest below `internal`. Each is keyed in `modulith_store` by module and name, so `baseline.py` records the ones that exist today.

An `@ApplicationModuleTest` checks the module's boundaries again when it starts, without the record, so on an existing codebase set `verifyAutomatically = false` on module tests and leave the boundaries to this test.

Violations listed in `src/test/resources/modulith_store` are tolerated. Each is keyed by what it is, not by line: a cycle by its modules, so another call along a recorded cycle passes while a new cycle fails; a disallowed dependency by its two modules; an internal-type access by caller and callee. A fixed violation drops out of this violation record when the test runs. Only `baseline.py` adds to it.

IntelliJ IDEA Ultimate's Spring Modulith plugin flags internal-type access and disallowed dependencies in the editor, but not cycles and not the violation record, so recorded violations still show red there. Declaring `allowedDependencies` on each module gives developers the editor warning before the build fails.

## `CodeRulesTests`

ArchUnit rules for mistakes that compile and pass most tests:

- a class calling its own `@Transactional`, `@Async`, `@Cacheable` or `@Retryable` method (the proxy is skipped). A call into a `@Transactional` method that would only have joined the caller's transaction passes: the caller is `@Transactional`, and the callee sets nothing but a joining propagation and `readOnly`, and isn't a writer called from a read-only transaction
- controllers that start transactions, use repositories (Spring Data, `@Repository` classes, or an interface one of them implements), or take or return JPA entities
- `@Retryable` or `@ConcurrencyLimit` with nothing switching them on
- `@ManyToMany` fields that aren't a `Set` (with a `List`, removing one element rewrites every join row)
- `@ManyToOne` and `@OneToOne` without `fetch = LAZY`
- enum columns stored by position
- a `@Transactional` method calling an HTTP client, an HTTP interface or an AWS SDK client, directly or through the project's own classes (it holds a database connection for the whole call); likewise a call in a lambda of a method that opens a `TransactionTemplate`, unless the lambda sits above the template's first `execute` call, where the callback can't be
- `RestClient.create()`, `WebClient.create()`, `new RestTemplate()`, or the static `builder()` in a class that sets no request factory (no timeouts)
- proxy annotations on private, final or static methods
- `@Async` or `@Scheduled` with nothing switching them on
- services that throw `ResponseStatusException`, use the servlet API or return `ResponseEntity`
- `@ExceptionHandler` methods outside a `@ControllerAdvice` or `@RestControllerAdvice` class (a handler in a controller maps every exception of its type to one status, bypassing the app's own mapping)
- `Clock.systemUTC()`, `Clock.systemDefaultZone()`, `Clock.system(..)` or a no-argument `now()` on the `java.time` types outside `@Configuration` classes (inject a `Clock` bean, so a test can set the time)
- `@Deprecated` code outside controllers (update the callers and delete it)
- `@Autowired` fields, `System.out`, Jackson 2 (Boot 4 ignores it), Spring's deprecated nullness annotations
- a `@Component` with several constructors, none `@Autowired` (or `@Inject`) and none without parameters: Spring can't choose, so the context fails to start while a test that builds the class with `new` passes. `@ConfigurationProperties` classes are left out
- JUnit 4 tests (never run) and `@Disabled` tests
- `Thread.sleep` or `TimeUnit.sleep` called in a test method (deslop-please's `time-in-test`): the test guesses how long the work takes. A helper that polls a condition with a deadline passes, since it waits for the thing itself
- a Mockito `@Mock` field whose type is a `@Service` of the test's own module (the first package under the base package): the test splits the module in pieces and misses how they call each other. Clients, gateways, repositories, event publishers and other modules' services stay mockable, and a slice test's `@MockitoBean` isn't checked
- `@Timed` on a controller or one of its methods, on a `@KafkaListener`, `@RabbitListener`, `@JmsListener` or `@SqsListener` method, or a `Timer` built or started in a controller: Boot, the load balancer and the broker already measure these (rule 1 in `observability.md`)
- a `@RequestBody` or `@RequestPart` whose type declares `jakarta.validation` constraints, without `@Valid` on the parameter (the constraints never run)
- a `@ConfigurationProperties` class that declares constraints without `@Validated` (Boot binds the bad value and starts)
- a record whose generated `toString` prints a component named like a credential (`password`, `secret`, `apiKey`, `token`, `jwt`, `authorization`, ...), matched on whole camelCase words and skipping primitives, so `passwordExpired` and `tokenCount` pass; a hand-written `toString` passes
- a counter (`AtomicInteger`, `LongAdder`, ...) or a mutable primitive or boxed field in a singleton bean: with two instances each has its own, so limits double, flags go stale and counts reset on deploy. Left out: `@Configuration` classes, beans that implement `Lifecycle`, scoped beans, `@ConfigurationProperties`, `@Value` fields and fields set only in constructors (configuration, not state), and fields the project marks with its own `@PerInstance` annotation (any annotation of that simple name with `CLASS` or `RUNTIME` retention; a `SOURCE` one isn't in the class file), which is the sanctioned way to keep per-instance state on purpose, and which `REVIEW.md` tells reviewers to question
- a static field that can be reassigned (a `static final` mutable collection isn't visible from the field's type, so it isn't caught)
- `@Transactional` without `transactionManager` when main code declares more than one `DataSource` bean and neither exactly one nor a `@Primary` `TransactionManager`; `jakarta.transaction.Transactional` can't name one, so it is reported with the Spring annotation as the fix
- a `@Scheduled` method without `@SchedulerLock` that doesn't itself call into ShedLock or a `LockRegistry`, when the project declares a `LockProvider` or `LockRegistry` bean (other than the in-JVM `DefaultLockRegistry`) or `@EnableSchedulerLock`: the team chose to run jobs on one instance at a time, and this job doesn't. The classes alone on the classpath don't count, since Spring Integration ships `LockRegistry` to every project that uses it

Each failure message says how to fix it. It uses the project's ArchUnit or Taikai, and adds ArchUnit only when neither is declared. It and `UnusedCodeTests` leave out classes generated into `target/generated-sources` or `build/generated`, such as OpenAPI models and MapStruct mappers.

## `DesignRulesTests`

Structure rules from the design books, on the compiled classes. Each `because` names its source:

- a class outside `@Configuration` (and without `@Bean` methods) that builds a `@Component`-stereotyped class with `new`: the bean has no proxy, so `@Transactional`, `@Async` and `@Cacheable` do nothing, and it gets none of its dependencies (Feathers, *Working Effectively with Legacy Code*: construction is the seam)
- a `@Transactional` method that sends through `KafkaOperations`, `AmqpTemplate`, `JmsOperations`, `SqsOperations`, `SnsOperations` or `MailSender`: a dual write (Kleppmann, *Designing Data-Intensive Applications*, ch. 11). Publish an event and deliver it with `@ApplicationModuleListener` and Spring Modulith's event publication registry, which stores the event with the commit and retries, or write an outbox row; `@TransactionalEventListener` alone sends after the commit at most once
- a method that is `@Async` and `@EventListener` for one of the project's own event types, without `@TransactionalEventListener`: it runs before the publisher commits. Spring's lifecycle events aren't checked, since they are never published in a transaction; `fallbackExecution = true` keeps a listener firing for events published outside one
- a project exception that extends `Exception` but not `RuntimeException` (Bloch, *Effective Java*, Item 71)
- a field or parameter of type `Optional` (Item 55)
- `new Thread(..)`, `Thread.ofVirtual()`, `Executors.new*` except `newVirtualThreadPerTaskExecutor`, `ForkJoinPool.commonPool()` or a one-argument `CompletableFuture.supplyAsync` outside `@Configuration` (Item 80; Nygard, *Release It!*: bulkheads): inject Boot's `TaskExecutor`
- more than 7 parameters on a method, or more than 7 constructor parameters on a bean (McConnell, *Code Complete*, 7.5; Fowler, Long Parameter List; Clean Code, SRP). Records, entities, `@ConfigurationProperties`, `@Bean` methods and non-bean constructors are exempt
- a type in a `domain` or `model` package, or an `@Entity`, that depends on `controller`, `web`, `service`, `repository`, `infrastructure`, `config`, `client`, `gateway` or `adapter` packages, on a Spring bean, or on Spring web, http, servlet, security, transaction, scheduling, cache or JDBC types (Martin, *Clean Architecture*: the Dependency Rule; Evans, *Domain-Driven Design*, ch. 4). Layer names are matched below the base package, so a base package such as `com.acme.gateway` names no layer; a dependency between two domain types passes, so entities in a `persistence` package may refer to each other; JPA, Jackson and logging are allowed on purpose
- a `repository`, `persistence`, `service` or `application` package that depends on a `controller`, `web` or `rest` package
- a controller that depends on `JdbcClient`, `JdbcTemplate`, `NamedParameterJdbcTemplate`, `JdbcAggregateOperations`, `MongoOperations`, `EntityManager` or `DataSource`: the Spring Data case is in `CodeRulesTests`; this closes the rest
- a bean whose every public method reads one of its fields, calls one method on it, and does nothing else (Ousterhout, *A Philosophy of Software Design*, ch. 7: pass-through methods). A bean that implements an interface, carries an annotation beyond its stereotype (`@Transactional`, `@Validated`, ...), has an annotated method (an entry point) or is a controller passes
- a vendor SDK service package (`software.amazon.awssdk.services.s3`, `com.google.cloud.storage`, `com.azure.storage`, `com.stripe`, `com.twilio`, ...) used from more than one top-level package, `@Configuration` classes aside (Cockburn, Ports and Adapters; Evans, Anticorruption Layer). The service package, not the SDK root: S3 in one module and SQS in another is sound, and the packages every client shares (`com.azure.core`, `com.azure.identity`, STS) don't count

Error Prone already fails `equals` without `hashCode`, so that rule isn't repeated here.

## `.github/workflows/harness-integrity.yml`, `.github/harness/check-protected.sh`

Fails a pull request that:

- adds entries to the ArchUnit freeze record or `modulith_store`
- widens a module's rules in `package-info.java` (adds to or removes `allowedDependencies`, lists an entry that isn't a quoted module name, such as a constant, or changes the module's type; dropping entries passes)
- changes `archunit.properties`, or changes or deletes an existing rule test, including a team-written `*ArchRuleTests` or `*PropertyTests`
- changes or deletes a migration on the base branch
- changes the hooks or this check, unregisters a harness hook or narrows its matcher in `.claude/settings.json` or `.codex/hooks.json`
- changes the harness's plugin block in the pom (NullAway, Spotless) or `gradle/harness.gradle`, or stops a Gradle build file applying that script
- removes a line from `.mvn/jvm.config`
- changes or deletes the verify workflow the harness added
- stops `LogLeakCheck` running by unregistering it or turning off extension autodetection
- adds `@NullUnmarked` to Java code: NullAway skips the marked method or class from then on. `baseline.py` marks today's failing methods when the harness is adopted, in a pull request that needs the label anyway for the records it writes

whichever tool made the change. Removing fixed violations from the record and adding new migrations or rule tests pass, and so do other edits to those two JUnit files, which aren't checked at all in a project without `LogLeakCheck`. It runs the base branch's copy of the script, so a pull request can't weaken it. A maintainer accepts an intended change, such as a harness update, with the `harness-rule-change` label; the files are still listed for the reviewer. Make it a required status check and put `.github/` and the rule tests under CODEOWNERS. Added for every project, also when CI already runs Maven.
