# {{PROJECT_NAME}}

Spring Boot {{BOOT_VERSION}} on Java {{JAVA_VERSION}}, built on JDK {{BUILD_JDK}}<!-- nullaway:begin --> (Error Prone needs 21.0.8 or later)<!-- nullaway:end -->. Base package: `{{BASE_PACKAGE}}`.

## Done means verify passes

Run `{{VERIFY}}` (`{{VERIFY_WINDOWS}}` on Windows) before you say a change is finished, and report its result. Don't claim it passed without running it. It is slow: while you work, run only the tests your change touches, and run it once at the end. When it fails, fix and rerun what it names first. It starts containers, so Docker must be running. If it isn't, say which tests didn't run; don't skip or disable them.

<!-- guardrails:begin -->
In Claude Code, a hook runs the gates that need no Docker whenever a turn ends with changed code, and sends any failure or advice back to you. In other tools, run `{{VERIFY}}` yourself.

<!-- guardrails:end -->
When a gate fails, fix what its message names; `harness-gates` explains each one. The rule tests, `harness-rules.properties` and the records of old violations under `src/test/resources` are the team's: don't edit one to get a change through<!-- guardrails:begin -->, and the harness blocks edits to them<!-- guardrails:end -->. When a rule seems wrong, or fails on code nobody changed, ask the user.

<!-- nullaway:begin -->
Null checks: {{NULLAWAY_CHECKED}} is checked at compile. Annotate what can be null with `org.jspecify.annotations.Nullable` and handle it. Don't add `@SuppressWarnings("NullAway")` or `@NullUnmarked`. Code marked `@NullUnmarked` isn't checked: before you change it, load `harness-gates`.

<!-- nullaway:end -->
Log ERROR when someone must act, with the exception as the last argument, WARN when the app recovered but someone should look, INFO once per business state change, and DEBUG for the rest. Log internal ids, never personal data or credentials (`LogLeakCheck` fails the test). Let `@ExceptionHandler` methods build the response<!-- failure-filter:begin -->; `HandledFailureFilter` logs every 5xx with its cause, so don't log it again<!-- failure-filter:end -->.

<!-- observability:begin -->
Before you say a change to runtime behaviour works, prove it on one request: start the app and the local stack as `docs/observability.md` says, run `python3 observability/check_request.py --service <spring.application.name> <url>` on a request the change affects, and report its output and what in it shows the change worked. If you can't, say that the change isn't verified at runtime; neither passing tests nor `check_dashboards.py` is this proof. Don't add meters (`Counter`, `@Timed`, `Gauge`, a log metric filter): a person decides which are exported.

<!-- observability:end -->
## Tests

- Before you write or change a test, load `test-conventions`: it names the shared annotations and what not to add to them.
- When you change what an endpoint returns or accepts, add or update a full-API test for it (the whole app with Testcontainers), one request for the case you built and one it must refuse.
<!-- flyway:begin -->
- Never edit a migration that is on the main branch or `develop`: a shared database may have run it, and Flyway fails when its checksum changes. Write a new one. Rename a column over several releases: add the new one and write both, copy the old values into the rows nobody has written since, read the new one, and drop the old one once no running version uses it.
<!-- flyway:end -->

## How to work here

- If you can describe the change in one sentence, make it. Otherwise read the code it touches and agree a plan with the user first.
- For a bug, first write a test that fails because of it, then fix the code. Say whether another class could make the same mistake; when one could, offer the check that stops it everywhere: a type where the compiler can hold the rule, otherwise `add-rule`.
- A new setting, column, flag, status or permission is finished when something sets it, something acts on it, and a test shows that changing it changes the outcome, not only that it is stored and shown again. When a call to another system fails, say so to the caller or log at WARN what is now missing: an empty result reads as "nothing found".
- Before you write a method or component, search the repository, backend and frontend, for code that already does it. Reuse it, or move the shared logic into one place in this change, not in a note for later.
- Write a comment only for what the code can't show: a constraint from outside it, or why the obvious alternative is wrong. Never describe what the code does or what changed.
- When a change is finished, and before you commit or open a pull request, load `finish-change`. Never commit on `main` or `master`, and don't push unless asked.
- Reviewers, people or agents, read `REVIEW.md` first.

## Skills

When a request matches one of these, read the code it touches, then load its skill and follow it (the Skill tool in Claude Code, `$name` in Codex):

- A gate failed, a rule fails on code nobody changed, or you change code marked `@NullUnmarked`: `harness-gates`
- Writing or changing a test here: `test-conventions`
- Finishing a change, committing, or opening a pull request: `finish-change`
- A new project or service: `creating-springboot-projects`
- Upgrading Spring Boot or Java: `springboot-migration`
- Reviewing code, a slow endpoint or query, or whether the tests catch bugs: `code-reviewer`
- Writing tests for HTTP clients, messaging, events, who may call each route, or full-API tests with containers: `writing-springboot-tests`
- A rule this project's code must keep, stated by the user or a decision record, or finding the rules nothing enforces yet: `add-rule`
- Causes or work items from a harness assessment (ids such as `C-3f2a1b0c` or `W-3f2a1b0c`): `fix-audit`
- Changing these rules or the build checks: `spring-boot-team-harness`
<!-- modules:begin -->

## Modules

{{MODULES_ARE}} A module's top-level package is its API; nested packages are internal. A module that declares `@ApplicationModule(allowedDependencies = ...)` in its `package-info.java` may depend only on those modules; add one there only when the user agrees the dependency belongs. To add a module, load `add-module`.

Modules are named in the domain language of the project's glossary (`GLOSSARY.md` or `CONTEXT.md`): each owns a section of it, and is named after that business capability, not a vendor or a layer. A term the glossary lacks is agreed with the user and added there before code uses it.

<!-- List the modules, one line each: name, the glossary section it owns, what it owns. -->
<!-- modules:end -->

## Run and test

<!-- How to start the app locally, what it needs (Docker, env vars, ports), and which tests need Docker. -->

## Team conventions

<!-- Only what this team decided and a newcomer could not guess, for example:
- Integration tests use Testcontainers, never H2.
- Money is a value type, never double. -->
