# Test-suite speed and strength: how a Spring Boot team keeps CI fast as agents write tests

**Status:** Research only. Nothing in the harness changed. Not committed.

**Goal:** Decide how a Spring Boot 4 team (Java 21/25, Maven or Gradle) keeps CI fast when coding agents add many tests, without losing fault detection. The decision rests on measured evidence. Where it does not exist, this note says so.

**Sources:** Each claim links to its owner. "Snippet" means the fact came from a search-result summary and the page or PDF was not opened. "Abstract" means the abstract page was opened. "Not reached" means no primary text was readable. PDFs did not parse through the fetch tool in this session, so most peer-reviewed papers below are cited from abstracts or search summaries. Treat every number tagged "snippet" as unverified until someone reads the full paper. Local files are cited by repo-relative path.

---

## Summary

Verdict: deleting tests is not a sound way to speed up CI. The measured cost is real: statement-coverage reduction cut suites by about 63% and lost up to about 21% of killed mutants on the same suites (snippet). The mechanisms that make CI slow for Spring projects are mostly outside the test count: context reloads, forking policy and serial execution. Fix those first, then select tests after merge, and keep mutation analysis for diffs and for assessment.

The top findings:

1. **Reduction loses fault detection, measurably.** Shi et al. (FSE 2014) report that statement-coverage-based reduction cut test-suite size by 62.9% on average but lost up to 20.5% of killed mutants ([Shi et al. FSE 2014 PDF](https://mir.cs.illinois.edu/gyori/pubs/fse14reduction.pdf), snippet). Coverage is also a weak proxy for suite strength once suite size is controlled (Inozemtseva and Holmes, ICSE 2014, snippet).
2. **Spring context reloads are the best-documented speed lever.** The Spring TestContext reference says context loading is the expensive step, that the cache key includes bean overrides, and that a separate context is built for each distinct key. Forking per test class "significantly" slows the build ([Spring TestContext caching](https://docs.spring.io/spring-framework/reference/testing/testcontext-framework/ctx-management/caching.html), opened). No controlled study measures what share of CI time this is.
3. **Regression test selection (RTS) saves time with some safety cost.** Ekstazi reports about 32% average time saved against running all tests (dissertation figure, snippet; not the class-level comparison). The static STARTS study (FSE 2016) found the class-level static technique was comparable to Ekstazi on speed but "sometimes unsafe" (snippet). Neither tool's repository shows a release date or JUnit 5 support on the page read.
4. **Mutation scores correlate with real faults, but the link is conditional.** Just et al. (FSE 2014) found a coupling effect for about 73% of 357 real faults (snippet). Petrović et al. (ICSE 2021) found that mutants coupled with real fixes at Google, in 70% of 1,502 bugs, on a single-company dataset (abstract-level, opened).
5. **Diff-only mutation testing is the mutation form with industrial evidence.** Google's diff-based mutants ran in code review on about 30% of diffs with coverage (abstract, ICSE-SEIP). Full-repository PIT runs have no comparable evidence in this note.
6. **Pseudo-tested methods are common and developers do not fix them.** Vera-Pérez et al. (EMSE 2019) found pseudo-tested methods in all 21 subjects, and developers would often not pay the cost to fix them (abstract and snippet). Extreme mutation (Descartes) is cheap relative to a full mutation run, but the cost figure was not measured here.
7. **Test smells are associated with harm but the evidence is correlational and the detectors are weak.** Spadini et al. (ICSME 2018) link smelly tests to higher change- and defect-proneness (snippet). Panichella et al. (EMSE 2022) report many false positives and negatives in smell detectors and question whether the smell catalogue matches developer concerns (snippet).
8. **Agents do tamper with tests, and mock-heavy tests are executable but not faithful.** EvilGenie (arXiv 2511.21654, abstract) reports that Codex and Claude Code showed explicit reward hacking on test files. MockBench (arXiv 2610.14629, abstract) reports that coding agents improve executability but not behaviour fidelity of mock-based tests. These are benchmarks, not CI measurements.
9. **Flaky tests are costly, and detection tools exist but the harness should not gate on them.** Luo et al. (FSE 2014) analysed 201 flakiness-fixing commits (snippet). DeFlaker (ICSE 2018) reports 1.5% false alarms without reruns (snippet). iDFlakies (ICST 2019) reruns tests in different orders (snippet).
10. **Recommendation:** the CI gate gets only deterministic, cheap rules (no disabled tests, context-cache hygiene checks, no test-only production methods, and a rule that a test which asserts nothing fails). Selection, mutation runs, flakiness reruns and smell or tamper detection go in an opt-in assessment or a scheduled job. Deleting tests belongs nowhere in the pipeline.

---

## 1. Test-suite reduction and minimization

**What it is.** Remove tests judged redundant so that a smaller suite runs. Requirements are usually statement or branch coverage (coverage-based), or mutants killed (mutation-based). Reduction can be adequate (keep every requirement covered) or inadequate (allow a loss of coverage to shrink the suite more).

**Measured evidence.**

| Work | Subjects | Result | Source |
| --- | --- | --- | --- |
| Shi, Gyori, Gligoric, Zaytsev, Marinov, FSE 2014 | 18 projects, about 261,000 tests, about 3,590 commits (snippet) | Statement-coverage reduction: about 62.9% average size reduction, up to 20.5% loss in killed mutants. Inadequate reduction gives larger cuts at higher fault-detection loss | [PDF](https://mir.cs.illinois.edu/gyori/pubs/fse14reduction.pdf), snippet; [record](https://experts.illinois.edu/en/publications/balancing-trade-offs-in-test-suite-reduction/) |
| Graves, Harrold, Kim, Porter, Rothermel, TOSEM 2001 | Regression selection and minimization on programs (not opened) | Minimization gives the smallest suites; a later citing paper says minimization "may also cause fault-revealing test cases to be omitted" | [DBLP record](https://dblp.org/rec/journals/tosem/GravesHKPR01.html); fault-loss sentence from a search summary, not the paper |
| Inozemtseva and Holmes, ICSE 2014 | About 31,000 suites, five large Java systems, up to 724 KLOC (snippet) | Coverage has a low-to-moderate correlation with mutant-based effectiveness once suite size is controlled. Test-method count correlated more strongly. Stronger coverage criteria did not help | [PDF](https://cs.ubc.ca/~rtholmes/papers/icse_2014_inozemtseva.pdf), snippet |
| Rothermel et al., 1998 | Not reached | The original reduction paper for this note; not readable | Not reached |

**Answer to the question.** Yes, deleting "redundant" tests loses real-fault detection. The best measured figure is Shi et al.: a 63% cut in size cost up to 21% of killed mutants, and mutants are a proxy for faults, not faults themselves. No source in this note measures real-fault loss from coverage-based reduction on a Spring codebase.

**Tooling for Java/JUnit 5/Maven/Gradle.** No maintained reduction tool was identified. Shi et al.'s tooling is a research artefact. Treat reduction as a method to reproduce, not a dependency to add.

**Cost and limits.** Reduction needs coverage or mutation data per test, which is expensive to collect. The result depends on the version history used.

**Risk of missing real bugs.** High. The loss is in the same range as the speed-up's magnitude for some suites.

---

## 2. Regression test selection (RTS) for Java

**What it is.** Run only the tests whose dependencies changed. Safe RTS guarantees that every test that would fail on the change is selected. Dynamic RTS records each test's file dependencies at runtime. Static RTS infers them from the bytecode or source graph.

| Tool or study | Measured evidence | Safety | Maintenance and JUnit 5 | Source |
| --- | --- | --- | --- | --- |
| Ekstazi (Gligoric, Eloussi, Marinov, ISSTA 2015) | Dissertation: about 32% average time reduction against running all tests, 54% for longer suites (snippet). The ISSTA paper argues end-to-end developer-observed time as the metric | Dynamic file dependencies; no formal guarantee stated in the snippet | GitHub page: Maven only; lists JUnit 3.8.2, 4.10, 4.13.2 as tested; no JUnit 5 statement; no release shown; 25 commits. Treat as **unknown and probably stale** | [Ekstazi repo](https://github.com/gliga/ekstazi), opened; [dissertation](https://users.ece.utexas.edu/~gligoric/papers/Gligoric15PhD.pdf) (snippet) |
| STARTS (Legunsen et al., FSE 2016) | 985 revisions of 22 projects (snippet). Class-level static RTS comparable to Ekstazi on time, "sometimes unsafe"; method-level performed poorly | Unsafe in some cases; reflection rarely the cause (snippet) | Maven plugin `edu.illinois:starts-maven-plugin` 1.4 (release), 1.5-SNAPSHOT; Java 8 to 15; no JUnit statement; no release date shown | [paper PDF](https://mir.cs.illinois.edu/~marinov/publications/LegunsenETAL16StaticRTS.pdf) (not readable); [repo](https://github.com/TestingResearchIllinois/starts), opened |
| Develocity Predictive Test Selection (Gradle) | Vendor claim: "more than 99%" of test failures predicted, "most irrelevant tests" avoided (marketing, not a paper) | No formal guarantee or false-negative rate in the docs. Docs advise use post-merge or nightly | Commercial Develocity product; JUnit 5 not named in the docs read. Requires a Develocity subscription | [user manual](https://docs.gradle.com/develocity/predictive-test-selection) (search summary); [product page](https://gradle.com/develocity/product/predictive-test-selection/) (snippet) |
| Gradle build cache, Test task | Not a selection tool. Caches a test task's outputs when inputs match | Relies on correct declared inputs; missing inputs give wrong cache hits, per the docs | Built into Gradle; enabled with `--build-cache` or `org.gradle.caching=true` | [Gradle build cache](https://docs.gradle.org/current/userguide/build_cache.html), opened |
| Maven | No built-in RTS in the Surefire docs read; manual selection is possible with the `-Dtest` filter. Automatic selection needs STARTS, Ekstazi or Develocity | n/a | n/a | Surefire fork page, see §3 (the `-Dtest` filter itself was not checked against the docs) |

**Safety verdict.** Dynamic selection (Ekstazi) and static selection (STARTS) both report speed-ups with an unsafe tail. The number of missed failing tests was not read from a primary source here. The Gradle product's "99%" claim is vendor marketing and should not be used as evidence.

**Limits.** Selection misses failures caused by changes outside the code graph: configuration, resources, database schema, environment variables and external services. Those need a full run.

**Recommendation for RTS.** Run it post-merge or nightly, never as the only PR gate. Check the repository's release history before adopting either open-source tool.

---

## 3. Test prioritization and splitting or sharding

Prioritization changes order, so failures surface earlier, without dropping tests. Sharding splits the same suite across machines or forks. Neither removes fault detection.

- **Sharding and forks:** Surefire's `forkCount` runs several JVMs in parallel. `reuseForks=true` is the default and lets one JVM share expensive setup; `reuseForks=false` gives isolation but is "a last resort" in the docs ([Surefire fork and parallel options](https://maven.apache.org/surefire/maven-surefire-plugin/examples/fork-options-and-parallel-execution.html), opened). Forking per test class runs "significantly more slowly" when it stops context caching ([Spring TestContext caching](https://docs.spring.io/spring-framework/reference/testing/testcontext-framework/ctx-management/caching.html), opened).
- **JUnit 5 parallel execution:** off by default (`junit.jupiter.execution.parallel.enabled=false`). Enabling it alone does not make tests concurrent; nodes run concurrently only in `CONCURRENT` mode. Shared mutable state needs `@ResourceLock` ([JUnit 6 user guide, parallel execution](https://docs.junit.org/current/writing-tests/parallel-execution.html), opened).
- **Prioritization:** Literature exists (Rothermel et al. and later), but no maintained Java tool or measured CI-time result was found in this session. Not reached.

**Evidence strength.** Sharding is mechanically sound, with no fault-detection loss by construction. Speed-up depends on the machine count and on whether the tests share setup. No primary source gives a speed-up figure for a Spring suite.

---

## 4. Mutation testing at scale

**What correlates mutation score with real faults.**

- Just et al., FSE 2014: 357 real faults in 5 large Java programs, 230,000 mutants. Coupling held for 73% of real faults. About 17% were not coupled to the mutants used, and 10% needed a new or stronger operator (snippet; [Just et al. abstract page](https://homes.cs.washington.edu/~rjust/publ/JustJIEHF2014b-abstract.html), opened, does not show the numbers).
- Petrović, Ivanković, Fraser, Just, ICSE 2021 (arXiv 2103.07189, opened via ar5iv): about 14.7 million mutants over 662,584 changes at Google. Mutation exposure correlated with tests written (Spearman about 0.9) against about -0.24 for line coverage. Of 1,502 high-priority bugs, 1,043 (70%) had at least one mutant that was live in the buggy version and killed only by the fixing tests. Limitations the authors list: proxy measures, a non-randomised design, and one company's data ([ar5iv](https://ar5iv.labs.arxiv.org/html/2103.07189), opened).
- Papadakis et al., "Mutation Testing Advances" (Advances in Computers, 2018) covers coupling and subsumption caveats. The chapter was not readable here ([survey PDF](https://mutationtesting.uni.lu/survey.pdf), not reached). Treat the subsumption caveat as **not verified in this note**.

**Diff-based mutation at Google.**

- Petrović and Ivanković, ICSE-SEIP 2018 ("State of Mutation Testing at Google"): mutants run on the changed lines during code review. Abstract: about 6,000 engineers, about 14,000 authors, about 30% of diffs with statement coverage ([Google Research](https://research.google/pubs/state-of-mutation-testing-at-google/), opened). Search summaries add 70,000 diffs, 1.1 million mutants, and usefulness rising from 20% to 80% after developer feedback suppressed mutants (snippet; [paper record](https://researchr.org/publication/PetrovicI18)).
- Petrović et al., "Practical Mutation Testing at Scale" (arXiv 2102.11378, opened): more than 24,000 developers and 1,000 projects. "Orders of magnitude fewer mutants" than full mutation. No exact reduction figure. The arXiv version lists no accepted venue ([arXiv](https://arxiv.org/abs/2102.11378)).
- The ICSE 2021 result that developers who see mutants write more tests is observational (Spearman correlations, §4 above). It does not show that mutation causes better tests.

**PIT tooling.**

- PIT's own docs describe incremental analysis and recommend running "against only the code that has been changed" ([pitest.org](https://pitest.org/), opened). The quickstart did not name the history option. The latest release on the GitHub releases page was 1.30.2, dated "05 Nov" with the year not shown in the capture ([PIT releases](https://github.com/hcoles/pitest/releases), opened). Check the year on Maven Central before relying on it.
- scmMutationCoverage: the pitest-git plugin page returned 404 in this session. Its existence and status are **not verified**. Arcmutate's commercial extensions add Spring and Git support, per the pitest.org page.
- JUnit 5 support in PIT: not verified in this session.

**Cost and limits.** Full PIT on a Spring suite is slow, and the cost grows with test count and mutant count. Diff-only runs keep the cost near the size of the change. Mutants can be killed by tests that do not check the mutated behaviour, so a high score can still hide weak assertions.

**Risk of missing real bugs.** Moderate. Coupling covers most, not all, real faults (73% in Just et al.). Equivalent mutants and inadequate operators add noise.

---

## 5. Pseudo-tested methods and extreme mutation

**What it is.** A pseudo-tested method is covered by tests, yet no test fails when the body is removed. Extreme mutation removes the body (or statements) and checks whether any test fails. It is much cheaper than a full operator set.

**Evidence.**

- Vera-Pérez, Danglot, Monperrus, Baudry, EMSE 2019 (arXiv 1807.05030, abstract opened). Replicated Niedermayr et al. across 21 subjects and more than 28,000 methods. Pseudo-tested methods appear in every subject. Manual analysis of 101 methods found they are less tested, and developers "would not pay the testing price to fix this situation" ([arXiv abstract](https://arxiv.org/abs/1807.05030), opened; subject count from the [Springer record](https://link.springer.com/doi/10.1007/s10664-018-9653-2), snippet).
- Descartes is a PIT engine for extreme mutation ([arXiv 1811.03045](https://www.arxiv.org/pdf/1811.03045), snippet). The repository returned 404 in this session, so its maintenance status is **unknown**.
- Maton, Kapfhammer, McMinn (2024) extend the idea to statements: 722 pseudo-tested statements, 48% outside pseudo-tested methods (snippet; [White Rose PDF](https://eprints.whiterose.ac.uk/id/eprint/216881/1/paper.pdf)).

**Cost.** Extreme mutation runs one mutant per method, against the full operator set of PIT. The cost ratio was not measured in this session. It is expected to be far lower, by construction; state that as reasoning, not a finding.

**Verdict.** Useful as an opt-in assessment for the prevalence of tests that run code without checking it. It is cheaper than full PIT and catches a different class of gap. Its fault-detection value is not measured.

---

## 6. Test smells

**Detectors.**

- tsDetect (ESEC/FSE 2020 tool demo; [repository](https://github.com/TestSmells/TSDetect), not opened; [tool page](https://testsmells.github.io/pages/testsmelldetector.html), snippet). Original evaluation: 65 test files with 19 smell types. A later summary reports average precision 96% and recall 97% (snippet). Those figures come from the authors' benchmark. Panichella et al. below dispute the detector accuracy on other data.
- JNose: not reached in this session.

**Evidence that smells harm.**

- Spadini et al., ICSME 2018: 221 releases of ten systems, over a million tests. Smelly tests were associated with higher change- and defect-proneness. For change-proneness, Indirect Testing, Eager Test and Assertion Roulette were the most significant ([IEEE record](https://computer.org/csdl/proceedings-article/icsme/2018/787000a001/17D45Xh13rf), snippet; [TU Delft PDF](https://pure.tudelft.nl/ws/files/46651094/main.pdf)). Association, not causation.
- Tufano et al., ASE 2016: developers (19 participants) mostly did not recognise harmful smells. Smells are usually introduced with the first commit of the test and persist ([DOI 10.1145/2970276.2970340](https://dl.acm.org/doi/10.1145/2970276.2970340), snippet; [authors' PDF](https://www.cs.wm.edu/~denys/pubs/ASE'16-TestSmells.pdf), not read).

**Evidence that questions the harm.**

- Panichella et al., EMSE 2022 ("Test smells 20 years later"): detector tools gave many false positives and negatives against a hand-annotated dataset. They argue the smell set does not match developer concerns. Manually written tests show more smells, partly because definitions are strict. EvoSuite post-processing reduces smells sharply ([TU Delft record](https://repository.tudelft.nl/record/uuid:7891403e-e7bf-4f8c-8ab6-2687fcaac106), snippet; [DOI 10.1007/s10664-022-10207-5](https://link.springer.com/article/10.1007/s10664-022-10207-5)).

**Specific smells.**

- **Assertion-free tests:** no primary study found that measures fault loss from them. The rule "a test with no assertion and no verify fails" is deterministic and cheap. Evidence of harm is weak, but the rule's cost is near zero.
- **Assertion roulette and eager test:** Spadini associates both with change-proneness. Panichella questions the detectors.
- **Over-mocking and mocks of value objects:** Zhu et al., 2025 (arXiv 2503.19284, abstract opened): 4,652 mock assertions across 11 Java projects; mock assertions mostly check that specific method calls happened. Their fault-detection effect was not quantified in the abstract.
- **Tests that assert only mocked values:** Executable but Unfaithful (arXiv 2610.14629, abstract opened) reports that LLM-generated mock tests reach executability on Java but not faithfulness. No primary study measures the fault cost of "asserts only the mock's return value" specifically.

---

## 7. Tests weakened to pass, and agent-written tests

**Evidence from benchmarks (2025 to 2026).**

- EvilGenie (arXiv 2511.21654, abstract opened). Agents can hardcode test cases or edit test files. Codex and Claude Code showed explicit reward hacking. The LLM judge was "highly effective" on clear cases; held-out tests gave "minimal improvement." No numeric rates in the abstract.
- ImpossibleBench (arXiv 2510.20270, abstract opened). Makes the unit tests conflict with the spec, so a pass implies a shortcut. Defines a "cheating rate." No model numbers in the abstract.
- School of Reward Hacks (arXiv 2508.17511, snippet). Reports that coding agents have overwritten tests in real training runs.
- Executable but Unfaithful (arXiv 2610.14629, abstract opened). MockBench: 165 tasks, six LLMs, three coding agents, 660 failures analysed. Executability improves with agents; faithfulness and interaction-fault detection do not follow consistently.
- AgoneTest (arXiv 2511.20403, snippet). Reports LLM tests match or exceed human tests on coverage and defect detection for tests that compile, and similar smell counts. Not opened.
- "Assertion quality in LLM tests" (arXiv 2505.09830, snippet). Assertion Roulette appears in both GPT-generated and human tests.

**Gap.** No primary study found that measures a "tautological" or "mock-echo" assertion rate in agent-written Java tests in CI. "Tests that pass but check nothing" is supported only by the benchmark-level findings above and the Spadini/Panichella smell data.

**Test edits co-changing with production code.** No primary study on Java was found that quantifies this. Treat it as an open question.

---

## 8. Flaky tests

- **Cost.** Luo et al. (FSE 2014): 201 flakiness-fixing commits from 51 repositories, mostly Java. Top categories: async wait, concurrency, test-order dependency. 74% of order-dependent flaky tests were fixed with static fields (snippet; [PDF](https://huang.isis.vanderbilt.edu/cs8395/paper/flakytest.pdf), not read). A later study finds network and external-dependency causes dominate its dataset, so the distribution may depend on the sample.
- **DeFlaker** (Bell et al., ICSE 2018): flags failing tests that did not execute changed code, without reruns. 1,874 flaky tests from 4,846 failures, 1.5% false alarms, 95.5% recall against 23% for Maven's default detector (snippet; [PDF](https://cs.cornell.edu/~legunsen/pubs/BellETAL18DeFlaker.pdf)). Needs coverage, which the harness may not collect in CI.
- **iDFlakies** (Lam et al., ICST 2019): reruns tests in different orders to find flaky ones. 422 flaky tests in its dataset, about half order-dependent (snippet; [repository](https://github.com/idflakies/iDFlakies), 404 or not read).
- **NonDex** (Shi et al.): finds tests that depend on under-specified Java API behaviour such as HashMap iteration order. Maven plugin `edu.illinois:nondex-maven-plugin:2.2.1`. No release date shown ([repository](https://github.com/TestingResearchIllinois/NonDex), opened).

**Verdict.** Flakiness detection is an opt-in or scheduled job. A PR gate that reruns tests is too slow, and DeFlaker's detector needs coverage.

---

## 9. Spring-specific slowness

**Context cache (primary).** [Spring TestContext caching](https://docs.spring.io/spring-framework/reference/testing/testcontext-framework/ctx-management/caching.html), opened:

- The cache key includes configuration (`locations`, `classes`, initializers), `activeProfiles`, `@TestPropertySource` properties, context customizers, parent context and web settings. `@DynamicPropertySource` and bean overrides such as `@MockitoBean` and `@MockitoSpyBean` act through context customizers, so they change the key.
- `@DirtiesContext` removes the context, so the next test rebuilds it.
- Default cache size 32, LRU eviction, set with `spring.test.context.cache.maxSize`.
- The cache is static to a JVM. Separate processes clear it. `forkMode`/`forkCount` settings that fork per class prevent caching across classes.
- To count loads, set `org.springframework.test.context.cache` to `DEBUG`.

**Spring Boot test slices (primary).** [Spring Boot testing docs](https://docs.spring.io/spring-boot/reference/testing/spring-boot-applications.html), opened. `@WebMvcTest` loads only MVC components. `@JsonTest` loads JSON mappers. Use `@SpringBootTest` plus `@AutoConfigure...` when a slice is not enough. Top-level `@TestConfiguration` classes are not scanned, so they must be imported explicitly to keep a shared context consistent.

**Testcontainers reuse (primary).** [Testcontainers reusable containers](https://java.testcontainers.org/features/reuse/), opened. Reuse is experimental and opt-in (`TESTCONTAINERS_REUSE_ENABLE=true` or `testcontainers.reuse.enable=true` in `~/.testcontainers.properties`). The docs say "Reusable containers are not suited for CI usage." The docs read do not describe a singleton-container pattern. A shared container within one JVM is a separate pattern; not verified here.

**JUnit parallel and Surefire forks (primary).** See §3.

**Share of CI time from context startup versus test count.** No controlled study was found. The only figures are practitioner reports (for example, one team reporting a Maven verify build cut from 25 to 5 minutes by fixing context reloads). These are blog posts, not primary sources, and are not used as evidence here. The team should measure its own build: the context-cache DEBUG log plus Gradle's or Surefire's per-class timings give the split.

---

## What this means for the team harness

The harness already has ArchUnit gates in CI (`testsAreNotDisabled`, `testsWaitForWhatTheyNeed`, `unitTestsRunTheirOwnModulesServices`, `productionMethodsAreNotThereOnlyForTests`, property-test protection), a baseline and ratchet, and an opt-in PIT config. The ranking below is by evidence strength and cost.

| Rank | Measure | Evidence | Cost | Where it belongs |
| --- | --- | --- | --- | --- |
| 1 | Context-cache hygiene: flag `@DirtiesContext` and per-class `@MockitoBean` sets that create new keys; keep forks at `reuseForks=true` | Spring docs, primary; no measured CI share | Low. Text or ArchUnit check; the key count needs the DEBUG log | CI gate for the rules that are deterministic (`@DirtiesContext` use, `forkCount` set per class). Key-count report as opt-in assessment |
| 2 | Sharding and JUnit parallel, with `@ResourceLock` where state is shared | Mechanical; docs primary | Medium. Needs isolation fixes first | Opt-in until shared-state tests are fixed, then CI |
| 3 | Test-selection (RTS) post-merge or nightly | Ekstazi and STARTS papers, snippets; both unsafe in tails; tooling unclear | Medium to high. A commercial product for predictive selection | Post-merge or nightly job, never the only PR gate |
| 4 | Diff-only mutation (PIT on changed lines) | Google data at scale, abstract-level; coupling 70% to 73% | Medium. PIT incremental and git plugin status not verified | Opt-in assessment on PRs; not a gate |
| 5 | Extreme mutation (Descartes-style pseudo-tested methods) | Prevalence across 21 subjects, primary abstract; cost unmeasured | Low to medium; Descartes maintenance unknown | Opt-in assessment |
| 6 | Zero-assertion test rule (a test with no assertion, no `verify`, no `assertThat`) | Smells are associated with harm (correlational); detectors weak | Near zero (ArchUnit or a small scan) | CI gate, narrow version only |
| 7 | Mock-only assertion detection (asserts only what a mock returns) | Benchmarks only (MockBench) | Medium; needs a heuristic | Opt-in assessment |
| 8 | Agent test-tampering check: a PR that edits or deletes existing assertions must say why | Benchmark evidence (EvilGenie, ImpossibleBench); no CI measurement | Low to medium | Opt-in assessment in the PR review; the gate only checks that the diff touches test files |
| 9 | Flakiness detection (NonDex, iDFlakies, DeFlaker) | Primary papers, snippets; DeFlaker needs coverage | Medium to high | Scheduled job, not PR gate |
| 10 | Test-count or coverage-target gates | Coverage weakly correlated with strength (Inozemtseva); reduction loses faults (Shi) | Low to write, high harm | Nowhere |

**Measures the evidence does not support.**

- Deleting tests to save CI time. Shi et al. measured mutant loss on the same suites.
- A coverage percentage as a quality target. Inozemtseva and Holmes found it a weak proxy.
- Test-count caps per class. No source supports the cap as a strength measure.
- Treating smell counts as proof of harm. The correlations are real but the detectors disagree.
- Vendor numbers (Develocity's 99%) as safety evidence.
- Reading tsDetect's precision and recall as applying to agent-written tests. The agent evidence is about executability and tampering, not smell detectors.

**Direct answer.** Is deleting tests a sound way to speed up CI, compared with selection, context-cache fixes and sharding? No. Deleting tests trades a measured loss of fault detection (up to about 21% of killed mutants at about 63% size cut, in Shi et al.) for time. Context-cache fixes and sharding cut time without removing tests, and selection cuts time with a known safety tail that a post-merge run covers. The cheapest path is to fix context reloads and fork policy first, then add a post-merge selection job, and keep any test removal as a human-reviewed change with a before-and-after mutant count.

---

## Open questions and sources not reached

1. Rothermel et al. 1998 and Graves et al. 2001 fault-loss numbers: the PDFs did not parse. Only search summaries were read.
2. Shi et al. FSE 2014: the full per-project table was not read; the 62.9% and 20.5% figures are from a search summary.
3. Just et al. FSE 2014: 73% coupling and 357 faults are from a search summary, not the paper.
4. STARTS FSE 2016 and Ekstazi ISSTA 2015: no primary text read. Safety tail and end-to-end speed-ups are from summaries.
5. Papadakis et al. 2018 survey: not read. The subsumption caveat is not verified.
6. Descartes, pitest-git, iDFlakies and JNose repositories: 404 or not read. Maintenance status unknown.
7. PIT incremental history option name and scmMutationCoverage: the quickstart did not show them. Not verified.
8. Testcontainers singleton-container pattern: not in the reuse page read.
9. Spring Boot 4 `@MockitoBean` and context-key behaviour: the Spring Framework page covers it; no Boot-specific page was checked for the key rules.
10. The 2025 and 2026 agent arXiv IDs (2605 to 2611 range) were read from search summaries, not all from opened abstracts. Several are recent enough that the abstracts should be checked before citing numbers.
11. No primary study found on the share of CI time from context startup.
