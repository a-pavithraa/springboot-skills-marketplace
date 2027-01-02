---
name: spring-boot-team-harness
description: "Use when a team wants every developer's coding agent (Claude Code or Codex) to follow the same rules and coding conventions on a Maven or Gradle Spring Boot 4 repository: setting up AGENTS.md, coding standards, guardrails, shared agent settings, or build and CI checks that agents must pass before code merges. It adds ./mvnw verify or ./gradlew build gates that check for module-boundary breaches (Spring Modulith), unknown or deprecated Boot property keys, Spring mistakes that compile (ArchUnit), design rules from the classic books (dependency direction, events handled before commit, parameter counts) and unformatted code, a CI workflow and, when asked for, null checks (NullAway with JSpecify) and Claude Code and Codex hooks that run the gates before a turn ends. Also use to assess, audit or improve an existing Spring Boot codebase: a report of what is wrong, the runtime bugs fixed with tests, the missing tests added, and a slow test suite made faster; and to clear the @NullUnmarked marks baseline.py left."
---

# Spring Boot team harness

The harness leaves a project with fewer bugs, a test suite worth waiting for, and build rules that keep it that way. The rules come last: a rule on top of an unfixed bug only records the bug. Rules live in the build wherever they can (`./mvnw verify`, or `./gradlew build` on Gradle): a gate holds whoever writes the code and costs no context.

On a new project, go straight to [Apply it](#apply-it) with `--nullaway all`, and `--modules` when it is laid out by business area, since nothing there fails yet. Add `--guardrails` in a rerun once the modules have settled: its guard refuses edits to a module's `package-info.java`.

## On an existing codebase

Each step is its own branch and pull request, and useful if the team stops there. Settle with the user which steps to take, then do them in this order.

1. **Assess and measure.** Read `references/assess.md` first: it says how to read one workflow yourself, how to check the report's causes against the code, the `conclusions.json` you write, and how to draw and serve the page. `references/assess-details.md` explains a signal or a part of the page when you need it.
   ```bash
   python3 ${CLAUDE_SKILL_DIR}/scripts/assess.py . --measure-contexts
   ```
   It works on the last commit in temporary git clones, so uncommitted and untracked files neither change the project nor reach the report, and it times the project's own test suite before adding anything. Keep the report: later steps are compared with it, and a later assessment with `--against <that report.json>` says what was fixed since and what was only accepted or not checked. When you present it, name the commit assessed, say local edits were left out, and lead with at most three causes you checked against the code, not the counts.
2. **Fix what goes wrong at runtime.** Take the causes you settled as `bug`: few, and each with a wrong result you can name, such as a credential in a record's `toString`, a self-call that skips `@Transactional`, or a job that runs twice on two instances. Use `fix-audit`: a test that fails because of the bug, then the smallest fix. A cause that turns out `guarded` needs no change. Don't fix style here.
3. **Add the tests that are missing.** At most three to start, where a break would reach users and no test would fail: who may call each route, an endpoint that writes, a call to another service that times out or answers 500, work that runs later. `writing-springboot-tests` has a template for each. Prove each one: break the line it guards and see it fail.
4. **Make the suite faster.** Follow `references/speed-up-tests.md`, one group of tests at a time, and keep a change only when the measured time fell and the same tests still pass.
5. **[Apply the harness](#apply-it)**, with the parts whose findings the team will act on: start from the `setup` you recommended in step 1.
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

   Settle the options with the user before the real run. Read the section of `references/apply-options.md` on each one you recommend or the user asks about.

   | Option | Adds | When |
   |---|---|---|
   | `--areas` | only the parts named: `modules`, `design`, `correctness`, `null-safety`, `tests`, `determinism`, `observability` | On an existing codebase, name the parts whose findings the team will act on. A rerun adds to them; `--replace-areas` removes rules, so only when the user asks |
   | `--guardrails` | hooks for Claude Code and Codex, and a CI check on pull requests that weaken a rule | Agents finish turns with failing gates or edit the rules. The Stop hook runs the rule tests at the end of each turn that changed code: time `./mvnw test-compile` first and tell the user |
   | `--nullaway all` or `marked` | null checks at compile | `marked`, package by package, on a codebase never checked for nulls |
   | `--modules` | module boundary checks | The base package's subpackages are business areas, not layers. [How to tell](references/apply-options.md#modules-areas-and-nullaway-scope) |
   | `--observability` | tracing, logs, metrics and a local Grafana | Only on the user's yes: it changes the running app |
   | `--parallel-tests` | test classes side by side (experimental) | Only on the user's yes |
   | `--formatter` | Spotless, which a whole install adds by itself | With `--areas`, only on the user's yes: its first run rewrites most files. `--no-formatter` keeps it out |

   Say in the setup report which options you left out, and why the packages are or aren't modules. A rerun without these flags keeps the last install's choices. When the script stops, it says what to merge by hand.
2. If the script's last line names a formatter (`./mvnw spotless:apply`, or the project's own), run it and commit the result on its own, so the reformat stays out of later diffs. On an existing codebase, add that commit's hash to `.git-blame-ignore-revs` so `git blame` skips it.
3. Get `./mvnw verify` green. New code must meet the gates; code that already fails them is recorded, not rewritten. Don't suppress warnings or skip tests to get there.
   - If there are only a few findings, fix them with the user. Each NullAway finding is a question about what a missing value means, so don't guess.
   - Otherwise read `references/baseline.md` and run `python3 ${CLAUDE_SKILL_DIR}/scripts/baseline.py .`. It marks what NullAway rejects today `@NullUnmarked` and records today's violations of the other rules; new ones still count.
   - The record accepts real bugs along with clean-up work, so fix those first (step 2 of [On an existing codebase](#on-an-existing-codebase)). Before you commit the record, show the user the count per rule, and name each rule whose mistakes break production that still has violations in it.
   - Ask the user about each line under "To decide with the team", by name. Write the reason they give in `src/test/resources/harness-rules.properties`, or fix it and delete the line. Don't make a reason up.
   - Fix what it prints under "Not recorded" and what `LogLeakCheck` and `FreshEntitiesPerRequest` report: none has a record. Name to the user what it lists under "Not checked".
   - A baseline that stopped isn't done: fix what it names and run it again. `--adopt` accepts everything there is today, so ask first.
4. Draft the `Modules`, `Run and test` and `Team conventions` sections of `AGENTS.md` from the code, then go through them with the user. Read the packages, the pom, compose files, the test setup, and repeated patterns such as error handling, DTO mapping and naming. Write only what an agent would get wrong without being told: one line per module, naming the section of the project's glossary (`GLOSSARY.md` or `CONTEXT.md`) it owns, the commands and services the app needs, and the conventions the code follows. Mark each convention you inferred `(inferred)`; the user confirms or deletes it. Leave out generic Spring advice and anything the code makes obvious, and keep the file short: every session reads all of it. On a codebase with history, run the `git log` command in `REVIEW.md`'s Risk comment and propose the packages past fixes touched most as a High line there; the user keeps or drops each. On a real codebase, fixes clustered in short files that call external systems and in configuration, not in long files.
5. Commit the harness on its own so the team can revert it. Include `.claude/` (use `git add -f .claude/harness.lock` if ignored). Commit the baseline separately, including marked classes, `archunit_store`, `harness_store`, `modulith_store` and `harness-rules.properties`. Give bug fixes, formatting and the drafted `AGENTS.md` sections their own commits.
6. If `baseline.py` marked classes, tell the user how many and offer to clear them, one package per branch, starting with the package with the most marks. When they agree, or ask later, follow `references/clear-nullaway.md`.
7. On an existing codebase, find the files where comments make up a large share of the lines, often DTOs and records. Agents write comments as densely as the code they read, so the comment rule in `AGENTS.md` holds only once those files follow it. Offer to prune them module by module, each module in its own pull request, with `code-reviewer`'s comment pass: it changes only comments.
8. Offer a project verification skill, which proves behaviour the gates can't see. Read the repository and recommend one generator from pstack. Only the user can start them:
   - The app has a UI, or signs users in with `oauth2Login`: `/pstack:create-verification-skill`. It generates a skill that drives the real app and saves evidence. For a browser app, tell it to follow `references/browser-verification.md`.
   - The riskiest code is a state machine, retries, idempotency or concurrent updates: `/pstack:create-formal-verification-skill`. It checks one property of that code against every case in a stated scope.
   - Both apply: start with the first; the second can follow in its own pull request.
   If the project has `docs/observability.md`, tell the generator to read it, so journeys also check for server errors the page hides.
   If pstack isn't installed, say so and skip this step. Adding the skill to `AGENTS.md` doesn't make agents use it. They verify when the task asks for proof, so tell the team to ask for it in the task.

## Rerunning

Rerun the script after updating this plugin, then the formatter, `baseline.py` and `./mvnw verify`, since new rules and a newer checker can find new errors. It updates the files nobody has edited, and names each edited one to merge by hand. Commit each rerun and its baseline separately, as in step 5. Read [Rerunning](references/apply-options.md#rerunning) when it leaves a note, or when the project was set up with release 2.6 or earlier.

If the user asks to remove the harness, follow [Removing the harness](references/apply-options.md#removing-the-harness). Don't copy harness files into a project by hand.

## What each piece does

`references/pieces.md` describes every file the harness adds, and `references/gates.md` each gate in detail. In short:

- `AGENTS.md` (imported by `CLAUDE.md`) tells both tools how the repository works, where the app differs from Spring's defaults (asynchronous listeners, rows Hibernate hides, endpoints open by default; updated on each rerun) and which skill to load when; `REVIEW.md` tells reviewers what to report.
- The gates in `./mvnw verify`: the formatter check and, when asked for, NullAway at compile, then `ConfigurationKeysTests`, `BuildSetupTests`, `CodeRulesTests`, `DesignRulesTests`, `UnusedCodeTests` and `ModuleBoundariesTests`. `HarnessSupport` reads the compiled classes once for all of them; the project's own ArchUnit tests can use it too.
- With `--guardrails`, hooks for Claude Code and Codex: `verify-on-stop.sh` runs the fast gates on the session's files when a turn ends; `guard.sh` refuses destructive git commands and edits to the rule tests, records and migrations on main.
- CI: `verify.yml` runs the gates on every pull request when no workflow does. With `--guardrails`, `harness-integrity.yml` fails a pull request that weakens a gate; `check-file-size.sh` only warns, about a production file that the pull request takes over 30 KB, or adds 5 KB or more to when it was over.
- Project skills: `harness-gates` (what each gate checks and its fix), `test-conventions`, `finish-change` (comments, commits, review, pull request), `add-rule` and, for a project of modules, `add-module`.
- Scripts: `assess.py`, `baseline.py`, `fix_nullaway.py`, `report.py` and `serve.py`.
