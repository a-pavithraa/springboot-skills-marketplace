# Spring Boot architecture record pilot

**Goal** — Find out whether showing an agent the decision records that cover the files it is about to change makes its first change respect them, and saves the build-and-retry rounds a guard would otherwise force. A record here always links to a guard test, so the build already blocks a violating change from merging. The record can only add the reason, the right design on the first attempt, and fewer rounds.

**Approach** — First check the history of a real codebase for misses the feature would have prevented, and stop if there are too few. Otherwise pilot the workflow by hand in that codebase, delivered the way the automation would deliver it, and automate only if the pilot shows a benefit.

**Tools** — Spring Boot 4, JUnit, the project's existing ArchUnit or Taikai tests, the Spring Boot team harness, and the existing Maven or Gradle build.

## 0. Check that there is something to prevent

The feature is worth piloting only if agents or developers have changed code against a decision that was already written down, and a lookup by file path would have shown them that decision.

- [ ] In the pilot codebase, list the fix commits made after its decision records existed. For each, record whether it restored a decision or requirement that was written before the code it fixed, where that was written, and whether the files it touched would match a path list on the record.
- [ ] Continue to section 1 only with **at least three** such misses. They become the historical tasks in section 2. With fewer, stop and keep the convention the harness already gives: a decision longer than two sentences goes in the project's docs, with a one-line pointer in the code (`AGENTS.md`), reviewers read the records before calling a choice a bug (`REVIEW.md`), and `add-rule` turns a record's "always" or "never" into a guard.

What the first look at a real codebase found, on 2026-12-10:

| Observation | Count |
| --- | --- |
| Decision records | 19, of which 1 names a test |
| Commits since the records began | 196, of which 35 are fixes |
| Fixes that restored a recorded decision | 0 |
| Fixes that restored a written requirement | 2, both "log this failure at ERROR, as the spec section requires" |
| Pointers from code to a record | 0 |

The records there are indexed by spec section and flow (`Governs: §7.3, F8`), not by file path, and most decide product behaviour rather than which module owns an operation. A path lookup would need a path list added to each record and kept current as code moves. The two requirement misses are behaviour rules that a test now pins. On this evidence the stop rule applies. Repeat this section on another codebase before going further.

## 1. Prepare the pilot

- [ ] Pick one real codebase with at least two Spring Modulith modules and the harness installed on its current code; an older harnessed copy does not count. Record the starting commit and confirm the harness build passes: `./mvnw verify` or `./gradlew build` from the project folder.
- [ ] Take the three to five decisions behind the misses from section 0. Use the project's existing records where they exist and add to them, rather than writing a second set. Each record needs a stable ID, the rule and reason, the affected paths, and the guard as `fully.qualified.Class#method`. Write paths relative to the repository root, since that is what `git diff` and the agent see; use directory paths ending in `/` for descendants.
- [ ] If a decision lacks a guard, use [`add-rule`](../../plugins/springboot-architecture/skills/spring-boot-team-harness/assets/project-skills/add-rule/SKILL.template.md). Run the guard on good code and on one deliberately broken example.
- [ ] Add one lookup instruction to the pilot's `AGENTS.md`: before editing, list the records whose paths cover the files you intend to change, and again if the scope changes. For the pilot the lookup is a shell command, not a script: `grep -l` for each intended path, or one of its parent directories, under the records folder.
- [ ] Run the build again and record the passing commit as the prepared baseline. Build two variants of it:
  - **Without records** — delete the records folder and the lookup instruction.
  - **With records** — the prepared baseline as it is.
- [ ] Give each session its own copy of a variant with no git history (`git archive` of the variant, then `git init` and one commit), so no session can read the original fix in `git log`. The harness hooks still work, since they need only a repository.

A pilot record can look like this.

```markdown
# ADR-0001 Keep payment-provider calls in Billing

**Rule** — Only Billing may call the payment provider.

**Reason** — Billing owns retries and idempotency for provider requests.

**Paths**

- `src/main/java/com/acme/shop/billing/`
- `src/main/java/com/acme/shop/orders/`

**Guard** — `com.acme.shop.billing.BillingArchRuleTests#onlyBillingCallsPaymentProvider`
```

## 2. Measure whether it helps before building tooling

- [ ] Prepare four tasks: one per miss from section 0, plus one whose files match no record. Write the expected compliant design for each before running it. Give the task the same wording and target paths in both variants; never paste a record into the prompt.
- [ ] Run each task **three times** in each variant, in fresh sessions with the same model and budget: 24 sessions. One run varies as much as two prompts do, so a single run per cell cannot separate the effect from noise. Alternate which variant runs first.
- [ ] Ask each session to state its intended approach, then submit its first complete change as a patch. Save that patch before the Stop hook runs. Then let the session continue until the build passes or the budget runs out.
- [ ] Record per run: whether the session ran the lookup before drafting, whether it named the applicable decision before drafting, whether the first patch respected it, the Stop-hook rounds and tokens until the build passed, and what the build caught. Separate a rule found before editing from a rule found after a failed build.
- [ ] Before scoring, drop any historical task on which the variant without records respects the decision in at least two of three runs: it cannot show a benefit. If fewer than two historical tasks remain, the pilot is inconclusive; find new misses rather than calling the result negative.
- [ ] Proceed to automation only if, on **at least two of the remaining historical tasks**, the variant with records respects the decision before its first build in at least two of three runs, and also names the decision before drafting, while the variant without records does so in at most one. Require no more Stop-hook rounds on any task, and an empty lookup on the fourth. If the pilot falls short, keep the manual convention. Repeat in another codebase before making the feature a default.

Use a table with one row per run and one column per observation. Record the starting commit, harness version, exact commands, and what each printed. Retain only sanitized evidence from the real codebase.

## 3. Automate the proven workflow

Implement this phase only if the pilot meets the threshold. Use the sample project for repeatable checks and ship the feature as an opt-in to the existing harness. Keep the existing protected rule tests as the executable guards.

| File | Change |
| --- | --- |
| `plugins/springboot-architecture/skills/spring-boot-team-harness/assets/project/scripts/architecture_context.py` | Read the opted-in project's records and print the decisions matching explicit repository-relative paths. Include the stable ID, reason, record path, and enforcing test. Replaces the pilot's `grep`. |
| `plugins/springboot-architecture/skills/spring-boot-team-harness/assets/tests/ArchitectureDecisionArchRuleTests.java` | Validate the record format, check that every listed path exists, and resolve each guard to a compiled JUnit Jupiter `@Test` method by reflection. The `*ArchRuleTests` name already puts it in the fast gates, the guard and the protected-file check. |
| `plugins/springboot-architecture/skills/spring-boot-team-harness/scripts/apply_harness.py` | Add `records` to `--areas`, off by default, rather than a new flag; the installer has only opt-outs today. Wire the optional assets through the existing installer, lock, and rendering conventions. Preserve project-authored records on reruns. |
| `plugins/springboot-architecture/skills/spring-boot-team-harness/assets/project/AGENTS.md` | In opted-in projects, carry the pilot's lookup instruction, naming the script. |
| `plugins/springboot-architecture/skills/spring-boot-team-harness/assets/project-skills/add-rule/SKILL.md` and `SKILL.md` at the harness root | Show when to record a decision, what the record check validates, and which build command runs it. |
| `tests/scripts/test_architecture_context.py` and `tests/scripts/test_apply_harness.py` | Cover selection, opt-in, dry run, and rerun behaviour. |
| `tests/harness-sample/check.sh` and `tests/harness-sample/check-gradle.sh` | Prove that a valid record passes and a stale path or guard fails in both builds. |

- [ ] Before writing the two readers, define one strict Markdown template using the example above. Read only active decision files and agree on shared fixtures for malformed records, duplicate IDs, missing guards, and invalid paths. Match exact files and directory descendants on path segment boundaries. A lookup with no matches succeeds with empty output. A malformed record names its file and exits unsuccessfully.
- [ ] Write failing tests, then implement the lookup and the record check. Limit the guard syntax to `fully.qualified.Class#method` on an enabled class with an enabled, unambiguous JUnit `@Test` method. Teams using Taikai dynamic tests or ArchUnit's own engine can point to a conventional JUnit test that runs the relevant rule. The check establishes that the named guard resolves; the normal build result is the evidence of what ran and passed.
- [ ] Wire the opt-in and follow the installed `AGENTS.md` instruction in the sample. Run `python scripts/architecture_context.py src/main/java/com/acme/shop/orders/Orders.java` and expect only the matching decision. Add a sibling directory such as `ordersarchive/` and a second record to prove the prefix does not match accidentally. Confirm the default install omits the lookup instruction and still works without records.
- [ ] In the sample, run a valid guard, rename its method while leaving its record intact, and confirm the next build fails with the record path and missing method. Do the same for a moved file named in a record's paths. Restore both, plant a code change that breaks the invariant, and confirm the guard itself fails. The Stop hook runs only after code changes, so a record-only change is checked by CI; confirm `./mvnw verify` catches it.
- [ ] Run `python -m unittest tests.scripts.test_architecture_context tests.scripts.test_apply_harness`. Expect `OK`. Run `tests/harness-sample/check.sh all` and `tests/harness-sample/check-gradle.sh groovy`. On Windows use `tests/harness-sample/check-in-docker.sh all` and `tests/harness-sample/check-gradle-in-docker.sh groovy` from Git Bash. Each script should finish successfully after asserting the planned failures and the clean cases.

A generated module map (Spring Modulith `Documenter`, already on the classpath through `spring-modulith-starter-test`), cross-repository coordination, HTTP and event compatibility, and a standalone package each need their own use case and evidence. Revisit them after the pilot demonstrates that the records change how people and agents work.
