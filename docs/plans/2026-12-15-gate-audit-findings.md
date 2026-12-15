# Gate audit: which harness rules have fired, and on what evidence

**15 December 2026.** It applies the removal rule in `AGENTS.md` ("a gate that fires on no assessed codebase is a candidate for removal; record the counts in the findings note that decides it") to every rule the harness ships. It recommends; it deletes nothing. Each removal or demotion is a separate decision.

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

None of the counts says whether the fix kept a codebase's tests passing, which `AGENTS.md` asks before a signal becomes a gate. Only one rule has that evidence: `webTestsLoadOnlyTheWebLayer`, whose nine findings on one codebase became `@WebMvcTest` slices with all 82 test methods passing ([test-writing findings](2026-12-14-test-writing-harness-findings.md)).

## Every rule

| Rule | 1 | 2 | 3 | Origin | Decision |
|---|---:|---:|---:|---|---|
| `CodeRulesTests.proxiedMethodsAreNotCalledFromTheirOwnClass` | 0 | 9 | 0 | `78103e0`, first ArchUnit rules; no finding cited | Keep |
| `CodeRulesTests.controllersDontStartTransactions` | 0 | 0 | 0 | `78103e0`, first ArchUnit rules; no finding cited | Candidate to remove or demote |
| `CodeRulesTests.controllersDontUseRepositories` | 0 | 3 | 0 | `78103e0`, first ArchUnit rules; no finding cited; eval: scenario 23: missed by a review on Haiku | Keep |
| `CodeRulesTests.controllersDontExposeEntities` | n/a | 0 | 0 | `21a944a`, shortcuts sources show agents taking | Keep: guards a known mistake |
| `CodeRulesTests.manyToManyAssociationsAreSets` | n/a | n/a | n/a | `21a944a`, shortcuts sources show agents taking | Insufficient evidence |
| `CodeRulesTests.resilienceAnnotationsAreSwitchedOn` | 0 | n/a | n/a | `21a944a`, shortcuts sources show agents taking | Keep: guards a known mistake |
| `CodeRulesTests.asyncAndSchedulingAreSwitchedOn` | 0 | 0 | n/a | `10763f6`, runtime mistakes agents make; checked on a real codebase | Keep: guards a known mistake |
| `CodeRulesTests.proxiedMethodsCanBeIntercepted` | 0 | 0 | 0 | `10763f6`, runtime mistakes agents make; checked on a real codebase | Keep: guards a known mistake |
| `CodeRulesTests.exceptionsGoToTheLogger` | 0 | 0 | 0 | `43ef902`, the observability pack; no finding cited | Candidate to remove or demote |
| `CodeRulesTests.catchAllHandlersKeepTheExceptionServerSide` | 0 | 1 | 0 | `43ef902`, the observability pack; no finding cited | Keep |
| `CodeRulesTests.exceptionHandlersLiveInControllerAdvice` | 6 | 3 | 0 | `2619ab5`, a review of a real codebase | Keep |
| `CodeRulesTests.timeComesFromAClock` | 6 | 193 | 6 | `2619ab5`, a review of a real codebase | Keep |
| `CodeRulesTests.openTelemetryComesFromBoot` | n/a | n/a | 0 | `43ef902`, the observability pack; no finding cited | Candidate to remove or demote |
| `CodeRulesTests.httpClientsComeFromTheBuilder` | 0 | 0 | n/a | `10763f6`, runtime mistakes agents make; checked on a real codebase | Keep: guards a known mistake |
| `CodeRulesTests.transactionsDontWaitOnRemoteCalls` | 8 | 13 | 0 | `10763f6`, runtime mistakes agents make; checked on a real codebase | Keep |
| `CodeRulesTests.toOneAssociationsAreLazy` | n/a | 0 | n/a | `10763f6`, runtime mistakes agents make; checked on a real codebase; eval: scenario 24: an EAGER @ManyToOne left unfixed | Keep: guards a known mistake |
| `CodeRulesTests.enumColumnsAreStoredByName` | n/a | 0 | 0 | `10763f6`, runtime mistakes agents make; checked on a real codebase | Keep: guards a known mistake |
| `CodeRulesTests.servicesDontUseHttpTypes` | 0 | 4 | 0 | `10763f6`, runtime mistakes agents make; checked on a real codebase | Keep |
| `CodeRulesTests.oldCodeIsDeletedNotDeprecated` | n/a | n/a | n/a | `10763f6`, runtime mistakes agents make; checked on a real codebase | Insufficient evidence |
| `CodeRulesTests.dependenciesAreInjectedThroughConstructors` | 0 | 0 | n/a | `78103e0`, first ArchUnit rules; no finding cited | Candidate to remove or demote |
| `CodeRulesTests.beansHaveAConstructorSpringCanChoose` | 0 | 0 | 0 | `d85ea7f`, an agent building one service with the skills | Keep: guards a known mistake |
| `CodeRulesTests.codeLogsInsteadOfPrinting` | n/a | n/a | n/a | `78103e0`, first ArchUnit rules; no finding cited; eval: scenario 19: System.out without AGENTS.md | Keep: guards a known mistake |
| `CodeRulesTests.nullnessUsesJSpecify` | n/a | 10 | 0 | `78103e0`, first ArchUnit rules; no finding cited | Keep |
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
| `CodeRulesTests.configurationPropertiesAreValidated` | 0 | 0 | 0 | `8c05d8b`, design books; no finding cited | Candidate to remove or demote |
| `CodeRulesTests.recordsKeepSecretsOutOfToString` | 4 | 29 | 5 | `8c05d8b`, design books; no finding cited | Keep |
| `CodeRulesTests.beansKeepNoCountersOrFlags` | 0 | 3 | 1 | `8c05d8b`, design books; no finding cited | Keep |
| `CodeRulesTests.staticFieldsAreFinal` | 0 | 1 | 0 | `8c05d8b`, design books; no finding cited | Keep |
| `CodeRulesTests.transactionsNameTheirManagerWithSeveralDataSources` | n/a | n/a | n/a | `8c05d8b`, design books; no finding cited | Insufficient evidence |
| `CodeRulesTests.scheduledJobsRunOnOneInstanceAtATime` | n/a | 4 | n/a | `8c05d8b`, design books; no finding cited | Keep |
| `DesignRulesTests.beansAreInjectedNotConstructed` | 0 | 0 | 0 | `8c05d8b`, design books; no finding cited | Candidate to remove or demote |
| `DesignRulesTests.transactionsDontSendMessages` | n/a | n/a | 0 | `8c05d8b`, design books; no finding cited | Candidate to remove or demote |
| `DesignRulesTests.asyncListenersWaitForTheCommit` | n/a | 0 | 0 | `8c05d8b`, design books; no finding cited | Candidate to remove or demote |
| `DesignRulesTests.exceptionsAreUnchecked` | 0 | 2 | 0 | `8c05d8b`, design books; no finding cited | Keep |
| `DesignRulesTests.optionalIsAReturnType` | 3 | 5 | 0 | `8c05d8b`, design books; no finding cited | Keep |
| `DesignRulesTests.threadsComeFromTheExecutor` | 1 | 1 | 0 | `8c05d8b`, design books; no finding cited | Keep |
| `DesignRulesTests.parameterListsStayShort` | 7 | 60 | 1 | `8c05d8b`, design books; no finding cited | Keep |
| `DesignRulesTests.beansDoMoreThanPassCallsOn` | 0 | 1 | 2 | `4d52f52`, a hygiene checklist; no finding cited | Keep |
| `DesignRulesTests.domainDependsOnNothingOuter` | n/a | 5 | n/a | `8c05d8b`, design books; no finding cited | Keep |
| `DesignRulesTests.innerLayersDontDependOnTheWebLayer` | 0 | 23 | 0 | `8c05d8b`, design books; no finding cited | Keep |
| `DesignRulesTests.webLayerDoesntTouchTheDatabase` | 0 | 0 | 0 | `8c05d8b`, design books; no finding cited | Candidate to remove or demote |
| `DesignRulesTests.vendorSdksLiveInOneModule` | 21 | 0 | n/a | `8c05d8b`, design books; no finding cited | Keep |
| `BuildSetupTests.bootDependenciesAreNotTestOnly` | 0 | 0 | 0 | `21a944a`, shortcuts sources show agents taking | Keep: guards a known mistake |
| `BuildSetupTests.bootAutoConfigurationIsModular` | n/a | n/a | n/a | `21a944a`, shortcuts sources show agents taking | Insufficient evidence |
| `BuildSetupTests.flywayMigrationsRun` | 0 | 0 | 0 | `21a944a`, shortcuts sources show agents taking | Keep: guards a known mistake |
| `BuildSetupTests.schemaComesFromMigrations` | 0 | 1 | 0 | `21a944a`, shortcuts sources show agents taking | Keep |
| `BuildSetupTests.scheduledJobsDontShareOneThread` | 1 | 0 | n/a | `2619ab5`, a review of a real codebase | Keep |
| `BuildSetupTests.backgroundWorkFinishesOnShutdown` | 2 | 0 | n/a | `8c05d8b`, design books; no finding cited | Keep |
| `BuildSetupTests.completedEventPublicationsAreRemoved` | n/a | n/a | n/a | `d85ea7f`, an agent building one service with the skills | Insufficient evidence |
| `BuildSetupTests.constraintsHaveAValidator` | 0 | 0 | 0 | `8c05d8b`, design books; no finding cited | Candidate to remove or demote |
| `BuildSetupTests.testJvmsAreReused` | 0 | 0 | 0 | `9dab95b`, two real codebases | Keep: guards a known mistake |
| `BuildSetupTests.parallelSettingsLiveInOneFile` | 0 | 0 | 0 | `9dab95b`, two real codebases | Keep: guards a known mistake |
| `BuildSetupTests.testsRunOnTheProductionDatabase` | 0 | 2 | 0 | `9dab95b`, two real codebases | Keep |
| `ConfigurationKeysTests.everyBootKeyIsDefinedAndCurrent` | 0 | 0 | 0 | `b8e5633`, the harness's first gates | Keep: guards a known mistake |
| `ConfigurationKeysTests.shippedConfigKeepsActuatorPrivate` | n/a | n/a | 0 | `43ef902`, the observability pack; no finding cited | Candidate to remove or demote |
| `ConfigurationKeysTests.shippedConfigHasNoStandInDefaults` | 1 | 10 | 0 | `2619ab5`, a review of a real codebase | Keep |
| `UnusedCodeTests.productionMethodsAreNotThereOnlyForTests` | 4 | 7 | 1 | `1ba1737`, an agent trial | Keep |
| `ModuleBoundariesTests.modulesRespectTheirBoundaries` | 17 | 5548 | 1 | `b8e5633`, the harness's first gates | Keep |

## What this shows

Of the 72 rules:

| Decision | Rules |
|---|---:|
| Keep: fired on at least one codebase | 34 |
| Keep: found nothing, but a finding or an eval shows the mistake happens | 16 |
| Keep: opt-in parallel mode, not measured | 2 |
| Insufficient evidence: applied on none of the three | 9 |
| Candidate to remove or demote | 11 |

**The candidates.** Each applied on at least one codebase, found nothing, and was added without a finding:

- from the design books: `constraintsHaveAValidator`, `configurationPropertiesAreValidated`, `beansAreInjectedNotConstructed`, `asyncListenersWaitForTheCommit`, `transactionsDontSendMessages`, `webLayerDoesntTouchTheDatabase`
- from the first ArchUnit rules: `controllersDontStartTransactions`, `dependenciesAreInjectedThroughConstructors`
- from the observability pack: `exceptionsGoToTheLogger`, `openTelemetryComesFromBoot`, `shippedConfigKeepsActuatorPrivate`

A candidate isn't a deletion. Two questions decide each one. First, does an agent make the mistake without guidance? An eval that asks for the feature without `AGENTS.md`, like scenario 19, answers it. Second, does another rule already cover it? `webLayerDoesntTouchTheDatabase` overlaps `controllersDontUseRepositories`, which fired on one codebase. One that an eval shows agents making stays; one that neither an eval nor a codebase supports moves to an `assess.py` signal or goes.

**Rules that fired but came from no finding.** Twelve rules from the design books fired: `parameterListsStayShort` (68 findings across all three), `recordsKeepSecretsOutOfToString` (38), `innerLayersDontDependOnTheWebLayer` (23), `vendorSdksLiveInOneModule` (21), `optionalIsAReturnType`, `beansKeepNoCountersOrFlags`, `domainDependsOnNothingOuter`, `scheduledJobsRunOnOneInstanceAtATime`, `exceptionsAreUnchecked`, `backgroundWorkFinishesOnShutdown`, `threadsComeFromTheExecutor` and `staticFieldsAreFinal`. Under `AGENTS.md` they now meet half of what a gate needs, having fired on a real codebase. The other half is a fix that kept that codebase's tests passing, which no one has tried. Until then they stay, with that gap recorded.

**Where most findings come from.** Six rules fired on all three codebases: `timeComesFromAClock`, `springBootTestsShareOneConfiguration`, `parameterListsStayShort`, `recordsKeepSecretsOutOfToString`, `productionMethodsAreNotThereOnlyForTests` and the module boundaries, plus NullAway. Of the 13 test-writing rules added on 14 December, six fired, three of them on two or more codebases.

**A rule the assessment had hidden.** `shippedConfigHasNoStandInDefaults` has 11 findings across two codebases. The assessment didn't run `ConfigurationKeysTests` before this change, so it read as zero.

**Insufficient evidence.** The nine rules that applied on none of the three need a codebase that uses the feature: `@ManyToMany`, `@Deprecated`, `@Disabled`, `@DirtiesContext`, `@WebMvcTest`, `@Timed`, several DataSources, the Spring Modulith event registry or autoconfigure-classic.

## Limits

- Three codebases, one commit each, two of them written by agents under their own `AGENTS.md`. A rule that agents under guidance already avoid reads as "found nothing" here and still catches the mistake without that guidance.
- Rule matches, not reviewed findings: no finding's code was read for this note.
- Eligibility is a text search by annotation or type, not the rule's logic.
- The origin is the first commit's message. A rule added with others shares their citation, so a rule may have more evidence behind it than its commit says.
