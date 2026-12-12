# Spring Boot Skills Marketplace

Claude Code and Codex skills for Spring Boot 4 and Java 25. The main one, `spring-boot-team-harness`, gives every developer on a team the same agent setup and makes `./mvnw verify` (or `./gradlew build`) fail on the mistakes agents make. The others create, migrate, test and review Spring Boot projects.

Every skill was trialled with and without it, and content that made no difference was cut. The results are [below](#trial-results).

## Try these first

| Goal | Ask |
| --- | --- |
| Review a branch | "Review this diff for Spring proxy and transaction bugs. Trace one failure from the request to the data it persists. Leave files unchanged." |
| Test a change | "Prove that a failed second write rolls back the first. Show the test failing before the fix." |
| Upgrade | "Scan this service for Boot 4 blockers. List the builds checked and propose the smallest first change." |
| Start a service | "Create a Boot 4 orders endpoint with a passing HTTP smoke test. Preview the team setup separately." |
| Adopt the checks | "Assess the last commit in a temporary worktree. Show three verified problems and preview the smallest set of checks that covers them." |

## The team harness

`scripts/apply_harness.py` adds the harness to a Maven project or a single-project Gradle build (Groovy or Kotlin DSL). It adds only what the project lacks, so it works on existing services, on a project in a subfolder, and on top of a build that already has Spotless or Spring Modulith. On Gradle, the gates live in `gradle/harness.gradle`, which the build file applies with one line. The commands below are Maven's; on Gradle, `./gradlew build` runs the same gates. `creating-springboot-projects` runs it as its last step. Rerun it after updating the plugin.

It steers the agent at three points:

1. **Before it starts.** `AGENTS.md`, which both Claude Code and Codex read, describes the repository: modules, how to run and test it, conventions, and how to work (plan larger changes first, write a failing test first for bugs, review before the pull request). The agent drafts the repository-specific sections from the code, and the team corrects them.
2. **Before it says it's done.** `AGENTS.md` tells the agent to run `./mvnw verify`. A Stop hook runs the gates that need no Docker when a turn ends with changed code, and sends any errors back to the agent. A PreToolUse hook refuses force-pushes, `git reset --hard`, `git clean -f`, edits to Flyway migrations already on `main`, edits to the rule tests and the ArchUnit and Spring Modulith violation records, the record flag `baseline.py` uses, and any edit to a module's `package-info.java`, so an agent can't weaken a rule to get its change through. The Stop hook and CI also fail a change that adds a source file over 20 KB (about 5,000 tokens) or grows one, so each file stays small enough for an agent to read whole, and a new numbered copy such as `OrderService2`, the name a careless split takes. The hook is advisory, so a CI check backs it up.
3. **Before merge.** A CI workflow runs `./mvnw verify` on every pull request, unless one already runs `mvnw` (`./gradlew build` and `gradlew` on Gradle). A second one fails a pull request that weakens a rule, adds to either violation record, widens or removes a module's `allowedDependencies` or opens the module, or edits an applied migration (narrowing a module's dependencies passes), whichever tool made the change; a maintainer accepts an intended change with the `harness-rule-change` label. A `REVIEW.md` at the repository root tells reviewers, the `code-reviewer` skill and Claude Code's GitHub review alike, what the code doesn't show: the team's own failure rules, which changes are high risk, and what not to report. It asks for a finding only when the reviewer can trace it from an entry point to a wrong result, and at most five, and `AGENTS.md` tells the agent fixing the findings to re-trace each one and list the ones it didn't fix. In a trial, reviewers given the rules found a planted break of one in 6 of 6 reviews, against 0 of 6 without, at the same cost.

`./mvnw verify` fails on:

- a null-safety bug (NullAway with JSpecify)
- a module-boundary breach (Spring Modulith): a module using another's internal type, a published type whose public constructor takes an internal one, a dependency cycle, a dependency its `allowedDependencies` leave out, or an allowed dependency it no longer uses; and the ways around the check: an `OPEN` module that is more than a shared kernel, a named interface named after a layer, a `::*` allowance, three or more interfaces of one module, or a module that publishes most of its types
- a Boot property key that no dependency defines, or a deprecated one, since Boot ignores both silently
- code that compiles but breaks at runtime (ArchUnit): a class calling its own `@Transactional` or `@Cacheable` method, controllers using repositories or returning JPA entities, `@Retryable` or `@Async` that nothing switches on, a transaction held open across an HTTP call, HTTP clients with no timeouts, `@ManyToOne` left eager, enums stored by position, `@ManyToMany` mapped as a `List`, an `@ExceptionHandler` in a controller instead of the `@ControllerAdvice`, code that reads the system clock instead of an injected `Clock`, `@Autowired` fields, Jackson 2 code that Boot 4 ignores, and JUnit 4 or `@Disabled` tests that never run
- design rules from the classic books, each failure naming its source: a bean built with `new` (Feathers), a message or mail sent inside a transaction and an `@Async @EventListener` (Kleppmann: dual writes), checked exceptions and `Optional` fields or parameters (Bloch), hand-started threads, more than 7 parameters or collaborators (McConnell, Fowler), a domain type that depends on web, service, repository or infrastructure code (Martin: the Dependency Rule), a controller on `JdbcClient` or `EntityManager`, and a vendor SDK used from two modules (Ports and Adapters)
- mistakes a real codebase's fix history showed slip past unit tests: a `@RequestBody` or `@ConfigurationProperties` whose constraints never run (no `@Valid`, no `@Validated`, or no validator on the classpath), a counter or flag kept in a bean while a second instance of the app has its own, a mutable static, a record whose generated `toString` prints a credential, `@Transactional` that doesn't name its manager when there are several databases, and a `@Scheduled` job without the distributed lock the rest of the project uses
- build shortcuts that pass the tests while production lacks the feature: a starter in `test` scope, `spring-boot-autoconfigure-classic`, Flyway migrations that Boot 4 never runs, a schema from `ddl-auto` instead of the migrations, several `@Scheduled` jobs on Boot's one scheduler thread, and a scheduler or `@Async` executor that a deploy interrupts mid-job
- unformatted code (Spotless, or the project's own Spring Java Format)
- an email address or credential that the app's code logs during a test (`LogLeakCheck`)
- `printStackTrace`, a catch-all handler that reads the exception message, or a hand-built OpenTelemetry bean
- Actuator endpoints such as `env` exposed on the public port, and a `${VAR:default}` that falls back to a stand-in such as `mock` outside a local profile

Each failure message says how to fix it. Before applying it to an existing codebase, `scripts/assess.py` runs the harness and `baseline.py` in a temporary worktree and records what they find; the agent then reads the code behind every runtime finding and the largest causes, marks each a bug, guarded or not settled, and only then is a page drawn of what they find, by rule with each rule's reason and by module, beside comment, test-context and churn signals, under the conclusions the agent writes after reading the code, each linked to the findings it rests on; the project isn't changed. The team picks which parts of the harness to apply there, sees what each does to this codebase, and copies the command, `apply_harness.py --areas`. `scripts/serve.py` serves that page locally with an Agent panel, so the team asks the agent about a finding, a module or any selected text from the page and reads the answer there. On an existing codebase, `scripts/baseline.py` makes `verify` pass on day one: it marks the methods NullAway rejects today `@NullUnmarked`, or the whole class when an error sits outside a method, records today's ArchUnit violations with `FreezingArchRule`, and records today's Spring Modulith boundary violations in `modulith_store`, keyed by module and type rather than line so the record survives edits. New code and the rest of each class get the full checks, and fixed violations drop out of the record. NullAway skips all of a method or class marked `@NullUnmarked`, including code added to it later, until the mark is removed. `scripts/fix_nullaway.py` previews record components that may need `@Nullable` and groups other findings with their call sites. After checking the proposed contracts, run it with `--apply` to update the code and remove the baseline marks it no longer needs. Add `--mark-new` to keep the fixes and list newly failing code with temporary marks for follow-up. Once a package previews clean, it also lists the nulls the package passes into methods still marked elsewhere. The Stop hook blocks only on errors in files the session changed.

The harness also commits up to five project skills: `add-module` (named from the project's glossary, with its allowed dependencies declared up front), `add-rule` (turns a rule of the project, such as "only one module reads this database", into an ArchUnit test named `*ArchRuleTests`, which the hooks and CI then protect like the harness's own), `move-code` (moves classes between modules with OpenRewrite `ChangeType` and `ChangePackage` recipes, since agents can't call IntelliJ's move refactoring), `fix-audit` (takes causes or work items from an `assess.py` report, one branch each, and counts one fixed only when a rerun of the assessment on its commit confirms it) and `db-migration`. It also enables this plugin for every teammate through `enabledPlugins` and adds no MCP servers.

### What each tool gets

Claude Code and Codex run the same two hook scripts: `.claude/settings.json` registers them for Claude Code and `.codex/hooks.json` for Codex. Codex runs a project's hooks only after each developer trusts them with `/hooks`, and asks again whenever `.codex/hooks.json` changes.

| | Claude Code | Codex |
| --- | --- | --- |
| Skills | Yes | Yes |
| `AGENTS.md` guidance | Yes (through `CLAUDE.md`) | Yes |
| Gates checked when a turn ends (Stop hook) | Yes | Yes, once the hooks are trusted |
| Refusing force-pushes and edits to rules, freeze record and applied migrations (PreToolUse hook) | Yes | Yes, once the hooks are trusted |
| `./mvnw verify` gates | Yes | Yes |
| CI: `verify` and the integrity check | Yes | Yes |

The hooks are advisory in both tools. Make both CI checks required on the main branch: they are the protection every tool shares.

### Observability

With `--observability`, the harness also adds an observability pack, so an agent can check what a running app did, not only what it returned. A first install leaves it out, since it changes what the running app does; `LogLeakCheck`, which fails a test that logs an email or credential, comes with every install. A page can look right while the server fails behind it.

- **Telemetry:** Boot sends traces, metrics and logs over OTLP, including SQL spans. Export is off until `OTLP_EXPORT_ENABLED=true`, and logs are capped at INFO on export. The app only knows an OTLP endpoint, so it doesn't change between a laptop, ECS and EKS.
- **Local stack:** `compose.observability.yml` runs Grafana, Prometheus, Tempo and Loki on this machine only, and the `observability` profile sends everything to it. Boot's Docker Compose support doesn't start it, so you run it when you want it.
- **Dashboards:** Service health and JVM and resources. `observability/check_dashboards.py` proves the pipeline and queries work: it fails if a required panel is empty, a panel has only `NaN`, or no traces arrive. It doesn't prove a change behaved.
- **One request:** `observability/check_request.py` sends a request with a fresh trace id and reports its status, spans and ERROR lines. `AGENTS.md` tells agents to run it before they say a runtime change works. Nothing blocks an agent that skips it.
- **Handled failures:** `HandledFailureFilter` logs each 5xx that an `@ExceptionHandler` answers once, with its cause, including async requests. Handlers can return a generic response without hiding the failure.

The harness doesn't provision a collector or anything else on AWS, and none of this has been run there yet. Each project gets `docs/observability.md` with the settings and queries.

### Why it's built this way

- Rules go in build checks, because instructions in `CLAUDE.md` are advisory and hooks are deterministic ([Claude Code best practices](https://code.claude.com/docs/en/best-practices)). OpenAI's Codex team enforces architecture with linters whose messages tell the agent how to fix the problem ([Harness engineering](https://openai.com/index/harness-engineering/)).
- Fast checks run on every change, slow ones after integration ([Birgitta Böckeler, Harness engineering](https://martinfowler.com/articles/harness-engineering.html)).
- `AGENTS.md` stays short. OpenAI found one large `AGENTS.md` failed and keeps theirs to about 100 lines.
- The gates check structure, not behaviour. For behaviour, `AGENTS.md` asks for a full-API test (the whole app on a random port, with Testcontainers) of each endpoint a change touches.

## Install

```bash
git clone https://github.com/a-pavithraa/springboot-skills-marketplace.git
cd springboot-skills-marketplace
python3 install.py            # Claude Code
python3 install.py --codex    # Codex
```

The script needs Python 3.10 or later and is safe to rerun. For Claude Code it installs at user scope and turns on auto-update for this marketplace. For Codex it copies the skill folders into `~/.codex/skills`.

Without the script, in Claude Code:

```bash
/plugin marketplace add a-pavithraa/springboot-skills-marketplace
/plugin install springboot-architecture@springboot-skills-marketplace
```

Or copy the folders by hand: `cp -r plugins/springboot-architecture/skills/* ~/.claude/skills/` (or `~/.codex/skills/`).

### Optional third-party skills

The marketplace also lists plugins by other authors, unchanged and pinned to a reviewed commit. Report problems with them to their authors.

| Plugin | What it adds | Source |
|--------|--------------|--------|
| `mattpocock-picks` | grilling, pr, tdd, diagnosing-bugs, prototype, domain-modeling, handoff, writing-for-agents | [mattpocock/skills](https://github.com/mattpocock/skills) |
| `html-plan` | an implementation plan as one interactive HTML page | [claude-plugins-community](https://github.com/anthropics/claude-plugins-community/tree/main/html-plan), by Thariq Shihipar |
| `grill-page` | a grilling interview answered through clickable options | [build-compass](https://github.com/a-pavithraa/build-compass) |
| `pstack` | technical-writing, unslop, blast-radius, correct and more; Claude Code only | [cursor/plugins](https://github.com/cursor/plugins/tree/main/harness/pstack), by Lauren Tan |

`python3 install.py --with extras` adds the first three, and `--with extras,pstack` adds all four. [GUIDE.md](GUIDE.md) shows how the team workflow uses them.

## Skills

| Skill | Use it to |
|-------|-----------|
| `spring-boot-team-harness` | Add `AGENTS.md`, build gates, hooks and CI to a project, as described above |
| `creating-springboot-projects` | Start a service. It asks about the domain and team, picks an architecture, generates the project with Spring Initializr, and applies the team harness |
| `springboot-migration` | Upgrade to Boot 4, Java 25, Spring Modulith 2 and Testcontainers 2. It scans the project, then changes dependencies, code and config in that order |
| `writing-springboot-tests` | Test HTTP clients, retries, timeouts, transactions and Kafka listeners, with templates run against Postgres, Kafka and WireMock. Check who may call each route, with test logins that go through the app's own role mapping. Test domain rules as properties over generated inputs |
| `code-reviewer` | Review code or tests for Boot 4 changes, architecture fit and performance traps such as N+1 queries. It proves each test finding by breaking the guarded line and showing the test stays green |

Claude Code and Codex both load a skill when a request matches its description. To make sure one loads, name it: `$code-reviewer review this service` in Codex. Automatic loading has been trialled only in Claude Code ([Scenario 25](tests/baseline-results/scenario-25.md)).

`creating-springboot-projects` and `code-reviewer` cover five architectures, from simplest to most complex: Layered, Package-by-Module, Modular Monolith, Tomato (rich domain with value objects) and DDD+Hexagonal. Start with the simplest that fits.

## Trial results

Each trial ran the same task in fresh sessions with and without a skill, and scored the result with planted bugs, PIT mutation scores or Hibernate statement counts. Most ran once per arm, so read them as direction, not proof. Full records are in [`tests/baseline-results/`](tests/baseline-results/).

| # | Skill | Model | Result | Outcome |
|---|-------|-------|--------|---------|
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

Fixtures and run scripts are in `tests/fixtures/`. [`tests/README.md`](tests/README.md) explains how to add a trial. The bundled scripts have their own tests, which need no network or Docker:

```bash
python3 -m unittest discover -s tests/scripts -v
```

## Prerequisites

- Claude Code or Codex
- Python 3.10 or later for `install.py` and the skills' scripts. The `python3` that ships with macOS is 3.9
- Java 17 or later, Java 25 for new projects. A project with the harness needs JDK 21.0.8 or later, because Error Prone does
- Maven or Gradle
- Docker, for the harness's local Grafana stack

## Credits

- Architecture patterns: [Siva Prasad Reddy](https://github.com/sivaprasadreddy), from [spring-boot-application-architecture-patterns](https://github.com/sivaprasadreddy/spring-boot-application-architecture-patterns)
- Spring Boot 4 features: [spring-boot-4-features](https://github.com/sivaprasadreddy/spring-boot-4-features)
- Modular monolith reference: [spring-modular-monolith](https://github.com/sivaprasadreddy/spring-modular-monolith)
- Marketplace inspiration: [sivalabs-marketplace](https://github.com/sivaprasadreddy/sivalabs-marketplace)
- JPA and Hibernate practices: [Vlad Mihalcea](https://vladmihalcea.com/blog/)
