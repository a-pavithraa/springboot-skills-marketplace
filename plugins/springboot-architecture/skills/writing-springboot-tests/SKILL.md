---
name: writing-springboot-tests
description: "Use when writing or adding tests or integration tests for Spring Boot code at a service's edges: HTTP clients that call other services (WireMock: 4xx and 5xx responses, timeouts, retries), Kafka or RabbitMQ listeners (redelivery, poison messages, dead-letter topics), events published to other services, or full-API tests against real databases with Testcontainers; domain logic whose rules must hold for every input (calculations, value objects, state transitions, parsing and formatting), tested as properties over generated inputs; also when a Boot 4 test needs the right imports, slices or container wiring. Supplies verified Boot 4.1 templates and the framework traps that make such tests pass without proving anything. Not for reviewing existing tests (see code-reviewer) or Boot 3 to 4 test migration (see springboot-migration)."
---

# Writing Spring Boot Tests

Use this for tests where the framework, not the logic, decides whether the test proves anything: calls and messages between services, retries, timeouts, transactions, and Boot 4 test wiring. For domain logic, see "Domain rules as properties". For other plain unit tests you need nothing here beyond the rules.

## Rules

1. **Cases come from the contract, clause by clause.** Every sentence of the Javadoc, the provider's API documentation, or an agreed message format is a case: units and formats (cents or decimals, field names), status codes with a special meaning (a 409 that means "already done"), headers, time limits, delivery promises (once only, after commit, poison messages dead-lettered). Call the code the way its callers do, with their values, so conversions run.
2. **Run the real thing at the edge.** Real HTTP (WireMock), the real broker and database (Testcontainers), real transactions. A mocked client, template, or transaction manager can't show timeouts, retries, redelivery, or publish-after-commit. Timeout tests use the **production** timeout value. Build the client the way production does (its bean, or its builder settings) and point it at the stub. If the client can't be pointed elsewhere, make its base URL or endpoint configurable: that improves the design. If it has no timeout at all, report that as a finding instead of skipping the test. AWS SDK clients count: see `traps.md`.
3. **Show each test failing once, and treat a failing test as a finding.** Break the guarded line and watch the test go red (PIT for classes with logic). If a test fails on the current code, report it with the contract clause; never weaken the assertion.
4. **Test through what the code does, not its internals.** Assert on results, stored rows, sent messages, and calls to other services. Don't widen a method's visibility, or add a getter, counter or flag that only a test uses: `UnusedCodeTests` fails on a method only tests call. Changing the code for a test is right when it also improves the design, such as taking a `Clock` or a client through the constructor instead of creating it.
5. **Every unit test can run beside any other, even while the build runs them one at a time.** Parallel execution gets switched on later, and a test that leans on shared state then fails at random. So: no `static` field a test writes; the time from a `Clock` and the locale or zone passed in, never `Locale.setDefault` or `TimeZone.setDefault`; no `System.setProperty` or environment changes; `Mockito.mockStatic` and `mockConstruction` only in try-with-resources, closed in the test that opened them; temp files under `@TempDir`; a test that must read `System.out` (`OutputCaptureExtension`) marked `@Isolated`, so JUnit runs it alone (a `SYSTEM_OUT` lock protects only tests that take it too), and one that must change JVM-wide state holding that state's `@ResourceLock` (`Resources.SYSTEM_PROPERTIES`, `LOCALE`, `TIME_ZONE`) or marked `@Isolated`. Nothing a test leaves behind may change another test's result, whatever the order.

## Before writing

Read `../code-reviewer/references/testing/traps.md`: the Boot 4.1 / Framework 7 / Spring Kafka 4 traps found by running these templates (`@Retryable` behind an interface proxy, `@RestClientTest` ignoring timeouts, Apache HttpClient retrying 503, blocked partitions, corrupted dead letters, single-batch topic reads), and the Testcontainers and test-data traps.

Imports, starters and PIT: `../code-reviewer/references/testing/boot4-test-toolkit.md`.

Which test to write, at what scope, and what proves it: `references/test-design.md`.

## Spring contexts and waiting

- Pick the smallest Spring test: a controller is `@WebMvcTest(TheController.class)` with the layer below as `@MockitoBean`; a repository is `@PersistenceTest`; a workflow across layers is `@IntegrationTest`; logic needs no Spring at all.
- Spring keeps one application context per distinct test configuration, and a mock's field name is part of it. Every Spring test class carries the project's shared annotation (`assets/integration-test-annotation.java`, `assets/persistence-test-annotation.java`) and adds no `@MockitoBean`, `@ActiveProfiles`, `@TestPropertySource`, `@Import`, `@DynamicPropertySource` or `@DirtiesContext` of its own. Mock other systems on the annotation, once, with `@MockitoBean(types = ...)`, and `@Autowired` the mock in the test. A group that really needs other settings gets a second composed annotation, agreed with the user.
- Containers come only from `TestcontainersConfiguration` (`@Bean @ServiceConnection`), never `@Testcontainers` or a `@Container` field on a Spring test.
- A web slice imports the class that declares the app's `SecurityFilterChain`. With several chains, import the one whose `securityMatcher` covers the route, and test one allowed and one refused request.
- Code that runs later (`@Async`, `@TransactionalEventListener`, `@Scheduled`, message listeners) is tested by waiting for its effect: `await().atMost(Duration.ofSeconds(5)).untilAsserted(...)` (Awaitility's default limit is 10 seconds, polled every 100 ms), `assertThat(future).succeedsWithin(...)`, or Spring Modulith's `Scenario`, which uses Awaitility's default unless `andWaitAtMost(...)` sets one. Never a sleep, and never a wait with no limit (`assets/async-work-test.java`).
- Tests share a context, so they share its database: a row one test commits is there for the next unless something removes it. Find where each write commits before choosing how to clean it up:

  | Test | Isolation |
  |---|---|
  | Unit test, `@WebMvcTest` | No database |
  | `@PersistenceTest` | The slice's transaction, rolled back |
  | `@SpringBootTest` with MockMvc | Rollback only for writes that join the test's transaction; `REQUIRES_NEW` and `@Async` commit on their own. After-commit listeners don't run, and without the harness's `FreshEntitiesPerRequest` all requests share the entities the first one loaded |
  | `@IntegrationTest` (real port) | `reset.sql`, which the annotation runs before each class and after each test; the server commits on its own thread, so `@Transactional` on the test removes nothing |
  | Work that finishes later | Wait for its effect inside the test, so it doesn't write after the reset |

  Load a class's own rows with `@Sql` on the class: it runs after the reset. Reuse the project's cleanup when it has one; keep the migration history and reference rows. Assert on the records the test created, by id, never on a table's count. A test that really needs its own database gets a second shared annotation agreed with the user, not a container of its own.
- To see how many contexts a suite builds, run it with `LOGGING_LEVEL_ORG_SPRINGFRAMEWORK_TEST_CONTEXT_CACHE=DEBUG` and read `missCount` on the last cache statistics line (or the harness's `assess.py --measure-contexts`). A change that adds a test class should not add a miss.

## Templates

Take the mechanics (annotations, wiring, stubbing, polling) from them; take the cases from rule 1, not from the template.

| Edge | Template |
|------|----------|
| Outbound HTTP client: request, 4xx, 5xx, retries, timeout, unusable answers | `assets/http-client-wiremock-test.java` |
| Message listener: state change, redelivery, poison and non-JSON messages | `assets/message-listener-test.java` |
| Event other services consume: after commit, never on rollback | `assets/event-publication-test.java` |
| The whole service over HTTP, other services stubbed | `assets/api-integration-test.java` |
| Secured routes: signing in as a named user through the app's own role mapping (session OIDC login, JWT bearer, or database users); who may call each route | `assets/personas-oidc.java`, `assets/personas-jwt.java` or `assets/personas-db.java`; `assets/route-access-test.java` |
| Web slice, persistence slice, service unit test | `assets/webmvc-slice-test.java`, `assets/repository-slice-test.java`, `assets/service-unit-test.java` |
| Where the transaction starts and ends around a remote call: the read before it, the write and audit row inside it, one commit | `assets/transaction-boundary-test.java` |
| A rule that must hold across every replica (a cap, a rate limit, a claim, a once-only job, gap-free or sequential numbers, a cache invalidated on save): two instances built by hand over one Postgres, sharing one clock, with the race forced on a row lock | `assets/two-instances-test.java` |
| Domain rules over generated inputs: invariant, round trip, idempotence | `assets/property-test.java` |
| Work that finishes later: an `@Async` method, an after-commit event listener, a `@Scheduled` job, a Modulith `Scenario` | `assets/async-work-test.java` |
| The shared configuration every Spring test class carries instead of its own: whole application, repositories; the reset that empties the tables around each whole-application test | `assets/integration-test-annotation.java`, `assets/persistence-test-annotation.java`, `assets/reset.sql` |
| Shared containers; PIT | `assets/testcontainers-configuration.java`, `assets/pitest-plugin.xml` |

## Rules that hold across replicas

A single-instance test can't show that a counter, a cache, an in-memory limiter or an unlocked `@Scheduled` job breaks on the second replica, and in a real codebase these were the fixes that reached production. When a change touches state the whole service shares (a cap, a limit, a claim, a once-only job, a number that must have no gap or duplicate, a setting read from a cache), write the test from `two-instances-test.java`: two object graphs over one database, one clock, both acting at once. Assert the rule on the database, not on either instance. Force the interleaving rather than hoping two futures overlap: the template's first instance holds the row lock, starts the second instance's call and waits (`pg_stat_activity`) until that call is queued behind the lock before continuing. That needs an overridable repository method; adding one is a seam, not a test-only hack.

For a table of deliveries claimed by a scheduled job (webhooks, an outbox), take the cases from "Outbound webhooks and outbox delivery" in `../code-reviewer/references/architecture-patterns.md`.

For a listener whose failed events are run again, make the real listener fail on its first delivery, then wait for the retry and check its effect happened once. A test-only `CHECK` constraint the test drops, or a `@MockitoSpyBean` that throws on the first call, does it. A test that inserts a `FAILED` row and calls the job by hand shows the job runs, not that a failing listener's event is recorded and picked up again.

## Domain rules as properties

Example tests written by the agent that wrote the code test the inputs it already thought of. For calculations, value objects, state transitions, and parsing or formatting code, also state the rule that holds for every input and check it on generated inputs. Write the property from the requirement before the code. Three shapes cover most domain rules:

- **Invariant:** every operation keeps a rule true. An order total is always the sum of its lines; a balance never goes below its limit; a state machine never reaches a state its transitions don't allow.
- **Round trip:** `parse(format(x))` equals `x`, for order numbers, money amounts, codes and message mappings.
- **Idempotence:** doing it twice equals doing it once, for cancel, refund, apply-discount and redelivered commands.

Use `@ParameterizedTest` with a `@MethodSource` that draws from a seeded `SplittableRandom`, as `assets/property-test.java` does. Name the class `<Subject>PropertyTests`: the team harness, where installed, refuses agent edits to an existing file with that name, so agree the properties with the user before writing it. When nobody can be asked (an unattended run), write the ones the requirement states and list them in your summary, each with the sentence it comes from, for the user to confirm. Don't add jqwik: its 1.10 release notes say it is "not meant to be used by any 'AI' coding agents at all", and it targets JUnit Platform 1.x while Boot 4 manages 6.x. Mix boundary values into the generator on purpose; random values rarely hit them. Check both sides of each limit: the smallest and largest valid values are accepted, and the values just outside (0, -1, the maximum plus one) are rejected. Put the input in each assertion's `as(...)`: Surefire names a failing case by its index only. There is no shrinking, so when a property fails, cut the input down by hand to the smallest one that still fails, fix the code, and keep that input as an example test. Then run PIT on the class: a mutant that survives every property is a rule nobody stated.

When the code and a property disagree, decide which is wrong (the code, the property, or the requirement) before changing either, and ask the user when the requirement is unclear.

## Secured routes

Spring's test logins skip the app's own role mapping. `oidcLogin().authorities(...)`, `jwt().authorities(...)` and `user(...).roles(...)` hand the test a finished role. A test that signs in this way passes even when the code that turns the provider's claims, or the stored user, into roles is broken. Sign in through a persona instead, so that code runs:

```java
.with(oidcLogin().authorities(new SimpleGrantedAuthority("ROLE_ADMIN")))  // the role mapping never runs
.with(personas.as("admin"))                                                // the app's mapping produces the role
```

Copy the helper that matches how the app signs users in: `personas-oidc.java` for an OIDC login kept in a server-side session, `personas-jwt.java` for JWT bearer tokens, or `personas-db.java` for users loaded by a `UserDetailsService`. A persona is the claims the provider sends, or the username of a seeded user. The helper needs the app's mapper, `JwtAuthenticationConverter` or `UserDetailsService` as a bean.

`route-access-test.java` lists who may call each route. It calls every route as every persona and with no login, and it fails when a route is missing from the list. It checks roles, not records. Whether one user can read another user's data needs a test with two users. A request on a random port can't sign in through a persona, so test secured routes through `@AutoConfigureMockMvc`.

## Report

List the tests added (behavior and level), how each was shown to fail, tests that fail on the current code with the contract clause they rely on, and contract clauses left untested.
