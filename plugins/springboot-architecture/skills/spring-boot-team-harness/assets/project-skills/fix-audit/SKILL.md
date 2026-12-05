---
name: fix-audit
description: Fixes work items from a harness assessment (report.json from assess.py), one branch per item, and proves each one fixed by rerunning the assessment. Use when the user pastes a /fix-audit command from the assessment page, names work item ids such as W-3f2a1b0c, or asks to burn down the findings an assessment reported.
---

# Fix assessment items

The user gives a `report.json` path and one or more work item ids. The report lists each item under `work_items`, with its rule, module, action and the ids of its findings under `findings`, where each finding has a `detail` line naming the code. The report also records `assess_script`, the assessment script, and `project_path`.

If the user gives no ids, list the report's items with their action, rule, module and count, and ask which to take. Take the items one at a time, in the order given.

## For each item

1. Start a branch from the default branch named after the item, such as `fix/W-3f2a1b0c`. One item per branch and per pull request.
2. Read every finding's `detail` and the code it names before you change anything. The findings of one item share a cause; find it and fix that, not each line.
3. Act on the item's `action`:
   - **fix**: change the code until the rule holds. The rule's failure message, in `CodeRulesTests`, `DesignRulesTests`, `UnusedCodeTests` or `ModuleBoundariesTests`, says what to do instead. When the fix needs a design decision the message doesn't settle, such as where a seam goes or which module owns a type, stop and ask the user, with the options you see.
   - **encode**: each finding is a comment that states a constraint. Use the `add-rule` skill to make the constraint a test, or make it a type the compiler checks, then delete the comment. If the comment's claim is false today, delete it and say so.
   - **prune**: delete commented-out code, and comments that narrate the code or apologise for a workaround. When a workaround comment names a real defect, fix the defect in this change or leave the comment and say why.
4. These don't count as a fix, and the harness refuses most of them: editing a rule test, `archunit_store`, `modulith_store`, `archunit.properties` or a module's `package-info.java`; `@Disabled`; `@NullUnmarked`; `@SuppressWarnings`; deleting or weakening a test; moving the code to another module or behind a new name so the rule no longer sees it.
5. Run `{{VERIFY}}`. A fixed violation drops out of `archunit_store` or `modulith_store` when the tests run: commit that change to the record with the fix. The integrity check allows a record to shrink.
6. Commit, then prove the item fixed on that commit:
   ```bash
   python3 <assess_script> <project_path> --check <item id> --against <report.json>
   ```
   It builds the last commit in a worktree, so commit first. It exits 1 unless the item has no findings left, no new finding appeared under its rule or in its module, and the module kept all its test methods. Fix what it reports and run it again. A line starting `note` is a finding elsewhere that this item didn't cause; mention it, don't fix it here.
7. Report the item id, what the cause was, what you changed, and the check's output. Ask the user before you push or open a pull request.
