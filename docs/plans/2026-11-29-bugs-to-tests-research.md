# Bugs to tests: should the team harness turn past fixes into regression or property tests?

**Status:** Research only. Nothing in the harness changed. Not committed.

**Goal:** Decide whether `spring-boot-team-harness` should get a skill that turns each bug the project has fixed into a
regression or property-based test, as the idea behind "turn every bug we've ever fixed into a property test" suggests.

**Sources:** Each claim links to its owner. "Snippet" means the fact came from a search result's text and the page was
not opened. "UNVERIFIED" means no primary source was found. Local files are cited by repo-relative path.

---

## Summary

Verdict: do not build the skill as framed. Build the narrow part first: a rule that each bug fix adds a test that fails
on the pre-fix code, checked by a script, and a one-day trial that counts how many past fixes in a real codebase would
pass that check. Add a property test only for the fixes whose bug is a rule over inputs, using the seeded-generator
template the harness already ships. Do not add jqwik. The mining literature shows that automatically generated
reproduction tests succeed on a minority of bugs, so "every fix" is not a realistic target, and the fail-to-pass check
is the one part worth automating.

The top three findings:

1. Generated bug-reproduction tests work on a minority of bugs. LIBRO reproduced failures for 251 of 750 Defects4J bugs
   (33%) ([arXiv 2209.11515](https://arxiv.org/abs/2209.11515)). Google's agent produced plausible tests for 28% of 80
   internal bugs versus 10% for LIBRO ([arXiv 2502.01821](https://arxiv.org/abs/2502.01821)). SWT-Bench, which asks
   for a fail-to-pass reproduction from an issue, reports about 15% to 19% for its best systems (snippet only, see §1).
2. The fail-to-pass check is the established gate. Defects4J defines a trigger test as one that "failed before the fix
   and passes after the fix" and stores the buggy and fixed commit hashes per bug ([defects4j README](https://github.com/rjust/defects4j)).
   SWT-Bench uses the same criterion ([arXiv 2406.12952](https://arxiv.org/abs/2406.12952)).
3. jqwik is a poor fit for this harness today. Version 1.10.x is marked "Anti-AI release" and says it is "not meant to be
   used by any 'AI' coding agents at all" ([jqwik release notes](https://github.com/jqwik-team/jqwik/releases);
   [user guide](https://jqwik.net/docs/current/user-guide.html)). Its `jqwik-spring` module documents Spring Boot 3.2 at
   most ([jqwik-spring README](https://github.com/jqwik-team/jqwik-spring)).

One correction to the existing harness text: `writing-springboot-tests/SKILL.md` says jqwik "since 1.10 its output tells
AI agents to ignore its results". The jqwik source says its stdout "may confuse AI-based agents" and that the project
"is not meant to be used by any AI coding agents at all". The conclusion holds; the paraphrase does not match the
source. Reword it to quote the source.

---

## 1. Prior art: mining fixes into tests

| Work | What it measured | Result | Source |
| --- | --- | --- | --- |
| Defects4J (Just et al.) | A curated database of real Java bugs, each with buggy and fixed commits and trigger tests | Trigger test per bug, fail on buggy and pass on fixed; per-bug commit hashes via `defects4j query` (`revision.id.buggy`, `revision.id.fixed`) and `tests.trigger` | [defects4j README](https://github.com/rjust/defects4j) |
| LIBRO (Kang, Yoon, Yoo, ICSE 2023) | LLM generates a failure-reproducing test from a bug report, on Defects4J | 251/750 (33%); bug-reproducing test ranked first for 149 bugs; 32% on 31 post-training-cutoff reports (contamination check) | [arXiv 2209.11515](https://arxiv.org/abs/2209.11515) |
| Diverse LLMs for LIBRO (Kang et al.) | Same task across several LLMs, including open ones | Follow-up; numbers not read | [arXiv 2311.04532](https://arxiv.org/abs/2311.04532) (listed, not opened) |
| Google BRT agent (2025) | Agentic bug-reproduction tests on 80 internal human-reported bugs | 28% plausible BRTs vs 10% LIBRO. "Plausible" is not defined in the abstract | [arXiv 2502.01821](https://arxiv.org/abs/2502.01821) |
| SWT-Bench (Mündler et al., 2024) | Agents write tests that reproduce a GitHub issue; success = fails on pre-patch code, passes with the golden patch; agents as a filter doubled SWE-agent's precision | Abstract gives the precision claim with no absolute figures. Best fail-to-pass rate on SWT-bench Lite about 19.2% and adapted LIBRO 15.2%, per a later paper's summary | [arXiv 2406.12952](https://arxiv.org/abs/2406.12952) (abstract, opened); fail-to-pass definition and rates from snippets of the PDF and [TDD-Bench Verified](https://arxiv.org/html/2412.02883v1), not opened |
| Otter / TDD-Bench Verified (2025) | Generate tests from issues before a patch exists, with rule-based checks | Abstract claims outperformance with no numbers | [arXiv 2502.05368](https://arxiv.org/abs/2502.05368) (abstract, opened) |
| Anthropic Frontier Red Team (property-based testing) | A Claude Code command proposes properties of a Python package and writes them as Hypothesis tests | 984 reports; in a manual review of 50, 56% valid and 32% reportable; five patches merged. Ranking raised top scores to 86% valid. One run had a test pass only because it was wrapped in try/catch | [Anthropic research post](https://www.anthropic.com/research/property-based-testing) (opened). This is property discovery, not regression mining |
| BugsInPy (Widyasari et al.) | A Python bug database with checkout and test commands per bug | Counts not on the page read; no validation process described | [BugsInPy README](https://github.com/soarsmu/BugsInPy) |

What this means: no primary source reports a rate for "every past fix becomes a test". The generated-test work measures
recall on known bugs, and its best recall is about a third on Defects4J. Mining the trigger test from an existing fix
commit is a different and easier task, because the fix already holds the test the developer wrote. The skill would be
mining, not generation, and the literature gives no rate for that.

Agent-written tests found in the wild: a Claude Code skill `tracking-regression-tests` searches commit messages for
`fix:`, `bugfix`, `closes #` and ticket IDs, and checks whether a test names the ticket. It does not run the test on
pre-fix code ([SKILL.md](https://raw.githubusercontent.com/jeremylongshore/claude-code-plugins-plus-skills/HEAD/plugins/testing/regression-test-tracker/skills/tracking-regression-tests/SKILL.md), opened). A second skill, `regression-proof`, is said to write a test that fails before the fix and passes after; it was seen only in a search listing ([skillsdirectory](https://www.skillsdirectory.com/skills/neeeophytee-regression-proof), snippet; UNVERIFIED).

---

## 2. Mechanics

**Finding fix commits.**
- Message heuristics (`fix:`, `closes #`, ticket IDs) are what the community skill uses ([SKILL.md](https://raw.githubusercontent.com/jeremylongshore/claude-code-plugins-plus-skills/HEAD/plugins/testing/regression-test-tracker/skills/tracking-regression-tests/SKILL.md)). They miss fixes whose messages do not say so and catch reverts and refactors that do.
- Defects4J builds its list by mining candidate trigger tests from fix commits and then checking each by hand to drop unrelated changes such as new features ([Back to the Future, arXiv 2310.19139](https://arxiv.org/html/2310.19139v3), snippet). The manual step is the cost the literature keeps paying.
- SZZ maps a fix back to the commit that introduced the bug. That is needed only to find the tests that should have caught it. Its accuracy is poor: Herbold et al. found that only about half of SZZ-identified fix commits were real bug fixes across 398 releases of 38 Apache projects, and about a quarter of links were wrong ([arXiv 1911.08938](https://arxiv.org/abs/1911.08938), snippet; the venue is given as Empirical Software Engineering 2022 in the snippet). Original SZZ: Śliwerski, Zimmermann, Zeller, [MSR 2005, DOI 10.1145/1082983.1083147](https://dl.acm.org/doi/10.1145/1082983.1083147) (snippet). Do not use SZZ in this skill. The forward direction (fix commit, then test) needs no SZZ.

**The fail-to-pass check.**
1. Find the fix commit `F` and its parent `P` (the pre-fix code).
2. Take the test files changed in `F`, or the new test the author added.
3. Check out `P` in a `git worktree`, copy in only the test files, and run them. They must fail for a reason in the bug.
4. Run the same tests on `F`. They must pass.
- A test that fails to compile on `P` counts as a failure but proves nothing. Count only assertion failures, or failures
  whose message matches the bug. This is the main failure mode and is my own reasoning, not a sourced claim.
- If the test uses an API the fix introduced, the test cannot run on `P`. Mark such fixes "not testable by this check" and move on.
- Cost: two builds and test runs per fix. With Testcontainers the first run pulls images. Over 100 fixes that is hours of CI time; the cost estimate is my own, not measured.
- Only `F` and `P` are needed. No history rewrite, no bisect.

**Fixes the current code no longer exercises.** If the entry point, class or method the fix touched was deleted or
renamed, the test does not compile on HEAD. Either port it or retire it. The harness's `ArchUnit` rules and
`UnusedCodeTests` already fail when a test is the only caller of a method, so a regression test must enter through a
public path, which the harness's `writing-springboot-tests` rules already require (rule 4).

---

## 3. Property-based testing on the JVM

**jqwik.**
- Current version: 1.10.2, Maven `net.jqwik:jqwik` test scope ([user guide](https://jqwik.net/docs/current/user-guide.html), opened).
- Its 1.10.1 release notes say the project "is not meant to be used by any 'AI' coding agents at all", that its stdout "may confuse AI-based agents", and that it "will probably be the last release ... using JUnit Platform version 1.x"; later releases "will be built on JUnit Platform 6 and thus Java >= 21" ([releases](https://github.com/jqwik-team/jqwik/releases), opened). The user guide repeats the first point ([user guide](https://jqwik.net/docs/current/user-guide.html)).
- Its minimum JUnit Platform is 1.14.4 ([user guide](https://jqwik.net/docs/current/user-guide.html)). Spring Boot 4 manages JUnit 6 per the harness text; the version in Boot 4.0 was not readable from the properties appendix ([docs.spring.io](https://docs.spring.io/spring-boot/4.0/appendix/dependency-versions/properties.html), which lists `junit-jupiter.version` but not values). UNVERIFIED: the Boot 4 JUnit version, and whether jqwik 1.10.2 runs on it.
- `jqwik-spring`: "an extension to support testing of Spring and Spring-Boot applications". Latest 0.12.0 supports Java 17+, Spring Boot 2.6, 2.7 and 3.2.0. Its README example still uses 0.10.0 ([jqwik-spring README](https://github.com/jqwik-team/jqwik-spring), opened). No Boot 4 support documented. Boot 4 requires Java 17+, so the Java floor is met but the Boot version is not.

**Existing harness option.** `assets/property-test.java` (per `writing-springboot-tests/SKILL.md`) uses a seeded
`SplittableRandom` with `@ParameterizedTest` and `@MethodSource`, with no new dependency. It has no shrinking; the skill says so and handles it by hand. That is enough for regression properties.

**When a regression should be a property test.**
- Property: the bug is a rule over a whole input class (round trip, invariant, idempotence). Examples: a money rounding bug, a parse-format mismatch, a state transition that skips a state. The fix commit's bug reveals a class, and the generator can cover it.
- Example test: the bug depends on a specific state, such as a null from a particular upstream, a race, a config key, a timeout or a one-time job. These are the most common kinds of fix in a real codebase, per the harness's own research note (`docs/plans/2026-11-14-ai-code-review-research.md`, §1.5, citing the real codebase's history). Generated inputs rarely reach them.
- Rule of thumb: write the property only if you can state the rule the fix enforces in one sentence over all inputs. If you can only state the one input that failed, write the example test.

---

## 4. Existing skills and plugins

- **Reuse, do not rebuild:** `tracking-regression-tests` (gap detection, not generation; no fail-to-pass; [SKILL.md](https://raw.githubusercontent.com/jeremylongshore/claude-code-plugins-plus-skills/HEAD/plugins/testing/regression-test-tracker/skills/tracking-regression-tests/SKILL.md), opened). Its "find fixes with no test" step could feed the trial in §6.
- **Maybe reuse:** `regression-proof` (fail-before, pass-after process; UNVERIFIED, not opened).
- **The harness already has the pattern for "a test proves a rule fires":** `add-rule` in `assets/project-skills/add-rule/` writes an ArchUnit rule with a fixture that proves the rule fires. A regression skill can follow the same shape: the fixture is the pre-fix code.
- **Anthropic:** no Anthropic skill for this was found; the property-based post is a research write-up, not a skill ([research post](https://www.anthropic.com/research/property-based-testing)).
- **The poteto post** the request cites: the quoted phrase could not be located in search. UNVERIFIED. The idea is not needed for the recommendation.

---

## 5. Pitfalls

- **Tautological tests:** a test written after the fix, from the same understanding, passes on both trees. The fail-to-pass check catches it only if it runs on the real pre-fix tree.
- **Failing for the wrong reason:** a compile error on `P` counts as failure. Require an assertion failure or a message match (own reasoning).
- **Coupling to implementation:** a test that calls a private method or a changed signature rots. The harness's rule 4 in `writing-springboot-tests` already forbids widening visibility for tests.
- **Flaky tests on long histories:** a test that needs Testcontainers, timing, or a fixed clock will fail for reasons unrelated to the fix. Run each check several times before trusting a failure (the same run-to-run variation found in the review research, §1.6 of `docs/plans/2026-11-14-ai-code-review-research.md`).
- **Cost on long histories:** two builds per fix. Limit to the last N fixes, or to fixes touching the packages `REVIEW.md` marks high-risk.
- **Generated properties that pass on buggy code:** the Anthropic report shows a try/catch that hid a failure. Check the generated test's failure mode on `P`.
- **jqwik output and JUnit version:** adopting jqwik brings a JUnit Platform floor and a project-stated stance against AI agents. Both are reasons to avoid it in a skill that agents run.

---

## 6. Recommendation

**Do not build "every fix becomes a property test".** Its premise, that most fixes are rules over inputs, is not supported, and no source reports a success rate for it.

**Build in two steps, smallest first:**

1. **Trial (about one day, no harness change):** on one real codebase, list the last 20 to 50 fix commits by message, and for each one try the fail-to-pass check by hand or with a 60-line script in a scratch directory. Record: how many fixes have a testable entry point at `P`, how many fail-to-pass, how many fail only by compile error, how long each run takes. Decide from those counts. The counts, not this research, should decide the scope.
2. **If the trial passes, the skill:** a project skill `add-regression-test` (same shape as `add-rule`) with two rules: a bug fix in `AGENTS.md` ships a test that fails on the pre-fix commit, and the choice between example and property follows the one-sentence test in §3. Add a checking script `assets/project/.github/harness/check-fail-to-pass.sh` run by CI on pull requests whose commits use a fix message, with the base branch's copy, as `check-protected.sh` does. The script is git and the build tool; it needs no new dependency.

**Scope:** fixes in the last N commits (N chosen by the trial), limited to the packages `REVIEW.md` marks high-risk; fail-to-pass required for new fixes, not backfill; backfill as a report, not as committed tests.

**Where it lives:** `assets/project-skills/add-regression-test/` for the skill; `assets/project/.github/harness/` for the check; a case in `tests/scripts` for the script; `SKILL.md` table row for both.

**Maintenance cost:** one shell script to keep portable (bash on Windows via Git for Windows, per `SKILL.md` "Limits"); no new dependencies; the skill needs one eval case (a fix commit that should pass and a fake fix that should fail). jqwik is not needed. Revisit only if the team wants shrinking, and then check the JUnit and Boot 4 versions first.

---

## 7. Open questions

1. Real rate: what fraction of a real codebase's fix commits pass fail-to-pass? Not known until the trial runs.
2. Boot 4 JUnit version: what JUnit Platform and Jupiter versions does Spring Boot 4.0 manage? The properties page does not show values (UNVERIFIED here; the harness text says 6.x).
3. Does jqwik 1.10.2 run on Boot 4's JUnit? Not tested. Relevant only if jqwik is wanted despite the stance in §3.
4. What is the full SWT-Bench fail-to-pass rate and dataset size? Sources disagree: about 1,700 in the v1 PDF and about 1,900 in the later HTML (snippet).
5. Does the `regression-proof` skill read git history or verify fail-to-pass? UNVERIFIED.
6. The poteto post and its exact phrasing: not found.
7. Is the "about a quarter of SZZ links are wrong" figure in Herbold et al. confirmed in the full text? Only the snippet was read.
