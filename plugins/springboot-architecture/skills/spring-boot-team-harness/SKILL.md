---
name: spring-boot-team-harness
description: "Use when a team wants every developer's coding agent (Claude Code or Codex) to follow the same rules and coding conventions on a Maven or Gradle Spring Boot 4 repository: setting up AGENTS.md, coding standards, guardrails, shared agent settings, or build and CI checks that agents must pass before code merges. It adds ./mvnw verify or ./gradlew build gates that fail on null-safety bugs (NullAway with JSpecify), module-boundary breaches (Spring Modulith), unknown or deprecated Boot property keys, Spring mistakes that compile (ArchUnit), design rules from the classic books (dependency direction, dual writes, parameter counts) and unformatted code, Claude Code and Codex hooks that run those gates before a turn ends, and a CI workflow. Also use to assess or audit an existing Spring Boot codebase before adopting the harness: a report of what the gates would find, grouped by cause, with which parts to apply; and to clear the @NullUnmarked marks baseline.py left."
---

# Spring Boot team harness

The harness steers the agent in three places. `AGENTS.md` tells it how this repository works before it starts. Hooks check its work before a turn ends, so it fixes its own mistakes. `./mvnw verify` (`./gradlew build` on Gradle) in CI holds the same gates for every developer and every tool. Rules live in the build wherever they can: a gate holds whoever writes the code and costs no context.

## Assess it first

On an existing codebase, show the team what the harness would find before applying it. Read `references/assess.md` first: it says what the report holds, how to check its causes against the code, the `conclusions.json` you write, and how to draw and serve the page.

```bash
python3 ${CLAUDE_SKILL_DIR}/scripts/assess.py .
```

It assesses the last commit in a temporary git worktree, so uncommitted and untracked files neither change the project nor reach the report. Open with that when you present it: name the commit assessed and say local edits were left out. Lead with at most three causes you checked against the code, not the counts.

## Apply it

1. Run the script from the project root. Preview with `--dry-run` first:
   ```bash
   python3 ${CLAUDE_SKILL_DIR}/scripts/apply_harness.py . --dry-run
   python3 ${CLAUDE_SKILL_DIR}/scripts/apply_harness.py .
   ```
   `${CLAUDE_SKILL_DIR}` is this skill's folder. Codex doesn't set it, so there use the folder this `SKILL.md` is in. Run it in the folder with the `pom.xml`, `build.gradle` or `build.gradle.kts`; on Gradle the gates go in `gradle/harness.gradle`, and in a larger repository the CI workflow, settings and hooks go to the repository root.

   Before the dry run, read what settles the options: the build file and the JDK it targets, the base package's subpackages (layers or modules), the formatter, the test setup, `.github/workflows` and any `.claude/` or `.codex/` settings. Recommend options from what you read, naming the code that decides each. Then show the user the dry run's list, every file it adds or patches grouped as build, rule tests, agent settings and hooks, CI and project skills, and the exact command you will run, so they can see what changes and rerun it. Ask only what the repository can't settle.

   Settle the options with the user before the real run. `references/apply-options.md` describes each, what the script adds and keeps, when it stops, and its limits:
   - `--observability` adds the observability pack, for a team that wants agents to check what the running app did. Ask the user whether they want it. It changes the running app (it narrows actuator exposure and adds a filter that logs handled 5xx), so without a yes a first install leaves it out; say so in the setup report. `LogLeakCheck`, which fails a test that logs an email or credential, comes with every install.
   - `--no-modules` when the base package's subpackages are layers (`controller`, `service`, `domain`) rather than modules.
   - `--parallel-tests` (experimental: tried on one real codebase, about a fifth faster) runs test classes side by side in one JVM, with Spring tests taking turns. Ask the user whether they want it, like `--observability`; without a yes, leave it off and say so in the setup report. It turns on two rules that are never recorded: Spring tests hold `@ResourceLock("spring-context")`, and tests that change JVM-wide state hold its lock. When to turn it on: [references/apply-options.md](references/apply-options.md).
   - `--areas` applies only some parts (`modules`, `design`, `correctness`, `null-safety`, `tests`, `determinism`, `observability`), for a team that adopts the harness a part at a time. On a rerun it adds to the parts installed: to add tests, pass `--areas tests`. Pass `--replace-areas` only when the user asks to remove a part, and say which rules go.
   - `--nullaway marked` on an existing codebase with many null findings: NullAway then checks only `@NullMarked` packages.
   - On a build that targets Java 17 to 20 the script leaves NullAway out, since Error Prone compiles only on JDK 21.0.8 or later. If the team already builds on JDK 21, recommend `--nullaway all` or `marked`.

   A rerun without these flags keeps the last install's choices. The script stops, and says what to merge by hand, on a multi-project Gradle build, a build that already runs Error Prone, or a `<pluginManagement>` that configures the compiler.
2. Run the formatter the script names in its last line (`./mvnw spotless:apply`, or the project's own) and commit the result on its own, so the reformat stays out of later diffs. On an existing codebase, add that commit's hash to `.git-blame-ignore-revs` so `git blame` skips it.
3. Get `./mvnw verify` green. New code must meet the gates; code that already fails them is recorded, not rewritten:
   - If there are only a few findings, fix them with the user. Each NullAway finding is a question about what a missing value means, so don't guess.
   - Otherwise run `python3 ${CLAUDE_SKILL_DIR}/scripts/baseline.py .`. It marks each method and constructor NullAway rejects today `@NullUnmarked` (the whole class when an error sits outside a method, such as a field initialised to `null`), records today's `CodeRulesTests`, `DesignRulesTests` and `UnusedCodeTests` violations in `src/test/resources/archunit_store`, and today's module-boundary violations in `src/test/resources/modulith_store`. New code, and the rest of a class with a marked method, are checked in full, and a fixed violation drops out of the record. NullAway skips all of a marked method or class, including code added to it later, so remove `@NullUnmarked` once the code is fixed; the template `AGENTS.md` tells agents to try when they change one. When an update of the harness adds rules, run `baseline.py` again: a rule the record doesn't list fails on existing code too, and the rerun records only the new rules' violations. A rule whose reason was reworded keeps its record, since the record is matched on what the rule checks, the text before "because"; one whose check text changed counts as new.
   When a build fails, `baseline.py` names the known causes it finds in the output (a Lombok too old for the JDK, a test JVM out of heap or killed) and saves the whole output to `target/harness-build.log` (`build/` on Gradle).
   Don't suppress warnings or skip tests to get green. The Stop hook only blocks on problems in files the agent changed, but until `verify` is green it can't fully check those either.
4. Draft the `Modules`, `Run and test` and `Team conventions` sections of `AGENTS.md` from the code, then go through them with the user. Read the packages, the pom, compose files, the test setup, and repeated patterns such as error handling, DTO mapping and naming. Write only what an agent would get wrong without being told: one line per module, naming the section of the project's glossary (`GLOSSARY.md` or `CONTEXT.md`) it owns, the commands and services the app needs, and the conventions the code follows. Mark each convention you inferred `(inferred)`; the user confirms or deletes it. Leave out generic Spring advice and anything the code makes obvious, and keep the file short: every session reads all of it. On a codebase with history, run the `git log` command in `REVIEW.md`'s Risk comment and propose the packages past fixes touched most as a High line there; the user keeps or drops each. On a real codebase, fixes clustered in short files that call external systems and in configuration, not in long files.
5. Commit everything, including `.claude/settings.json`, the marked classes and `archunit_store`.
6. If `baseline.py` marked classes, tell the user how many and offer to clear them, one package per branch, starting with the package with the most marks. When they agree, or ask later, follow `references/clear-nullaway.md`.
7. On an existing codebase, find the files where comments make up a large share of the lines, often DTOs and records. Agents write comments as densely as the code they read, so the comment rule in `AGENTS.md` holds only once those files follow it. Offer to prune them module by module, each module in its own pull request, with `code-reviewer`'s comment pass: it changes only comments.
8. Offer a project verification skill, which proves behaviour the gates can't see. Read the repository and recommend one generator from pstack. Only the user can start them:
   - The app has a UI, or signs users in with `oauth2Login`: `/pstack:create-verification-skill`. It generates a skill that drives the real app and saves evidence. For a browser app, tell it to follow `references/browser-verification.md`.
   - The riskiest code is a state machine, retries, idempotency or concurrent updates: `/pstack:create-formal-verification-skill`. It checks one property of that code against every case in a stated scope.
   - Both apply: start with the first; the second can follow in its own pull request.
   If the project has `docs/observability.md`, tell the generator to read it, so journeys also check for server errors the page hides.
   If pstack isn't installed, say so and skip this step. Adding the skill to `AGENTS.md` doesn't make agents use it. They verify when the task asks for proof, so tell the team to ask for it in the task.

## Rerunning

Rerun the script after updating this plugin. It adds what the project is missing, updates the files it owns that nobody has edited since (tracked in `.claude/harness.lock`), names each edited one to merge by hand, and raises the tool versions it pinned. Run `./mvnw verify` after, since a newer checker can find new errors. Don't copy harness files into a project by hand. Details in `references/apply-options.md`.

## What each piece does

`references/pieces.md` describes every file the harness adds, and `references/gates.md` each gate in detail. In short:

- `AGENTS.md` (imported by `CLAUDE.md`) tells both tools how the repository works and how to fix each gate; `REVIEW.md` tells reviewers what to report.
- The gates in `./mvnw verify`: NullAway and the formatter check at compile, then `ConfigurationKeysTests`, `BuildSetupTests`, `CodeRulesTests`, `DesignRulesTests`, `UnusedCodeTests` and `ModuleBoundariesTests`.
- Hooks for Claude Code and Codex: `verify-on-stop.sh` runs the fast gates on the session's files when a turn ends; `guard.sh` refuses destructive git commands and edits to the rule tests, records and migrations on main.
- CI: `verify.yml` runs the gates on every pull request when no workflow does; `harness-integrity.yml` fails a pull request that weakens a gate; `check-file-size.sh` fails new files over 20 KB.
- Project skills: `add-module`, `add-rule`, `move-code`, `fix-audit` and, with Flyway, `db-migration`.
- Scripts: `assess.py`, `baseline.py`, `fix_nullaway.py`, `report.py` and `serve.py`.
