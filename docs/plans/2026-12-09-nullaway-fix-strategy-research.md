# Clearing NullAway marks without a blanket @Nullable: strategy research

**Status:** Research only. No code changed. Not committed.

**Goal:** Decide how `fix_nullaway.py` and the clear-nullaway workflow should resolve the ~170 remaining NullAway errors (about 126 decisions) on a real codebase. The three optimisation targets are LLM judgement only where needed, low token cost, and deterministic results wherever a machine can decide.

**Sources:** Each claim links to its owner. "Read" means the primary PDF or page was read in this session. "Snippet" means a search summary only. "Not verified" means the claim is ours or from memory and was not checked. Local files are cited by repo-relative path.

---

## Short answer

1. Blanket `@Nullable` is wrong for most of the remaining errors. The real variable is the nullness of each **declaration** (field, parameter, return); decide that once and NullAway propagates it.
2. NullAway Annotator showed that eager insertion raises errors, and searches with compiler-resolved impact regions. We take the lesson, not the search: it failed on this codebase's records, and a grep-based copy would miss overrides.
3. Profile first: group the 170 errors by kind and framework pattern, and clear what NullAway configuration can clear (`FIELD_INIT` on entities and DI fields, library models) before any card exists.
4. Framework annotations are **evidence**, not edits: `@RequestParam(required=false)` without `defaultValue`, validated request bodies, `@Column(nullable=false)` (a database constraint; `@GeneratedValue` ids are null before persist). Test code is outside NullAway in this harness, so no rule can fire on it.
5. Residual decisions get a fixed-size card. The answer is a label from a fixed list plus an evidence id, about 30 tokens; a deterministic codemod per label writes the edit.
6. Verify per package batch: one compile and the package's tests, bisect only on failure. Accept only if the targeted errors are gone and nothing new appears anywhere, no new suppression included.
7. NullRepair (arXiv 2507.20674) is the closest published design: 63% of 1,119 residual errors at about 15,000 tokens per error, with tests kept passing in 10 of 12 projects. Our estimate is ~70k–165k tokens for 126 decisions.
8. The decision file is local to the branch; once merged, the annotations are the record.
9. `@NullUnmarked` works on methods on our versions (§7), so marks can shrink from classes to methods and narrow the blind spot of still-marked readers.
10. Next: step 0 (profile, an hour) and a one-package, read-only pilot reviewed by hand. Build codemods and a model only where the pilot's numbers say they pay.

---

## 1. NullAway Annotator: what it does and why it does not carry over

**The search (read).** Karimipour, Pham, Clapp and Sridharan (ESEC/FSE 2023) treat NullAway as a black-box oracle. They search for a set of `@Nullable` qualifiers that minimises remaining errors. Three points from the paper matter for us:

- Eager insertion is wrong: "eagerly inserting all possible qualifiers could *increase* the final number of errors" (Section 1, [FSE 2023 paper](https://doi.org/10.1145/3611643.3616326); copy at [NSF PAR](https://par.nsf.gov/servlets/purl/10519000)). Read.
- Candidates are evaluated with bounded depth-first search, iterated to a fixed point (Algorithm 1, Section 3). A "fix chain" is one inserted annotation that causes one new error whose fix causes another. Depth limit `d` bounds how far the chain is followed. Read.
- A naive search needed over 1,000 builds on the test set. The fix is graph coloring. Two candidates are independent when their *potentially-impacted regions* do not overlap (Section 4.1). Regions are computed from the type hierarchy and symbol tables without a build: a field's region is every method that reads or writes it; a parameter's or return's region is the method plus its callers and overriders. Colouring the conflict graph lets one NullAway run evaluate a whole colour class (Algorithm 2). In the paper's example, 7 compiles drop to 2. Read.
- Client code is cached once, up front, as "impacts on clients" (Section 5). A strict mode refuses any annotation that adds errors in other modules (Section 5, "Weighting" and strict mode). Read.
- Reported effect: 69.5% average reduction in reported NullAway errors, about 6.1x faster with the optimisations (Section 1). Read.

**Follow-up.** Karimipour et al. (FSE 2025) compare NullAway Annotator with the Checker Framework's whole-program inference and report that Annotator performed best overall ([A New Approach to Evaluating Nullability Inference Tools](https://web.njit.edu/~ea442/A_New_Approach_to_Evaluating_Nullability_Inference_Tools.pdf), snippet).

**Why it fails on records (not reproduced).** The team reports it did not work on this codebase's records. This note cannot give the exact mechanism, for these reasons:

- Annotator's tracker has record-specific issues only on the Injector and parsing side: [#225](https://github.com/ucr-riple/NullAwayAnnotator/issues/225) "Record declaration not recognized by Injector" (closed 8 Feb 2024), fixed by [PR #226](https://github.com/ucr-riple/NullAwayAnnotator/pull/226) "Add support for fixes on record declarations", whose single commit is "add support for record parsing". The PR does not say whether record components, canonical constructors or compact constructors are handled. Read. [#228](https://github.com/ucr-riple/NullAwayAnnotator/issues/228) "Could not find class of type: Top-Level for a record" (closed 1 Apr 2024). Read (titles only).
- If the team's version predates these fixes, the failure is the parsing gap. Otherwise the cause is unknown; reproduce on the version that failed.
- Language rule, not a javac bug: an explicitly declared canonical constructor's parameter annotations may differ from the record component's, while an implicitly declared one takes the component's annotations ([JLS 25 §8.10.4](https://docs.oracle.com/javase/specs/jls/se25/html/jls-8.html#jls-8.10.4); read through a summary, exact wording not checked). So `@Nullable` on a component does not reach an explicit canonical constructor's parameter. *Correction (review, 2026-12-09):* an earlier draft cited [JDK-8246257](https://bugs.openjdk.org/browse/JDK-8246257) for this; the reviewer reports it covers an annotated-varargs regression. The page refused automated fetches, so neither reading is verified here; the citation is withdrawn.
- NullAway's own record handling: [NullAway #374](https://github.com/uber/NullAway/issues/374) was about records making NullAway throw; a fix commit avoids exceptions on records. Snippet.

**Why this matters for us.** `fix_nullaway.py` already respects that rule. It writes `@Nullable` on the *component* in the record header, which propagates to the implicit or compact canonical constructor. It skips records that also declare a parenthesised constructor that could overload the canonical one (`record_component`, lines 117–124 of `fix_nullaway.py`). Explicit canonical constructors are the case to review by hand. Keep that rule.

**Ideas worth borrowing (no dependency on Annotator):**

| Idea | Source | What we build |
| --- | --- | --- |
| Downstream-impact regions per candidate | FSE 2023 §4.1 | Regions from compiler-resolved symbols, not grep (grep misses overrides); deferred to after the pilot |
| Bounded fix chains, fixpoint loop | FSE 2023 Alg. 1 | Depth 1 first; a second pass only for chains |
| Batch independent candidates in one compile | FSE 2023 Alg. 2 | Colour candidates whose regions do not overlap; compile once per colour. Deferred |
| Strict mode: no new errors outside the target | FSE 2023 §5 | Stricter still: reject any decision that adds a diagnostic anywhere (§6.3) |
| Cache client impacts once | FSE 2023 §5 | Cache callers' errors before the search |

---

## 2. LLM-assisted nullability repair

**NullRepair (Karimipour, Joos, Pradel, Kellogg, Sridharan; arXiv 2507.20674 v3, Sept 2026).** Read ([arXiv abstract](https://arxiv.org/abs/2507.20674), [PDF](https://arxiv.org/pdf/2507.20674)).

- Scope: the errors that remain after Annotator. The authors report 24.8% of initial errors remain after annotation inference (p. 2).
- Study: 200 residual errors, manually traced into a decision flowchart (Fig. 3). Decision nodes: heuristic rewrite applicable; false positive; resolvable by annotation; third-party code; extract safe usages; generate patch. Each error is one flowchart walk, not a free-form prompt (p. 5–6).
- Heuristic rewrites run first and need no LLM. Examples from Table 1: `x.equals(y)` to `Objects.equals(x, y)` when `x` is `@Nullable`; an early `return null` guard (p. 6). Read.
- Safe-usage extraction: the tool indexes where a symbol is dereferenced safely and unsafely across the codebase and puts those examples in the prompt. This is the context the model needs. Read.
- Results: resolves 63% of 1,119 errors. Single-shot prompt resolves 72% and mini-SWE-agent 78%, but both break tests in most projects (8/12). NullRepair keeps all unit tests passing in 10/12 projects and 98%+ in the other two. Read (abstract, p. 2).
- Cost: "1.2 minutes and 15,000 tokens ($0.05 as of current pricing) per error", comparable to the agentic baseline (p. 2). Read.
- Human-review finding: NullRepair's patches are 61–81% more likely than baselines to be acceptable without changes (p. 2). Read.
- Limit to remember: the abstract's "plausible but incorrect" warning. Fixes that clear the checker but change behaviour are the main risk. Read (p. 1–2).

**Related.** Karimipour et al. (arXiv 2406.15676, "Nullability Type Inference via Machine Learning") use learned models for qualifiers on 12 projects. Snippet, not read. A Sonar blog post, "automating java codebase annotations for null safety", covers a related approach. Not read.

**Generic LLM repair with verification.** Agentless (Xia et al., arXiv 2407.01489) uses three fixed phases (localisation, repair, patch validation) and no agent loop. The abstract reports 32.00% on SWE-bench Lite (96 fixes), and says the pipeline is simpler and cheaper than agents. Read (abstract). The cost figure ($0.70) is not stated per issue in the abstract. Not verified.

---

## 3. NullAway's options and metadata that cut manual work

**Options (read).** From [NullAway Configuration wiki](https://github.com/uber/NullAway/wiki/Configuration), all flags are `-XepOpt:NullAway:<Name>`. Those that reduce manual annotation:

- `JSpecifyMode` (default false): fuller JSpecify checking; turns on `AcknowledgeRestrictiveAnnotations`.
- `AcknowledgeRestrictiveAnnotations`: honours `@Nullable` in unannotated code when more restrictive than defaults.
- `CastToNonNullMethod`: names a cast method; warns when applied to a non-null expression. Use it only for documented invariants.
- `ExcludedFieldAnnotations`: skips initialisation checks for DI, mock and test-field annotations (default has 15, e.g. `Inject`, `Mock`, `Autowired`, `TempDir`).
- `CustomInitializerAnnotations`, `KnownInitializers`: lifecycle methods that initialise fields.
- `HandleTestAssertionLibraries`: lets `assertThat(x).isNotNull()` inform later dereferences. Relevant to test code.
- `CustomNonnullAnnotations`, `CustomNullableAnnotations`: add project annotations.
- `OnlyNullMarked`, `AnnotatedPackages`: scope which code is annotated.
- `ExcludedClassAnnotations` (default `lombok.Generated`), `TreatGeneratedAsUnannotated`: generated code.
- `SerializeFixMetadata`, `FixSerializationConfigPath`, `SerializeFixMetadataVersion` (default 4): the metadata stream `fix_nullaway.py` uses. Cannot be combined with `SuggestSuppressions`.
- Library models: a `com.uber.nullaway.LibraryModels` SPI loaded by ServiceLoader; `IgnoreLibraryModelsFor` skips one method. Read.

**Serialized metadata (read).** `fix_nullaway.py` `read_errors` (lines 63–80) reads, per error: `message_type`, `message`, `path`, `offset`, and a `nonnull_target` with `target_kind`, `target_class`, `target_method`, `target_param`, `target_path`. Its config (line 39) sets `suggest active="true" enclosing="true"` and `fieldInitInfo active="false"`. The metadata gives the declaration key (class, member, parameter) for free, with no parsing of messages.

**Not verified:** whether `KnownInitializers` or library models would handle this codebase's `Optional`-returning repository calls. Test before relying on them.

---

## 4. Deterministic evidence that can decide nullness

Each row is **evidence for a decision, not an edit by itself**. Under `@NullMarked` a field is already non-null, so "keep it non-null" clears nothing: the evidence says which side to fix (the producer, the declaration or the reader), and a codemod or a person makes the fix.

| Evidence | Points to | Caveat | Verified here |
| --- | --- | --- | --- |
| `@RequestParam`, `@RequestHeader` or `@PathVariable` with `required=false` and no `defaultValue` | Parameter is `@Nullable` | `defaultValue` makes it non-null even with `required=false` | Not verified (from memory of Spring docs) |
| `@Valid @RequestBody` DTO with `@NotNull` / `@NotBlank` on the field | Non-null after successful validation; fix the producer | An invariant of validated objects only; internal construction is not covered | Not verified |
| `@Column(nullable=false)` on an entity field | A database constraint | Says nothing about a Java value before persist; `@GeneratedValue` ids *are* null before `persist()` | Not verified |
| Every caller passes a non-null expression | The parameter stays non-null | Needs compiler-resolved callers; grep misses overrides | Reasoning only |
| Lombok `@NonNull` on a parameter | Non-null after entry | Whether NullAway reads Lombok's generated check as a guard is not checked | Not verified |

**Out of reach:** test code. Both harness builds keep NullAway off test sources (`assets/pom/plugins.xml` overrides `default-testCompile`'s `compilerArgs`; `assets/gradle/harness.gradle:51` disables Error Prone on `compileTestJava`), and `fix_nullaway.py` reads only `src/main/java`. A test passing `null` never shows up as an error, so no rule can trigger on it, and `HandleTestAssertionLibraries` (§3) has no effect here (review, 2026-12-09).

**Configuration before code.** `FIELD_INIT` errors on JPA entities (no-arg constructors), DI fields or Lombok classes are often cleared by NullAway options (`ExcludedFieldAnnotations`, `CustomInitializerAnnotations`) or a small `LibraryModels` provider, with no source edits and no tokens. The harness sets only `JSpecifyMode=true` today. Whether this applies depends on how many of the 170 errors are of that kind, which is not yet counted (§7 step 0). Note: `fieldInitInfo` in `fix_nullaway.py`'s serialization config records initializer-method details; it does not decide whether `FIELD_INIT` errors appear, as they are reported either way.

Papers using such evidence were not found in this session. This is a gap to state, not a claim that none exist.

---

## 5. Token economics of agent fixing

- **NullRepair's per-error cost** (15,000 tokens, p. 2 above) is the only measured figure found for this task. Read.
- **Decision card.** About 350–600 input tokens (estimate from its fields). A file read of a 300–800 line class is 4,000–12,000 tokens.
- **Answer.** A label and an evidence id, about 30 output tokens; codemods write the edit (§6.2).
- **Compile cost.** A NullAway-only compile is about 75 s (our number). One compile per decision would be ~95 minutes for 76 decisions, so verification is per package batch (§6.3).
- **Prompt caching.** Put the instructions and the action enum in a cached prefix. The per-decision cost then falls to the card and the answer. Not measured here.
- **Grouping.** `rest_by_target` groups 170 errors into 126 lines, but its key includes the error kind, so one declaration's contract can be split across several lines. Keying by declaration (§6.2) merges them.

---

## 6. Proposed design

Revised after two reviews (2026-12-09). The principles: decide per **declaration**, the model returns a **label** and codemods edit, verify per **package batch**, and the merged annotations are the lasting record.

### 6.1 Pipeline

**Step 0. Profile (no code).** Group the 170 errors by kind and by framework pattern (entity, DTO, controller, DI field, library call). Clear whatever NullAway configuration can clear (§4) before any card exists.

**Step 1. Cards.** Extend `fix_nullaway.py --json`, which already emits record proposals, call sites and diffs but only a count for the residue, to emit the residue as cards. Two kinds, kept apart:
- a **declaration decision**: can this field, parameter or return hold null? One per declaration, keyed by `(target_class, target_member, target_param or field)`, whatever error kinds it caused;
- a **site finding**: one dereference or call that is wrong on its own, keyed by the enclosing method and the expression.

**Step 2. Evidence.** Attach the §4 evidence to each card: boundary annotations, `call_at` call sites, safe uses (the same symbol null-checked elsewhere), and the NullRepair Table 1 rewrites that apply (`x.equals(y)` to `Objects.equals(x, y)`, early `return null` guard). High-precision matches (the `@RequestParam` rule, the Table 1 rewrites) propose a label directly.

**Step 3. Labels.** A person, or later a small model with a cached prefix, picks one label per remaining card. Only decisions the small model marks low-confidence, or that verification rejects, go to a larger model.

**Step 4. Codemods.** One deterministic codemod per label writes the edit.

**Step 5. Verify per package (§6.3).** **Step 6. Review** the label table (§6.5).

### 6.2 Decision card and answer

```
key:         declaration (class, member, param|field) or site (class, method, expression)
kind:        declaration | site
errors:      count, and kinds, e.g. PASS_NULLABLE x3, DEREFERENCE x1
symbol:      com.acme.orders.Order.findLine(String) param sku
call_sites:  up to 3, whole call via call_at
safe_uses:   up to 3 uses of the same symbol with a null check
evidence:    boundary annotations and rule matches from §4
allowed:     add-nullable, null-guard-here, requireNonNull-at-boundary,
             default-value, empty-collection, optional-return, fix-caller,
             objects-equals, leave-for-review
```

Answer: `{"action": "<one of allowed>", "evidence": "<a call_site or safe_use id>"}`. No diff: a model's diff breaks on formatting and line drift; the same label always gives the same codemod edit. `leave-for-review` carries a one-sentence reason instead.

### 6.3 Verification per package batch

- Apply every labelled edit of one `--only <package>` run together, then run one NullAway compile and the package's unit tests.
- Accept the batch only if: every targeted diagnostic is gone; no new diagnostic anywhere in the checked build; no new suppression (`@NullUnmarked`, `@SuppressWarnings`, `castToNonNull`); no OTHER_ERROR; the tests pass (the NullRepair lesson: the checker passes while behaviour changes).
- A declaration that becomes `@Nullable` creates errors at its readers by design. Those readers' fixes belong to the same batch; "no new diagnostic" applies to the batch.
- If the batch fails, bisect: split the edits in halves and recompile, so a clean batch costs one compile and a failure about log2(N) more. Bisect assumes edits are independent; two edits that fail only together show up as a pair.
- Finish with the project's own gate (`./mvnw verify` or `./gradlew build`), as `clear-nullaway.md` step 6 does.

**Known blind spot.** A reader in a class (or method) still marked `@NullUnmarked` reports nothing, so a `@Nullable` decision can look clean while a marked reader would fail. Method-level marks (§7) narrow this; the reader's error appears when its own package is cleared. The review step lists marked readers of each new `@Nullable` declaration.

### 6.4 Decision file: local, not committed

- Decisions live in a local working file per branch, like `assess.py`'s `report.json` and `conclusions.json`. Once a package's marks are cleared and merged, the annotations are the lasting record and NullAway enforces them on every build; a committed decision file would be migration scaffolding with its own staleness.
- Each entry: key, label, evidence id, rule or model, model id, prompt hash, verification result. Within the branch, a re-run replays an entry only if both its key and its **evidence hash** (call sites, boundary annotations, safe uses cited) still match.
- The reasons a reviewer needs later go into the pull request description.

### 6.5 What the human sees

- One row per decision: key, label, evidence, rule/model/person, verified or not.
- The codemod's diff on demand, not up front.
- Marked readers of each new `@Nullable` (§6.3 blind spot).
- Rejected batches and the edits bisect blamed.
- Shown on the assessment page in place of today's diff-first preview.

### 6.6 Token estimate for 126 decisions

Assumptions, not measurements: 40% closed by configuration, rules or rewrites (about 50); 76 go to a model.

| Path | Per decision | Decisions | Total |
| --- | --- | --- | --- |
| Configuration, rules, rewrites | 0 model tokens | ~50 | 0 |
| Model, card, cached prefix, label answer | ~900 input + ~30 output | ~76 | ~70k |
| Model, card, no caching | ~1,300 | ~76 | ~100k |
| NullRepair per-error cost (published) | 15,000 | 126 | ~1.9M |
| Agent reading whole files (estimate) | 30k–80k | 126 | 4M–10M |

If rules close nothing, the model path is about 126 × 1,300 ≈ 165k tokens. The ratios depend on the 40% assumption, which step 0 tests.

### 6.7 Ideas dropped after review

- **Impact-region search and graph colouring.** Needs compiler-resolved symbols, overrides, Spring proxies and generated mappers; grep is brittle. Package batches plus bisect give the safety with no static analysis.
- **Per-decision compiles in scratch copies.** ~95 minutes of compiles for 76 decisions.
- **Runtime null recording in tests.** Fragile with JDK 21+, Mockito and Spring proxies, and "never null in tests" is too weak to justify a non-null contract.
- **A committed decision store** (§6.4).

---

## 7. Plan, smallest first

| Step | What | Effort | Decides |
| --- | --- | --- | --- |
| 0 | Profile the 170 errors by kind and framework pattern; apply NullAway configuration where it clears a group | ~1 hour plus one compile | How much is configuration, how much is decisions |
| 1 | Read-only pilot on the package with the most marks: declaration-keyed cards, a person labels each one | 1–2 days | Review time, the declaration/site split, which rules are worth automating |
| 2 | Codemods for the labels the pilot used, package-batch verify with bisect | 2–3 days | Whether labels plus codemods reproduce the reviewer's fixes |
| 3 | Small model labels the residue, escalating on low confidence or rejection | 3–5 days | Tokens per decision, human reversal rate |
| — | Method-level `@NullUnmarked` in `baseline.py` | M, independent | Shrinks unchecked code and the blind spot in §6.3 |

Both reviews (2026-12-09) agree on starting with steps 0 and 1.

### Method-level marks (probe, 2026-12-09)

JSpecify allows `@NullUnmarked` on methods and constructors. A probe compile on the harness's versions (Error Prone 2.51.0, NullAway 0.14.3, JSpecify mode, JDK 25) showed:

| Case | Error |
| --- | --- |
| Dereference in a method marked `@NullUnmarked` | none |
| Same, unmarked | reported |
| Dereference in a constructor marked `@NullUnmarked` | none |
| `new Rec(null)` in a marked method | none |
| Assigning `null` to a field in a marked setter | none |
| Field initialised to `null` (`String f = null;`) | reported: no method to mark |

**Built (2026-12-09, not committed).** `baseline.py` now marks only the failing methods and constructors and falls back to the class for an error outside a method, or for one a method mark did not silence on the next compile round. It finds the enclosing method from the error line with a brace scanner over `java_code` (comments and literals hidden), not from fix serialization: methods, constructors, compact constructors, and methods of anonymous classes; lambdas, initializer blocks, enum constants and annotation arrays are not mistaken for methods. `fix_nullaway.py` takes off method marks too, re-marks newly failing readers per method, compiles once more only when it wrote a method mark, and marks the class where one does not hold. `assess.py` reads the new summary (`marked @NullUnmarked in N files: C whole classes, M methods or constructors`). Not yet run on the real codebase, so how much checked code it wins back there is unmeasured.

### What to measure

- Step 0: errors per kind and pattern; errors cleared by configuration.
- Step 1: review time per card; the declaration/site split; rule matches a reviewer confirmed.
- Step 2: compiles per package, bisect rounds, wall-clock time; tests failing after apply.
- Step 3: tokens per decision (API usage field); human reversal rate, the best proxy for "plausible but incorrect".

---

## 8. Open questions

1. Why did Annotator fail on this codebase's records? Reproduce on the version that failed. Low priority now that we do not depend on it.
2. How many of the 170 errors are `FIELD_INIT` on entities, DI fields or Lombok classes? Step 0 answers it.
3. Does NullAway treat Lombok `@NonNull` as a guard? One compile test answers it.
4. Does NullAway 0.14.3 report a never-initialised field at the field, the class or the constructor? Decides the class fallback for method-level marks.
5. Is the 40% closure assumption right? Steps 0 and 1 answer it.
