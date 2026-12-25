---
name: spring-boot-team-harness
description: "Use when a team wants every developer's coding agent (Claude Code or Codex) to follow the same rules and coding conventions on a Maven or Gradle Spring Boot 4 repository: setting up AGENTS.md, coding standards, guardrails, shared agent settings, or build and CI checks that agents must pass before code merges. It adds ./mvnw verify or ./gradlew build gates that fail on module-boundary breaches (Spring Modulith), unknown or deprecated Boot property keys, Spring mistakes that compile (ArchUnit), design rules from the classic books (dependency direction, events handled before commit, parameter counts) and unformatted code, a CI workflow and, when asked for, null checks (NullAway with JSpecify) and Claude Code and Codex hooks that run the gates before a turn ends. Also use to assess, audit or improve an existing Spring Boot codebase: a report of what is wrong, grouped by cause, the runtime bugs fixed with tests, the missing tests added, and a slow test suite made faster; and to clear the @NullUnmarked marks baseline.py left."
---

# Spring Boot team harness

The harness leaves a project with fewer bugs, a test suite worth waiting for, and build rules that keep it that way. The rules come last: a rule on top of an unfixed bug only records the bug. Rules live in the build wherever they can (`./mvnw verify`, or `./gradlew build` on Gradle): a gate holds whoever writes the code and costs no context.

On a new project, go straight to [Apply it](#apply-it) with `--nullaway all --guardrails`, since nothing there fails yet.

## On an existing codebase

Each step is its own branch and pull request, and useful if the team stops there. Settle with the user which steps to take, then do them in this order.

1. **Assess and measure.** Read `references/assess.md` first: it says what the report holds, how to check its causes against the code, the `conclusions.json` you write, and how to draw and serve the page.
   ```bash
   python3 ${CLAUDE_SKILL_DIR}/scripts/assess.py . --measure-contexts
   ```
   It works on the last commit in temporary git worktrees, so uncommitted and untracked files neither change the project nor reach the report, and it times the project's own test suite before adding anything. Keep the report: later steps are compared with it. When you present it, name the commit assessed, say local edits were left out, and lead with at most three causes you checked against the code, not the counts.
2. **Fix what goes wrong at runtime.** Take the causes you settled as `bug`: few, and each with a wrong result you can name, such as a credential in a record's `toString`, a self-call that skips `@Transactional`, or a job that runs twice on two instances. Use `fix-audit`: a test that fails because of the bug, then the smallest fix. A cause that turns out `guarded` needs no change. Don't fix style here.
3. **Add the tests that are missing.** At most three to start, where a break would reach users and no test would fail: who may call each route, an endpoint that writes, a call to another service that times out or answers 500, work that runs later. `writing-springboot-tests` has a template for each. Prove each one: break the line it guards and see it fail.
4. **Make the suite faster.** Follow `references/speed-up-tests.md`, one group of tests at a time, and keep a change only when the measured time fell and the same tests still pass.
5. **[Apply the harness](#apply-it)**, with the parts whose findings the team will act on.
6. **Write down the project's own rules.** Read the fix commits first (the `git log` command in `references/assess.md`), then ask which mistakes the team keeps correcting in review, and use `add-rule`, which the harness adds to the project, for the few that a class or package structure can show. These catch what no shared rule knows about.
7. **Report the result** on one page, measured the same way as in step 1 (`assess.py . --measure-contexts` on the final commit): bugs fixed, each with its test; tests added, and the break each one catches; suite time, contexts and test count before and after, with the harness's own rule tests named apart; the parts installed and the lines the team now owns (`git diff --stat`); what is recorded and not fixed; what you tried and took back.

## Apply it

1. Run the script from the project root. Preview with `--dry-run` first:
   ```bash
   python3 ${CLAUDE_SKILL_DIR}/scripts/apply_harness.py . --dry-run
   python3 ${CLAUDE_SKILL_DIR}/scripts/apply_harness.py .
   ```
   `${CLAUDE_SKILL_DIR}` is this skill's folder. Codex doesn't set it, so there use the folder this `SKILL.md` is in. Run it in the folder with the `pom.xml`, `build.gradle` or `build.gradle.kts`; on Gradle the gates go in `gradle/harness.gradle`, and in a larger repository the CI workflow, settings and hooks go to the repository root.

   Before the dry run, read what settles the options: the build file and the JDK it targets, the base package's subpackages (layers or modules), the formatter, the test setup, `.github/workflows` and any `.claude/` or `.codex/` settings. Recommend options from what you read, naming the code that decides each. Then show the user the dry run's list, every file it adds or patches grouped as build, rule tests, agent settings and hooks, CI and project skills, and the exact command you will run, so they can see what changes and rerun it. Ask only what the repository can't settle.

   Settle the options with the user before the real run. `references/apply-options.md` describes each, what the script adds and keeps, when it stops, and its limits:
   - `--areas` installs only some parts (`modules`, `design`, `correctness`, `null-safety`, `tests`, `determinism`, `observability`). On an existing codebase, name the parts whose findings the team will act on: every other rule is code the team owns and a record nobody reads. On a rerun it adds to the parts installed: to add tests, pass `--areas tests`. Pass `--replace-areas` only when the user asks to remove a part, and say which rules go.
   - `--guardrails` adds the Claude Code and Codex hooks, this plugin's entry in the shared settings, and the CI check that fails a pull request which weakens a rule. For a team whose agents finish turns with failing gates or edit the rules. The Stop hook compiles and runs the rule tests each time a turn ends with changed code, minutes on a large project, so measure `./mvnw test-compile` first and tell the user. `--no-guardrails` removes them, but leaves the settings' permissions and plugin entry.
   - `--nullaway all` or `marked` adds null checks at compile. It rejects code in most packages of a codebase never checked for nulls: `marked` checks only `@NullMarked` packages, so the team adopts it package by package.
   - `--observability` adds the observability pack, for a team that wants agents to check what the running app did. Ask the user whether they want it. It changes the running app (it narrows actuator exposure and adds a filter that logs handled 5xx), so without a yes a first install leaves it out; say so in the setup report. `LogLeakCheck`, which fails a test that logs an email or credential, comes with every install.
   - `--formatter` adds Spotless to a build without a formatter. A whole install adds it by itself; one with `--areas` leaves it out, since its first run rewrites most files of an existing codebase. Ask the user before you pass it there, and pass `--no-formatter` when a whole install shouldn't bring one.
   - `--no-modules` when the base package's subpackages are layers (`controller`, `service`, `domain`) rather than modules.
   - `--parallel-tests` (experimental: tried on one real codebase, about a fifth faster) runs test classes side by side in one JVM, with Spring tests taking turns. Ask the user whether they want it, like `--observability`; without a yes, leave it off and say so in the setup report. It turns on two rules that are never recorded: Spring tests hold `@ResourceLock("spring-context")`, and tests that change JVM-wide state hold its lock. When to turn it on: [references/apply-options.md](references/apply-options.md).
   - On a build that targets Java 17 to 20 NullAway can't run unless the build uses JDK 21.0.8 or later, which Error Prone needs.

   A rerun without these flags keeps the last install's choices. The script stops, and says what to merge by hand, on a multi-project Gradle build, a build that already runs Error Prone, or a `<pluginManagement>` that configures the compiler.
2. If the script's last line names a formatter (`./mvnw spotless:apply`, or the project's own), run it and commit the result on its own, so the reformat stays out of later diffs. On an existing codebase, add that commit's hash to `.git-blame-ignore-revs` so `git blame` skips it.
3. Get `./mvnw verify` green. New code must meet the gates; code that already fails them is recorded, not rewritten:
   - If there are only a few findings, fix them with the user. Each NullAway finding is a question about what a missing value means, so don't guess.
   - Otherwise run `python3 ${CLAUDE_SKILL_DIR}/scripts/baseline.py .`. With NullAway on, it marks each method and constructor NullAway rejects today `@NullUnmarked` (the whole class when an error sits outside a method, such as a field initialised to `null`), records today's `CodeRulesTests`, `DesignRulesTests` and `UnusedCodeTests` violations in `src/test/resources/archunit_store`, and today's module-boundary violations in `src/test/resources/modulith_store`. New code, and the rest of a class with a marked method, are checked in full, and a fixed violation drops out of the record. NullAway skips all of a marked method or class, including code added to it later, so remove `@NullUnmarked` once the code is fixed; the template `AGENTS.md` tells agents to try when they change one. When an update of the harness adds rules, run `baseline.py` again: a rule the record doesn't list fails on existing code too, and the rerun records only the new rules' violations. A rule whose reason was reworded keeps its record, since the record is matched on what the rule checks, the text before "because"; one whose check text changed counts as new.
   - The record accepts real bugs along with clean-up work, so fix those first (step 2 of [On an existing codebase](#on-an-existing-codebase)) and look at what is left before committing it: show the user the count per rule. Large clean-ups can stay recorded: `Clock`, shared test configuration, module boundaries, `@NullUnmarked` marks. A rule is fully in force once its file in `archunit_store`, which `stored.rules` names, is empty; name in the result each runtime rule that still has violations recorded.
   - `BuildSetupTests`, `ConfigurationKeysTests` and `LogLeakCheck` have no record, so fix what they report before `verify` can pass. `baseline.py` doesn't run them. `LogLeakCheck` fails the project's own tests where the code logs an email address or a credential: log the internal id there, and search for the same log call in code no test reaches.
   When a build fails, `baseline.py` names the known causes it finds in the output (a Lombok too old for the JDK, a test JVM out of heap or killed) and saves the whole output to `target/harness-build.log` (`build/` on Gradle).
   Don't suppress warnings or skip tests to get green. With `--guardrails`, the Stop hook only blocks on problems in files the agent changed, but until `verify` is green it can't fully check those either.
4. Draft the `Modules`, `Run and test` and `Team conventions` sections of `AGENTS.md` from the code, then go through them with the user. Read the packages, the pom, compose files, the test setup, and repeated patterns such as error handling, DTO mapping and naming. Write only what an agent would get wrong without being told: one line per module, naming the section of the project's glossary (`GLOSSARY.md` or `CONTEXT.md`) it owns, the commands and services the app needs, and the conventions the code follows. Mark each convention you inferred `(inferred)`; the user confirms or deletes it. Leave out generic Spring advice and anything the code makes obvious, and keep the file short: every session reads all of it. On a codebase with history, run the `git log` command in `REVIEW.md`'s Risk comment and propose the packages past fixes touched most as a High line there; the user keeps or drops each. On a real codebase, fixes clustered in short files that call external systems and in configuration, not in long files.
5. Commit the harness on its own so the team can revert it. Include `.claude/` (use `git add -f .claude/harness.lock` if ignored). Commit the baseline separately, including marked classes, `archunit_store` and `modulith_store`. Give bug fixes, formatting and the drafted `AGENTS.md` sections their own commits.
6. If `baseline.py` marked classes, tell the user how many and offer to clear them, one package per branch, starting with the package with the most marks. When they agree, or ask later, follow `references/clear-nullaway.md`.
7. On an existing codebase, find the files where comments make up a large share of the lines, often DTOs and records. Agents write comments as densely as the code they read, so the comment rule in `AGENTS.md` holds only once those files follow it. Offer to prune them module by module, each module in its own pull request, with `code-reviewer`'s comment pass: it changes only comments.
8. Offer a project verification skill, which proves behaviour the gates can't see. Read the repository and recommend one generator from pstack. Only the user can start them:
   - The app has a UI, or signs users in with `oauth2Login`: `/pstack:create-verification-skill`. It generates a skill that drives the real app and saves evidence. For a browser app, tell it to follow `references/browser-verification.md`.
   - The riskiest code is a state machine, retries, idempotency or concurrent updates: `/pstack:create-formal-verification-skill`. It checks one property of that code against every case in a stated scope.
   - Both apply: start with the first; the second can follow in its own pull request.
   If the project has `docs/observability.md`, tell the generator to read it, so journeys also check for server errors the page hides.
   If pstack isn't installed, say so and skip this step. Adding the skill to `AGENTS.md` doesn't make agents use it. They verify when the task asks for proof, so tell the team to ask for it in the task.

## Rerunning

Rerun the script after updating this plugin. It adds what the project is missing, updates the files it owns that nobody has edited since (tracked in `.claude/harness.lock`), names each edited one to merge by hand, and raises the tool versions it pinned. A file the team deleted stays deleted, unless its flag or its part in `--areas` asks for it again. The skills earlier releases copied into projects (`fix-audit`, `move-code`, `db-migration`) go unless edited: the first two are skills of this plugin now, and `AGENTS.md` holds the migration rule. Run `./mvnw verify` after, since a newer checker can find new errors.

Releases up to 2.6 asked for `spring.task.scheduling.shutdown.await-termination` and `spring.task.execution.shutdown.await-termination`, and were wrong to. By default Spring already lets running work finish, for up to `spring.lifecycle.timeout-per-shutdown-phase` (30 s), before it closes the connection pool. The execution setting closes the pool under a running `@Async` task instead, so offer to remove it. The scheduling setting makes tests on Framework 7.0.8 and 7.0.9 wait out the whole period each time Spring closes a cached context. On virtual threads (`spring.threads.virtual.enabled`), keep it for a `fixedRate` job, which the default doesn't wait for, and tell the user that `@Async` work is not waited for either way.

Commit each rerun and its baseline separately as in step 5. If the user asks to remove the harness, follow [Removing the harness](references/apply-options.md#removing-the-harness).

Don't copy harness files into a project by hand. Details in `references/apply-options.md`.

## What each piece does

`references/pieces.md` describes every file the harness adds, and `references/gates.md` each gate in detail. In short:

- `AGENTS.md` (imported by `CLAUDE.md`) tells both tools how the repository works and how to fix each gate; `REVIEW.md` tells reviewers what to report.
- The gates in `./mvnw verify`: the formatter check and, when asked for, NullAway at compile, then `ConfigurationKeysTests`, `BuildSetupTests`, `CodeRulesTests`, `DesignRulesTests`, `UnusedCodeTests` and `ModuleBoundariesTests`. `HarnessSupport` reads the compiled classes once for all of them; the project's own ArchUnit tests can use it too.
- With `--guardrails`, hooks for Claude Code and Codex: `verify-on-stop.sh` runs the fast gates on the session's files when a turn ends; `guard.sh` refuses destructive git commands and edits to the rule tests, records and migrations on main.
- CI: `verify.yml` runs the gates on every pull request when no workflow does. With `--guardrails`, `harness-integrity.yml` fails a pull request that weakens a gate; `check-file-size.sh` fails a source file over 20 KB that a pull request adds or grows.
- Project skills: `add-rule` and, for a project of modules, `add-module`.
- Scripts: `assess.py`, `baseline.py`, `fix_nullaway.py`, `report.py` and `serve.py`.
