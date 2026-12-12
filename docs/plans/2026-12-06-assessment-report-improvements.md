# Assessment report: what to improve

Feedback from reading one `assess.py` report of a real codebase end to end (3,218 gate findings, 47 comment signals, 175 work items, 36 modules, a 3.5 MB page), the generator (`assess.py`, `serve.py`), the `fix-audit` skill, and the test-quality literature. Four parts: the generator, the page, token use, and classifying comments and tests.

## 1. Generator fixes

Ordered by value for effort.

### 1.1 Module attribution is inconsistent (one line, high value)

`module_in()` looks through container packages (`modules`, `features`, ...) so `base.modules.billing.X` belongs to `billing`. Churn, test counts, NullAway and ArchUnit findings all use it. `gate_findings()` does not: for Spring Modulith violations it takes the store's literal `Module 'modules'` name. In the report this put 2,333 findings in a module whose own row showed 0 commits and 0 tests, and made the headline "most of them in modules" true of a package that is not a module.

Fix: in the Modulith branch of `gate_findings()`, find the caller class in the detail (`Method <base.modules.supervisor...>` or `Field <...>`), run it through `module_of_class`, and fall back to the Modulith name only when no class is named. Add a test in `tests/scripts` with a store line from a container-package project.

### 1.2 Assess with the right module model (larger, removes the noise at source)

When a container package exists, Spring Modulith sees one module and flags every use of shared code from inside it, and never checks the boundaries between the real modules. The verdict on the report said exactly this; the numbers did not. In the worktree only, register an `ApplicationModuleDetectionStrategy` (via `META-INF/spring.factories`) that makes each child of the container package a module. The assessment then reports the real breaches. Until this exists, 1.1 at least puts the noise in the right rows, and the page should carry a warn banner ("`modules` groups 25 packages; Spring Modulith checks them as one") like the Boot 3 banner.

### 1.3 Smaller defects

- `effect()` says "Today's 0 violations are frozen in archunit_store" for a part that was not run. Pass `skipped` in and say "not assessed on Boot 3".
- `evidence_link` cuts finding details at 80 characters mid-word ("prints accessToken, refreshTo,"). Cut at a word boundary, or link the work item when the evidence entries share one.
- `CONSTRAINT` matches `\bNOTE:`. Of nine "comment that states a rule" findings, seven were SDK caveats ("Note: this API wants ADF for bodies"); one was a rule ("leave on queue, do not delete"). See part 4 for the replacement.
- The headline is computed from counts and contradicts the agent's verdict two lines below it. When `conclusions.json` exists, let the verdict lead and demote the computed claim to the deck line.
- `work_items` for the comment area produce one item per rule and module, so "prune 1 comment in customer" is a work item with the same weight as "fix 49 NullAway classes in billing". Merge all comment items of one module into one.

## 2. The page

### 2.1 Weight

3,265 `<li>` rows at about 1 KB each, the full detail repeated three times per row (`data-label`, `title`, visible text), and 7,127 Explain/Ask buttons. Render each rule's finding list from the embedded JSON when its `<details>` opens, show the first five with "show all N", and drop the `title` duplicate. The page falls under 500 KB and opens without a stall.

### 2.2 Structure: three levels instead of nine sections

Today the same findings appear in three cuts (by rule, as work items, in the module grid) and the reader joins them by hand. A reader asks three questions in order, and the page should be built in that order:

1. **What is wrong and what to do first.** Verdict, the first steps, the warn banners. Already there; keep it to one screen.
2. **The causes.** One card per cause, not per rule-finding. A cause is what one person fixes in one change: "193 direct `now()` calls across 21 modules; one `Clock` bean", "`AuditService` is used from 212 places in 14 modules and `common` is not published", "29 records print a credential in `toString`". Each card: count, modules affected, one example, the rule's reason, the action (fix / encode / prune), a checkbox, and one agent control. This replaces both "Findings by rule" and "Work items".
3. **The evidence.** The finding lines, loaded on demand from the card.

Causes come from grouping. The generator already groups by (rule, module); add a second grouping key per rule where one exists: Modulith `internal` by callee type, `timeComesFromAClock` by nothing (one cause), NullAway by package, `recordsKeepSecretsOutOfToString` by nothing. A card shows its modules as tags, so a module filter is a tag filter.

### 2.3 Navigation and grouping controls

- A sticky bar with three filters: module, part (today's area checkboxes), action. Every card and count follows them, as the area checkboxes already do.
- The module grid becomes navigation: clicking a module name sets the module filter and scrolls to the causes. It is the best "where do I start" device on the page and today it is a dead table.
- Sort cards by findings, by modules affected, or by churn of the modules they touch.
- A text search over cause titles and class names, since "where is `TenantContext` used from" is the question people have.

### 2.4 Visual

- The heat map scales to the single largest cell. With one outlier at 2,333, a cell with 49 NullAway classes renders nearly white. Scale per column, or on a log scale, and add a legend.
- The churn scatter overlaps labels when several modules share a churn count. A ranked list with two bars per module (commits, findings) reads faster and needs no label placement logic.
- "comment lines 0%" on a module with no lines should be "–".
- Tables have no `<thead>` or `scope`; a screen reader reads 175 rows without column names.
- Progress. `fix-audit` proves items against a previous report; when `assess.py` is run with `--against`, show "fixed since <date>: 3 causes, 112 findings" at the top. Nothing on the page today ever gets better.

### 2.5 Agent controls

One control per cause card, not two per finding line. The panel's "annotate selected text" already covers the per-line case. Also show, before sending, how many tokens of context the message carries (the card's sample, not its 2,000 lines).

## 3. Token use: let code count, Jev judge, the agent reason

### 3.1 Where tokens go today

- The agent reads `report.json` to write `conclusions.json`. At 3,265 findings of roughly 250 characters each that is about 800 KB, more than one context window, so the agent samples blind.
- Explain, Suggest a fix and Ask each send a finding or item to the agent, which re-reads the code around it. Nothing is cached between two questions on the same cause.
- `fix-audit` reads every finding's detail for an item before changing anything. For "212 uses of `AuditService`" that is 212 lines saying the same thing.
- The comment heuristics have a high false-positive rate (seven of nine "rules" were notes), so the agent spends reading on things that need no decision.

### 3.2 The split

Three tiers, each doing what it is cheapest at:

| Tier | Does | Cost |
|---|---|---|
| Code (`assess.py`) | Counting, grouping by cause, stable ids, blame gaps, candidate detection with regexes | Free |
| System One model (Jev) | Thousands of small, typed judgments over short state: is this comment a tautology, does this test assert anything the mock did not dictate, does this cause change behaviour or style | Cents, seconds, parallel |
| Reasoning agent (Claude / Codex) | The few things that need reasoning: the verdict, the root cause of a cluster, bugs found by reading, answers to the reader | Dollars, minutes |

Jev returns a typed answer and a calibrated probability (Choice, Score, Noul), never prose, so its output goes into `report.json` as data and the agent sees only the result. Low-confidence answers are routed to the agent; high-confidence ones never reach it. Independent questions over one state run in one request, in parallel. SDK: `pip install typesafe-sdk`, `TYPESAFE_API_KEY` from the environment, `client.system_one(state=..., questions={...})`. Docs: https://docs.typesafe.ai (System One concept, primitives, confidence, Python SDK).

### 3.3 Concrete uses, in order of payoff

1. **Rank causes before the agent reads.** For each cause card: `Score("Does fixing this change what the program does, or only how it is written?", criteria=["style only", "could change behaviour", "changes what users or customers see"])` with state = the rule's reason, the cause title, two sample details, module churn. The agent then reads the top 20 of 175, and the "Do these first" list has a default order with a reason, not "largest first".
2. **Classify comments** (part 4): one Noul per category over state `{comment, code_below, path, blame_gap_days}` for every comment in main code, plus `Choice` of the category. Today's regexes become the candidate filter that decides which comments to send at all. Estimated 1,500 to 3,000 comments for a codebase this size, one request per batch, well under a dollar.
3. **Classify tests** (part 4): per `@Test` method, state `{test_source, sut_signature, mocks_declared}`, Nouls for "asserts only what a mock was told to return", "has no assertion on an outcome", "pins a named decision or bug", "disabled or never runs".
4. **Route reader questions.** A `Choice` on each Explain/Ask message: answerable from the report text, needs the code, needs the user to decide. The first kind gets a templated answer from `report.json` with no agent turn.
5. **Dedupe follow-ups.** Finding ids are stable across runs. Keep the agent's explanation per cause id beside the report and reuse it when the same cause appears in the next assessment; only re-ask when the finding set under it changed.

### 3.4 Use the agent's own inference better

- Give the agent a brief, not a dump. `assess.py --brief <out>` prints the causes with count, modules, one example and the Jev severity, about 150 lines. The SKILL tells the agent to start there and run `assess.py show <cause-id>` for details it decides it needs.
- Let `fix-audit` read the cause, not the findings. The item carries the grouping key ("callee `AuditService`", "no-arg `now()`") so the agent reads one sample and greps for the pattern instead of 212 details.
- Hand the agent a labelled seed. The comment and test classifications arrive as data with probabilities; the agent's job is to confirm the uncertain tail (say, 0.35 to 0.65) and the ones it will act on, not to classify from scratch.
- Cache the agent's conclusions by cause id, so a re-assessment after a fix shows what changed and asks for no new verdict when nothing did.

### 3.5 Guardrails

- Jev decides nothing destructive on its own. `prune` still goes through `fix-audit`, which reads and confirms. A probability is a sort key and a filter, not a permission.
- Run without the key. If `TYPESAFE_API_KEY` is absent or the call fails, the report falls back to the regex buckets and says so in the "What this assessment read" box.
- Calibrate on this repository's own fixtures first. The 47 comment signals of the sample report are a seed; label them by hand, run Jev, and set thresholds from the result. Record the threshold and the labelled set under `tests/fixtures`.
- Send only main-code comments and test method bodies, never full files, and never configuration values (secrets in `${VAR:default}` keys).
- Keep the key in the developer's environment. The page runs on 127.0.0.1 and never calls the model; `assess.py` does.

## 4. Classifying comments and tests

### 4.1 Comments: five buckets

| Category | Today in `assess.py` | Candidate detection in code | Jev question |
|---|---|---|---|
| **Tautology**: repeats what the code shows | none | Content words of the comment ≥ 60% covered by identifiers of the next code line (camelCase split); fixed phrases "getter for", "default constructor" | Noul: "Does the comment say anything the code line below does not already show?" |
| **Excuse**: lets a hack through, which agents then copy | `workaround-comment`, `suppression` | Widen: "for now", "should be", "ideally", "good enough", "not ideal", "proper fix", "until we", "revisit", "assume" | Noul: "Does the comment admit the code does less than it should?" |
| **Stale**: names code or facts that no longer hold | none | A CamelCase token, `{@link X}` or `X.java` with no match in the tree; `git blame` gap: code in the next five lines rewritten more than 180 days after the comment was last touched; `TODO(<milestone>)` after the milestone | Noul over `{comment, code_below}`: "Does the code below still match what the comment describes?" |
| **Decision record**: a why that the code cannot show | partly mis-filed under `constraint-comment` | "because", "so that", "otherwise", "instead of", "decision:", "trade-off", a ticket or ADR link, a citation | Noul: "Does the comment record a reason for a choice, which would be lost if deleted?" |
| **Constraint**: a rule in prose | `constraint-comment` | Keep "do not", "must ... before", "keep in sync"; drop `NOTE:` and `IMPORTANT` | Noul: "Does the comment state a rule a later change could break?" |

Actions in `work_items`: tautology → prune; excuse → fix the code and the comment with it; stale → verify, then prune or rewrite; decision → keep (count per module in the grid as a positive, offer "move to an ADR" when long); constraint → encode with `add-rule`. One comment can be two things ("decision: keep static for now" is a decision and an excuse); Nouls allow that, a single Choice does not.

### 4.2 Tests: the same four categories exist in the literature

**Tautology → change-detector and tautological tests.** A test that mirrors the code under test passes for a correct and a broken program alike (Google Testing Blog, "Change-Detector Tests Considered Harmful", 2015; "Test Behavior, Not Implementation", 2013). Static candidates: `when(dep.x()).thenReturn(V)` then `assertEquals(V, sut.y())` with nothing in between; `verify(mock).x()` as the only assertion; assertions on constants. The dynamic version is a **pseudo-tested method**: covered, yet no test fails when its body is emptied (Niedermayr et al., 2018). Descartes runs this as a PIT engine in minutes; it is the natural next gate behind a flag, and answers the "whether the tests would catch a bug" line the page says it did not read.

**Excuse → tests that let a bad implementation through.** The harness catches the main ones already: mocking the module's own services, `Thread.sleep`, `@Disabled`. Add from the test-smell catalogue (tsDetect, 19 smells, 96% precision): Conditional Test Logic, Exception Handling (catch and swallow), Unknown Test (no assertion). The hardest case, a test that asserts the bug, needs reading; Jev can flag "the expected value looks like a defect given the method name" as a candidate.

**Stale → rotten green and never-run tests.** Rotten green tests pass while their assertions never execute (Delplanque et al., ICSE 2019); `@Disabled` without an expiry; JUnit 4 under JUnit 5 (already a rule); a test whose name or `@DisplayName` names a class that no longer exists; the same blame-gap heuristic as for comments.

**Decision record → the tests to protect.** A regression test named for the bug it pins, a property test, an ArchUnit rule, a contract test against an external SDK. The harness already refuses agent edits to `*ArchRuleTests` and `*PropertyTests`; count them per module so the grid shows which modules have tests that record decisions and which only echo the code.

A 2024 study of LLM-written tests found Magic Number and Assertion Roulette the most common smells, which is the population this harness exists to check.

### 4.3 Where it lands in the report

A `tests` signal pass beside `comment_signals`, writing findings with `kind: signal`, `area: tests`, rules `tautological-test`, `no-outcome-assertion`, `stale-test`, and a per-module count `decision_tests`. The module grid gets two columns, "tests that echo" and "tests that pin", in place of the single test count. `fix-audit` gets a fourth action, `strengthen`: rewrite the test to assert an outcome, or delete it and say why.

## 5. Order of work

| Step | Change | Size |
|---|---|---|
| 1 | Module attribution in `gate_findings` (1.1), `effect()` when skipped, evidence truncation | Small, one afternoon with tests |
| 2 | Lazy finding lists, per-column heat, one agent control per card | Small |
| 3 | Cause grouping and the three-level page (2.2, 2.3), `--brief` and `show` | Medium |
| 4 | Five-bucket comment classifier with blame gap; regex-only first, fixtures under `tests/fixtures` | Medium |
| 5 | Jev behind `TYPESAFE_API_KEY`: comment Nouls, cause severity Score; calibrate on the fixtures | Medium |
| 6 | Test signal pass and `strengthen` action; Descartes behind a flag | Medium to large |
| 7 | Modulith detection strategy in the worktree (1.2) | Large |

Sources: Google Testing Blog, https://testing.googleblog.com/2015/01/ and https://testing.googleblog.com/2013/08/testing-on-toilet-test-behavior-not.html; Niedermayr et al., "A Comprehensive Study of Pseudo-tested Methods", https://arxiv.org/abs/1807.05030; Descartes, https://arxiv.org/abs/1811.03045; Delplanque et al., "Rotten Green Tests", ICSE 2019, https://inria.hal.science/hal-02002346v2; Peruma et al., "tsDetect", FSE 2020, https://testsmells.org; "Test smells in LLM-Generated Unit Tests", https://arxiv.org/abs/2410.10628; TypeSafe docs, https://docs.typesafe.ai. Content from these sources is paraphrased.
