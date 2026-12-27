---
name: fix-audit
description: Fixes causes and work items from a harness assessment (report.json from assess.py), one branch per item, and proves each one fixed by rerunning the assessment. Use when the user pastes a /fix-audit command from the assessment page, names cause ids such as C-3f2a1b0c or work item ids such as W-3f2a1b0c, or asks to burn down the findings an assessment reported.
---

# Fix assessment items

The user gives a `report.json` path and one or more ids. A cause (`C-...`) is what one change fixes, such as every use of one module's internal type, and may span modules; a work item (`W-...`) is one rule in one module. The report lists them under `causes` and `work_items`, each with its rule, action, module or modules, and the ids of its findings under `findings`, where each finding has a `detail` line naming the code; `python3 <assess_script> --show <report folder> <id>` prints an item's findings. The report also records `assess_script`, the assessment script, and `project_path`.

Before taking an item, read `conclusions.json` beside the report, if there is one. A cause concluded `false-positive`, or `guarded` with a `proved` run, has nothing to fix: skip it and say so, with its `why`.

If the user gives no ids, list the report's largest causes with their action, rule, modules and count, and ask which to take. Take the items one at a time, in the order given.

## For each item

1. Start a branch from the default branch named after the item, such as `fix/W-3f2a1b0c`. One item per branch and per pull request.
2. Read every finding's `detail` and the code it names before you change anything. The findings of one item share a cause; find it and fix that, not each line.
3. Act on the item's `action`:
   - **fix**: change the code until the rule holds. The rule's failure message, in `CodeRulesTests`, `DesignRulesTests`, `UnusedCodeTests` or `ModuleBoundariesTests`, says what to do instead. When the fix needs a design decision the message doesn't settle, such as where a seam goes or which module owns a type, stop and ask the user, with the options you see.
   - **encode**: each finding is a comment that states a constraint. Use the `add-rule` skill to make the constraint a test, or make it a type the compiler checks, then delete the comment. If the comment's claim is false today, delete it and say so.
   - **prune**: delete commented-out code, and comments that narrate the code or apologise for a workaround. A comment flagged as naming code that is gone: search for the name first, then rewrite the comment to what the code does now or delete it. When a workaround comment names a real defect, fix the defect in this change or leave the comment and say why.
   - **strengthen**: each finding is a test method with no recognized assertion, whose expected values all also appear in a stub, swallows an exception, accepts any exception, or skips itself on an assumption. First name a wrong result the test would let through. When there is none, because starting up or not throwing is the check, or a person reads the output, say so and leave the test alone: an added `assertDoesNotThrow` proves nothing new. `--check` still counts it, so report the item as done except for the tests you left on purpose. Otherwise read the code it tests and make it assert the outcome a caller relies on: the value computed, the state saved, the exception the code really throws. A test that only proves a call is passed on can stay when passing it on is the behaviour; say so for each one you keep. Deleting a test fails the check, since the module loses a test method; if one is truly worthless, ask the user first.
   - **cover**: each finding is code that runs later, on another thread or a schedule, and no test refers to its class. First look for a test that already proves its outcome without naming it (a workflow test that commits and waits for the effect); if one does, conclude `guarded` in `conclusions.json` beside the report, with that test file as `where` and the assertion in `why`, and write nothing. Otherwise write the test with `writing-springboot-tests` (`async-work-test.java`, or the message-listener and event templates): trigger the work the way production does, wait for its outcome with `await().atMost(...)` or `Scenario`, and assert what a caller relies on. A test that calls a listener method directly is fine when the threading isn't the point; say which you wrote. A test that returns before the work it started finishes leaks that work into a later test class.
4. These don't count as a fix, and the harness refuses most of them: editing a rule test, `archunit_store`, `modulith_store`, `archunit.properties` or a module's `package-info.java`; `@Disabled`; `@NullUnmarked`; `@SuppressWarnings`; a pattern in `archunit_ignore_patterns.txt`; a check turned off in the build file; deleting or weakening a test; moving the code to another module or behind a new name so the rule no longer sees it.
5. Run `./mvnw verify` (`./gradlew build` on Gradle). A fixed violation drops out of `archunit_store` or `modulith_store` when the tests run: commit that change to the record with the fix. The integrity check allows a record to shrink.
6. Commit, then prove the item fixed on that commit:
   ```bash
   python3 <assess_script> <project_path> --check <item id> --against <report.json>
   ```
   Add `--judge jev` when the report you were given was made with it: a finding only Jev found reads `INCONCLUSIVE` without it, and the check fails. It builds the last commit in a clone, so commit first. It exits 1 unless the item has no findings left, no new finding appeared under its rule or in its modules, and its modules kept all their test methods. It also fails a finding that is gone while its line, itself the mistake, is unchanged. Where it says `with the flagged line unchanged`, name in your report the change that fixed them. Fix what it reports and run it again. A line starting `note` is a finding elsewhere that this item didn't cause; mention it, don't fix it here. A `WARN full-application test configurations rose` line means your change gave a `@SpringBootTest` a configuration no test had before, so the suite starts one more application context; it doesn't fail the check. Fold the new setting into the shared test annotation, or say in your report why the new configuration is needed.
7. Report the item id, what the cause was, what you changed, and the check's output. For a test item, report the check and the evidence from the table below separately: a finding that disappeared is not by itself a test that catches the bug. Ask the user before you push or open a pull request.

## Evidence a test change needs

The check proves the finding is gone. These prove the tests still catch what they should; get the one that fits before you call a test item done:

| The change | Evidence |
| --- | --- |
| Strengthen an assertion | The test asserts a value, a state change or a failure a caller sees, and fails when you break the line it guards |
| Add a test for code nothing covered | The test's name and its focused run, red with the line broken and green without |
| Move a test to a smaller scope (a slice instead of the whole app) | Its assertions still hold, including security, filters, JSON and exception handling |
| Move settings to the shared test annotation | The settings mean the same, and the tests that use the annotation pass together in one run |
| Stabilise a flaky test | A `Clock`, a wait with a limit, or state the test owns replaces what varied, and the test passes repeated runs |
