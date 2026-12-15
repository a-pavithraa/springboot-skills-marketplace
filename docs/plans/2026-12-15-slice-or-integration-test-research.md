# Repository tests: a persistence slice or the shared whole-application annotation?

**Date:** 2026-12-15
**Branch:** harness/slice-signal
**Goal:** Decide the default for repository and persistence tests in the team harness: `@PersistenceTest` (a composed `@DataJpaTest` with the shared Testcontainers configuration), or the shared whole-application `@IntegrationTest`. Say what a slice changes beyond speed, what the rollback hides, what each choice costs, and under which conditions the answer flips. This note builds on the three 2026-12-13 notes (context caching, pausing, Surefire executions) and does not repeat them.

**Sources:** Boot source is read at tag `v4.1.1` (via the GitHub API, file and line numbers given). Framework source and docs are read from `main`, because the claims needed are stable across the 7.0 line and no tag was pinned. Hibernate flushing is read from the `main` branch of `hibernate-orm` (`documentation/src/main/asciidoc/userguide/chapters/flushing/Flushing.adoc`, commit `78826e35`); the Hibernate HTML user guide could not be read past its section 3 through WebFetch. Testcontainers is read from `main`. "Opened" means the file or page was read in this session. "Inferred" means the claim follows from opened sources but no source states it in those words.

Local measurements come from a real codebase and are not reproduced from primary sources. They are marked "measured".

## Summary

- The better default for repository tests in this harness is still `@PersistenceTest`. Its cost is one extra context and one extra container when a whole-application context is also alive. What it buys is rollback isolation, no table reset, and a test scope that matches the layer under test. The gate and template changes below are small.
- Two of the three "known facts" are confirmed in source. Fact (c) is confirmed: `@WebMvcTest` keys its context on `controllers`. Fact (a) is confirmed: each context starts and closes its own `@Bean @ServiceConnection` container. Fact (b) is confirmed for `@DataJpaTest` and `@JdbcTest`, and by the Boot reference for `@DataJdbcTest`. No fact in the list is false. Two details of the "known facts" wording need correcting (see the verdicts table).
- The rollback hides four things: commit-time behaviour in Hibernate (flush on commit), after-commit event listeners, `REQUIRES_NEW` and `@Async` work, and threads that read the test's rows. Each is documented in a first-party source.
- A slice loads a short list of auto-configurations. Hand-written `@Repository` classes are not picked up by any slice unless `includeFilters` names them. This is the mechanism the harness must keep in mind.

## 1. What Spring Boot's documentation recommends

Opened: `documentation/spring-boot-docs/.../testing/spring-boot-applications.adoc` at `v4.1.1` (the file the Boot reference is built from).

- Lines 285-288 (heading "Auto-configured Tests"): "It often helps to load only the parts of the configuration that are required to test a 'slice' of your application. ... you might want to test JPA entities, and you are not interested in the web layer when those tests run."
- Lines 294 and 298-299: "Each slice restricts component scan to appropriate components and loads a very restricted set of auto-configuration classes." and "Including multiple 'slices' by using several `@...Test` annotations in one test is not supported."
- Lines 534-545 (heading "Auto-configured Data JPA Tests"): "By default, it scans for `@Entity` classes and configures Spring Data JPA repositories." and "Regular `@Component` and `@ConfigurationProperties` beans are not scanned when the `@DataJpaTest` annotation is used."
- Lines 571-586 (JDBC): "By default, JDBC tests are transactional and roll back at the end of each test." and, for a real database, "use the `@AutoConfigureTestDatabase` annotation in the same way as for `@DataJpaTest`."
- Line 28 (heading "Testing With a Running Server"): "If your test is `@Transactional`, it rolls back the transaction at the end of each test method by default. However, ... the HTTP client and server run in separate threads and, thus, in separate transactions. Any transaction initiated on the server does not roll back in this case."

What the Boot reference does not say: it gives no advice on choosing a slice over `@SpringBootTest` for repositories. The closest statement is the `DataJpaTest` javadoc (opened: `module/spring-boot-data-jpa-test/src/main/java/org/springframework/boot/data/jpa/test/autoconfigure/DataJpaTest.java`, lines 62-65): "If you are looking to load your full application configuration, but use an embedded database, you should consider `@SpringBootTest` combined with `@AutoConfigureTestDatabase` rather than this annotation." That sentence is about a full configuration with an embedded database, not about a real database in a container.

Boot issue 18213 (opened via the GitHub API) is about documenting slice annotations. It contains no recommendation. No first-party issue comment that settles the question was found in the searches run for this note.

## 2. What a slice changes

### 2.1 Which auto-configurations load

Opened, `v4.1.1`:

- `@DataJpaTest` is annotated with `@OverrideAutoConfiguration(enabled = false)`, `@TypeExcludeFilters(DataJpaTypeExcludeFilter.class)`, `@Transactional`, `@AutoConfigureDataJpa`, `@AutoConfigureJdbc`, `@AutoConfigureTestDatabase`, `@AutoConfigureTestEntityManager` and `@ImportAutoConfiguration` (`DataJpaTest.java`, lines 85-91).
- `@AutoConfigureDataJpa` imports `DataJpaRepositoriesAutoConfiguration` and `HibernateJpaAutoConfiguration` (`module/spring-boot-data-jpa-test/src/main/resources/META-INF/spring/org.springframework.boot.data.jpa.test.autoconfigure.AutoConfigureDataJpa.imports`).
- `@AutoConfigureJdbc` imports `DataSourceAutoConfiguration`, `DataSourceTransactionManagerAutoConfiguration`, `JdbcClientAutoConfiguration`, `JdbcTemplateAutoConfiguration`, `TransactionAutoConfiguration`, `TransactionManagerCustomizationAutoConfiguration`, and an optional `ServiceConnectionAutoConfiguration` (`module/spring-boot-jdbc-test/src/main/resources/META-INF/spring/org.springframework.boot.jdbc.test.autoconfigure.AutoConfigureJdbc.imports`). It is also annotated `@AutoConfigureDataSourceInitialization` (`AutoConfigureJdbc.java`, lines 42-43), which is how Flyway and Liquibase initialise the schema in a slice (inferred from the imports files that exist under `module/spring-boot-flyway` and `module/spring-boot-liquibase`).

Consequence: a `@DataJpaTest` context has no web layer, no Spring Security, no messaging and no application services. A `JdbcClient` bean exists, because `@AutoConfigureJdbc` is part of the slice. This is why a hand-written repository built on `JdbcClient` works in a `@DataJpaTest`, not only in `@JdbcTest`.

### 2.2 Which classes are scanned: the TypeExcludeFilter

Opened:

- `core/spring-boot/src/main/java/org/springframework/boot/context/TypeExcludeFilter.java`, lines 52-69. `@SpringBootApplication` scanning excludes every class for which the registered `TypeExcludeFilter` delegates return `true`. The filter is the extension point the slices use.
- `core/spring-boot-test/src/main/java/org/springframework/boot/test/context/filter/annotation/AnnotationCustomizableTypeExcludeFilter.java`, lines 55-58: `match` returns `!(include && !exclude)`, so a class is excluded unless it is included and not excluded.
- Same file, lines 63-70: `include` is true when an `includeFilters` entry matches, or when `useDefaultFilters` is set and the default includes match.
- `DataJpaTypeExcludeFilter.java` (lines 17-33) and `JdbcTypeExcludeFilter.java` (lines 17-33) add no known includes. Their only inputs are the annotation's `includeFilters`, `excludeFilters` and `useDefaultFilters`, plus any `META-INF/spring/...DataJpaTest.includes` file. No such `.includes` file exists for `DataJpaTest` or `JdbcTest` in the v4.1.1 tree (the tree lists `.includes` files only for `JsonTest`, `WebMvcTest` and `WebFluxTest`).
- `DataJpaTest.java` lines 117-122: "By default no beans are" (scanned, in the `useDefaultFilters` javadoc).

Consequence, stated as inferred from the lines above: a hand-written `@Repository` class is excluded from `@DataJpaTest` and `@JdbcTest` unless `includeFilters = @Filter(Repository.class)` names it. This matches the measured setup. Spring Data repository interfaces are not affected, because `DataJpaRepositoriesAutoConfiguration` registers them. `@DataJdbcTest` is narrower still: the Boot reference (`spring-boot-applications.adoc` line 596) says that "only `AbstractJdbcConfiguration` subclasses are scanned", so hand-written repositories need an `includeFilters` entry there too.

### 2.3 Transactions and rollback

Opened:

- `DataJpaTest.java` lines 52-53: "By default, tests annotated with `@DataJpaTest` are transactional and roll back at the end of each test." Line 86: `@Transactional`.
- `JdbcTest.java` lines 47-50 and 75: the same, for `@JdbcTest`.
- Boot reference lines 547, 580 and 601: the same for JPA, JDBC and Data JDBC. Line 620 says Data R2DBC is not transactional by default, which is not relevant here.
- Spring Framework `framework-docs/modules/ROOT/pages/testing/testcontext-framework/tx.adoc` (main), lines 28-42: a warning that a test run in a new thread (for example by a timeout extension) runs outside the test-managed transaction, and "such actions will be committed to the persistent store ... even though the test-managed transaction is properly rolled back by Spring."

### 2.4 What a rolled-back test does not exercise

Each row cites the first-party statement that owns the behaviour. "Inferred" means the behaviour follows from the cited sources but no source states that exact case.

| Behaviour | Why a rolled-back test misses it | Source | Verdict |
|---|---|---|---|
| Flush at commit | Hibernate flushes pending changes on commit by default (`AUTO`). A rollback discards them without a flush, so an error that only a flush raises (a constraint checked at flush, an insert order issue) never appears. Spring's docs tell tests to flush explicitly. | Hibernate `Flushing.adoc` lines 7 ("It does not commit the transaction: flushed changes may still be rolled back") and 31-34 (`AUTO` flushes on commit; `COMMIT` flushes on commit); Spring `tx.adoc` lines 468-469 ("make sure to flush the underlying unit of work ... Failing to flush ... can produce false positive") | opened |
| `@TransactionalEventListener(AFTER_COMMIT)` | The listener is bound to commit (default phase). In a rolled-back test it never runs. `AFTER_ROLLBACK` does run. | Spring `event.adoc` lines 11-15 (listener bound to commit by default) and 50-56 (phases; "If no transaction is running, the listener is not invoked") | opened; the rollback consequence is inferred from these lines |
| `REQUIRES_NEW` | Starts an independent physical transaction that commits or rolls back on its own. Its rows survive the test's rollback. | Spring `tx-propagation.adoc` (main) lines 51-58 | opened; consequence inferred |
| `@Async` and other threads | The test transaction is bound to the test thread. Work on another thread does not see the uncommitted rows, and any commit it makes survives the rollback. | Spring `tx.adoc` lines 28-42; Boot reference line 28 | opened; consequence inferred |
| Commit-time triggers and deferred constraints | These run at commit in the database. The database is not one of the allowed sources, so no citation is given. | None | inferred |

The traps file in this repository already records the thread case (`code-reviewer/references/testing/traps.md`, "Test data").

### 2.5 `@AutoConfigureTestDatabase` and `@ServiceConnection`

Opened, `module/spring-boot-jdbc-test/src/main/java/org/springframework/boot/jdbc/test/autoconfigure/TestDatabaseAutoConfiguration.java`:

- Lines 84-87: the default `spring.test.database.replace` is `NON_TEST` (`matchIfMissing = true`).
- Lines 180-184: for `NON_TEST`, a `DataSource` is replaceable unless it is auto-configured by `org.springframework.boot.jdbc.autoconfigure.*` and connects to a test database.
- Lines 197 and 200-204: "connects to a test database" means a `ContainerImageMetadata` bean definition (`@ServiceConnection` on a Testcontainers bean) or a test database URL.

`AutoConfigureTestDatabase.java` lines 59 and 76-84 say the same in the javadoc: the default `NON_TEST` does not replace "any bean definition that includes `ContainerImageMetadata` (including `@ServiceConnection` annotated Testcontainers databases ...)".

Consequence:

- With `@ServiceConnection`, the container database is kept. No `replace = NONE` is needed, which matches the template comment in `persistence-test-annotation.java`.
- The `DataJpaTest` javadoc (`DataJpaTest.java` lines 53-54) still says slices "replace any explicit or usually auto-configured DataSource" with an in-memory database. For a `@ServiceConnection` database that sentence is out of date. The fact is the code path above.
- If the database is wired without `@ServiceConnection` (a `DynamicPropertyRegistrar` URL, for example), `NON_TEST` replaces it with an embedded database when one is on the classpath. The option C below depends on this.

The existing note `2026-12-13-test-writing-harness-research.md` (line 25) already says the same thing about the `replace = NONE` attribute in the template. This note confirms it from source.

## 3. Cost model

### 3.1 Context start

- Measured (real codebase): a `@JdbcTest` slice starts in 5-7 s, the whole application in 11-18 s, in a fresh JVM. The figures are from the question and were not re-measured here.
- No first-party source quantifies context start. Boot and Framework docs say the slice "loads a very restricted set of auto-configuration classes" (Boot reference line 294), which is the basis for the difference. The size of the difference depends on how many beans the whole application has.

### 3.2 Container per context

Verified, claim (a). Opened: `core/spring-boot-testcontainers/src/main/java/org/springframework/boot/testcontainers/lifecycle/TestcontainersLifecycleBeanPostProcessor.java`:

- Lines 84-93 and 115-127: on the first `Startable` bean the post-processor starts every `Startable` bean in its own context. Each context has its own post-processor, so each context starts its own container beans.
- Lines 163-177 (`requiresDestruction` and `postProcessBeforeDestruction`): `startable.close()` is called when the context is destroyed, unless the destroy method is framework-managed or the container is reused.

First-party statement, opened: Boot reference `testing/testcontainers.adoc` (v4.1.1) lines 92-95: "Container beans are created and started once per application context managed by Spring's TestContext Framework." and "Container beans are stopped as part of the TestContext Framework's standard application context shutdown process."

So with `TestcontainersConfiguration` imported by both `@IntegrationTest` and `@PersistenceTest`, the suite starts two containers, one per context. The count is the number of live contexts, not the number of test classes.

Inferred: the Framework 7 context pausing (see `2026-12-13-context-pausing-and-surefire-executions-research.md`, sections 1 and 2) stops `Lifecycle` and `SmartLifecycle` beans in a paused context, and a Testcontainers `Startable` bean is not one of them. So a paused context keeps its container running. Two live contexts therefore mean two running containers, whichever one is active.

### 3.3 Cache limit

Opened: Framework `framework-docs/modules/ROOT/pages/testing/testcontext-framework/ctx-management/caching.adoc` (main), lines 58-61: the context cache has "a default maximum size of 32", set by the `spring.test.context.cache.maxSize` JVM system property. Two contexts are far below that limit, so the limit is not reached in this suite.

The cache key (lines 12-24) includes `contextCustomizers`, which covers `@DynamicPropertySource`, bean overrides such as `@MockitoBean`, and "various features from Spring Boot's testing support". The slice's `@TypeExcludeFilters` are part of that set (section 4.1).

### 3.4 Pausing beside a whole-application context

The existing 2026-12-13 pausing note (section 2, rows on "Two consecutive Spring classes, different contexts") already covers this. Alternating a full-application context and a `@DataJpaTest` slice pays a pause and restart at every switch between the two. Boot's embedded web server is not pausable (`isPauseable()` returns `false`), so a `RANDOM_PORT` server keeps its port across pauses (the same note, section 2, row on the web server).

## 4. Context keys and the slice annotation

### 4.1 `@WebMvcTest` keys its context on `controllers` (claim c, verified)

Opened, `v4.1.1`:

- `module/spring-boot-webmvc-test/.../WebMvcTest.java` lines 124-134: `controllers` is an alias of `value`, the controllers named by the test.
- `module/spring-boot-webmvc-test/.../WebMvcTypeExcludeFilter.java` lines 95 and 107-109: `controllers` is read into a field and returned from `getComponentIncludes()`.
- `core/spring-boot-test/.../annotation/AnnotationCustomizableTypeExcludeFilter.java` lines 133 and 147: `equals` and `hashCode` include `getComponentIncludes()` as well as the include and exclude filters.
- `core/spring-boot-test/.../annotation/TypeExcludeFiltersContextCustomizer.java` lines 75-82: the customizer's `equals` and `hashCode` compare the set of filter instances, so two classes with different `controllers` get different customizers and different keys.

Contrast: `core/spring-boot-test/.../filter/ExcludeFilterContextCustomizer.java` lines 39-46 compare by class only. That customizer registers `TestTypeExcludeFilter` (test classes and `@TestComponent`), not the slice filter, so it does not split keys by slice settings.

### 4.2 Why `@DataJpaTest` and `@IntegrationTest` make two contexts

Inferred from the above: `@DataJpaTest` carries `@TypeExcludeFilters(DataJpaTypeExcludeFilter.class)` and a different bootstrapper (`@BootstrapWith(DataJpaTestContextBootstrapper.class)`, `DataJpaTest.java` line 82). Its customizers therefore differ from those of a `@SpringBootTest` class, so the keys differ. The `@Import(TestcontainersConfiguration.class)` on both annotations is part of each key, but it does not make the keys equal.

## 5. Isolation

| Approach | Where rows come from | How a test's data is removed | Limits |
|---|---|---|---|
| `@PersistenceTest` (slice, `@Transactional`) | The test's own transaction | Rollback at the end of each test | Misses the rows of other threads, `REQUIRES_NEW`, `@Async` and after-commit listeners; see section 2.4 |
| `@IntegrationTest` (real port) | The server, on its own thread, commits each request | `reset.sql` before each class and after each test, in its own transaction (template `reset.sql`, `integration-test-annotation.java`) | Needs the table list kept current; the reset runs a `TRUNCATE` per test, which costs time; a test's `@Transactional` does nothing on a real port (Boot reference line 28) |

Data visibility between the two contexts: the template gives each context its own container and so its own database. Two live contexts that shared one database would see each other's committed rows, and the slice's rollback would not clean up the whole-application context's commits. The template avoids this by starting two containers. A shared container (option C) brings the sharing back, so it needs a reset that covers both contexts.

## 6. Conditions that choose each option

Repository tests belong on `@PersistenceTest` (the slice) when:

- The tests check queries, constraints, mappings and the JPA or JDBC layer, and do not need the web layer, services or messaging. The slice matches the scope the Boot reference describes (section 1).
- The suite has no whole-application context that the repository tests can share. Then the slice is the only extra context and its start cost is 5-7 s (measured).
- Rollback is enough: no test needs a commit, a commit-time listener, a `REQUIRES_NEW` write, or rows read by another thread.

Repository tests belong on `@IntegrationTest` when:

- The suite already needs a whole-application context for other tests. The repository tests then add no context start, while a slice adds a second context and a second container. This is the main flip. The measured figures are consistent with it: one shared whole-application context took 21.6-32.0 s for 130 tests across six classes, and one shared slice 17.2-27.2 s (measured). The slice was faster because it was the only context, and the two ranges overlap, so the gap is not established. Beside an existing whole-application context it would add a start of 5-7 s plus a container start.
- Most repository tests need commit semantics: an `AFTER_COMMIT` listener, a `REQUIRES_NEW` write, a flush-time constraint, or rows read by worker threads. The slice then needs `@Transactional(propagation = NOT_SUPPORTED)` and manual cleanup in each such test, which is the workaround the traps file already lists. At that point the reset is the simpler model.
- The repositories are Spring Data JDBC with many hand-written classes, so each slice needs an `includeFilters` list that drifts from the code.

## 7. Recommendation for the harness

Options, with costs:

**Option 1 (recommended): keep `@PersistenceTest` as the default for repository tests.** Add one sentence to the `springBootTestsShareOneConfiguration` gate message pointing repository-only tests at `@PersistenceTest`. The gate text is in `plugins/springboot-architecture/skills/spring-boot-team-harness/references/gates.md` line 58 and the message in `assets/tests/CodeRulesTests.java` (`springBootTestsShareOneConfiguration`'s `because`); `scripts/assess.py` line 228 holds only its title. Cost: one extra context and one extra container whenever a whole-application context is also alive (inferred from sections 3.2 and 3.3), and the `includeFilters` list for hand-written repositories. Benefit: rollback isolation without a reset, a scope that matches the layer under test, and the Boot-documented use.

**Option 2: drop the slice and put repository tests on `@IntegrationTest`.** One context, one container, no `includeFilters`. Cost: the reset runs per class and per test, the whole application starts (11-18 s measured), and rollback-based tests must be rewritten to clean up. Choose this when the suite already has a whole-application context and most repository tests need commit semantics (section 6).

**Option 3: share one container across both contexts.** Start it as a static singleton (Testcontainers documents this pattern, `docs/test_framework_integration/manual_lifecycle_control.md` lines 18-49, with Ryuk stopping it at the end of the suite) and register its address with a `DynamicPropertyRegistrar`. Boot's closing rule (`TestcontainersLifecycleBeanPostProcessor` lines 173-177) then does not stop it when a context is evicted, which avoids the cached-context trap in the Boot reference (`testing/testcontainers.adoc` lines 43-46). Costs and risks: the database is no longer a `@ServiceConnection` bean, so the `NON_TEST` replacement path applies (section 2.5). Any embedded database on the classpath would replace the shared container's `DataSource` in every context that is not declared `replace = NONE`. The two contexts would also share rows: the slice's rollback does not clean up the whole-application context's commits. Pick this only after measuring a real need for one container (for example Docker resource limits) and after writing a reset that covers both contexts.

**What evidence would change the recommendation:**

- Measured per-run times that differ by more than the run-to-run spread, on a suite that already has a whole-application context. The current slice and whole-application ranges overlap (17.2-27.2 s and 21.6-32.0 s), so the difference is not yet established beyond noise.
- A count of repository tests that need commit semantics. If more than about a third need them, Option 2 is cheaper to maintain.
- A Docker host where two Postgres containers per run are a problem. Then Option 3 becomes worth its risks.

## 8. Known facts: verdicts

| Fact | Verdict | Evidence |
|---|---|---|
| (a) Template `@Bean @ServiceConnection` container, suite using both annotations starts two containers, one per context; Boot closes container beans with their context | True, with a note. Two containers while both contexts are alive. The count is per live context, not per test class. | `TestcontainersLifecycleBeanPostProcessor.java` lines 84-93, 115-127, 173; Boot `testcontainers.adoc` lines 92-95. Opened. |
| (b) `@DataJpaTest`, `@DataJdbcTest`, `@JdbcTest` are `@Transactional` and roll back each test | True for `@DataJpaTest` (`DataJpaTest.java` line 86, javadoc lines 52-53) and `@JdbcTest` (`JdbcTest.java` line 75, javadoc 47-50). True for `@DataJdbcTest` by the Boot reference (line 601). | Opened. |
| (c) `@WebMvcTest` keys its context on the controllers named | True. `controllers` feeds `getComponentIncludes()`, which `equals`/`hashCode` include. | `AnnotationCustomizableTypeExcludeFilter.java` lines 133, 147; `WebMvcTypeExcludeFilter.java` lines 95, 107-109; `TypeExcludeFiltersContextCustomizer.java` lines 75-82. Opened. |

A wording correction for the fact list: the `DataJpaTest` javadoc says the slice "replac[es] any explicit or usually auto-configured DataSource" with an embedded database (`DataJpaTest.java` lines 53-54). That is not true of a `@ServiceConnection` database under the `NON_TEST` default. The code is correct; the javadoc is stale.

No fact on the list is false.

## Sources

| Claim | Source | How read |
|---|---|---|
| Slice intent and "restricts component scan" | Boot `documentation/spring-boot-docs/src/docs/antora/modules/reference/pages/testing/spring-boot-applications.adoc` at `v4.1.1`, lines 285-299, 534-545, 571-601, 28-30 | Opened |
| `TypeExcludeFilter` delegates | Boot `core/spring-boot/src/main/java/org/springframework/boot/context/TypeExcludeFilter.java` at `v4.1.1`, lines 52-69 | Opened |
| Include and exclude matching | Boot `core/spring-boot-test/src/main/java/org/springframework/boot/test/context/filter/annotation/AnnotationCustomizableTypeExcludeFilter.java` at `v4.1.1`, lines 55-70, 133, 147 | Opened |
| `@DataJpaTest` annotations | Boot `module/spring-boot-data-jpa-test/src/main/java/org/springframework/boot/data/jpa/test/autoconfigure/DataJpaTest.java` at `v4.1.1`, lines 38, 52-65, 82-91 | Opened |
| `@DataJpaTypeExcludeFilter` | Same directory, `DataJpaTypeExcludeFilter.java`, lines 17-33 | Opened |
| `@JdbcTest` annotations | Boot `module/spring-boot-jdbc-test/src/main/java/org/springframework/boot/jdbc/test/autoconfigure/JdbcTest.java` at `v4.1.1`, lines 47-50, 73-77 | Opened |
| Auto-configuration imports for JPA and JDBC slices | Boot `module/spring-boot-data-jpa-test/src/main/resources/META-INF/spring/org.springframework.boot.data.jpa.test.autoconfigure.AutoConfigureDataJpa.imports` and `module/spring-boot-jdbc-test/src/main/resources/META-INF/spring/org.springframework.boot.jdbc.test.autoconfigure.AutoConfigureJdbc.imports`, at `v4.1.1` | Opened |
| `NON_TEST` and `ContainerImageMetadata` | Boot `module/spring-boot-jdbc-test/src/main/java/org/springframework/boot/jdbc/test/autoconfigure/TestDatabaseAutoConfiguration.java` lines 84-87, 180-204; `AutoConfigureTestDatabase.java` lines 59, 76-84 | Opened |
| Container bean start and close | Boot `core/spring-boot-testcontainers/src/main/java/org/springframework/boot/testcontainers/lifecycle/TestcontainersLifecycleBeanPostProcessor.java` lines 63, 84-93, 115-127, 163-177 | Opened |
| Controllers in key | Boot `module/spring-boot-webmvc-test/.../WebMvcTest.java` lines 124-134; `WebMvcTypeExcludeFilter.java` lines 95, 107-109; `core/spring-boot-test/.../annotation/TypeExcludeFiltersContextCustomizer.java` lines 75-82; `core/spring-boot-test/.../filter/ExcludeFilterContextCustomizer.java` lines 39-46 | Opened |
| Container bean lifecycle statements | Boot `documentation/.../testing/testcontainers.adoc` at `v4.1.1`, lines 43-46, 76-95 | Opened |
| Context cache default size 32, and key contents | Framework `framework-docs/modules/ROOT/pages/testing/testcontext-framework/ctx-management/caching.adoc` (main), lines 12-24, 58-61 | Opened |
| Test transactions and threads | Framework `framework-docs/modules/ROOT/pages/testing/testcontext-framework/tx.adoc` (main), lines 28-42, 468-473 | Opened |
| Transaction-bound events | Framework `framework-docs/modules/ROOT/pages/data-access/transaction/event.adoc` (main), lines 9-16, 50-56 | Opened |
| `REQUIRES_NEW` | Framework `framework-docs/modules/ROOT/pages/data-access/transaction/declarative/tx-propagation.adoc` (main), lines 51-58 | Opened |
| Hibernate flush on commit and rollback | Hibernate `documentation/src/main/asciidoc/userguide/chapters/flushing/Flushing.adoc` (main, `78826e35`), lines 7, 31-34, 206-207 | Opened. The HTML user guide was not readable past section 3 through WebFetch. |
| Singleton container pattern | Testcontainers `docs/test_framework_integration/manual_lifecycle_control.md` (main), lines 18-49 | Opened |
| Context pausing (Framework 7) | `docs/plans/2026-12-13-context-pausing-and-surefire-executions-research.md` sections 1-2, which cite Framework `context-pausing.adoc` (main) | Opened in that note |
| Repository harness annotations and gate | `plugins/springboot-architecture/skills/writing-springboot-tests/assets/*.java`, `references/gates.md` line 58, `assets/tests/CodeRulesTests.java` (the gate's message) | Opened |

## What this note does not cover

- No new measurements. The timings are the ones the question supplied and were not re-run, and no Maven or Docker build was run.
- Postgres and Hibernate behaviour that depends on the database (deferred constraints, commit-time triggers): these need a database manual, which is not among the allowed sources. They are listed as inferred only.
- The Framework 7 pausing behaviour under parallel execution, which the 2026-12-13 pausing note covers.
- A first-party Spring team statement recommending slices over full contexts for repositories. None was found.
- The Hibernate user guide sections 4-7 read from the HTML version. The `Flushing.adoc` source was used instead, from the `main` branch.
