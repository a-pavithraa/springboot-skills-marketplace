# Apply options in detail

## Gradle and repositories with several projects

Run it in the folder with the `pom.xml`, or the `build.gradle` or `build.gradle.kts`. On Gradle, the gates go in `gradle/harness.gradle`, which the harness owns like its tests, so a rerun updates it while nobody has edited it; the build file gets one line that applies it, and the team's `plugins {}` block stays as it is. A build's own Spotless stays as it is, as on Maven; the script only narrows it to the session's files for the Stop hook. It stops on a multi-project build, and when the build already applies Error Prone: remove that, or merge `assets/gradle/harness.gradle` by hand. Starters are found in the build file and `gradle/libs.versions.toml`. The rest of this skill names the Maven commands; on Gradle they are `./gradlew build` for `verify`, `harnessCheck` for the Stop hook's gates, and `spotlessApply` (or `format`) for the formatter.

When that folder is inside a larger repository (for example `backend/` next to `frontend/`), the CI workflow, `.claude/settings.json`, the hooks and `.gitattributes` go to the repository root, where GitHub and Claude Code read them, and the root `AGENTS.md` gets a line pointing to the project's own. The Stop hook then reacts only to changes in that folder.

## The observability pack

`--observability` adds the observability pack: dependencies, safe defaults, a local Grafana stack, Service health and JVM dashboards, a filter that logs and marks every handled 5xx, and `docs/observability.md`. Telemetry stays off in deployments until `OTLP_EXPORT_ENABLED=true`. It narrows `management.endpoints.web.exposure.include` to what's safe on the public port, and says so. A first install leaves the pack out, since the narrowed exposure and the filter change what the running app does; add it in its own change, and not on an existing service when the task says behaviour must not change. A rerun keeps the pack once installed, also with `--no-observability`, which only stops it being added. `LogLeakCheck`, a test check that fails on logged emails and credentials, comes with every install: it changes nothing at runtime.

## Running tests side by side

Experimental: it passes on the harness's sample project, and on one real codebase its settings and locks, added by hand, ran the suite about a fifth faster in two rounds with no failure.

`--parallel-tests` writes JUnit's parallel settings to `src/test/resources/junit-platform.properties`: test classes run concurrently, the methods of a class one after another in its thread. Off by default; a rerun keeps the choice, and `--no-parallel-tests` sets `junit.jupiter.execution.parallel.enabled=false`. Spring tests share cached contexts, `@MockitoBean` mocks (reset after every test method, so two classes on one context reset each other's) and the database, so with it on two rules, never recorded, make them take turns: `springTestsHoldTheContextLock` (each Spring test holds `@ResourceLock("spring-context")`, which the shared test annotation carries, or `@Isolated`, and none runs `@Execution(CONCURRENT)`) and `testsThatChangeGlobalStateHoldItsLock` (`System.setProperty` holds `Resources.SYSTEM_PROPERTIES`, `Locale.setDefault` `Resources.LOCALE`, `TimeZone.setDefault` `Resources.TIME_ZONE`; output capture and `System.setOut` need `@Isolated`). Unit tests still run beside a Spring test, so `LogLeakCheck` names the thread that logged a leak and every test running then: a leak from a thread that runs no test fails the run at its end, naming two or three tests rather than one.

Turn it on when both rules have no violations (the assessment's Tests tab counts the Spring tests without the lock) and `assess.py --random-order` finds no test that fails only in random order: a test that needs another's leftovers fails side by side too, and the random run shows it with a seed you can repeat. Prove it with three full `./mvnw verify` or `./gradlew build` runs. The other way to run tests side by side is several reused JVMs (`forkCount=2` with `reuseForks=true`, or Gradle's `maxParallelForks`): each JVM keeps its own context cache, so each starts its own contexts and containers. The harness prefers one JVM with `--parallel-tests`; pick one of the two. The script stops when the build file sets a `junit.jupiter.execution.parallel.*` key (Surefire's `configurationParameters`, a Gradle `systemProperty`), because that wins over the properties file the rules read; `BuildSetupTests.parallelSettingsLiveInOneFile` fails on one added later.

It never sets `spring.test.context.cache.pause`. If a parallel run shows one of these, first try `spring.test.context.cache.pause=never`, as a system property or in `src/test/resources/spring.properties`: JUL or Tomcat log output lost once a second context is cached (Boot before 4.0.9); parked `scheduling-N` threads and heap growing across evicted contexts (Framework before 7.0.10); a management context that stops or changes port when `management.server.port` is separate (Boot PR #52518, open when checked).

## Modules, areas and NullAway scope

The base package is the `@SpringBootApplication` or `@Modulith` class's package unless `--base-package` names another. With no such class under `src/main/java`, pass `--base-package`, and `--no-modules` if the project declares modules: the module boundary test starts from that class.

A first install adds the module boundary test where the project declares modules: a Spring Modulith dependency (the event log and its `starter-jpa`, `starter-jdbc` and other stores alone don't count, nor does one only managed or in a Maven profile), `@ApplicationModule`, `@NamedInterface`, `@Modulith`, jMolecules' `@Module`, or a test that uses `ApplicationModules.of` or `@ApplicationModuleTest`. Where nothing does, it says that boundaries aren't checked and guesses nothing from package names: Spring Modulith would report layers (`controller`, `service`, `domain`) as cycles. Pass `--modules` when the packages under the base package are modules, `--modules orders,modules.billing` when only some are or they sit in a package that groups them, and `--no-modules` to leave the test out of a project that declares some. An install that has the test keeps it. The names go into `ModuleBoundariesTests`, with the packages beside them that aren't modules, so the project's own code and settings stay as they are. A package added beside a named one later is checked as a module: to say it isn't one, or that a module is gone, pass `--modules` again with today's names. `--modules` alone goes back to every package that Spring Modulith finds, as does `--modules` after `--no-modules`, which removes the test and its names. In this test the names win over the project's own `spring.modulith.detection-strategy`. When the names change, the violations in `modulith_store` are under the old ones: delete that file and run `baseline.py`. Rerunning with `--no-modules` after a run without it removes `ModuleBoundariesTests` and the `add-module` skill unless they were edited, and names what to remove from `AGENTS.md` by hand. A rerun without `--modules` or `--no-modules` keeps the last install's choice, saved in `.claude/harness.lock`, and so does one without `--observability` or `--no-observability`; pass `--modules` or `--observability` to add a part left out.

`--areas` applies only some parts, for a team that adopts the harness a part at a time: any of `modules`, `design`, `correctness`, `null-safety`, `tests`, `determinism` and `observability`, comma-separated. On a first install, without `modules` it acts as `--no-modules`, without `null-safety` it leaves NullAway out, without `observability` as `--no-observability`, and the rule tests get only the rules of the parts named. `BuildSetupTests` keeps its build rules under any `--areas`, and `ConfigurationKeysTests` is installed whole; only its four test rules (`testsRunOnTheProductionDatabase`, `testsRunTheMigrations`, `testsRunInTheBuild`, `parallelSettingsLiveInOneFile`) need `tests`. On a rerun, `--areas` adds to the rule parts installed, so `--areas tests` after `--areas correctness` keeps correctness and says so, and modules, observability and the NullAway mode keep their last choice unless the part is named; `--replace-areas` makes `--areas` name the whole set, as on a first install, removing the rules of the parts it leaves out. A rerun without `--areas` keeps the rule parts installed, and the modules and observability choices; adding a part later changes a rule test, so that pull request needs the `harness-rule-change` label.

On a build that targets Java 17 to 20 (`<java.version>`, `<maven.compiler.release>` or the compiler plugin's `<release>`, or the Gradle toolchain or `sourceCompatibility`), the script leaves NullAway and Error Prone out and installs the rest, since Error Prone compiles only on JDK 21.0.8 or later; `AGENTS.md`, `REVIEW.md` and CI then name the project's own JDK. A build that sets no target itself, such as one that takes Java 17 from Spring Boot's parent, is judged by the JDK the repository asks its JDK manager for (`.sdkmanrc`, `mise.toml` or `.mise.toml`, `.tool-versions`, `.java-version`, in the project's folder or at the repository root; a major alone, such as `temurin-21`, counts as that major's latest), and without one, by the JDK the script finds (`JAVA_HOME`, else `java` on the PATH, as the wrappers find it): older than 21.0.8, NullAway stays out. `.claude/harness.lock` records that, so a rerun by a developer on a newer JDK keeps it out until NullAway is asked for. The assessment reads the same, with or without `--no-build`. A team that already builds on JDK 21.0.8 or later passes `--nullaway all` or `--nullaway marked`, or names `null-safety` in `--areas`; that rerun adds the line on null checks to `AGENTS.md` and NullAway's row to `harness-gates` and moves its JDK line and CI to the JDK Error Prone needs, and a plain rerun keeps NullAway once it is in the build. The assessment leaves null-safety unticked on such a build, so the command it builds doesn't ask for NullAway.

A first install leaves NullAway out unless `--nullaway` or `null-safety` in `--areas` asks for it, and a build that runs it keeps it. `--nullaway all` checks every class under the base package. On an existing codebase with many null findings, offer `--nullaway marked`: NullAway then checks only packages whose `package-info.java` has `@NullMarked`, so the team adopts null-safety one package at a time instead of marking classes `@NullUnmarked` across the codebase. The script reports how many packages are marked. With none, NullAway checks nothing, so mark at least the packages the team changes most. A rerun keeps the pom's mode unless `--nullaway` is passed again. Switch to `--nullaway all` once every package is marked.

## Choosing a rule's level

`src/test/resources/harness-rules.properties` holds the team's exceptions, one a line, in the module that has the harness. The first `baseline.py` run creates it when it finds a trade-off to ask about: H2 in the tests, tests without the migrations, a schema of their own for the tests, or email addresses in the logs, each at `warn` without a reason. It writes the line on email addresses wherever `LogLeakCheck` is installed, since only the whole test suite shows whether one is logged. A line the team wrote stays as it is, and a later run changes none. Of the rules the file doesn't name, the ones whose mistakes break production, and `testsAreNotDisabled`, are `new-only`, most are `advice`, and a few have a level of their own, named below. `RuleChoices` lists the `advice` ones under `ADVISED`.

```properties
# <rule>=<level> <reason>
BuildSetupTests.testsRunOnTheProductionDatabase=warn H2 keeps the suite fast; revisit with the MySQL container
CodeRulesTests.timeComesFromAClock=error
LogLeakCheck.email-address=warn
```

| Level | Recorded violations | New violations |
|---|---|---|
| `error` | fail | fail |
| `new-only` | tolerated | fail |
| `advice` | tolerated | reported |
| `warn` | reported | reported |

- The rule is the test class and method a failure names. `LogLeakCheck` has one per kind: `email-address`, `credential`, `bearer-token`, `jwt`.
- `warn` without a reason is an open question, and every run prints what the rule found. With a reason it prints one line. `advice` takes no such answer: a finding stays until it is fixed or the rule is set to `warn` with a reason. Ask the user for the reason; don't make one up. Keep credentials and tokens at `error`.
- Log leaks, the two test-lock rules and `parallelSettingsLiveInOneFile` have no record, so they are `error` unless set to `warn`, and `new-only` and `advice` are refused.
- `CodeRulesTests.transactionsDontReachRemoteCalls` and `messagesWaitForTheCommit` can't tell whether a call really happens or is safe, so they are `warn` unless set to `error`. They have no record either.
- A line that isn't in this form, or a rule named twice, fails `BuildSetupTests.teamChoicesAreReadable`. A rule nothing here checks prints a warning.
- `baseline.py` records nothing for a rule at `error` or `warn`. NullAway has no level.
- The assessment ignores the file: it reports what every rule finds.
- Warnings are in the test output, and in `target/harness-warnings/`, one file per rule. Gradle hides the output of passing tests, so there each rule's first line follows the test task, and the rest is in `build/harness-warnings/<task>/`; a task Gradle skips as up to date prints nothing. A rule's file changes when its test runs. On GitHub Actions the run's summary page lists them and each rule without a reason is an annotation, with no change to the workflow. With `--guardrails`, the Stop hook gives the agent the ones without a reason in files the session changed, once each, to fix or to answer; they never fail a build.
- With `--guardrails`, agents can't edit the file, and a pull request that lowers a level needs the `harness-rule-change` label. Without it, only the diff shows the change.
- A rule test the team edited before this file existed ignores it. The installer names each one.

## Guardrails

`--guardrails` adds what holds an agent to the rules while it works: the Stop hook, the guard, the shared settings, and the CI check that fails a pull request which weakens a rule. A first install leaves them out, since the build and CI already hold the rules for everyone, and the Stop hook compiles and runs the rule tests at the end of every turn that changed code. Add them when agents finish turns with failing gates, or edit rules to pass. A rerun without the flag keeps what is there; `--no-guardrails` removes the ones nobody edited, and leaves the team's own hooks and settings.

## What the script adds, and when it stops

It adds only what the project lacks. In the pom, it skips any property, dependency or plugin that is already declared, so an existing Spotless or Spring Modulith setup stays as it is. It adds `CLAUDE.md` (one line, `@AGENTS.md`), the rule tests, a CI workflow, and the project skills in both `.claude/skills/` and `.agents/skills/`. In `.gitattributes` it marks its own test files `linguist-generated`, so GitHub collapses them in a pull request and the files to review stand out; a later change to one is collapsed too, until the installer runs again and finds the team edited it. With NullAway it adds `.mvn/jvm.config`. With `--guardrails` it adds `.claude/settings.json` and its two hook scripts, `.codex/hooks.json`, which registers the same scripts for Codex, `*.sh text eol=lf` in `.gitattributes`, the CI integrity check and the file-size check: it merges its permissions, hooks and plugin into an existing `.claude/settings.json`, and its hooks into an existing `.codex/hooks.json`. It adds its CI workflow only when no workflow already runs the gates on every pull request: a `pull_request` or `merge_group` trigger (a `push` trigger alone checks code only after it merges), `verify` (or `install`, `deploy`) without a flag that skips tests or checks, or, for a project at the repository root, `test` on the whole suite in a step that nothing skips, forgives or moves (`if`, `continue-on-error`, `working-directory` or `defaults` on the step, its job or the workflow, or a flag the script doesn't know, keep the harness's job), when the pom, with what the harness adds to it, shows no check after the `test` phase (another parent than Spring Boot's, modules, a profile, a phase in a property or a goal the script doesn't know counts as one, and so does the formatter the harness adds), and the project's folder named when it isn't at the repository root (as `harness-verify.yml` if `verify.yml` is taken, with a note naming a workflow that runs Maven but not the gates), appends its sections on `verify` and tests to an existing `AGENTS.md`, adds `ModuleBoundariesTests` even when a test already calls `ApplicationModules.of(...)` and says which `verify()` call to remove, since only its own test honours the violation record and checks unused `allowedDependencies`, and never overwrites a file the team has edited. On a Boot 4 project whose production database is PostgreSQL, MySQL or MariaDB (its driver is declared) and whose tests share no configuration yet (no composed annotation or abstract base class meta-annotated with `@SpringBootTest` or a persistence slice, no `TestcontainersConfiguration`, no `@Bean @ServiceConnection` method), it seeds three test files in the base test package, from `writing-springboot-tests`: `@IntegrationTest` (`@SpringBootTest`, on a random port with `@AutoConfigureRestTestClient` when a web starter is declared, importing the containers, `@ActiveProfiles("test")` when `application-test.*` exists, and `@ResourceLock("spring-context")`), `@PersistenceTest` (`@DataJpaTest`, `@DataJdbcTest` or `@JdbcTest` by the data starter, with the same import and lock) and `TestcontainersConfiguration` (one `@Bean @ServiceConnection` container for the driver, with the image from `compose.yaml` when it names one). It adds the test dependencies they need that the build lacks, in the pom or as one `dependencies { testImplementation("...") }` block in the Gradle build file. The seeded files are the team's from then on: a rerun never rewrites them. `--areas` without `tests` and `--boot3` seed nothing. `--boot3` (Spring Modulith 1.4, no observability pack, none of the rules that only hold on Boot 4) is on by itself whenever the build declares Spring Boot 3, so a rerun without the flag never moves the project onto Boot 4's versions. The version comes only from Spring Boot's own declarations: the `spring-boot-starter-parent`, an imported `spring-boot-dependencies` BOM (a `${property}` resolved from the pom), or the Gradle plugin, inline or through the version catalog; a company parent's version says nothing. When the build shows no version, a rerun keeps the mode the last install recorded in `.claude/harness.lock`, and a first install takes Boot 4 and says so. Boot 2 isn't supported, and the installer says so rather than treating it as Boot 3. If `<build><plugins>` already configures `maven-compiler-plugin`, as MapStruct and Lombok projects do, it moves that plugin to `<pluginManagement>`, where the harness's block appends Error Prone and NullAway to its processor paths and arguments. When the pom lists no processor paths, javac finds processors such as Lombok, MapStruct and `spring-boot-configuration-processor` on the classpath, which stops once the harness lists its own, and never happens on JDK 23 or later: it lists each such processor the pom declares first, with the dependency's version or, through `annotationProcessorPathsUseDepMgmt`, the one Spring Boot manages (`maven-compiler-plugin` 3.12 or later, as on Boot 3.3 and later). It stops when `<pluginManagement>` configures the compiler too, or when the pom already runs Error Prone (javac fails on two `-Xplugin:ErrorProne` arguments): merge that part of `assets/pom/plugins.xml` by hand and run it again. On a pom with `nullability-maven-plugin`, NullAway checks only `@NullMarked` packages, as that plugin does.

## Formatters

A first install of the whole harness adds Spotless with palantir-java-format to a build that has no formatter. An install that names parts with `--areas` doesn't, unless `--formatter` asks: on one real codebase of about 1,300 Java files the first format run changed 1,188 of them. `--no-formatter` keeps it out of a whole install, and a rerun without either flag keeps what the build has.

The project's formatter is kept: `spring-javaformat:apply` or `formatter:format` on a project that uses Spring Java Format or `formatter-maven-plugin`. The script adds no Spotless there, and `baseline.py`, the Stop hook and `harness-gates` use the project's formatter; the hook only checks the session's files, since neither can format some files alone. When the build runs Checkstyle, the script says so: check its rules agree with palantir-java-format.

## Rerunning

Rerun the script after updating this plugin. It adds the pieces the project is missing and updates the files it owns (hooks, tests, project skills, its workflow) that nobody has changed since, which it tracks in `.claude/harness.lock`. It reports each edited one so you can merge the new version by hand. It raises the tool versions it pinned in its own pom blocks (the `harness:begin properties` block and ArchUnit's) to this release's, keeps a version the team raised further, and names each one it raised: run `./mvnw verify` after, since a newer Error Prone or NullAway can find new errors. A file the lock lists and the project no longer has was deleted by the team, so it stays out, and the script says so; its flag, or its part in `--areas`, brings it back. With `--areas`, a rule test holds only the chosen parts' rules and the helpers they use. It replaces its own hook entries in `.claude/settings.json` and `.codex/hooks.json`, the ones that run a script under `.claude/hooks/`, with this release's, and leaves the team's hooks alone. Don't copy harness files into a project by hand: rerun the script instead. A rerun also fills in template placeholders left in `AGENTS.md`, and reports an `archunit.properties` that allows store creation.

## Removing the harness

Start at the repository root with a clean working tree. Find the install, each rerun and each baseline. Check each with `git show HASH`. The lock history alone misses baselines.

```bash
git switch -c remove-harness
git log --first-parent --oneline
git log --oneline -- .claude/harness.lock src/test/resources/archunit_store src/test/resources/harness_store src/test/resources/modulith_store
git log --oneline -SNullUnmarked -- '*.java'
```

Revert only harness commits, newest first. Leave fixes, formatting and team instructions in place. Substitute commit hashes below and repeat the first command for each rerun. If a run has a separate baseline, use `git revert --no-edit BASELINE` just before reverting that run. This removes its `@NullUnmarked` marks and violation records. If the installer moved the compiler plugin into `<pluginManagement>`, reverting the install moves it back.

```bash
git revert --no-edit RERUN
git revert --no-edit INSTALL
```

For a squash merge, revert the squash commit once with `git revert --no-edit SQUASH`. For a merge commit, review `git diff MERGE^1 MERGE`. If the first parent is the target branch, run `git revert --no-edit -m 1 MERGE`. Skip the commits that merge covered.

Reverting the install also deletes the test setup it added to a project that had none: `IntegrationTest`, `PersistenceTest`, `TestcontainersConfiguration` and their test dependencies. If the team's own tests use them, bring them back right after that revert, add the Testcontainers and `spring-boot-*-test` dependencies they need back to the build file (`git diff HEAD HEAD^ -- pom.xml` lists them), and commit:

```bash
git grep -lE '@(IntegrationTest|PersistenceTest)|TestcontainersConfiguration' -- '*.java'
git checkout HEAD^ -- PATH
```

### If Git stops

Run `git status`. For a rerun, undo only its changes and keep the earlier harness until you revert the install.

- If the team edited beside a block in an existing `AGENTS.md` or `pom.xml`, keep the team's lines. When undoing the install, delete the block from `harness:begin` through `harness:end`, including both markers. Remove Git's conflict markers too. Stage the files you fixed with `git add AGENTS.md pom.xml`.
- If the harness created `AGENTS.md`, it has no markers. Git deletes an unchanged copy. If the team edited it, Git reports a modify/delete conflict and leaves the edited file on disk. Keep just the team's sections and run `git add AGENTS.md`. If nothing belongs to the team, run `git rm -- AGENTS.md`.
- A record or rule test changed since it was added also gives a modify/delete conflict. Save any rules the team wants in its own tests, then run `git rm -- PATH` for each obsolete file. A record that shrank as bugs were fixed can go.

Run `git revert --continue`, then resume with the next hash. To back out of the current revert, run `git revert --abort`. Earlier completed reverts stay committed.

### If a commit mixed team and harness work or you can't find the install

Leave mixed commits in place. Use `git show HASH` where available. Read `.claude/harness.lock` before deleting it. Its file paths are relative to the repository root. Skip the options entries. Review each listed file (rule tests, hooks, workflows, project skills, Gradle script and any observability files). Use `git rm -- PATH` for files only the harness needs. Keep team edits and files another project still uses.

Check these changes outside the lock. Undo only what the harness added. Delete files left empty.

- Remove the marked pom blocks. If the installer moved `maven-compiler-plugin` to `<pluginManagement>`, move the team's plugin back to `<build><plugins>` with its processors and arguments. Remove the Error Prone flags from `.mvn/jvm.config`. On Gradle remove the line applying `gradle/harness.gradle`.
- Remove baseline `@NullUnmarked` marks (including fully qualified ones) and the harness's records in `src/test/resources/archunit_store`, `src/test/resources/harness_store` and `src/test/resources/modulith_store`. Delete `src/test/resources/harness-rules.properties`.
- Under `src/test/resources`, undo the freeze settings in `archunit.properties`, autodetection and parallel settings in `junit-platform.properties` and the `LogLeakCheck` entry in `META-INF/services/org.junit.jupiter.api.extension.Extension`. Check any seeded `IntegrationTest`, `PersistenceTest`, `TestcontainersConfiguration`, application test and their build dependencies before dropping them.
- Clean up `AGENTS.md` as above, any root pointer, the `@AGENTS.md` import in `CLAUDE.md` and the generated `REVIEW.md`. Remove the `guard.sh` and `verify-on-stop.sh` registrations in `.codex/hooks.json` and `.claude/settings.json`, the added permissions and the entries under `enabledPlugins` and `extraKnownMarketplaces` for this plugin. Remove `*.sh text eol=lf` from `.gitattributes` if the harness added it, and the `linguist-generated` lines that name its test files.
- For observability, undo the defaults import and review the actuator exposure changes in `application.properties` or YAML and the appender in `logback-spring.xml`.

Remove the lock with `git rm -- .claude/harness.lock` once no project still needs it. Stage edits with `git add -u`, review `git diff --cached` and run `git commit -m "Remove the team harness"`.

### Pull request and checks

With `--guardrails`, removal changes protected files. Have a maintainer add the `harness-rule-change` label to the pull request. Remove any retired required checks (including `protected-files` and any harness-only `verify` job) from branch protection before merging. A required check whose workflow is gone stays pending and blocks later pull requests. Reverting the repository leaves each developer's own plugin install in place.

These searches should print nothing for the removed harness. Keep matches that predate it, and the `springboot-skills-marketplace` entry when the team uses its other skills.

```bash
git ls-files '*harness.lock' '*archunit_store/*' '*harness_store/*' '*modulith_store*' '*harness-rules.properties' '*harness*.yml'
git grep -nE 'harness:|harness[.]gradle|HarnessSupport|RuleChoices|NullUnmarked|archunit_store|harness_store|modulith_store|LogLeakCheck|verify-on-stop|springboot-skills-marketplace'
```

Run the project's own build, usually `./mvnw verify` or `./gradlew build`. If a team test still imports a library the harness supplied, declare that dependency in the project's own build and run it again.

## Limits

- Single-project builds only: a Maven project, or a Gradle build in Groovy or Kotlin DSL. A Gradle build that includes other projects needs the script applied to each by hand.
- On Gradle, javac runs on the toolchain's JDK, so Error Prone needs a toolchain of 21.0.8 or later. With an older toolchain the script leaves NullAway out; to have it, build on a newer JDK, set `options.release` instead, and rerun with `--nullaway all`.
- NullAway runs inside javac, so Kotlin sources pass the null-safety gate unchecked.
- Error Prone needs JDK 21.0.8 or later to build. Projects that set up the compiler plugin before the `-XDaddTypeAnnotationsToSymbol=true` argument was added need it added by hand to build on JDK 21.
- Codex runs the project's hooks only once the developer trusts the project's `.codex/` folder and the hooks themselves with `/hooks`. It records trust against each hook's hash, so a rerun of the script that changes `.codex/hooks.json` means every developer trusts it again. Until then Codex sessions get `AGENTS.md`, the project skills and the CI gates.
- The hooks are bash scripts. On Windows, Claude Code runs them with Git for Windows; without it they fail. Codex 0.166 on Windows runs them the same way.
- The hooks refuse and block by printing a decision as JSON (`permissionDecision: deny`, `decision: block`), which both tools honour; Codex 0.166 let an `apply_patch` edit through when the guard exited 2.
- The integrity check reads the hook registrations with `python3`, which GitHub's `ubuntu-latest` runners have.
- Tool versions are pinned in the pom properties and move only when the plugin is updated and the script rerun. To move one sooner, raise it in the pom and run `./mvnw verify`; a rerun keeps a version newer than the harness's. On Gradle they are pinned in `gradle/harness.gradle`, which a rerun replaces while nobody has edited it and keeps as it is once someone has.
