# Spring Boot skills developer experience review

Reviewed the December 12 working tree, including pending edits. The strongest first experience would be a developer asking about one change, seeing a failing test that proves a Spring-specific mistake, and deciding whether to keep a check for it. Today the most prominent path asks the team to adopt a large set of conventions before seeing that result.

## Four reproduced problems

Frequency estimates apply within the affected workflow. Impact measures the cost to the developer. Both use a 1–10 scale. These are judgments from fixtures, without production usage data. Paths below are relative to `plugins/springboot-architecture/skills/` unless stated otherwise.

| Priority | Problem | Frequency | Impact | Product |
| --- | --- | ---: | ---: | ---: |
| 1 | The new-project checker rejects the generated Gradle setup | 9 | 7 | 63 |
| 2 | An ordinary refresh expands a partial install | 7 | 8 | 56 |
| 3 | A migration check can pass without examining the relevant build | 6 | 9 | 54 |
| 4 | A manual release job suppresses PR verification | 5 | 9 | 45 |

### 1. Make creation and verification agree

In a temporary copy of `tests/harness-sample/project`, replace the POM with `build.gradle` using the existing `GROOVY_BUILD` fixture in `tests/scripts/test_apply_harness.py`. Run the harness, then `creating-springboot-projects/scripts/check_new_project.py` on the result. The harness exited 0 and declared ArchUnit 1.5.1 in `gradle/harness.gradle`. The checker exited 1 with “An ArchUnit test exists, but the build file has no com.tngtech.archunit test dependency.”

The checker reads only root build files at lines 156–161 and searches their text at line 115. A developer following the failure could add a duplicate dependency. Include the harness script when the build applies it. Test Groovy and Kotlin DSL with an applied script, then remove the apply line while leaving the script on disk and require failure. Handle version catalogs separately when the declaration cannot be resolved statically.

### 2. Preserve the team's choices through updates

Run `spring-boot-team-harness/scripts/apply_harness.py PROJECT --areas correctness` and then the same command without flags. On the sample with an existing workflow, the first run added 25 files. The second added 17 more, including a module boundary test, telemetry Java code and Compose configuration. Starting with `--no-modules --no-observability` produced the same expansion. For a layered service this can introduce checks against a module structure the creator deliberately excluded.

At lines 1212–1223, omitted flags restore defaults. Line 1130 recovers only the rule selection. The existing test near `tests/scripts/test_apply_harness.py:661` passes both opt-outs again. Save the selected areas and explicit overrides with the installation state. Define how older installs are inferred and show any uncertain expansion in the preview. Test a bare refresh twice and an explicit expansion once, comparing dependencies, generated files and enabled rules.

### 3. Distinguish a clean migration from an incomplete scan

Create a root `settings.gradle` with `include 'app'`, a root build declaring Boot 4.1.1 with `apply false`, and an app build containing `testImplementation 'org.testcontainers:postgresql:1.20.0'` in its dependencies. Run `springboot-migration/scripts/scan_migration_issues.py PATH --check`. At the root it exited 0. Inside app it exited 1 and identified the old PostgreSQL artifact. An empty directory also printed “CHECK PASSED” after warning about the missing build.

Lines 175–203 scan nested Maven builds and only root Gradle builds. Lines 1063–1068 decide success from critical findings alone. Print the builds examined. Scan included Gradle projects where resolvable and return a distinct incomplete status when the build is missing or the scan cannot cover the declared modules. Avoid treating unrelated examples and generated builds as included projects. Test an empty directory, a clean single build and a broken child under both DSLs.

### 4. Verify that CI actually runs the gates

Give the sample only a `workflow_dispatch` release workflow running `./mvnw -DskipTests package`. Applying the harness reported “already runs Maven in CI” and created no PR build. The integrity workflow still appeared, but it does not run the verification suite.

In `spring-boot-team-harness/scripts/apply_harness.py:1158` a Maven or Gradle token counts as coverage. Check the PR trigger, command, task, skip flags and project directory. For reusable workflows or expressions that cannot be evaluated, report uncertainty and offer the dedicated job. Preserve user workflows. Test the release-only case, a sibling service, and a matching PR build that should stay unduplicated.

## What to simplify

| Area | Keep | Change |
| --- | --- | --- |
| Getting started | Five first-party skills and a separate optional ecosystem | Put five task prompts before the gate inventory. Start GUIDE.md with the core install. Its current opening installs extras and describes automatic updates alongside Codex, which takes a local copy. Explain refresh separately for each tool. |
| Creating projects | Boot dependency checks and a working smoke test | Offer a small service and a team setup. Disclose CI, hooks, runtime dependencies and file changes before applying the team setup. Keep one stable command for teams that already chose it. |
| Team harness | Temporary-worktree assessment, baseline for existing violations and actionable errors | Show the assessed commit and excluded local edits up front. Lead with three verified causes. Move signal inventories, dashboard details and the long gate table into references. Update the docs test to check linked coverage so it permits a short entry point. |
| Enforcement | Checks tied to a demonstrable failure such as a self-call bypassing a transaction | Let teams opt into parameter limits, 20 KB file limits and numbered-name rules. Report the policy owner and override process. A size threshold alone gives weak evidence for splitting a class. |
| Writing tests | Real broker and database fixtures, rollback and replica races | Start from a contract clause and the cheapest test that can disprove it. Use a real broker for delivery semantics, two instances for shared state and PIT when surviving mutations would change the decision. |
| Reviewing code | REVIEW.md, the entry-point trace and the five-finding limit | Give each high-impact finding a reproduction command or the specific missing prerequisite. Keep optional fresh-context review from stalling an inline review. |
| Migration | Scanner before edits and a repeatable final check | Include a coverage summary and separate mechanical renames from behavior that needs a test. Show the first failing module and the command to recheck it. |

## A first experience worth shipping

Use the existing sample to demonstrate one bug from discovery to prevention. Add a small failing fixture where an internal call bypasses a transactional boundary and a second write fails. Assert the first write did not survive. Ensure the test itself has no wrapping transaction. Show the observed row count before and after the fix, then the specific harness rule that would catch recurrence. Keep the clean sample unchanged by applying the fixture in a temporary copy.

Suggested first prompts for the README are below.

| Goal | Prompt |
| --- | --- |
| Review a branch | Review this diff for Spring proxy and transaction bugs. Trace one failure from the request to persisted data. Leave files unchanged. |
| Test a change | Prove that a failed second write rolls back the first. Show why the test fails before the fix. |
| Upgrade | Scan this service for Boot 4 blockers. List the builds checked and propose the smallest first change. |
| Start a service | Create a Boot 4 orders endpoint with a passing HTTP smoke test. Preview the team setup separately. |
| Adopt checks | Assess the last commit in a temporary worktree. Show three verified problems and preview the smallest relevant set of checks. |

## How to decide what earns its place

The repository already has useful counterexamples. Trial 10 roughly doubled tokens for the same planted bug. Trial 11 caught four or five broker edge cases against one. Trial 12 initially lost two cases through template imitation and recovered to parity after revision. Trial 19 showed value from AGENTS.md with no incremental catch from the Stop hook in that run. Keep the hook available and measure its incremental catches and latency before making stronger claims.

1. Ship the four regression cases first. Run the creator, harness and checker together on Maven, Groovy and Kotlin DSL fixtures. Include a second run and a deliberate break.
2. Trial the smaller onboarding path against the current one. Measure time to first reproduced failure, unexpected files changed, commands needed and whether the developer can explain the result.
3. Repeat the broker, unseen-edge and review trials on both supported agent environments. Use the same starting commit and model within each comparison. Include clean controls. Report true defects caught, false alarms, elapsed time and tokens separately. Keep single runs labelled exploratory.
4. Add a new skill only when a repeated developer task still fails with the current five. First test whether a fixture, a narrower trigger or one reusable command closes the gap.

## Verification scope

`python -m unittest tests.scripts.test_check_new_project tests.scripts.test_scan_migration_issues tests.scripts.test_install tests.scripts.test_docs` ran 51 tests and printed OK. The reproductions above used temporary projects and Python scripts. The Codex installer copied all five skills to a temporary CODEX_HOME. No Java builds, Docker runs, live agent comparisons or hosted CI executions were performed. The recommendations and sample transaction demo are proposals.
