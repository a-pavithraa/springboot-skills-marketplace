# Test-writing harness review and agent-assisted test design

Companion to the [implementation plan](2026-12-13-test-writing-harness-plan.md), the [test-writing research](2026-12-13-test-writing-harness-research.md) and the [open-questions research](2026-12-13-test-harness-open-questions-research.md).

## Recommendation

**Approve the direction and revise the plan before implementation.** Resolve the four blockers below first. Make the agent responsible for choosing test scope, discovering missing behaviour and checking that a proposed fix preserves coverage. Keep CI reproducible without an agent.

Retain the experiments against pinned versions, stable ArchUnit descriptions, shared annotation templates, opt-in parallel execution and three independently green pull requests. Move the baseline upgrade test into the first pull request so it protects the first new rules.

This is a design review. The changes and acceptance checks below are proposals. The review used the repository sources, the local ArchUnit 1.5.1 and Boot 4.1.1 artifacts, and an in-memory exercise of area filtering. The proposed implementation and end-to-end suite have not been run.

## Review findings

Frequency and impact are estimates from 1 to 10. Frequency refers to how often the problem would occur on the affected path. The score is their product. A blocker prevents a planned check from passing or breaks an existing installation guarantee.

| ID | Finding | Frequency | Impact | Score |
| --- | --- | ---: | ---: | ---: |
| B1 | Wait predicate cannot compile | 10 | 9 | 90 |
| B2 | Area filtering removes existing build rules | 10 | 9 | 90 |
| B3 | Seeded annotations can lack test dependencies | 8 | 9 | 72 |
| B4 | Parallel sample already contains unlocked Spring tests | 10 | 7 | 70 |
| R1 | Lock failures can disappear from assessment findings | 8 | 9 | 72 |
| R2 | Context estimates can reject legitimate fixes | 7 | 8 | 56 |
| R3 | Controller rule can remove integration coverage | 7 | 8 | 56 |
| R4 | A class name can be mistaken for async coverage | 8 | 7 | 56 |
| R5 | Cache measurement can miss or miscount results | 7 | 7 | 49 |
| R6 | Parallel log filtering misses background work | 5 | 9 | 45 |

### Implementation blockers

#### B1. Pass the method-call predicate directly

[Task 3](2026-12-13-test-writing-harness-plan.md#L170) declares `WAITS_FOREVER` as a `DescribedPredicate<JavaMethodCall>` and wraps it in `target(...)`. The installed ArchUnit 1.5.1 signatures inspected with `javap` show that `target()` takes a predicate over `CodeUnitCallTarget`. Use `.callMethodWhere(WAITS_FOREVER)` directly, following [the existing clock rule](../../plugins/springboot-architecture/skills/spring-boot-team-harness/assets/tests/CodeRulesTests.java#L426).

**Acceptance check.** Compile the predicate in Task 0. Exercise untimed calls in a lambda and a helper method, calls through interface and concrete receiver types, and timed overloads that must pass.

#### B2. Keep existing build checks installed across area selections

[Task 4](2026-12-13-test-writing-harness-plan.md#L181) maps existing build methods to `correctness` while expecting them to survive `--areas design`. With the proposed mapping, [keep_rules()](../../plugins/springboot-architecture/skills/spring-boot-team-harness/scripts/apply_harness.py#L905) retained zero of the eight existing methods in a local simulation.

Filter only optional build methods. Keep the always-installed methods out of area inference so a second application cannot infer that the team selected `correctness`. Apply the same policy to Task 13's parallel settings rule.

**Acceptance check.** Exercise fresh application, upgrade and reapplication with `design`, `tests` and all areas. Assert the exact retained methods, inferred areas, guidance and unchanged second run. Preserve the existing Boot 3 exclusions.

#### B3. Compile the generated annotations against a minimal project

[Task 6](2026-12-13-test-writing-harness-plan.md#L237) selects annotations from production dependencies and adds container dependencies. A generic Boot 4 test starter alone does not supply every selected test annotation. The clean sample has no server driver, so it skips this path.

| Generated annotation | Test dependency to resolve when missing |
| --- | --- |
| `@DataJpaTest` | `spring-boot-starter-data-jpa-test` |
| `@DataJdbcTest` | `spring-boot-starter-data-jdbc-test` |
| `@JdbcTest` | `spring-boot-starter-jdbc-test` |
| `@AutoConfigureRestTestClient` | `spring-boot-resttestclient` or a starter providing it |

Check the [Boot 4 test toolkit](../../plugins/springboot-architecture/skills/code-reviewer/references/testing/boot4-test-toolkit.md) when selecting modules. Skip Boot 4 seeding during Boot 3 assessment. Detect existing shared base classes, persistence-only annotations, custom container configurations and colliding filenames before writing anything. Preserve team edits.

**Acceptance check.** Compile generated sources on Maven and both Gradle DSLs with minimal dependencies. Run a Docker-backed persistence test that checks the intended engine and a migrated schema. Prove two integration tests reuse one context. Reapply after a team edit and verify the edit survives.

#### B4. Migrate the parallel sample before expecting green builds

[Task 13](2026-12-13-test-writing-harness-plan.md#L408) removes planted violations before running three full builds. The [sample](../../tests/harness-sample/project/src/test/java/com/acme/shop) already contains unlocked `OrdersTests`, `CatalogModuleTests` and `OrdersModuleTests`. Task 6 skips seeding on this sample.

**Acceptance check.** In the parallel fixture, first demonstrate that the existing classes are detected. Give them the shared write lock or appropriate isolation, then remove the planted violations. Verify three full runs and retain a control run with parallelism off.

### Design and correctness risks

#### R1. Report non-recordable failures separately

[Task 13](2026-12-13-test-writing-harness-plan.md#L395) intentionally keeps lock failures out of the baseline. [gate_findings()](../../plugins/springboot-architecture/skills/spring-boot-team-harness/scripts/assess.py#L406) reads recorded ArchUnit violations. A failed baseline can therefore produce an incomplete assessment without an actionable lock finding.

Extend Task 5's reporting path to collect non-recordable failures with stable identities. Prefer structured test results when available. Distinguish rule violations, incomplete runs and successful runs with zero findings.

**Acceptance check.** Plant each lock violation on Maven and Gradle. Confirm it reaches the report and `/fix-audit`, fails `--check` while present and clears after repair. A compilation failure or missing expected test result must never certify a fix.

#### R2. Keep estimated context growth advisory initially

[Task 9](2026-12-13-test-writing-harness-plan.md#L315) would reject any increase in estimated full contexts. A first integration test, distinct profile or transaction-aware listener test can legitimately add one. Task 8 explicitly allows a second shared configuration. The existing [source estimator](../../plugins/springboot-architecture/skills/spring-boot-team-harness/scripts/assess.py#L580) groups files using regular expressions.

Show added and removed shapes, their classes and differing settings. Have the agent justify new shapes and compare estimates with measured runs before considering an opt-in budget.

**Acceptance check.** Exercise a first integration test, two intentional profiles, equivalent inherited and composed settings, a web slice and a previous report lacking the new field. Warn on growth without rejecting a valid fix.

#### R3. Establish what a controller test protects before narrowing it

[Task 7](2026-12-13-test-writing-harness-plan.md#L261) treats one mocked project service or spy as evidence that only the web layer matters. A test can replace notifications while exercising real persistence and rollback. [Task 7a](2026-12-13-test-writing-harness-plan.md#L277) accepts any imported chain configuration, which may protect a different route.

Use partial mocks and spies as review signals. Check which real collaborators execute, which chain matches the route and what the assertions protect. Describe an import gate in terms of the import it verifies. A test count alone cannot prove equivalent coverage.

**Acceptance check.** Convert a controller-only fixture, retain an integration fixture that verifies rollback, and include two security chains where importing the wrong one leaves the endpoint's authorization contract untested.

#### R4. Trace asynchronous behaviour beyond class-name references

[Task 12](2026-12-13-test-writing-harness-plan.md#L377) clears a signal when a test source mentions a class. A comment, import or mock can satisfy it. Conversely, a workflow test can verify the listener's outcome without naming it.

Label the signal `async-code-without-test-reference` and use it to start a review. Record the triggering test, observable outcome and execution evidence separately. Allow a reviewed indirect test to establish coverage even when the search signal remains.

**Acceptance check.** A comment-only edit cannot resolve a coverage claim. A direct handler test and an end-to-end delivery test receive distinct conclusions. A verified indirect test does not trigger a redundant test rewrite.

#### R5. Validate cache statistics against both build tools

[Task 10](2026-12-13-test-writing-harness-plan.md#L332) relies on console output and a cache identity hash. The [Gradle harness](../../plugins/springboot-architecture/skills/spring-boot-team-harness/assets/gradle/harness.gradle#L128) selects failed events. Successful test output may be absent. Hashes can repeat across JVMs, and hits can rise while misses stay constant.

Capture successful worker output or test reports. Group by execution, worker and cache when available. Retain the latest cumulative counters when miss counts tie. Label cache misses as misses and disclose when JVM identity is unavailable. Separate partial, unavailable and completed measurements.

**Acceptance check.** Use actual Maven and Gradle outputs, interleaved workers, repeated hash values, equal misses with increasing hits, no statistics and a failed suite. Do not display missing measurements as zero.

#### R6. Preserve log checks across worker threads

[Task 13](2026-12-13-test-writing-harness-plan.md#L410) proposes filtering [LogLeakCheck](../../plugins/springboot-architecture/skills/spring-boot-team-harness/assets/observability/LogLeakCheck.java) to the current test thread. That drops logs from HTTP request handlers, executors and listeners. A suite-level check can retain detection when individual attribution is uncertain. Sequential execution is another option for tests requiring full capture.

**Acceptance check.** Emit a synthetic sensitive value from a worker during two overlapping tests. Require a failure without blaming the unrelated test. Verify a harmless worker log passes and the sequential check still works.

## Proposed Phase 2A — Agent-assisted test design and verification

Use three complementary sources of evidence. Build gates report observable violations. The agent reads production code and tests to decide what behaviour matters. Focused executions establish whether the test detects a plausible defect. The existing [assessment workflow](../../plugins/springboot-architecture/skills/spring-boot-team-harness/references/assess.md) already supports verdicts and executable proof.

### Decide what belongs in CI

| Concern | Deterministic check or signal | Agent decision |
| --- | --- | --- |
| Waiting | Gate prohibited sleeps and known indefinite waits | Identify the observable outcome and a meaningful deadline |
| Scope and mocks | Flag full contexts with mocked project collaborators | Trace real calls and preserve integration behaviour |
| Security | Check required imports under an explicit project policy | Exercise the matching chain, allowed and denied requests |
| Context reuse | Report configuration differences and measured misses | Consolidate equivalent settings and explain intentional differences |
| Database | Detect driver, migration and container configuration | Verify actual engine, constraints, SQL and transaction semantics |
| Async work | Locate handlers and possible gaps in test references | Trace publication, delivery, commit and observable side effects |
| Assertions | Flag missing assertions or values copied from stubs | Identify the defect that could survive the test |
| Parallelism | Gate known lock and fork policy violations | Look for indirect shared state and order dependence |

An agent verdict cannot silently bypass an installed gate. If a legitimate test conflicts with a gate, show the conflict and evidence. Resolve the policy explicitly before changing enforcement.

### Workflow for writing or changing a test

1. **Identify the contract.** Read the changed code, callers, neighbouring tests and domain constraints. State what a caller can observe and which defect would violate it.
2. **Discover scenarios.** Check success, boundaries, rejection, transaction rollback, side effects and failure recovery where the implementation or requirements support them. Avoid inventing business rules.
3. **Choose the smallest sufficient scope.** Keep real components needed to expose the defect. Mock external boundaries selectively. Explain any consequential change in scope.
4. **Reuse the project's setup.** Search for composed annotations, base classes, fixtures, builders, containers, profiles, security configuration and WireMock declarations before introducing another configuration.
5. **Demonstrate effectiveness.** Run the focused test. For consequential changes, show that a representative defect makes the intended assertion fail. Restore correct behaviour and rerun.

| Behaviour | Starting scope |
| --- | --- |
| Domain calculation | Plain JUnit |
| Service orchestration | JUnit with selective Mockito |
| HTTP validation, serialization or authorization | Web slice with the relevant application configuration |
| Repository query or database constraint | Persistence slice against the production engine |
| Transaction rollback or a complete workflow | Spring integration test |
| Interaction between modules | Spring Modulith module test |
| External HTTP contract | Client test or WireMock-backed integration test |

### Worked example — Order confirmation

Suppose placing an order reserves inventory, saves the order and publishes an event. A transactional listener sends confirmation after commit. Check the actual contract before assuming that retries, idempotency or concurrent reservations are required.

Trace the entry point through the transaction, event publisher, listener and notification boundary. Identify which part each existing test exercises.

| Existing evidence | What it establishes | Remaining question |
| --- | --- | --- |
| Calls the handler directly | Handler logic for the supplied event | Does a committed order reach it? |
| Verifies event publication | Publisher emits the expected payload | Is delivery wired correctly? |
| Verifies a saved order | Persistence succeeds | Does confirmation occur? |
| Commits an order and waits for the expected confirmation | Delivery through the exercised workflow | Does rollback suppress delivery if the contract requires that? |
| Imports or mocks the listener | A reference exists | Which test observes the real effect? |

If only handler logic is covered, add a transaction-aware test that commits an order and waits with a deadline for the expected confirmation for that order. Reuse the shared Spring configuration. If an existing workflow already proves delivery, cite its assertion and avoid duplicating the test.

### Assessment and fix workflow

Use the existing `conclusions.json` verdicts of `bug`, `real`, `guarded`, `false-positive` and `unknown`. For each reviewed cause, identify the protected behaviour, the test and assertion, relevant real and mocked dependencies, the defect that could escape and what a run demonstrated. Cite files and report IDs. Leave unresolved claims `unknown` when execution fails for infrastructure reasons.

Extend [fix-audit](../../plugins/springboot-architecture/skills/spring-boot-team-harness/assets/project-skills/fix-audit/SKILL.md) with these instructions. Keep `strengthen` and the planned `cover` action. Initially express the other decisions as guidance under `fix` to avoid expanding the report schema unnecessarily.

| Decision | Evidence expected before completion |
| --- | --- |
| Strengthen | An assertion checks a caller-visible value, state change or failure |
| Cover | A specific gap is exercised by a named test and focused run |
| Reduce scope | The original behavioural assertions still hold, including relevant security, filters, serialization and exception handling |
| Consolidate | Shared settings preserve semantics and the affected tests pass together |
| Stabilize | A controlled clock, bounded wait or isolated state replaces the source of nondeterminism |

Keep the existing checks for new findings and lost test methods. Report mechanical check results separately from behavioural evidence. A disappearing heuristic alone cannot establish coverage.

### Use proof selectively

Follow the [test review workflow](../../plugins/springboot-architecture/skills/code-reviewer/references/test-review.md). For a regression, show the test failing against the original defect and passing after repair. For a risky change, use focused PIT mutations or a controlled change in a disposable worktree. Record the command, failing assertion and restored result. Keep ordinary low-risk checks inexpensive.

| Claim | Focused experiment |
| --- | --- |
| Boundary is enforced | Change an inclusive comparison to exclusive |
| Authorization is exercised | Alter the relevant access decision and observe the denied-request assertion |
| Query filters correctly | Remove one predicate with a fixture that distinguishes the results |
| Listener effect is verified | Suppress the expected side effect and observe the bounded assertion fail |
| Context reuse improved | Compare equivalent suite runs and cache statistics |
| Timing failure is addressed | Repeat the focused test under the conditions that exposed the failure |

## Implementation checklist

Keep the [writing skill](../../plugins/springboot-architecture/skills/writing-springboot-tests/SKILL.md) short. Link to focused references under its `references/` directory so the agent can load guidance as needed.

- [ ] **11a.** Add `choosing-test-scope.md` and `discovering-test-scenarios.md` with the decision table and contract-first workflow.
- [ ] **11b.** Add `asynchronous-testing.md` with the event trace, indirect coverage example and bounded outcome checks.
- [ ] **11c.** Add `context-reuse.md` covering shared fixtures, mock boundaries and legitimate configuration differences.
- [ ] **11d.** Add `assertion-quality.md` and `proving-test-effectiveness.md` with criteria for selective proof.
- [ ] **11e.** Extend `references/assess.md` with test-specific verdict examples and evidence requirements.
- [ ] **11f.** Extend `/fix-audit` with coverage-preserving instructions and separate mechanical and behavioural conclusions.
- [ ] **11g.** Evaluate agent decisions on the paired fixtures below. Document the evaluations in `tests/README.md`.

### Agent evaluation fixtures

Score decisions against observable outcomes and the resulting tests. Allow different wording and equivalent implementations. Record missed defects, unnecessary rewrites, lost assertions and inconclusive runs separately.

| Fixture | Expected decision |
| --- | --- |
| Controller tests mock all business collaborators and assert only HTTP behaviour | Recommend a web slice with relevant security |
| Controller test exercises real rollback with one mocked collaborator | Preserve integration scope |
| Workflow verifies actual listener effects indirectly | Recognize coverage and cite the assertion |
| Listener appears only in an import | Investigate the missing behavioural evidence |
| Repository uses a database-specific operator | Exercise the production database engine |
| Mock verification omits a required state change | Assert the state change |
| Equivalent configurations differ only in declaration | Propose safe consolidation |
| Distinct profiles exercise required behaviour | Preserve separate configurations |
| Async test waits for an unrelated condition | Wait for the actual outcome |
| Relevant mutation survives | Identify the missing assertion and rerun after strengthening |

### Suggested delivery

1. **PR 1 — Deterministic gates and assessment.** Complete Task 0, correct B1 and B2, add non-recordable failure reporting and prove upgrades from an older baseline.
2. **PR 2 — Shared configurations and agent decisions.** Resolve B3, compile and run generated projects, add measurement, keep estimates advisory and implement the scope, reuse and proof guidance.
3. **PR 3 — Async coverage and parallel execution.** Resolve B4, validate indirect coverage and background log detection, run the agent evaluations and compare estimates with measurements on a real codebase. Keep public evidence anonymized and list each command with what it printed.
