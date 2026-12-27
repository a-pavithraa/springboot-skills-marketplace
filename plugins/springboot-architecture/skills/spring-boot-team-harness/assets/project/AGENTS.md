# {{PROJECT_NAME}}

Spring Boot {{BOOT_VERSION}} on Java {{JAVA_VERSION}}, built on JDK {{BUILD_JDK}}<!-- nullaway:begin --> (Error Prone needs 21.0.8 or later)<!-- nullaway:end -->. Base package: `{{BASE_PACKAGE}}`.

## Done means verify passes

Run `{{VERIFY}}` (`{{VERIFY_WINDOWS}}` on Windows) before you say a change is finished, and report its result. Don't claim it passed without running it. These gates fail the build:

| Gate | Fails when | Fix |
| --- | --- | --- |
<!-- nullaway:begin -->
| NullAway, at compile | {{NULLAWAY_CHECKED}} can pass or return `null` where the type doesn't allow it | Annotate with `org.jspecify.annotations.Nullable` and handle the null. Don't add `@SuppressWarnings("NullAway")`, and don't add `@NullUnmarked`: methods and classes that have it are legacy code waiting to be fixed. NullAway skips all of such a method or class, your changes included, so when you change one, remove the mark and fix what NullAway reports; if that grows past the change, put the mark back and say the code is still unchecked. The one exception: the no-arg constructor a JPA entity needs leaves its fields null until Hibernate fills them, so give that constructor `@SuppressWarnings("NullAway.Init")` |
<!-- nullaway:end -->
<!-- modules:begin -->
| `ModuleBoundariesTests` | A module uses another module's internal type (outside its top-level package and named interfaces), modules depend on each other in a cycle, a module depends on one its `allowedDependencies` leave out or lists one it doesn't use; an `OPEN` module holds a controller, repository, entity or job or depends on a closed module; a named interface is named after a layer; `allowedDependencies` uses `::*` or lists more than two interfaces of one module; a module publishes most of its types | Call the other module through a type in its top-level package, or publish an event. Don't change `allowedDependencies`, make a module `OPEN`, or add a named interface to get through: ask the user. Violations in the violation record `src/test/resources/modulith_store` are older than the harness and tolerated; never edit it. When you change a module, fix its recorded violations one module per change |
<!-- modules:end -->
| `ConfigurationKeysTests` | A `spring.`, `management.`, `server.` or `logging.` key in `application*.properties` or `.yml` is unknown or deprecated | Use the key the message names, or the dependency that defines it. Problems recorded in `src/test/resources/harness_store` are older than the harness and tolerated; never edit that record |
| `CodeRulesTests` | Code compiles but breaks at runtime or on an upgrade. Among the rules: <!-- correctness-area:begin -->a class calls its own `@Transactional` or `@Async` method; a controller starts a transaction, uses a repository, `JdbcClient`, `EntityManager` or `DataSource`, or takes or returns a JPA entity; a transaction waits on an HTTP or AWS call; a service throws `ResponseStatusException`; a `@RequestBody` with constraints has no `@Valid`; a bean keeps a counter or flag that a second instance of the app wouldn't see; <!-- correctness-area:end --><!-- tests-area:begin -->a test is `@Disabled`, sleeps, waits with no deadline, or mocks a service of its own module; a Spring test uses `@DirtiesContext` or starts its own containers; a controller test uses a standalone `MockMvc`; a `@SpringBootTest` mocks the layer below a controller or declares its own context settings; a `@WebMvcTest` doesn't import the app's security configuration; a real-port test relies on `@Transactional` to clean up; <!-- tests-area:end --><!-- determinism-area:begin -->code reads the system clock; <!-- determinism-area:end --><!-- observability-area:begin -->a controller or message listener is `@Timed`; <!-- observability-area:end -->| Each failure message says what to do instead. Violations recorded in `src/test/resources/archunit_store` are older than the harness and tolerated; never edit that record to get a new one through, and don't change `archunit.properties`. If a rule fails on code nobody changed, the record is missing or older than the rule: ask the user to run the harness's `baseline.py` |
| `DesignRulesTests` | <!-- design-area:begin -->An `@Async @EventListener` isn't transactional; a project exception is checked; a field or parameter is `Optional`; <!-- design-area:end --><!-- determinism-area:begin -->code starts its own threads; <!-- determinism-area:end --><!-- design-area:begin -->a method or bean constructor takes more than 7 parameters; a `domain` or `model` type depends on controllers, services, repositories or Spring web and data types; a vendor SDK is used from two modules; a bean only passes calls on to one collaborator; <!-- design-area:end -->| Each failure message names the book and the fix. Same record and same rule as `CodeRulesTests`: never edit `archunit_store` to get through |
<!-- leak-check:begin -->
| `LogLeakCheck` (around every test) | The app's code logs an email address or a credential | Log an internal id, or give the type a `toString` that leaves the value out |
<!-- leak-check:end -->
| `BuildSetupTests` | A Boot starter is in `test` scope; `spring-boot-autoconfigure-classic` is a dependency; Flyway migrations exist without `spring-boot-starter-flyway`; `ddl-auto` creates or updates the schema, or code writes `flyway_schema_history`; two or more `@Scheduled` jobs share Boot's one scheduler thread; <!-- tests-area:begin -->tests run on another database than production, or with its migrations off; the build starts a JVM per test class; <!-- tests-area:end -->| Each failure message says what to do instead. Don't work around a missing feature by adding it to the test classpath only. Same record as `ConfigurationKeysTests`: never edit `harness_store` to get through |
| `UnusedCodeTests` | <!-- design-area:begin -->A non-private method is called only from tests; <!-- design-area:end --><!-- correctness-area:begin -->a feature is wired up halfway: a setting nothing reads, a column nothing fills, a flag that is stored and at most shown again, a status nothing sets; <!-- correctness-area:end -->| Finish the wiring when this change is meant to, with a test of the effect; otherwise delete it. Don't open up internals for a test, and don't add a caller or a read only to pass: if you can't tell what was meant, or nothing calls it yet on purpose, ask the user |
<!-- guardrails:begin -->
| File size (at the end of a turn and in CI, not in `verify`) | A source file the change adds or grows is over 20 KB, about 5,000 tokens, or a new file is a numbered copy (`OrderService2` next to `OrderService`) | Split it by responsibility and name each class for its job, as the message says. A file already over the limit passes while the change doesn't make it larger |
<!-- guardrails:end -->
| {{FORMATTER}} | Code isn't formatted | Run `{{WRAPPER}} {{FORMAT_APPLY}}` |

Log levels: ERROR means someone must act, and passes the exception as the last argument. WARN means the app recovered but someone should look. INFO is one line per business state change. DEBUG is everything else. Log internal ids, never personal data or credentials. Let `@ExceptionHandler` methods build the response<!-- failure-filter:begin -->; `HandledFailureFilter` logs every 5xx with its cause, so don't log the same exception again<!-- failure-filter:end -->.

<!-- observability:begin -->
To see what the running app did, read `docs/observability.md`. It shows how to start the local stack and query traces, metrics and logs. A response that looks right can hide a failure, so check for errors as well.

Before you say a change to runtime behaviour works, prove it on one request: start the app from this checkout with the local stack, run `python3 observability/check_request.py --service <spring.application.name> <url>` on a request the change affects, and report its output. The check shows the request ran here and hid no failure. You still have to say what in the trace or response shows the change worked. If you can't run the app or the stack, say that the change isn't verified at runtime. Tests alone aren't this proof, and neither is `check_dashboards.py`.

Don't add meters (`Counter`, `@Timed`, `@Counted`, `Gauge`, a log metric filter or an EMF line). Only listed meters are exported, and a person adds to the list. If a number would have helped, write the question in the pull request description.

<!-- observability:end -->
The rule tests above, `HarnessSupport` and `RuleChoices`, which they share, and any test named `*ArchRuleTests` or `*PropertyTests` hold the team's rules, and `src/test/resources/harness-rules.properties` holds what the team decided about them: don't edit one to get a change through<!-- guardrails:begin -->, and the harness blocks edits to them once they exist<!-- guardrails:end -->. Agree a new property test's rules with the user before you write the file. When a rule or a property seems wrong, say so and ask the user.

`{{VERIFY}}` also runs the tests that start containers, so Docker must be running. If it isn't, say that those tests didn't run. Don't skip or disable them.

<!-- guardrails:begin -->
In Claude Code, a hook runs the gates that need no Docker whenever a turn ends with changed code, and sends any failure back to you. In other tools, run `{{VERIFY}}` yourself.

<!-- guardrails:end -->
## Tests

<!-- shared-tests:begin -->
- Tests that start Spring: a controller test is `@WebMvcTest(TheController.class)`, a repository test `@PersistenceTest`, a test of the whole app `@IntegrationTest`. A `@WebMvcTest` takes the layer below as `@MockitoBean` and imports the app's security configuration. Don't add `@MockitoBean`, `@TestPropertySource`, `@ActiveProfiles`, `@Import` or `@DynamicPropertySource` to a test of the whole app or a repository, nor `@DirtiesContext` to any: each makes it start its own copy of the app. Change the shared annotation with the user instead. A test of the whole app starts from the reset `@IntegrationTest` runs: don't add `@Transactional` to it, load its rows with `@Sql` on the class, and assert on the rows it created, by id, not on a table's count.
- Code that runs later (`@Async`, event listeners, `@Scheduled` jobs, message listeners) is tested by waiting for what it does: Awaitility's `await().atMost(...)` or Spring Modulith's `Scenario`, never a sleep, and every wait has a limit.
- Write unit tests that can run side by side with any other test, even while the build runs them one at a time: no `static` state a test changes, the time from an injected `Clock`, no `System.setProperty`, `Locale.setDefault` or `TimeZone.setDefault`, and `Mockito.mockStatic` only in a try-with-resources.
<!-- shared-tests:end -->
<!-- parallel-tests:begin -->
- Test classes run side by side here (`src/test/resources/junit-platform.properties`), and Spring tests one at a time: every Spring test holds `@ResourceLock("spring-context")`, through the shared test annotation, or `@Isolated` (`springTestsHoldTheContextLock`). A test that calls `System.setProperty`, `Locale.setDefault` or `TimeZone.setDefault` holds `@ResourceLock(Resources.SYSTEM_PROPERTIES)`, `LOCALE` or `TIME_ZONE`, a unit test that reads one of them (the default locale or time zone, a system property) holds the same lock with `mode = READ`, as the shared Spring test annotations do, and one that captures output is `@Isolated` (`testsThatChangeGlobalStateHoldItsLock`). These two rules record nothing: fix every violation. Set parallel options only in that properties file, never in the build file.
<!-- parallel-tests:end -->
- When you change what an endpoint returns or accepts, add or update a full-API test for it (the whole app with Testcontainers; `writing-springboot-tests`), one request for the case you built and one it must refuse.
- In a project with Spring Security, keep the route access test from `writing-springboot-tests` (`route-access-test.java`). When you add a route, add it to that test's list with who may call it.
<!-- flyway:begin -->
- Never edit a migration that is on the main branch or `develop`: a shared database may have run it, and Flyway fails when its checksum changes. Write a new one. Rename a column over several releases: add the new one and write both, copy the old values into the rows nobody has written since, read the new one, and drop the old one once no running version reads or writes it.
<!-- flyway:end -->

## How to work here

- If you can describe the change in one sentence, make it. Otherwise read the code it touches and agree a plan with the user first, with the `grilling` or `html-plan` skill if installed.
- For a bug, first write a test that fails because of it, then fix the code. That test guards one place. In your report, say whether another class could make the same mistake; when one could, offer the check that stops it everywhere: a type or a narrower constructor where the compiler can hold the rule, otherwise `add-rule`.
- A new setting, column, flag, status or permission is finished when something sets it, something acts on it, and a test shows that changing it changes the outcome. Storing it and showing it again on its own screen isn't that. When a call to another system fails, say so to the caller or log it at WARN with what is now missing: an empty result reads as "nothing found".
- Before you write a method or component, search the repository's own code, backend and frontend, for code that already does it. Reuse it, or move the shared logic into one place in this change. Don't leave a note to extract it later: the next session won't see it.
- Write tests with the `writing-springboot-tests` skill if installed, also when working test-first with `tdd`: it has the Boot 4 wiring and the WireMock and Testcontainers templates.
- Write a comment only when deleting it would let the next reader make a mistake: a constraint the code can't show (an external system's behaviour, a limit, an ordering), or why the obvious alternative is wrong. Default to none, even where the code around you has more.
  - Not on getters, constructors, private methods, or anything whose name says what it is. A record or DTO field gets one only for what its name can't say: when it is null or empty, or a meaning that depends on state. No `@param` or `@return` that repeats the name.
  - Say each rule once, where it is enforced. A design decision longer than two sentences goes in the project's docs, with a one-line pointer in the code.
  - Never describe what the code does, what changed ("now", "instead of", "fixed"), or a ticket or plan. Write one or two sentences as one connected thought, and update or delete comments your change makes untrue.
- On a feature branch, when a change is finished and not committed, ask the user whether to commit it. Commit each logical step on its own, in the order a reviewer should read them, with a message that says what the step does and why. Each commit must compile and pass the rule tests. Run the full `{{VERIFY}}` before you open the pull request. Never commit on `main` or `master`, and don't push unless asked.
- Reviewers, people or agents, read `REVIEW.md` first. It says what to report, what to skip, and how.
- Before you open a pull request, review the branch's changes with the `code-reviewer` skill, in a fresh subagent where the tool has one, and write the description with the `pr` skill, if they are installed. In the review, search the repository's own code for code like what the branch adds, so a copy of existing logic shows up. Re-trace each finding yourself; the reviewer's severity doesn't decide. Fix it when a normal user doing normal work would hit it, judged by how often times how bad; fix the class of bug, not the one line. Answer the rest in one line with the reason, and list every finding you didn't fix in the description with that reason, so the user sees what was waved off. Then review only the new changes; after two rounds, ask the user instead of starting a third. The description says how the change was tested, what could break, and how to revert it.

## Skills

When a request matches one of these, read the code it touches, then load its skill and follow it (the Skill tool in Claude Code, `$name` in Codex):

- A new project or service: `creating-springboot-projects`
- Upgrading Spring Boot or Java: `springboot-migration`
- Reviewing code, a slow endpoint or query, or whether the tests catch bugs: `code-reviewer`
- Writing tests for HTTP clients, messaging, events, who may call each route, or full-API tests with containers: `writing-springboot-tests`
- A rule this project's code must keep, stated by the user or a decision record, or finding the rules nothing enforces yet: `add-rule`
- Causes or work items from a harness assessment (ids such as `C-3f2a1b0c` or `W-3f2a1b0c`): `fix-audit`
- Changing these rules or the build checks: `spring-boot-team-harness`
<!-- modules:begin -->

## Modules

Each direct subpackage of `{{BASE_PACKAGE}}` is a module. Its top-level package is its API; nested packages are internal. A module that declares `@ApplicationModule(allowedDependencies = ...)` in its `package-info.java` may depend only on those modules; add one there only when the user agrees the dependency belongs.

Modules are named in the domain language of the project's glossary (`GLOSSARY.md` or `CONTEXT.md`): each owns a section of it, and is named after that business capability, not a vendor or a layer. A term the glossary lacks is agreed with the user and added there before code uses it.

<!-- List the modules, one line each: name, the glossary section it owns, what it owns. -->
<!-- modules:end -->

## Run and test

<!-- How to start the app locally, what it needs (Docker, env vars, ports), and which tests need Docker. -->

## Team conventions

<!-- Only what this team decided and a newcomer could not guess, for example:
- Integration tests use Testcontainers, never H2.
- Money is a value type, never double. -->
