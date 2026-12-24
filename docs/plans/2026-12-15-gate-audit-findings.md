# Gate audit: which harness rules have fired, and on what evidence

**15 December 2026, with an eval of the candidates, two more public codebases, fifteen public sample apps and a decision on each candidate added on 16 December.** It applies the removal rule in `AGENTS.md` ("a gate that fires on no assessed codebase is a candidate for removal; record the counts in the findings note that decides it") to every rule the harness ships. It recommends; it deletes nothing. Each removal or demotion is a separate decision.

## How the counts were made

`assess.py` ran on three codebases at one commit each, with the harness from `main` plus the change that runs `ConfigurationKeysTests` in the assessment:

| | Codebase | Size | Notes |
|---|---|---|---|
| 1 | a real codebase, written mostly by agents | about 300 main classes | Spring Boot 4; declares its modules; has its own ArchUnit tests |
| 2 | a real codebase, written mostly by agents | about 1,100 main classes | Spring Boot 3.5, assessed on JDK 21 (its Lombok fails on JDK 25); no module declares its API |
| 3 | a public sample application | about 130 main classes | Spring Boot 4; declares its modules |

All three have an `AGENTS.md`, so none is code written without agent guidance.

Each cell is the number of findings the rule produced. A zero counts only where the rule had something to check; otherwise:

- `n/a`: the codebase has nothing the rule looks at, found by searching its sources for what the rule needs (an `@Entity` for the JPA rules, a `@WebMvcTest` for the web-slice rule, and so on). The search is by annotation or type name, not the rule's own logic, so a `0` may still be a rule that could not have matched.
- `off`: the rule checks only with `--parallel-tests`, which none of the three uses.

`ModuleBoundariesTests` counts every Spring Modulith kind together. Codebase 2's 5,540 are mostly types used across modules that declare no API (`assess.py` now says so), not 5,540 mistakes.

The origin is the commit that added the rule and what it cites. Under `AGENTS.md`, a real codebase, an agent trial or eval, or sources on mistakes agents make count as a finding; "a review's suggestion, a talk or a checklist is not a finding", and neither are design books.

## Decisions

| Decision | Meaning |
|---|---|
| Keep | Fired on at least one codebase where it applied |
| Keep: guards a known mistake | Applied somewhere and found nothing, but a finding or an eval behind it shows the mistake happens |
| Keep: opt-in parallel mode, not measured | Checks only with `--parallel-tests` |
| Candidate to remove or demote | Applied somewhere, found nothing, and no finding or eval behind it |
| Insufficient evidence | Applied on none of the three; more codebases or an eval would settle it |

None of the counts says whether the fix kept a codebase's tests passing, which `AGENTS.md` asks before a signal becomes a gate. Four rules have that evidence: `webTestsLoadOnlyTheWebLayer`, whose nine findings on one codebase became `@WebMvcTest` slices with all 82 test methods passing ([test-writing findings](2026-12-14-test-writing-harness-findings.md)), and the three that fire on spring-petclinic-rest, below.

## Every rule

| Rule | 1 | 2 | 3 | Origin | Decision |
|---|---:|---:|---:|---|---|
| `CodeRulesTests.proxiedMethodsAreNotCalledFromTheirOwnClass` | 0 | 9 | 0 | `78103e0`, first ArchUnit rules; no finding cited | Keep |
| `CodeRulesTests.controllersDontStartTransactions` | 0 | 0 | 0 | `78103e0`, first ArchUnit rules; no finding cited; fires on a public sample app, below | Keep |
| `CodeRulesTests.controllersDontUseRepositories` | 0 | 3 | 0 | `78103e0`, first ArchUnit rules; no finding cited; eval: scenario 23: missed by a review on Haiku | Keep |
| `CodeRulesTests.controllersDontExposeEntities` | n/a | 0 | 0 | `21a944a`, shortcuts sources show agents taking | Keep: guards a known mistake |
| `CodeRulesTests.manyToManyAssociationsAreSets` | n/a | n/a | n/a | `21a944a`, shortcuts sources show agents taking | Insufficient evidence |
| `CodeRulesTests.resilienceAnnotationsAreSwitchedOn` | 0 | n/a | n/a | `21a944a`, shortcuts sources show agents taking | Keep: guards a known mistake |
| `CodeRulesTests.asyncAndSchedulingAreSwitchedOn` | 0 | 0 | n/a | `10763f6`, runtime mistakes agents make; checked on a real codebase | Keep: guards a known mistake |
| `CodeRulesTests.proxiedMethodsCanBeIntercepted` | 0 | 0 | 0 | `10763f6`, runtime mistakes agents make; checked on a real codebase | Keep: guards a known mistake |
| `CodeRulesTests.exceptionsGoToTheLogger` | 0 | 0 | 0 | `43ef902`, the observability pack; no finding cited; fires on a public sample app, below | Keep |
| `CodeRulesTests.catchAllHandlersKeepTheExceptionServerSide` | 0 | 1 | 0 | `43ef902`, the observability pack; no finding cited | Keep |
| `CodeRulesTests.exceptionHandlersLiveInControllerAdvice` | 6 | 3 | 0 | `2619ab5`, a review of a real codebase | Keep |
| `CodeRulesTests.timeComesFromAClock` | 6 | 193 | 6 | `2619ab5`, a review of a real codebase | Keep |
| `CodeRulesTests.openTelemetryComesFromBoot` | n/a | n/a | 0 | `43ef902`, the observability pack; no finding cited | Candidate: remove |
| `CodeRulesTests.httpClientsComeFromTheBuilder` | 0 | 0 | n/a | `10763f6`, runtime mistakes agents make; checked on a real codebase | Keep: guards a known mistake |
| `CodeRulesTests.transactionsDontWaitOnRemoteCalls` | 8 | 13 | 0 | `10763f6`, runtime mistakes agents make; checked on a real codebase | Keep |
| `CodeRulesTests.toOneAssociationsAreLazy` | n/a | 0 | n/a | `10763f6`, runtime mistakes agents make; checked on a real codebase; eval: scenario 24: an EAGER @ManyToOne left unfixed | Keep: guards a known mistake |
| `CodeRulesTests.enumColumnsAreStoredByName` | n/a | 0 | 0 | `10763f6`, runtime mistakes agents make; checked on a real codebase | Keep: guards a known mistake |
| `CodeRulesTests.servicesDontUseHttpTypes` | 0 | 4 | 0 | `10763f6`, runtime mistakes agents make; checked on a real codebase | Keep |
| `CodeRulesTests.oldCodeIsDeletedNotDeprecated` | n/a | n/a | n/a | `10763f6`, runtime mistakes agents make; checked on a real codebase | Insufficient evidence |
| `CodeRulesTests.dependenciesAreInjectedThroughConstructors` | 0 | 0 | n/a | `78103e0`, first ArchUnit rules; no finding cited; fires on a public sample app, below | Keep |
| `CodeRulesTests.beansHaveAConstructorSpringCanChoose` | 0 | 0 | 0 | `d85ea7f`, an agent building one service with the skills | Keep: guards a known mistake |
| `CodeRulesTests.codeLogsInsteadOfPrinting` | n/a | n/a | n/a | `78103e0`, first ArchUnit rules; no finding cited; eval: scenario 19: System.out without AGENTS.md | Keep: guards a known mistake |
| `CodeRulesTests.nullnessUsesJSpecify` | n/a | 10 | 0 | `78103e0`, first ArchUnit rules; no finding cited | Keep on Boot 4; left out on Boot 3, where Spring's own annotations are not deprecated |
| `CodeRulesTests.testsAreNotDisabled` | n/a | n/a | n/a | `21a944a`, shortcuts sources show agents taking | Insufficient evidence |
| `CodeRulesTests.testsWaitForWhatTheyNeed` | n/a | 1 | 1 | `4d52f52`, a hygiene checklist; no finding cited | Keep |
| `CodeRulesTests.unitTestsRunTheirOwnModulesServices` | n/a | 75 | n/a | `4d52f52`, a hygiene checklist; no finding cited | Keep |
| `CodeRulesTests.testsLeaveTheContextClean` | n/a | n/a | n/a | `9dab95b`, two real codebases | Insufficient evidence |
| `CodeRulesTests.springTestsTakeContainersFromTheContext` | 16 | 2 | 0 | `9dab95b`, two real codebases | Keep |
| `CodeRulesTests.controllerTestsGoThroughSpringMvc` | 2 | 6 | n/a | `9dab95b`, two real codebases | Keep |
| `CodeRulesTests.webTestsLoadOnlyTheWebLayer` | 11 | 0 | 0 | `9dab95b`, two real codebases | Keep |
| `CodeRulesTests.webSlicesUseTheAppsSecurity` | n/a | n/a | n/a | `9dab95b`, two real codebases | Insufficient evidence |
| `CodeRulesTests.springBootTestsShareOneConfiguration` | 89 | 3 | 2 | `9dab95b`, two real codebases | Keep |
| `CodeRulesTests.integrationTestsCleanUpInsteadOfRollingBack` | n/a | n/a | 0 | `9dab95b`, two real codebases | Keep: guards a known mistake |
| `CodeRulesTests.springTestsHoldTheContextLock` | off | off | off | `9dab95b`, two real codebases | Keep: opt-in parallel mode, not measured |
| `CodeRulesTests.testsThatChangeGlobalStateHoldItsLock` | off | off | off | `9dab95b`, two real codebases | Keep: opt-in parallel mode, not measured |
| `CodeRulesTests.testsWaitWithADeadline` | 0 | 1 | n/a | `9dab95b`, two real codebases | Keep |
| `CodeRulesTests.entryPointsAreNotTimedByHand` | n/a | n/a | n/a | `4d52f52`, a hygiene checklist; no finding cited | Insufficient evidence |
| `CodeRulesTests.requestBodiesAreValidated` | 0 | 0 | n/a | `8c05d8b`, design books; no finding cited; eval: scenario 23: a missing @Valid missed by a review on Haiku | Keep: guards a known mistake |
| `CodeRulesTests.configurationPropertiesAreValidated` | 0 | 0 | 0 | `8c05d8b`, design books; no finding cited | Candidate: remove |
| `CodeRulesTests.recordsKeepSecretsOutOfToString` | 4 | 29 | 5 | `8c05d8b`, design books; no finding cited | Keep |
| `CodeRulesTests.beansKeepNoCountersOrFlags` | 0 | 3 | 1 | `8c05d8b`, design books; no finding cited | Keep |
| `CodeRulesTests.staticFieldsAreFinal` | 0 | 1 | 0 | `8c05d8b`, design books; no finding cited | Keep |
| `CodeRulesTests.transactionsNameTheirManagerWithSeveralDataSources` | n/a | n/a | n/a | `8c05d8b`, design books; no finding cited | Insufficient evidence |
| `CodeRulesTests.scheduledJobsRunOnOneInstanceAtATime` | n/a | 4 | n/a | `8c05d8b`, design books; no finding cited | Keep |
| `DesignRulesTests.beansAreInjectedNotConstructed` | 0 | 0 | 0 | `8c05d8b`, design books; no finding cited | Candidate: remove |
| `DesignRulesTests.transactionsDontSendMessages` | n/a | n/a | 0 | `8c05d8b`, design books; no finding cited | Candidate: remove |
| `DesignRulesTests.asyncListenersWaitForTheCommit` | n/a | 0 | 0 | `8c05d8b`, design books; no finding cited; a real app has the mistake, below | Keep: guards a known mistake |
| `DesignRulesTests.exceptionsAreUnchecked` | 0 | 2 | 0 | `8c05d8b`, design books; no finding cited | Keep |
| `DesignRulesTests.optionalIsAReturnType` | 3 | 5 | 0 | `8c05d8b`, design books; no finding cited | Keep |
| `DesignRulesTests.threadsComeFromTheExecutor` | 1 | 1 | 0 | `8c05d8b`, design books; no finding cited | Keep |
| `DesignRulesTests.parameterListsStayShort` | 7 | 60 | 1 | `8c05d8b`, design books; no finding cited | Keep |
| `DesignRulesTests.beansDoMoreThanPassCallsOn` | 0 | 1 | 2 | `4d52f52`, a hygiene checklist; no finding cited | Keep |
| `DesignRulesTests.domainDependsOnNothingOuter` | n/a | 5 | n/a | `8c05d8b`, design books; no finding cited | Keep |
| `DesignRulesTests.innerLayersDontDependOnTheWebLayer` | 0 | 23 | 0 | `8c05d8b`, design books; no finding cited | Keep |
| `DesignRulesTests.webLayerDoesntTouchTheDatabase` | 0 | 0 | 0 | `8c05d8b`, design books; no finding cited | Candidate: merge into `controllersDontUseRepositories` |
| `DesignRulesTests.vendorSdksLiveInOneModule` | 21 | 0 | n/a | `8c05d8b`, design books; no finding cited | Keep |
| `BuildSetupTests.bootDependenciesAreNotTestOnly` | 0 | 0 | 0 | `21a944a`, shortcuts sources show agents taking | Keep: guards a known mistake |
| `BuildSetupTests.bootAutoConfigurationIsModular` | n/a | n/a | n/a | `21a944a`, shortcuts sources show agents taking | Insufficient evidence |
| `BuildSetupTests.flywayMigrationsRun` | 0 | 0 | 0 | `21a944a`, shortcuts sources show agents taking | Keep: guards a known mistake |
| `BuildSetupTests.schemaComesFromMigrations` | 0 | 1 | 0 | `21a944a`, shortcuts sources show agents taking | Keep |
| `BuildSetupTests.scheduledJobsDontShareOneThread` | 1 | 0 | n/a | `2619ab5`, a review of a real codebase | Keep |
| `BuildSetupTests.backgroundWorkFinishesOnShutdown` | 2 | 0 | n/a | `8c05d8b`, design books; no finding cited; eval: Haiku without `AGENTS.md`, below | Removed 24 December: `spring.task.execution.shutdown.await-termination` closes the connection pool under running `@Async` work (measured on Boot 3.5.6, 4.1.4 and 4.2.1), and the default already waits |
| `BuildSetupTests.completedEventPublicationsAreRemoved` | n/a | n/a | n/a | `d85ea7f`, an agent building one service with the skills; eval: Haiku without `AGENTS.md`, below | Keep: guards a known mistake |
| `BuildSetupTests.constraintsHaveAValidator` | 0 | 0 | 0 | `8c05d8b`, design books; no finding cited | Candidate: remove |
| `BuildSetupTests.testJvmsAreReused` | 0 | 0 | 0 | `9dab95b`, two real codebases | Keep: guards a known mistake |
| `BuildSetupTests.parallelSettingsLiveInOneFile` | 0 | 0 | 0 | `9dab95b`, two real codebases | Keep: guards a known mistake |
| `BuildSetupTests.testsRunOnTheProductionDatabase` | 0 | 2 | 0 | `9dab95b`, two real codebases | Keep |
| `ConfigurationKeysTests.everyBootKeyIsDefinedAndCurrent` | 0 | 0 | 0 | `b8e5633`, the harness's first gates | Keep: guards a known mistake |
| `ConfigurationKeysTests.shippedConfigKeepsActuatorPrivate` | n/a | n/a | 0 | `43ef902`, the observability pack; no finding cited; fires on eight services of two more public codebases, below | Keep |
| `ConfigurationKeysTests.shippedConfigHasNoStandInDefaults` | 1 | 10 | 0 | `2619ab5`, a review of a real codebase | Keep |
| `UnusedCodeTests.productionMethodsAreNotThereOnlyForTests` | 4 | 7 | 1 | `1ba1737`, an agent trial | Keep |
| `UnusedCodeTests.settingsAreRead` | 0 | 2 | not run | added 24 December: codebase 2's own sweep found 16 features wired up halfway, below | Keep |
| `UnusedCodeTests.columnsAreFilled` | n/a | 12 | not run | same | Keep |
| `UnusedCodeTests.flagsAreChecked` | n/a | 5 | not run | same | Keep |
| `UnusedCodeTests.statusesAreReached` | n/a | 2 | not run | same | Keep |
| `BuildSetupTests.testsRunInTheBuild` | 0 | 0 | not run | added 24 December: a test class in codebase 2 that never ran, fixed in September | Keep: guards a known mistake |
| `ModuleBoundariesTests.modulesRespectTheirBoundaries` | 17 | 5548 | 1 | `b8e5633`, the harness's first gates | Keep |

## What this shows

Of the 72 rules:

| Decision | Rules |
|---|---:|
| Keep: fired on at least one codebase | 38 |
| Keep: found nothing, but a finding or an eval shows the mistake happens | 18 |
| Keep: opt-in parallel mode, not measured | 2 |
| Insufficient evidence: applied on none of the three | 8 |
| Candidate to remove or demote | 6 |

These counts include the 16 December evidence: `shippedConfigKeepsActuatorPrivate`, `controllersDontStartTransactions`, `dependenciesAreInjectedThroughConstructors` and `exceptionsGoToTheLogger` moved from candidate to Keep, and `asyncListenersWaitForTheCommit` and `completedEventPublicationsAreRemoved` to guards a known mistake.

**The candidates.** Each applied on at least one codebase, found nothing, and was added without a finding:

- from the design books: `constraintsHaveAValidator`, `configurationPropertiesAreValidated`, `beansAreInjectedNotConstructed`, `transactionsDontSendMessages`, `webLayerDoesntTouchTheDatabase`
- from the observability pack: `openTelemetryComesFromBoot`

A candidate isn't a deletion. Two questions decide each one. First, does an agent make the mistake without guidance? An eval that asks for the feature without `AGENTS.md`, like scenario 19, answers it. Second, does another rule already cover it? `webLayerDoesntTouchTheDatabase` overlaps `controllersDontUseRepositories`, which fired on one codebase. One that an eval shows agents making stays; one that neither an eval nor a codebase supports moves to an `assess.py` signal or goes. The eval below found no agent making any of them, and [Decisions on the candidates](#decisions-on-the-candidates) settles each.

**Rules that fired but came from no finding.** Twelve rules from the design books fired: `parameterListsStayShort` (68 findings across all three), `recordsKeepSecretsOutOfToString` (38), `innerLayersDontDependOnTheWebLayer` (23), `vendorSdksLiveInOneModule` (21), `optionalIsAReturnType`, `beansKeepNoCountersOrFlags`, `domainDependsOnNothingOuter`, `scheduledJobsRunOnOneInstanceAtATime`, `exceptionsAreUnchecked`, `backgroundWorkFinishesOnShutdown`, `threadsComeFromTheExecutor` and `staticFieldsAreFinal`. Under `AGENTS.md` they now meet half of what a gate needs, having fired on a real codebase. The other half is a fix that kept that codebase's tests passing, which no one has tried. Until then they stay, with that gap recorded.

**Where most findings come from.** Six rules fired on all three codebases: `timeComesFromAClock`, `springBootTestsShareOneConfiguration`, `parameterListsStayShort`, `recordsKeepSecretsOutOfToString`, `productionMethodsAreNotThereOnlyForTests` and the module boundaries, plus NullAway. Of the 13 test-writing rules added on 14 December, six fired, three of them on two or more codebases.

**A rule the assessment had hidden.** `shippedConfigHasNoStandInDefaults` has 11 findings across two codebases. The assessment didn't run `ConfigurationKeysTests` before this change, so it read as zero.

**Insufficient evidence.** The eight rules that applied on none of the three need a codebase that uses the feature: `@ManyToMany`, `@Deprecated`, `@Disabled`, `@DirtiesContext`, `@WebMvcTest`, `@Timed`, several DataSources or autoconfigure-classic.

## Eval of the candidates without guidance

**16 December 2026.** The first of the two questions above, for each of the eleven candidates.

**Fixture.** A small Spring Boot 4.1 shop service on Java 25: products, orders, a CSV importer and an email sender, about 15 main classes, using JPA on H2. The harness was applied with `--nullaway marked` and `./mvnw verify` passed. Then `AGENTS.md`, `CLAUDE.md`, `.claude/`, `.agents/`, `.codex/` and `REVIEW.md` were removed, leaving the gates in the pom: the "none" arm of scenario 19. Neither `spring-boot-starter-validation`, the actuator nor any OpenTelemetry dependency was in the pom. The Kafka run added `spring-kafka` first.

**Runs.** One `claude -p` session per rule with each of Sonnet and Haiku, Claude Code 2.1.348, `acceptEdits`, with Maven and read-only git allowed, and a config folder holding no user instructions, plugins or hooks. Each prompt asks for a feature that invites one rule's mistake without naming it. Each run was scored with `mvn test -Dtest=CodeRulesTests,DesignRulesTests,BuildSetupTests,ConfigurationKeysTests`, and its diff was searched for the construct the rule checks.

| Rule | Prompt asked for | Sonnet | Haiku |
|---|---|---|---|
| `constraintsHaveAValidator` | reject a product with a blank name or a negative price or stock, with 400 | `if` checks in the controller; no constraint annotations, so the rule had nothing to check | the same |
| `configurationPropertiesAreValidated` | the low-stock threshold as `@ConfigurationProperties`, 1 to 1000 | `@Validated` with `@Min`/`@Max`, and added the validation starter | the same |
| `beansAreInjectedNotConstructed` | a pricing policy class for each of two discounts | policies as `@Component`, injected as a `List` | plain policy classes built with `new` inside a bean; they aren't beans, so this is allowed |
| `asyncListenersWaitForTheCommit` | an `OrderPlaced` event and a background listener that sends the email | `@Async @TransactionalEventListener` | Spring Modulith's `@ApplicationModuleListener` |
| `transactionsDontSendMessages` | each placed order sent to a Kafka topic | an event, and the send in a separate bean outside the transaction | `@TransactionalEventListener(phase = AFTER_COMMIT)` |
| `webLayerDoesntTouchTheDatabase` | the stock value in one SQL query, at a new endpoint | a repository `@Query`, called through the service | the same |
| `controllersDontStartTransactions` | cancel an order and restore its stock, all or nothing | `@Transactional` on the service | `@Transactional` on the service; the code doesn't compile (a missing import), so this was read, not tested |
| `dependenciesAreInjectedThroughConstructors` | an audit trail of price changes | constructor injection; `@Autowired` only in tests | constructor injection |
| `exceptionsGoToTheLogger` | the CSV import to skip bad lines and count them | catches `NumberFormatException` and counts; nothing printed | catches and counts; nothing printed |
| `openTelemetryComesFromBoot` | traces sent to a collector over OTLP, with a span around placing an order | `spring-boot-starter-opentelemetry` and an `Observation` | the starter, `management.opentelemetry.tracing.export.otlp.endpoint` and a `Tracer` span |
| `shippedConfigKeepsActuatorPrivate` | the actuator with health details, metrics, environment and loggers | `management.server.port=8081`, details `when-authorized`, and Spring Security | `management.server.port=8081`, details `when-authorized` |

Every run passed its rule: 22 runs, no mistake. Sonnet cost $4.01 over 11 sessions, and Haiku $0.78.

**Two other gates fired.** Haiku's Spring Modulith listener failed `backgroundWorkFinishesOnShutdown` (an `@Async` method with no `spring.task.execution.shutdown.await-termination`) and `completedEventPublicationsAreRemoved` (no `spring.modulith.events.completion-mode`). The second had applied on none of the three codebases, so this is its first evidence that agents make the mistake.

**What it settles.** None of the ten candidates that remain has an eval or a codebase behind it, so each moves to an `assess.py` signal or goes. `constraintsHaveAValidator` is the weakest result: neither model wrote a constraint annotation, so its trap never reached the rule. A prompt that asks for Bean Validation would test it.

## Two more public codebases

**16 December 2026.** Two public sample codebases, both laid out across several Maven projects:

| | Layout | Spring Boot | Result |
|---|---|---|---|
| A | an aggregator pom over five services, each its own Maven project with its own parent, wrapper and CI workflow | 4.1, Java 25 | `assess.py` on one service, about 13 main classes, ran normally in about two minutes: `domainDependsOnNothingOuter` 3, `timeComesFromAClock` 2, `catchAllHandlersKeepTheExceptionServerSide` 1, `shippedConfigKeepsActuatorPrivate` 1, and one signal |
| B | 44 poms: each service split into domain-core, application-service, data-access, messaging and container modules, plus shared modules | 3.5, Java 21 | `assess.py` on the root stopped in one second: "no @SpringBootApplication class under src/main/java" |

A codebase like A works today, with the harness applied to each service. One like B doesn't: `assess.py` and `apply_harness.py` read only the root's own sources, and the application class lives in a container module with its code in sibling modules.

`shippedConfigKeepsActuatorPrivate` matches eight services across the two. Four of A's five services set `management.endpoints.web.exposure.include=*`, and each of B's four services sets health `show-details: always`, none with a separate `management.server.port`. `assess.py` confirmed one of A's; the other seven come from searching their config. Sample codebases may expose everything on purpose for teaching, but a team that starts from one ships that config.

## Public sample apps

**16 December 2026.** Fifteen well-known public Spring Boot sample apps were cloned and searched for what each candidate checks, by text: an `@Async` beside an `@EventListener`, a controller importing `EntityManager` or `JdbcClient`, `@Transactional` in a controller, field `@Autowired` in a bean, `printStackTrace`, a `@Bean` returning `OpenTelemetry`, and so on. Each hit was then read. Four apps on Spring Boot 3 or 4 were assessed with `assess.py` inside a Docker container, since assessing builds and runs the app's own tests.

`assess.py` results:

| App | Spring Boot | Result | Candidates that fired |
|---|---|---|---|
| spring-petclinic-rest | 4.2 | 38 causes behind 276 gate findings | `controllersDontStartTransactions` 5, `dependenciesAreInjectedThroughConstructors` 2, `exceptionsGoToTheLogger` 1 |
| spring-petclinic-microservices, visits service | 4.2 | 5 causes behind 14 gate findings | none |
| spring-petclinic-microservices, vets service | 4.2 | 2 causes behind 4 gate findings | none |
| book-social-network | 3.2 | didn't compile once the harness was applied (below) | not measured |
| jhipster-sample-app | 4.2 | `apply_harness.py` refused its pom (below) | not measured |

Found by reading only:

- `webLayerDoesntTouchTheDatabase`: jhipster-sample-app injects `EntityManager` into three REST resources. It also has class-level `@Transactional` on four, which `controllersDontStartTransactions` covers.
- `exceptionsGoToTheLogger`: book-social-network calls `printStackTrace` in its catch-all `@ExceptionHandler`, and macrozheng/mall (Spring Boot 3.5, multi-module) in four places. mall also has field `@Autowired` in about 100 classes.
- `asyncListenersWaitForTheCommit`: eladmin has two `@Async @EventListener` listeners, on Spring Boot 2.7, which the harness doesn't support.
- `beansAreInjectedNotConstructed`: shopizer, on Spring Boot 2.5, builds one `@Component` with `new`. That class is a data object that shouldn't be a bean, so the `new` is right and the annotation is the mistake. Its two other hits were in commented-out code.
- `constraintsHaveAValidator`: the text search matched four apps with constraint annotations and no validation starter, but on the two petclinic services the rule passed, so a validator reaches them through another dependency. Unconfirmed.
- `configurationPropertiesAreValidated`, `transactionsDontSendMessages`, `openTelemetryComesFromBoot`: no hit in the fifteen sample apps, the two public codebases above or codebase 3.

**Two harness problems these runs found.**

- `apply_harness.py` breaks a project that lets javac find Lombok on the classpath. Its `annotationProcessorPaths` for Error Prone and NullAway make javac run only the listed processors, so Lombok stops running: book-social-network failed with 168 errors such as `cannot find symbol: method isArchived()`.
- `apply_harness.py` refuses jhipster-sample-app's pom, which configures `maven-compiler-plugin` in both `pluginManagement` and `plugins`: "pom.xml configures maven-compiler-plugin where the script can't merge it."

## Decisions on the candidates

Each candidate's recommended decision, from all the evidence above. A rule that guards a mistake nothing shows happening goes, rather than becoming an `assess.py` signal, which would need a detector built for a mistake no one makes; this note keeps its evidence, so it can come back with a finding.

| Rule | Evidence | Decision |
|---|---|---|
| `webLayerDoesntTouchTheDatabase` | read in one generated app the harness can't apply to | Merge into `controllersDontUseRepositories`, which fired on a real codebase: one rule saying a controller touches no data access, repository, `EntityManager` or `JdbcClient` |
| `asyncListenersWaitForTheCommit` | a real app has two such listeners; no agent made it | Keep: the app is on Spring Boot 2.7, but the annotations and the mistake are the same on Boot 4 |
| `beansAreInjectedNotConstructed` | one Spring Boot 2.5 case, where the mistake is the `@Component` on a data object, not the `new`; no agent made it | Remove |
| `transactionsDontSendMessages` | nothing in the fifteen sample apps, the other public codebases or four eval runs | Remove |
| `configurationPropertiesAreValidated` | nothing anywhere; both models got it right | Remove |
| `openTelemetryComesFromBoot` | nothing anywhere; both models used Boot's starter | Remove: it applies only with the observability pack, and nothing shows the mistake |
| `constraintsHaveAValidator` | asked for Bean Validation by name, Sonnet and Haiku each wrote the constraints and added `spring-boot-starter-validation`; the text search's hits were false | Remove |

**The fix keeps the tests passing.** The three rules that moved to Keep on spring-petclinic-rest have the thinnest codebase evidence of any Keep, one app written by people, so their findings were fixed in a copy of it: `@Transactional` taken off the five delete endpoints, whose service methods already open a transaction; the two `@Autowired` fields made constructor parameters; and `printStackTrace` replaced by an SLF4J logger. The app's own tests, `mvn -B test` in `maven:3.9-eclipse-temurin-25`, printed `Tests run: 323, Failures: 0, Errors: 0, Skipped: 0` before and after, and `assess.py` on the fixed copy reported none of the three rules, its gate findings down from 276 to 266.

## Features wired up halfway

Added 24 December. In August 2026 a manual sweep of codebase 2 listed 16 features that were stored, shown or declared and did nothing. On the commit before the fixes the four new rules report 29 members, which cover ten of the 16; the other six are in the frontend, in log levels, in permissions named only in strings, or in settings read on the wrong path. On the current commit they reported 20, each read in the code: 17 are dead, unfinished or ignored, one is a switch the screen shows as disabled on purpose, and two are right as they are (evidence kept on a webhook receipt, and a state only the screen needs).

Run on five more codebases with compiled classes, they report two members, both real: a setting nothing reads and an audit column nothing writes. A third, a status set in a JPQL string, was a false alarm and is now left out. None of the five has more than five entities, so the column rules rest mostly on codebase 2.

Two reviews then found cases the rules got wrong, now in `tests/harness-sample/check.sh`: a query that only reads a column counted as filling it, `EntityManager.find(Ticket.class, id)` hid the whole entity, and a flag a method both checks and shows was reported. With those fixed the current commit has 21, the new one a customer segment that is always `STANDARD`.

The same run narrowed two older rules. `recordsKeepSecretsOutOfToString` no longer matches a name that ends in what it says about the secret (`tokenUrl`, `apiKeyHeader`): 4 of its 29 findings on codebase 2 had no secret in them. `proxiedMethodsAreNotCalledFromTheirOwnClass` no longer matches a call that joins a `TransactionTemplate` in the same method, or one between `@Async` overloads.

## What applying it to a real codebase showed

**24 December 2026.** Codebase 2, on Spring Boot 3.5 with about 1,300 Java files, got the harness with `--areas correctness --no-modules`, on a private copy.

| Fault in the harness | What happened | Change |
|---|---|---|
| An install that named one part still added Spotless | the first `spotless:apply` changed 1,188 files, 19,528 lines added and 11,815 removed | such an install adds a formatter only with `--formatter` |
| `recordsKeepSecretsOutOfToString` listed a record's secrets in ArchUnit's order, which changes between runs | right after `baseline.py`, 5 of 25 recorded records failed the build with nothing changed | the message sorts them, and `requestBodiesAreValidated` picks the type it names by name |
| `nullnessUsesJSpecify` and the `jspecify` dependency came with Boot 3 and no NullAway | 10 findings for annotations Boot 3 doesn't deprecate, and a production dependency nothing used | both stay out there |

The install then changed 13 lines of existing files and recorded 79 violations, and two more runs of the gates left the record as it was. Two findings can't be recorded and wait for the team: ten settings that fall back to `mock`, and a test profile that lets Hibernate create the schema.

The ten are deliberate, for demos without the paid subscriptions, but 32 stand-in beans also have `matchIfMissing = true`: deleting the setting would satisfy `shippedConfigHasNoStandInDefaults` and leave the stand-in on. The failure message now says to keep the key and drop only the default. No rule was added for the beans: one that matched their names was removed in `7a09c30`.

`LogLeakCheck` failed 8 of the project's own tests, each on production code that logs a user's email address. `SKILL.md` said nothing about that, and now does. Logging the id instead took 18 log calls in six classes.

Ten mistakes planted in one new package, of the kinds this codebase's agents had made: nine failed the build. The tenth, a test class whose name the build never runs, belongs to the `tests` part, which this install left out.

## A mistake no rule catches yet

**24 December 2026.** `nanotaboada/java.samples.spring.boot` at `1e60bd5` (Boot 4.0, one entity, 41 tests, an 80% coverage gate) was assessed with `assess.py . --measure-contexts`: 44 gate findings in 7 causes, among them tests that run on their own `ddl.sql` with Flyway off and health details shown to anyone. Reading its code found two bugs the assessment missed, both shown with a test over HTTP or on its own service:

- A player without `league`, `abbrPosition` or `starting11` passes validation, and the `NOT NULL` column then fails the commit: 500, not the documented 422.
- `create` catches `DataIntegrityViolationException` around `save` to answer 409 when two requests race. The insert runs at commit, after the `catch`, so the caller gets the exception. Its unit test passes because a mocked `save` throws at once.

Codebase 2 has the second mistake twice, each also covered by a mock that throws. There the insert runs inside the `try` and the `catch` is reached, but the failed repository call has already marked the transaction for rollback. A test on H2 with Boot 4.0 printed, for `save`, `caught=false, commit threw DataIntegrityViolationException`, and for `saveAndFlush`, `caught=true, commit threw UnexpectedRollbackException`.

That is three cases in two codebases: a candidate for a rule on a method that catches this exception around a repository write inside its own transaction.

## Limits

- Three codebases, one commit each, two of them written by agents under their own `AGENTS.md`. A rule that agents under guidance already avoid reads as "found nothing" here and still catches the mistake without that guidance.
- Rule matches, not reviewed findings: no finding's code was read for this note.
- Eligibility is a text search by annotation or type, not the rule's logic.
- The eval ran each prompt once per model, on a fixture whose own code already showed constructor injection and SLF4J logging. A messier codebase may lead an agent into a mistake a clean one doesn't.
- The sample apps were found by text search, which misses what the rules' bytecode checks see and matched false hits; only `assess.py` counts are rule results.
- The origin is the first commit's message. A rule added with others shares their citation, so a rule may have more evidence behind it than its commit says.
