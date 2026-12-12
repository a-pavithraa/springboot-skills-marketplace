# Our skills against sivalabs-agent-skills: one billing service, built twice

Run on 2026-12-11/12. Two Opus agents (medium effort) built the same subscription-billing service from the same brief. One followed only our `springboot-architecture` skills; the other followed only [sivalabs-agent-skills](https://github.com/sivaprasadreddy/sivalabs-agent-skills) at `e590576`. I then rebuilt both myself and planted the same bugs in each.

The brief (`arena/brief.md`) is a simplified version of the user's use case, cut to fit a machine that runs out of memory. It keeps plans, trials, upgrades with proration, cancellation, late usage, gap-free invoice numbers, idempotent invoicing, payment retries on days 3/7/14 with suspension, and a finance feed that must not block billing. It drops downgrades, price grandfathering, credit notes, webhooks and multi-currency. Both projects sit in the session scratchpad, `arena/ours/billing` and `arena/sivalabs/billing`, each with the agent's `NOTES.md` beside it.

## Results I checked myself

| | ours | sivalabs |
|---|---|---|
| Generator | Spring Initializr, Boot 4.1.3, Modulith 2.1 | progen v2.0.0, Boot 4.2.0, Modulith 2.2.0 |
| Persistence | JDBC (`JdbcClient`), switched from JPA because of NullAway | Spring Data JPA |
| `./mvnw verify`, run by me | pass: 1581 tests (22 behaviour, 1500 generated proration cases, 59 gates), 54 s | pass: 21 tests, 68 s |
| Main code | 1,660 lines | 2,584 lines |
| Hand-written test code | about 900 lines (plus 3,700 lines of harness gates) | 911 lines |
| Agent time and tokens | 43 min, 268k | 27 min, 306k |

## Planted bugs: the same three in each, tests run after each

| Bug | ours | sivalabs |
|---|---|---|
| First retry on day 2, not 3 | caught (`PaymentRetryTest`) | caught (`PaymentRetryTests`) |
| Invoice counter steps by 2 (gaps) | caught (2 tests) | caught (2 tests) |
| A resent usage record is added again | caught (3 tests) | caught (1 test) |

Both suites catch the obvious regressions in what the brief asked for. This round is a draw.

## Planted mistakes the build should stop

| Mistake in the invoicing service | ours | sivalabs |
|---|---|---|
| `Instant.now()` instead of the `Clock` bean | build fails (`timeComesFromAClock`) | **passes** |
| `System.out.println` | build fails (`codeLogsInsteadOfPrinting`) | **passes** |
| `@Autowired` field | build fails (`dependenciesAreInjectedThroughConstructors`) | build fails (Taikai) |

The first row matters most for this use case: "time must be testable" holds only while nobody calls `now()`, and nothing in the sivalabs build keeps it that way.

## Our gates run on the sivalabs code

I applied our harness to a copy of the sivalabs project. 7 of 80 gate tests failed:

| Rule | Finding | Verdict |
|---|---|---|
| `scheduledJobsDontShareOneThread` | 3 `@Scheduled` jobs (billing, retries, event resubmission) on one scheduler thread | Real: a slow billing run delays payment retries |
| `backgroundWorkFinishesOnShutdown` | No `await-termination`, so a deploy interrupts a running billing job | Real |
| `toOneAssociationsAreLazy` | `SubscriptionEntity.periodPlan` and one more `@ManyToOne` are eager | Real, minor at this size |
| `beansKeepNoCountersOrFlags` | `FakeFinanceFeedClient.failing` | Fake sitting in `src/main`; harmless |
| `productionMethodsAreNotThereOnlyForTests` | `FakeFinanceFeedClient.received()` | Same cause |
| `beansDoMoreThanPassCallsOn` | `PaymentsAPI` only forwards to `PaymentService` | Style conflict: sivalabs prescribes `*API` facades |
| `domainDependsOnNothingOuter` | `InvoiceNumberGenerator` in `domain/` takes a `JdbcClient` | Style conflict: their `domain/` package holds repositories |

None of our rules flagged the sivalabs payment call inside a transaction (`PaymentService`, `@Transactional`), which the agent itself noted. `transactionsDontWaitOnRemoteCalls` looks for HTTP clients, and here the gateway is a plain interface backed by a fake.

## Same in both

- **Design:** a counter row updated in the invoice's transaction for gap-free numbers; `FOR UPDATE SKIP LOCKED` to claim work on several instances; usage deduplicated with `on conflict (id) do nothing`; late records claimed with `invoice_id is null`; Modulith's `event_publication` table as the outbox; `@ApplicationModuleListener` for the finance feed; one `Clock` bean and a `MutableClock` in tests; schedulers off in tests.
- **Billing rules chosen alone:** billing in arrears, upgrades only, the same proration formula (both get 10,161.29 for the sample case), and late usage charged at its own period's quota and rate.
- **Test setup:** one shared Postgres container, Awaitility for async listeners.
- **The same gaps:** neither skill set covers gap-free numbering, row claiming, payment idempotency keys or money rounding. Both agents worked these out themselves. Neither ran the app outside tests.

## What ours did better

- **Gates:** the build enforces the clock, logging, scheduler threads, shutdown, module boundaries and configuration keys. Sivalabs enforces naming and visibility through Taikai, plus Modulith `verify()` and NullAway.
- **Payment crash safety:** ours calls the provider outside any transaction, with a claim lease and an idempotency key per attempt (`PaymentCollector`). Sivalabs calls it inside the payment transaction. With a real provider that holds a row lock and a connection open during a remote call.
- **Tests checked against broken code:** the skill told the agent to break each guarded line once and watch the test fail, and it did that four times. Proration also has a property test with 500 generated cases per rule.
- **Gap-free numbers after a rollback:** ours tests that a rolled-back invoice gives its number back. Sivalabs argues it but doesn't test it.
- **The agent's notes:** the harness made the agent fill in `AGENTS.md` (modules, run and test, conventions) for the next agent.

## What sivalabs did better

- **Concurrency test:** three overlapping billing runs over 6 customers give `INV-000001` to `INV-000012` with no gap. Ours has no concurrency test; the skill has a `two-instances-test.java` template that the agent didn't use.
- **Payment timing:** the first charge runs right after the invoice commits, in an after-commit listener. Ours waits for the next 60-second collector poll. The brief says to charge "when an invoice is issued".
- **Its review found a real bug:** a provider idempotency key built from the payment row id, which a rollback regenerates. The agent fixed it.
- **Less to read:** one fixed layout (`domain/`, `api/`, `*API` facade, `@NamedInterface`) and short skills. The agent finished in 27 minutes against our 43.
- **Boot 4.2 and Modulith 2.2,** because progen pins them. Our skill still says 4.1.x.

## Problems the run found in our skills

1. **`check_new_project.py` fails every project that has the harness.** It reports "RestClient used but spring-boot-starter-restclient not found" (and the same for WebClient). The cause is the migration scanner matching the rule text inside the harness's own `CodeRulesTests.java` and `BuildSetupTests.java`. Reproduced on `arena/ours/billing`. Step 6 makes Step 7 fail.
2. **The harness breaks a project that already sets NullAway up some other way.** On the sivalabs project, which uses `am.ik.maven:nullability-maven-plugin` (its own NullAway setup in `OnlyNullMarked` mode), `apply_harness.py` adds `AnnotatedPackages`. NullAway then refuses to start, which crashes the compiler: "AnnotatedPackages … or OnlyNullMarked (but not both)". The harness should detect that plugin, or an existing `-Xplugin:ErrorProne`, and stop or merge.
3. **JPA and NullAway `all` mode don't mix well, and no skill says so.** The agent dropped JPA for `JdbcClient` because entities need no-arg constructors. Step 3's baseline still lists `data-jpa`.
4. **Nothing tells the agent to create Modulith's `event_publication` table in a Flyway migration.** The agent copied the schema out of the Modulith jar.
5. **The skill asks the agent to agree property-test rules with the user,** which can't happen in an unattended run. It needs a default.

## Problems the run found in the sivalabs skills

- The `progen` skill documents a config schema older than v2.0.0.
- `spring-service-layer.md` marks `SpringEventPublisher` as `@Service`, which breaks its own Taikai naming rule.
- `spring-data-jpa.md` asks for TSID ids while progen generates sequences.
- With the JDBC event store the skill picks, Modulith 2.2.0's `FailedEventPublications.resubmit` returns nothing. The agent fell back to the deprecated API and exempted two classes from Taikai's deprecation rule. This is the agent's finding, which it checked with `javap`; I did not reproduce it.
- progen's `FlywayConfig` (`@Profile("local")`) still runs `flyway.clean()` when a migration fails. The agent kept it.

## Verdict

- **Code that ships:** the two agents produced about the same core design, and both test suites catch the same planted regressions. Ours has the safer payment flow; sivalabs charges sooner and has a concurrency test.
- **What stops the next mistake:** ours is clearly ahead. Two of three common mistakes pass the sivalabs build, and our gates find two real operational problems in the sivalabs code (scheduler threads and shutdown).
- **Cost:** sivalabs is faster to work with (27 against 43 minutes, a smaller project and fewer files to read). Ours makes the agent fill in more (`AGENTS.md`, hooks, CI, an observability pack).

Worth taking from sivalabs: their structure for a concurrency test of invoice numbering (our skill already has the template; the agent didn't reach for it), and an after-commit trigger for the first charge.

## Not checked

- One run per arm, so differences between the two agents are mixed in with differences between the skills.
- Neither app was started outside tests; nothing ran on several instances.
- The full use case (downgrades, grandfathering, credit notes, webhooks, multi-currency) was not built.
