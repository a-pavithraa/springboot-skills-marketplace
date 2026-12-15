# Modules tab redesign: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the report's Modules tab from an inventory into a decision: which module to start with, why, and which cause to fix there first.

**Architecture:** A render-only change in `assess.py`. `render()` builds the Modules panel from `report["modules"]` (rows from `summarise()`), the causes (`causes()`) and the agent's checks (`conclusions["checked"]`). `report.json` keeps its shape, so an older report re-renders with `--render`. Two review notes shaped the design. One reviewer proposed the layout; the other amended it, and the amendments have been checked against the code (see "Decisions already made").

**Tech Stack:** Python 3 standard library, the page's own inline CSS and JS, `unittest`.

**Spec:** this document. The layout came from a review of a screenshot of the tab on a real codebase. Name none of that codebase's modules in code, tests or docs; use the sample's `orders`, `catalog` and `billing`.

**Branch:** `harness/modules-tab`, stacked on `harness/test-writing-rules` (pushed, commit `9dab95b`, no PR yet). Open this branch's PR against `harness/test-writing-rules`, not `main`.

## Global Constraints

- Repo rules (`AGENTS.md`): name no client, client project or client data; in a PR's evidence, each item names a command run on this branch and what it printed.
- Stage files by name.
- Python edits write LF: use `write_bytes`, or the Edit tool. `write_text` gives CRLF on Windows.
- Commit or push only when the user asks.
- Comments only for a why the code can't show.
- File: `plugins/springboot-architecture/skills/spring-boot-team-harness/scripts/assess.py` (called `assess.py` below). Tests: `tests/scripts/test_assess.py`, class `ReportTests`.
- One test file: `python -m unittest tests.scripts.test_assess` (about 10 s). Whole suite: `python -m unittest discover -s tests/scripts` (about 4 min on Windows; 496 OK at `9dab95b`).

## Decisions already made

1. **Priority stays weighted by gates.** The order is `summarise()`'s: `(churn + 1) × (gate findings + 1)`, then the module name.
   - A gate is a build rule: once applied, new code that breaks it fails the build. A signal is only read from the code.
   - The reviewer's `findings × (changes + 1)` would weigh them equally, so it was not taken.
   - The mismatch the reviewer found is real: the rank uses gates, but the table shows totals. It is fixed by display, not by a new formula. The Findings column shows gates first (decision 2), and the rank's tooltip states the formula.
2. **The Findings column is "gates · signals", not "new · recorded".** An assessment deletes the ArchUnit and Modulith stores (`assess.py` around line 901), and `baseline.py` records every gate finding again. So in an assessment every gate finding is "recorded", except the lock rules under "Not recorded (fix these)". A new-vs-recorded split would therefore be empty.
   - Gates count as `row["gate_findings"]`.
   - Signals count as `sum(row["areas"].values()) - row["gate_findings"]`.
   - Compute both in `render()`; `summarise()` doesn't change.
3. **The per-module pick is named "Start with", not "Fix first".** "Fix first" is already the name of the page's first tab.
4. **Bar segments are by harm, not by area.** They use the colours the Findings tab already uses:
   - colour `var(--tN)` from `HARM_OF[area]`;
   - label from `HARM[tN][0]`;
   - `tests` and `determinism` share t4, so one harm is one colour across the page.

   The scale is absolute: every bar is measured against the largest module's total. No bar is normalised to 100%.

## Review Focus

1. **A report with no agent conclusions.** "Start with" falls back to the largest cause in the module, and the status line keeps its current unchecked wording.
2. **A module whose every cause the agent marked `guarded` or `false-positive`.** "Start with" shows "nothing to fix" (a muted dash), never a cause the agent dismissed.
3. **A report with only `(root)` or `(build)` findings, or one module.** The concentration line doesn't show. Its threshold is guarded, with no division by zero.
4. **An older `report.json`** without `gate_findings` (if any), re-rendered with `--render`. Use `row.get("gate_findings", 0)`.
5. **The phone layout.** `table.stack` stacks each row into a block with `data-label` names; the new cells carry `data-label` too.

---

### Task 1: Rank, the gates · signals count, and a module count without root and build

**Files:**
- Modify: `assess.py`:
  - `render()`, the `grid` rows (around line 3055) and `modules_body` (around line 3299);
  - the tab list `("modules", "Modules", len(rows))` (around line 3334).
- Test: `tests/scripts/test_assess.py`, `ReportTests`.

**Interfaces:**
- Produces: `PROJECT_ROWS = ("(root)", "(build)")`, a module-level constant. Tasks 4 and 5 use it.

- [ ] **Step 1: Write the failing test.** The test is `test_modules_are_ranked_and_count_gates_before_signals`. Its findings:
  - `orders`: 2 gates and 1 signal;
  - `catalog`: 1 gate;
  - `(root)`: 1 gate.

  Use `summarise(findings, {"orders": 5, "catalog": 1}, {}, {})` and render. Assert:
  - the orders row has `data-label="rank">1<` and `data-label="findings"><b>2</b> · 1<`;
  - the catalog row has rank `2`;
  - the rank cell's `title` contains `(changes + 1) × (build-rule findings + 1)`;
  - the tab reads `Modules</span>` with count `2`, not `3`.

  Match the tab count against how the other tabs render theirs.
- [ ] **Step 2:** Run `python -m unittest tests.scripts.test_assess.ReportTests`. Expected: FAIL on the rank cell.
- [ ] **Step 3: Implement.**
  - Add the Rank column (`#`) after Module.
  - Rank only rows not in `PROJECT_ROWS`, in their existing order.
  - In the Findings cell, the gate count is `<b>` and the signal count follows ` · `.
  - The tab count excludes `PROJECT_ROWS`.
- [ ] **Step 4:** Run the same test. Expected: PASS. Then run the whole `test_assess`: fix any expectation that pinned the old columns, and change no behaviour you didn't intend to.

### Task 2: Area bars on one absolute scale

**Files:**
- Modify: `assess.py`:
  - `render()`: `cell()` and `peaks` (around line 2764) go; add the bar cell and a legend;
  - CSS (around lines 2065–2068): `.grid td.heat`/`.hot` go; add `.bar` rules.
- Test: `test_assess.py`.

- [ ] **Step 1: Write the failing test.** The test is `test_each_module_has_one_bar_scaled_to_the_largest_module`. Its findings:
  - `orders`: 4 findings, 3 in `modules` (t2) and 1 in `tests` (t4);
  - `catalog`: 2 in `tests`.

  Assert:
  - the orders bar's segments have `style="--w:75%;--c:var(--t2)"` and `--w:25%`;
  - catalog's single segment has `--w:50%`, because the scale is absolute: 2 of the largest 4;
  - each segment's `title` names the harm and its count, e.g. `Blocks safe change: 3`;
  - the legend lists only the harms present, in `HARM` order;
  - the page no longer contains `class="heat`.
- [ ] **Step 2:** Run it. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - The bar is one `<td class="bar" data-label="areas">` holding `<span>` segments. Each segment's width is `count / largest_total`, as a percentage.
  - Drop the per-area columns and the two comment columns: "Comment lines" and "Why comments".
  - Put the comment figures in the module name's `title`, e.g. `comment lines 12% · 3 why comments`.
  - The lead sentence "Each column is shaded against its own largest count" goes.
- [ ] **Step 4:** Run `test_assess`. Expected: PASS.
  - `test_the_page_lists_modules_by_churn_and_findings_and_escapes_details` asserts the old comment-lines cell. Move that assertion to the new `title`.

### Task 3: "Start with": the cause to fix first in each module

**Files:**
- Modify: `assess.py`:
  - `render()`: a nested `start_with(module) -> dict | None` next to `harm_of`;
  - a `start-with` cell in the grid rows.
- Test: `test_assess.py`.

**Interfaces:**
- Consumes:
  - `grouped`, the causes sorted by harm in `render()`; each has `id`, `count`, `modules: {module: count}`;
  - `checks: {cause id: {"verdict": ...}}`;
  - `title(entry)`, the plain-words rule name.
- Produces: `start_with(module)`, which returns the chosen cause or `None`.

- [ ] **Step 1: Write the failing tests.**
  - `test_start_with_prefers_a_confirmed_bug_then_an_improvement_then_the_largest_unchecked`. Three causes in `orders`:
    - A: 1 finding, verdict `bug`;
    - B: 5 findings, verdict `real`;
    - C: 9 findings, unchecked.

    Assert the orders cell links to A. Then drop A's check: it links to B. Then drop all checks: it links to C, the cause with most findings in orders.
  - `test_start_with_skips_causes_the_agent_dismissed`. The only cause in `catalog` has verdict `false-positive`; another has `guarded`. Assert the catalog cell is `<td class="start-with muted" data-label="start with">–</td>`.
  - The link is `<a href="#causes?module=orders">` followed by the escaped `title()` and the count in that module, e.g. `(5)`. The rule's method name goes in the link's `title`.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - The causes considered are `entry["modules"].get(module)`.
  - Drop verdicts `false-positive` and `guarded`.
  - The order key is `(tier, -count_in_module)`, where `tier` is 0 for `bug`, 1 for `real`, 2 for unchecked or `unknown`.
  - Verify that `#causes?module=x` opens with the module filter set: the hash handler is around line 2433.
- [ ] **Step 4:** Run `test_assess`. Expected: PASS.

### Task 4: The concentration line, shown only when it says something

**Files:** `assess.py` (`modules_body`), `test_assess.py`.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_few_modules_holding_most_findings_are_named_above_the_table`. Use 6 real modules: two hold 80 of 100 findings and the other four hold 5 each. Assert the page contains `<p class="insight">2 of 6 modules hold 80% of the findings.</p>`.
  - `test_no_concentration_line_when_findings_are_spread_or_modules_few`:
    - 6 modules with equal findings: no `class="insight"`;
    - 3 modules: none;
    - only `(root)` findings: none.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Count only real modules (not `PROJECT_ROWS`), sorted by total findings.
  - Take the smallest top `k` whose share is at least 60%.
  - Show the line only when there are at least 5 real modules with findings and `k ≤ max(1, n // 3)`.
  - Round the percentage down.
  - The current lead sentence and `start_here` stay. Trim the lead to one sentence on what the rank means.
- [ ] **Step 4:** Run `test_assess`. Expected: PASS.

### Task 5: Fold modules without findings, and give root and build their own row

**Files:** `assess.py` (grid rows, CSS), `test_assess.py`.

- [ ] **Step 1: Write the failing test.** The test is `test_quiet_modules_and_project_rows_fold_under_the_table`. It covers:
  - a module with churn but no findings;
  - a `(root)` finding and a `(build)` finding.

  Assert:
  - the main table has no row for them;
  - `<details class="quiet"><summary>1 module without findings</summary>` follows the table and holds the quiet module's row;
  - `<details class="project"><summary>Project root and build · 2 findings</summary>` holds the two project rows. They have the same cells but no rank.
- [ ] **Step 2:** Run it. Expected: FAIL.
- [ ] **Step 3: Implement.** Split `rows` into ranked, quiet and project rows, and render them through one row function. Omit a fold that would be empty.
- [ ] **Step 4:** Run `test_assess`. Expected: PASS.

### Task 6: Name the review progress as the agent's

**Files:** `assess.py`, the `status` line (around line 3227), `test_assess.py`.

- [ ] **Step 1: Change the test that pins `Checked {n} of {m} causes`.** It now expects `Agent review: {n} of {m} causes checked`. The counts and their links stay as they are. The unchecked branch reads `Agent review: not started.` followed by the existing link.
- [ ] **Step 2:** Run it. Expected: FAIL.
- [ ] **Step 3: Implement.** Change both branches of `status`. `found_line`, the assessment's totals, stays a separate small sentence.
- [ ] **Step 4:** Run `test_assess`. Expected: PASS.

### Task 7: Docs and the whole check

**Files:**
- Modify `plugins/springboot-architecture/skills/spring-boot-team-harness/references/assess.md`, line 32, the paragraph that lists the tabs. Add one sentence for Modules:

  > Modules ranks the modules by recent changes and build-rule findings (gates, then signals, in the count), draws each module's findings as one bar coloured by harm on a scale shared by every module, names the cause to start with there (a confirmed bug, else one worth fixing, else the largest unchecked cause; never one the agent dismissed), says when a few modules hold most of the findings, and folds quiet modules and the project root and build under the table.
- Modify `tests/README.md`: add the Modules tab to the `test_assess.py` summary.

- [ ] **Step 1:** Make the two doc edits.
- [ ] **Step 2:** Run `python -m unittest discover -s tests/scripts`. Expected: OK, at least 496 tests plus the new ones.
- [ ] **Step 3: Look at the page.**
  - Run `python assess.py --render <folder>` on any assessment folder with a `report.json`; the harness sample's own works, from `python assess.py tests/harness-sample/project --no-build --out <scratch>`.
  - Open `report.html` and check the Modules tab at desktop width and at 390 px. Every bar must start at the same x, and the "Start with" link must open Causes filtered to the module.
- [ ] **Step 4:** When the user asks, commit (stage by name) and open the PR against `harness/test-writing-rules`. The evidence is the two commands above and what they printed.
