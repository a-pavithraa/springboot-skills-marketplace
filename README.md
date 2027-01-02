# Spring Boot Skills Marketplace

**Spring Modulith checks your module boundaries. The team harness runs it as a gate, adds the Spring runtime, null-safety and test rules it doesn't cover, and, if you ask, hooks so coding agents can't get around them.**

Claude Code and Codex skills for **Spring Boot 4 and Java 25**, on Maven or Gradle. The main one, `spring-boot-team-harness`, gives every developer on a team the same agent setup and makes `./mvnw verify` (or `./gradlew build`) check for the mistakes agents make, and fail on the ones that break production. It also installs on Spring Boot 3, without the rules that only hold on Boot 4. The others create, migrate, test and review Spring Boot projects.

Each skill was trialled with and without it, and content that made no difference was cut ([results](#trial-results)).

![The team harness on a sample app, in four steps: the assessment report finds two bugs, the agent proves one with a test run, a failing test comes before the fix, and the build fails when the same mistake comes back](docs/images/harness-capabilities.png)

## Quick start

Claude Code:

```bash
/plugin marketplace add a-pavithraa/springboot-skills-marketplace
/plugin install springboot-architecture@springboot-skills-marketplace
```

Codex, or Claude Code with auto-update:

```bash
git clone https://github.com/a-pavithraa/springboot-skills-marketplace.git
cd springboot-skills-marketplace
python3 install.py --codex    # Codex
python3 install.py            # Claude Code, user scope with auto-update
```

Then ask your agent:

| Goal | Ask |
| --- | --- |
| Improve a service | "Assess this repo with the team harness, fix the runtime bugs with tests, and make the test suite faster. Show me the numbers before and after." |
| Adopt the checks | "Assess this repo with the team harness and serve the report." |
| Review a branch | "Review this diff for Spring proxy and transaction bugs. Trace one failure from the request to the data it persists. Leave files unchanged." |
| Test a change | "Prove that a failed second write rolls back the first. Show the test failing before the fix." |
| Upgrade | "Scan this service for Boot 4 blockers. List the builds checked and propose the smallest first change." |
| Start a service | "Create a Boot 4 orders endpoint with a passing HTTP smoke test. Preview the team setup separately." |

## Skills

| Skill | Use it to |
| --- | --- |
| `spring-boot-team-harness` | Improve an existing codebase, then keep it that way: find and fix runtime bugs, add missing tests, speed up the suite, then add build gates, `AGENTS.md` and CI ([below](#the-team-harness)) |
| `fix-audit` | Fix causes from an assessment report, one branch each. A cause counts as fixed only when `assess.py --check` confirms it |
| `move-code` | Move classes between packages or modules with OpenRewrite `ChangeType` and `ChangePackage`, since agents can't call IntelliJ's move refactoring |
| `creating-springboot-projects` | Start a service: asks about the domain and team, picks an architecture, generates the project with Spring Initializr, applies the harness |
| `springboot-migration` | Upgrade to Boot 4, Java 25, Spring Modulith 2 and Testcontainers 2: scan, then dependencies, code, config |
| `writing-springboot-tests` | Test HTTP clients, retries, timeouts, transactions and Kafka listeners against real Postgres, Kafka and WireMock; route access with the app's own role mapping; domain rules as properties |
| `code-reviewer` | Review code or tests for Boot 4 changes, architecture fit and traps such as N+1 queries. Proves each test finding by breaking the guarded line |

A skill loads when a request matches its description. To force one, name it: `$code-reviewer review this service` in Codex. Automatic loading has been trialled only in Claude Code ([Scenario 25](tests/baseline-results/scenario-25.md)).

`creating-springboot-projects` and `code-reviewer` cover five architectures, simplest first: **Layered → Package-by-Module → Modular Monolith → Tomato → DDD+Hexagonal**. Start with the simplest that fits.

## The team harness

75 seconds on a small sample app: assess, prove, fix, speed up the tests, enforce. The output is from real runs, shortened, with the waits cut.

https://github.com/user-attachments/assets/805f0a2a-88cd-4d43-ab56-abfdc9c89f63

`scripts/apply_harness.py` adds the harness to a Maven project or a single-project Gradle build (Groovy or Kotlin DSL). In a Maven project with several modules, run it on each module that has an application: it checks that module's code, not its libraries', and builds it on its own, so it needs a wrapper there and the modules it uses installed. The CI job it writes covers the first module; add the others to the team's workflow. A first install adds the rule tests, `AGENTS.md` and CI; `--guardrails` adds the agent hooks and the integrity check, `--nullaway` null checks, and `--areas` picks the rules. It adds only what's missing, so it works on existing services, on a project in a subfolder, and on top of Spotless or Spring Modulith. On Gradle the gates live in `gradle/harness.gradle`, applied with one line. Rerun it after updating the plugin.

### Where it steers the agent

```mermaid
flowchart LR
    A["AGENTS.md<br/>modules, commands,<br/>conventions, how to work"] --> B["Agent changes code"]
    G["PreToolUse hook<br/>refuses force-push, reset --hard,<br/>rule edits, applied migrations"] -. guards .-> B
    B --> C{"Stop hook<br/>gates without Docker"}
    C -- "errors and advice sent back" --> B
    C -- pass --> D["Pull request"]
    D --> E{"CI<br/>./mvnw verify<br/>+ integrity check"}
    E -- fail --> B
    E -- pass --> R["Review with REVIEW.md"] --> F["Merge"]
```

| Point | What does it | Notes |
| --- | --- | --- |
| **Before it starts** | `AGENTS.md` (Claude Code reads it through `CLAUDE.md`) | The agent drafts the repo-specific sections from the code; the team corrects them. Asks for a failing test first for bugs |
| **While it works** | PreToolUse hook (`--guardrails`) | Refuses force-pushes, `git reset --hard`, `git clean -f`, edits to applied Flyway migrations, rule tests, violation records and `package-info.java` |
| **Before it says done** | Stop hook (`--guardrails`) | Runs the Docker-free gates on changed code and sends errors back. Blocks only on files the session changed. Advises on a production file that a change takes over 30 KB, or adds 5 KB to past that, and on numbered copies such as `OrderService2` |
| **Before merge** | CI: `verify`, and the integrity check (`--guardrails`) | The integrity check fails a PR that weakens a rule, grows a violation record, widens a module's `allowedDependencies` or edits an applied migration. Label `harness-rule-change` accepts an intended change |
| **In review** | `REVIEW.md` | The team's failure rules, high-risk changes, what not to report. At most five findings, each traced from an entry point to a wrong result. In a trial, reviewers with the rules found a planted break in 6 of 6 reviews, against 0 of 6 without, at the same cost |

> [!IMPORTANT]
> Hooks are advisory in both tools. Make both CI checks required on `main`: they are the protection every tool shares.

### What `./mvnw verify` checks

About 20 rules whose mistakes break production fail the build, and so does a new `@Disabled` test. The rest advise: they report a new violation, and the build passes. A team can move any rule either way. Every message says how to fix it.

| Gate | Checked by | For example |
| --- | --- | --- |
| Null safety (`--nullaway`) | NullAway + JSpecify | a nullable value returned where non-null is declared |
| Module boundaries | Spring Modulith | another module's internal type, a cycle, an undeclared or unused dependency |
| Property keys | `ConfigurationKeysTests` | a misspelt or deprecated Boot key |
| Runtime traps | ArchUnit `CodeRulesTests` | a self-call to `@Transactional`, an HTTP client with no timeouts, `@ManyToOne` left eager |
| Design rules | ArchUnit `DesignRulesTests` | an `Optional` field, a service that depends on a controller, a method with more than 7 parameters |
| Lessons from a real codebase | ArchUnit | `@RequestBody` without `@Valid`, a counter kept in a bean, a record whose `toString` prints a credential |
| Features wired up halfway | ArchUnit `UnusedCodeTests` | a setting nothing reads, a column nothing fills, a flag nothing checks, a status nothing sets, a method only tests call |
| Build shortcuts | `BuildSetupTests` | a starter in `test` scope, a schema from `ddl-auto`, Flyway migrations Boot 4 never runs, tests on H2 while production runs PostgreSQL, JUnit's parallel keys in the build file |
| Formatting | Spotless (or Spring Java Format) | unformatted code |
| Log leaks | `LogLeakCheck` | an email or credential logged during a test |
| Bugs a rollback hides | `FreshEntitiesPerRequest` | a JPA delete that fails for every user and passes its `@Transactional` MockMvc test |
| Exposure | `ConfigurationKeysTests` | Actuator `env` on the public port, `${VAR:mock}` outside a local profile |

The [gate audit](docs/plans/2026-12-15-gate-audit-findings.md) records how often each rule fired.

<details>
<summary>Full list of rules</summary>

`ADVISED` in the project's `RuleChoices.java` lists the rules that only advise. `harness-rules.properties` moves any of them.

- **Null safety, with `--nullaway`:** NullAway with JSpecify.
- **Module boundaries (Spring Modulith):** a module using another's internal type, a published type whose public constructor takes an internal one, a dependency cycle, a dependency its `allowedDependencies` leave out, or an allowed dependency it no longer uses; and the ways around the check: an `OPEN` module that is more than a shared kernel, a named interface named after a layer, a `::*` allowance, three or more interfaces of one module, or a module that publishes most of its types.
- **Property keys:** a Boot key that no dependency defines, or a deprecated one.
- **Compiles but breaks at runtime (ArchUnit):** a class calling its own `@Transactional` or `@Cacheable` method, controllers using repositories, `JdbcClient` or `EntityManager`, or returning JPA entities, `@Retryable` or `@Async` that nothing switches on, a transaction held open across an HTTP call, HTTP clients with no timeouts, `@ManyToOne` left eager, enums stored by position, `@ManyToMany` mapped as a `List`, an `@ExceptionHandler` in a controller instead of the `@ControllerAdvice`, code that reads the system clock instead of an injected `Clock`, `@Autowired` fields, Jackson 2 code that Boot 4 ignores, and JUnit 4 or `@Disabled` tests that never run.
- **Design rules from the classic books** flag hand-started threads, methods with more than 7 parameters and beans with more than 7 collaborators (McConnell, Fowler). They also flag an `@Async @EventListener` that can run before commit, a bean that only forwards calls, a domain type that depends on web, service, repository or infrastructure code (Martin's Dependency Rule), a service that depends on a controller and two modules using the same vendor SDK service (Ports and Adapters).
- **Mistakes a real codebase's fix history showed slip past unit tests:** a `@RequestBody` whose constraints never run (no `@Valid`), a counter or flag kept in a bean while a second instance has its own, a record whose generated `toString` prints a credential, `@Transactional` that doesn't name its manager when there are several databases, and a `@Scheduled` job without the distributed lock the rest of the project uses.
- **Build shortcuts that pass tests while production lacks the feature:** a starter in `test` scope, Flyway migrations that Boot 4 never runs, a schema from `ddl-auto` instead of the migrations, and several `@Scheduled` jobs on Boot's one scheduler thread; and a test class whose name Surefire never runs.
- **Features wired up halfway (ArchUnit):** a setting nothing reads, a column nothing fills, a flag that is stored and at most shown again, a status nothing sets, and a method only tests call.
- **Tests (ArchUnit):** JUnit 4 or `@Disabled` tests, `Thread.sleep` and waits with no deadline, `@DirtiesContext`, a Spring test starting its own containers, a standalone `MockMvc`, a full-application test that mocks the services under a controller, a `@WebMvcTest` without the app's security, a `@SpringBootTest` with its own context settings, a rollback on a real port; with `--parallel-tests`, a Spring test without `@ResourceLock("spring-context")` and a test that changes JVM-wide state without its lock (never recorded).
- **Formatting:** Spotless, or the project's own Spring Java Format. A team that adopts only some parts keeps its code as it is unless it asks for a formatter.
- **Logging:** an email address or credential the app logs during a test (`LogLeakCheck`); `printStackTrace`, or a catch-all handler that reads the exception message.
- **Exposure:** Actuator endpoints such as `env` on the public port, and a `${VAR:default}` that falls back to a stand-in such as `mock` outside a local profile.

</details>

### Adopting it on an existing codebase

```mermaid
flowchart LR
    A["assess.py<br/>finds causes, times the suite,<br/>in temporary clones"] --> B["Agent reads the code<br/>behind each cause:<br/>bug · real · guarded · unknown"]
    B --> C["fix-audit<br/>fixes the runtime bugs,<br/>each with a test"]
    C --> D["Missing tests added,<br/>slow tests moved<br/>to shared slices"]
    D --> E["apply_harness.py --areas …<br/>the rules the team will act on"]
    E --> F["baseline.py<br/>records eligible violations"]
    F --> G["Result: bugs, tests<br/>and suite time,<br/>before and after"]
```

The rules come last: a rule added on top of an unfixed bug only records the bug. The assessment never changes the project. See [Removing the harness](plugins/springboot-architecture/skills/spring-boot-team-harness/references/apply-options.md#removing-the-harness).

- **Prove it before you adopt.** Doubt a finding? `serve.py` opens the report with an Agent panel: click **Prove it** on a card and the agent runs the relevant test in a throwaway worktree and replies with what it printed, for example `retryPending tasks registered = 0` when `@EnableScheduling` is missing.
- **Green build on day one.** `baseline.py` records existing NullAway, ArchUnit, Spring Modulith, build and configuration violations, and fixed ones drop out. The trade-offs it finds, such as H2 in the tests or email addresses in the logs, become questions for the team instead of failures. Two things still block, because recording them would be unsafe: a credential in the logs, and tests that run in parallel without the locks they need.
- **The team decides what blocks.** One line in `harness-rules.properties` sets a rule to `error`, `new-only`, `advice` or `warn`, with the reason beside it. By default about 20 rules whose mistakes break production and the one on `@Disabled` tests fail the build, and the rest advise. Advice and warnings show in the build output, on the GitHub run's summary page and, with `--guardrails`, go to the agent whose turn changed the file. With `--guardrails`, a pull request that lowers a level needs a maintainer's label.

The page it draws has these tabs:

| Tab | Shows |
| --- | --- |
| **Fix first** | The agent's verdict, its first items with the code at each, a `fix-audit` command or a prompt to copy and a **Prove it** button per item, and every cause it checked by verdict |
| **Findings** | Causes grouped by harm, worst first: confirmed bugs, runtime misbehaviour, boundaries, null safety, tests that may miss a bug, slow tests, shape, comments. Filter by module, harm, action or search; tick cards to build one `fix-audit` command |
| **Tests** | Tests that may not catch a bug, slow or flaky tests, Spring contexts |
| **Modules** | Findings per module and part, beside churn; a click filters Findings |
| **Set up** | Each part of the harness and each of its rules: what it would flag here, how strict it is and what that does. Change a level or tick an extra, and copy the `apply_harness.py` command and the lines for `harness-rules.properties` |
| **Limits** | What the assessment read and what it couldn't |

| Script | What it does |
| --- | --- |
| `apply_harness.py` | Adds the harness. `--areas` picks the parts, `--guardrails` adds the hooks and integrity check, `--nullaway` null checks, `--observability` adds the [observability pack](#observability), `--parallel-tests` (experimental) runs unit tests side by side and Spring tests one at a time |
| `assess.py` | Records what the harness would find, by rule and module, with comment, test-context and churn signals. `--measure-contexts` times the project's own test suite before the harness is in it. `--render` draws the page from the agent's `conclusions.json`; `--check` proves a cause fixed; `--against` an earlier report tells what was fixed from what was accepted, loosened or not checked |
| `serve.py` | Serves the page locally with an Agent panel: ask about a finding, click **Prove it**, or ask about a module or any selected text |
| `baseline.py` | Marks methods NullAway rejects `@NullUnmarked`, freezes ArchUnit violations with `FreezingArchRule`, records Modulith violations in `modulith_store` by module and type, so the record survives edits, and build and configuration problems in `harness_store`. Fixed violations drop out |
| `fix_nullaway.py` | Previews record components that may need `@Nullable` and groups findings with their call sites. `--apply` updates code and removes marks it no longer needs; `--mark-new` keeps fixes and re-marks newly failing code |

> [!NOTE]
> NullAway skips everything in a `@NullUnmarked` method or class, including code added later, until the mark is removed. Clear marks with `fix_nullaway.py`.

### Project skills it commits

| Skill | Does |
| --- | --- |
| `add-module` | Adds a module named from the project's glossary, with its allowed dependencies declared up front |
| `add-rule` | Turns a project rule ("only one module reads this database") into an `*ArchRuleTests` ArchUnit test, protected like the harness's own |
| `harness-gates` | Says what each gate checks and how to fix it, for when one fails |
| `test-conventions` | Says how tests are set up here, for before one is written |
| `finish-change` | Holds the steps for comments, commits, the review and the pull request |

With `--guardrails` it also lists this plugin in the shared settings (`enabledPlugins`); each teammate still installs it once. It adds no MCP servers.

### Claude Code and Codex

With `--guardrails`, both run the same two hook scripts: `.claude/settings.json` registers them for Claude Code, `.codex/hooks.json` for Codex.

| | Claude Code | Codex |
| --- | :---: | :---: |
| Skills | ✅ | ✅ |
| `AGENTS.md` guidance | ✅ via `CLAUDE.md` | ✅ |
| Stop hook gates | ✅ | ✅ once trusted |
| PreToolUse guard | ✅ | ✅ once trusted |
| `./mvnw verify` gates | ✅ | ✅ |
| CI: `verify` + integrity check | ✅ | ✅ |

Codex runs a project's hooks only after each developer trusts them with `/hooks`, and asks again whenever `.codex/hooks.json` changes.

### Observability

Opt in with `--observability`, so an agent can check what a running app did, not only what it returned: a page can look right while the server fails behind it. It's off by default because it changes what the running app does. `LogLeakCheck` comes with every install.

```mermaid
flowchart LR
    App["Spring Boot app<br/>traces · metrics · logs · SQL spans"] -- "OTLP<br/>OTLP_EXPORT_ENABLED=true" --> Stack["compose.observability.yml<br/>Grafana · Prometheus · Tempo · Loki"]
    Agent["Agent"] -- "check_request.py<br/>fresh trace id" --> App
    Stack -- "status, spans, ERROR lines" --> Agent
```

| Piece | What it gives you |
| --- | --- |
| Telemetry | OTLP export, off until `OTLP_EXPORT_ENABLED=true`, logs capped at INFO. The app knows only an OTLP endpoint, so it's the same on a laptop, ECS or EKS |
| Local stack | `compose.observability.yml`, run by hand with the `observability` profile; Boot's Docker Compose support doesn't start it |
| `check_dashboards.py` | Fails if a required panel is empty or `NaN`, or no traces arrive. Proves the pipeline, not that a change behaved |
| `check_request.py` | Sends one request and reports its status, spans and ERROR lines. `AGENTS.md` asks agents to run it before claiming a runtime change works; nothing enforces that |
| `HandledFailureFilter` | Logs each 5xx an `@ExceptionHandler` answers, once, with its cause, async requests included |

Nothing is provisioned on AWS, and none of this has run there yet. Each project gets `docs/observability.md` with the settings and queries.

### Why it's built this way

- **Rules live in build checks**, because `CLAUDE.md` instructions are advisory and hooks are deterministic ([Claude Code best practices](https://code.claude.com/docs/en/best-practices)). OpenAI's Codex team enforces architecture with linters whose messages tell the agent the fix ([Harness engineering](https://openai.com/index/harness-engineering/)).
- **Fast checks on every change, slow ones after integration** ([Birgitta Böckeler, Harness engineering](https://martinfowler.com/articles/harness-engineering.html)).
- **`AGENTS.md` stays short.** OpenAI found one large `AGENTS.md` failed and keeps theirs to about 100 lines. Ours holds what every task needs; what only some need is in a project skill. A test in this repository limits the length of that template; a team's own file can be any length.
- **Gates check structure, not behaviour.** For behaviour, `AGENTS.md` asks for a full-API test (whole app, random port, Testcontainers) of each endpoint a change touches.

## Install options

`install.py` needs Python 3.10+ and is safe to rerun. For Claude Code it installs at user scope with auto-update; for Codex it copies the skills into `~/.codex/skills`.

Or copy by hand: `cp -r plugins/springboot-architecture/skills/* ~/.claude/skills/` (or `~/.codex/skills/`).

### Optional third-party skills

Listed unchanged and pinned to a reviewed commit. Report problems to their authors.

| Plugin | Adds | Source |
| --- | --- | --- |
| `mattpocock-picks` | grilling, pr, tdd, diagnosing-bugs, prototype, domain-modeling, handoff, writing-for-agents | [mattpocock/skills](https://github.com/mattpocock/skills) |
| `html-plan` | an implementation plan as one interactive HTML page | [claude-plugins-community](https://github.com/anthropics/claude-plugins-community/tree/main/html-plan), by Thariq Shihipar |
| `grill-page` | a grilling interview answered through clickable options | [build-compass](https://github.com/a-pavithraa/build-compass) |
| `pstack` | technical-writing, unslop, blast-radius, correct and more; Claude Code only | [cursor/plugins](https://github.com/cursor/plugins/tree/main/harness/pstack), by Lauren Tan |

`python3 install.py --with extras` adds the first three; `--with extras,pstack` adds all four. [GUIDE.md](GUIDE.md) shows how the team workflow uses them.

## Trial results

Each trial ran the same task in fresh sessions with and without a skill, scored with planted bugs, PIT mutation scores or Hibernate statement counts. Most ran once per arm: read them as direction, not proof.

| Highlight | With skill | Without |
| --- | :---: | :---: |
| Reviewers given `REVIEW.md` rules find a planted break | **6 / 6** | 0 / 6 |
| `code-reviewer` on Haiku finds planted issues | **13 / 13** | 9 / 13 |
| `writing-springboot-tests` on Sonnet catches edge bugs | **4–5 / 5** | 1 / 5 |
| Right skill loads from its description | **Sonnet 15 / 15**, Haiku 11 / 15 | no comparison arm |

<details>
<summary>All trials (10–25)</summary>

| # | Skill | Model | Result | Outcome |
| --- | --- | --- | --- | --- |
| 10 | writing-springboot-tests | default | Both caught the planted bug. The skill raised the PIT score from 98% to 100%, at about twice the tokens | Small gain |
| 11 | writing-springboot-tests | Sonnet | Caught 4 to 5 of 5 edge bugs against 1 of 5. The baseline's mocks hid broker bugs, and 3 of its tests failed on correct code | Gain |
| 12 | writing-springboot-tests | Sonnet | On edge bugs the skill doesn't name, the baseline caught 4 of 4 and the skill 2 of 4, because the agent copied template shortcuts. The skill now says to take cases from the contract | Loss, fixed |
| 13 | code-reviewer (tests) | Sonnet | Both found all 6 defects. The skill proved 3 by running them, the baseline 1 | Gain in proof only |
| 14 | spring-data-jpa | Sonnet | Same fixes, identical statement counts | No gain, skill retired |
| 15 | springboot-migration | Sonnet | Same handling of silent hazards. The skill targeted 4.1 with complete dependencies; the baseline missed a starter 4.1 needs | Small gain |
| 16 | creating-springboot-projects | Sonnet | The baseline started on Boot 3. The skill used Boot 4.1 and Testcontainers 2, and added the architecture test once the workflow named it | Gain |
| 17 | code-reviewer | Sonnet | Old and trimmed `SKILL.md` both found 13 of 13 planted issues, with 42% fewer words | No loss from trim |
| 18 | code-reviewer (tests) | Sonnet | Proved 16 gaps in a green, well-kept suite | Gain, no comparison arm |
| 19 | team harness | Sonnet | With `AGENTS.md` the agent ran `verify` and avoided both traps it fell into without. The Stop hook caught nothing extra | Gain from `AGENTS.md` |
| 20 | code-reviewer | Sonnet | The fresh-context review offer appeared only when placed as a step before the review | Works |
| 21 | run-app (harness) | Sonnet | Found nothing the tests missed and couldn't sign in to secured endpoints | Dropped |
| 22 | harness, code-reviewer | Sonnet | Agents copy the comment density of the code they read. Pruning that code halved new comments | Rule and pruning pass added |
| 23 | code-reviewer | Haiku | 13 of 13 with the skill, 9 of 13 without. Without it, Haiku missed the Boot 4 changes | Gain |
| 24 | spring-data-jpa | Haiku | Gained pagination, lost a bulk update | No net gain, retirement holds |
| 25 | all five | Sonnet, Haiku | New descriptions loaded the right skill on Sonnet 15 of 15 and Haiku 11 of 15. With an `AGENTS.md` skills section, Haiku loaded it on all 10 earlier misses. No false triggers | Descriptions rewritten |

</details>

Full records: [`tests/baseline-results/`](tests/baseline-results/). Fixtures and run scripts: `tests/fixtures/`. How to add a trial: [`tests/README.md`](tests/README.md). The bundled scripts' own tests need no network or Docker:

```bash
python3 tests/run_script_tests.py              # in four processes
python3 -m unittest discover -s tests/scripts -v  # one by one
```

## Prerequisites

| Need | Version |
| --- | --- |
| Claude Code or Codex | — |
| Python | 3.10+ (macOS ships 3.9) |
| Java | 17+; 25 for new projects. The harness's NullAway needs JDK 21.0.8+ (Error Prone); on Java 17 to 20 the harness installs without it |
| Build | Maven or Gradle |
| Docker | for the local Grafana stack |

## Credits

- Architecture patterns: [Siva Prasad Reddy](https://github.com/sivaprasadreddy), from [spring-boot-application-architecture-patterns](https://github.com/sivaprasadreddy/spring-boot-application-architecture-patterns)
- Spring Boot 4 features: [spring-boot-4-features](https://github.com/sivaprasadreddy/spring-boot-4-features)
- Modular monolith reference: [spring-modular-monolith](https://github.com/sivaprasadreddy/spring-modular-monolith)
- Marketplace inspiration: [sivalabs-marketplace](https://github.com/sivaprasadreddy/sivalabs-marketplace)
- JPA and Hibernate practices: [Vlad Mihalcea](https://vladmihalcea.com/blog/)
