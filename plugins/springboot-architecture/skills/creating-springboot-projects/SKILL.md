---
name: creating-springboot-projects
description: "Use when starting a new Spring Boot project or service: scaffolding or bootstrapping a backend, REST API, microservice or modular monolith; choosing how to structure it (layered, package-by-module, modular monolith, tomato, DDD-hexagonal); selecting Spring Boot 4 features; generating the base project with Spring Initializr; or applying the bundled templates and references in this skill. Not for migrating existing projects or for isolated JPA/repository work without broader project-creation context."
---

# Creating Spring Boot Projects

## Purpose

Use this skill to create new Spring Boot 4 projects or define their structure before implementation. The skill adds value when the user needs an architecture decision, Spring Boot 4 feature selection, or the bundled templates in `assets/`.

## Critical rules

- Never jump straight to implementation before assessing project complexity.
- Default to the simplest architecture that fits the domain.
- Treat Spring Boot 4 as the target. Default new projects to Java 25 (LTS). Accept 21 or 17 when the user asks. Read `references/java-version-policy.md` before you pick a newer, non-LTS Java.
- Read the reference files before choosing a higher-complexity architecture or optional framework feature.
- Reuse the templates in `assets/` instead of rewriting the same scaffolding from scratch.

## Workflow

### Step 1: Assess project shape

Collect the project constraints first:

1. Domain complexity: simple CRUD, moderate workflow, or rich domain rules.
2. Team size: 1-3, 3-10, or 10+.
3. Expected lifespan: months, 1-2 years, or 5+ years.
4. Type-safety needs: basic validation or strong value-object-heavy modeling.
5. Bounded contexts: single domain or multiple feature areas.
6. Persistence and infrastructure needs: database choice, migration tool, local development setup.
7. Whether agents should check what the running app did (traces, logs, metrics, a local Grafana stack). This decides `--observability` in Step 4.

### Step 2: Choose the architecture

Use this matrix as the default decision aid. If the choice is not obvious, read `references/architecture-guide.md` before proceeding.

| Pattern | Use when | Complexity |
|---------|----------|------------|
| `layered` | CRUD services, prototypes, MVPs | Low |
| `package-by-module` | 3-5 distinct features with moderate growth | Low-Medium |
| `modular-monolith` | Module boundaries matter and Spring Modulith is justified | Medium |
| `tomato` | Rich domain modeling, value objects, stronger type safety | Medium-High |
| `ddd-hexagonal` | Complex domains, CQRS, strong infrastructure isolation | High |

> `tomato` is a value-object-heavy modular monolith: JPA entities embed VOs, validation lives in VO constructors, and Spring converters bind VOs at the request boundary. See `references/architecture-guide.md` for the full definition.

### Step 3: Generate the base project

Generate it with Spring Initializr, from the CLI (`curl https://start.spring.io/starter.zip -d ...`), not the web page. Take `bootVersion` from the ids in `https://start.spring.io/metadata/client`, which end in `.RELEASE` (`4.2.1.RELEASE`); the pom gets `4.2.1`. Capture the baseline:

- Project: Maven or Gradle
- Language: Java
- Spring Boot: 4.2.x
- Java: 25 (LTS). See `references/java-version-policy.md`.

Baseline dependencies for most projects:

- Spring Web MVC
- Validation
- Spring Data JPA if persistence is required. Then set `spring.jpa.open-in-view=false`, so no query runs while the response is written, and `spring.jpa.properties.hibernate.query.fail_on_pagination_over_collection_fetch=true`, so a paged query that would load every row fails
- Flyway or Liquibase
- database driver
- Spring Boot Actuator
- Testcontainers for integration tests

Optional dependencies based on architecture or features:

- Spring Modulith for modular monolith or tomato designs. When modules talk through events, check that the pom has an event publication registry (`spring-modulith-starter-jdbc` with a Flyway-managed table): without one an event is lost if the app stops before the listener finishes. Then follow "Event publication in production" in `../code-reviewer/references/architecture-patterns.md`
- `spring-boot-starter-restclient` with the first outbound HTTP call: Boot 4 configures `RestClient.Builder` and `spring.http.clients.*` only with it
- ArchUnit rules (`CodeRulesTests`, Step 4) for every project
- Additional Spring Boot 4 features only when the use case needs them

When the brief needs one of these, start from its template in `assets/`, which the repository's sample compiles, and read only that feature's section of `references/spring-boot-4-features.md`:

- RestTestClient: `resttestclient-test.java`; section 1
- resilience (`@Retryable`, `@ConcurrencyLimit`): `resilience-service.java`, which retries the client of `http-service-client.java`; section 2
- HTTP Service Clients: `http-service-client.java`; section 3
- API versioning: `api-versioning-config.java`; section 4
- JSpecify null-safety: `package-info-jspecify.java`; section 6

Download it from the Initializr API. Before you do, check the names, because Initializr returns HTTP 200 and silently rewrites a bad package (`1bad.pkg` becomes `_bad.pkg`, `class.demo` becomes `com.example.demo`):

- `packageName`: lowercase dot-separated segments, each a Java identifier that is not a keyword (`class`, `new`, `int`...).
- `artifactId` (also the folder name): lowercase letters, digits and `-`, starting with a letter.
- The target folder `<out-dir>/<artifactId>/` must not exist. Stop and ask if it does; never unzip over a project.

`bootVersion` takes an exact release: read the newest 4.2 one from `curl -s -H 'Accept: application/vnd.initializr.v2.3+json' https://start.spring.io | jq -r '.bootVersion.values[].id'`.

```bash
test ! -e shop || { echo "shop/ exists"; exit 1; }
curl -sf https://start.spring.io/starter.zip -o shop.zip \
  -d type=maven-project -d language=java -d bootVersion=4.2.1 -d javaVersion=25 \
  -d groupId=com.acme -d artifactId=shop -d name=shop -d packageName=com.acme.shop -d baseDir=shop \
  -d dependencies=web,validation,data-jpa,flyway,postgresql,actuator,testcontainers
unzip -q shop.zip && rm shop.zip
ls shop/src/main/java/com/acme/shop/*Application.java   # fails if Initializr rewrote the package
```

Use `type=gradle-project` or `gradle-project-kotlin` for Gradle.

Then add the `git-commit-id` plugin from `assets/pom-additions.xml`, so `/actuator/info` shows the commit the running app was built from. An agent compares it with `git rev-parse HEAD` to know it is testing the build it just made.

### Step 4: Add the build rules

Install them before you write code, so each part is checked as it is added and `add-module` is there to read when you design the modules.

Maven projects get the shared agent setup from the `spring-boot-team-harness` skill: `AGENTS.md`, null checks at compile (`--nullaway all`), project skills, the `./mvnw verify` gates, and a CI workflow. Its `CodeRulesTests` is the project's architecture test: ArchUnit rules for proxied methods called from their own class, controllers that start transactions, use repositories or expose entities, `@Retryable` that nothing switches on, `@Autowired` fields, `System.out`, Jackson 2 and disabled tests. `BuildSetupTests` checks the pom and properties. Pass `--modules` unless the project is `layered` or `ddd-hexagonal`, whose subpackages are layers, not modules:

```bash
python3 "${CLAUDE_SKILL_DIR}/../spring-boot-team-harness/scripts/apply_harness.py" /path/to/project --nullaway all [--modules] [--observability]
```

`${CLAUDE_SKILL_DIR}` is this skill's folder. Codex doesn't set it, so there use the folder this `SKILL.md` is in.

Pass `--observability` as well when the user said yes to item 7 of Step 1; a new project has no behaviour to preserve. See `docs/observability.md` in the generated project.

Then run `./mvnw spotless:apply` and `./mvnw verify`. From here on, run both after each module or feature you add, and fix what they report before you go on.

On a Gradle project, the harness puts the same gates in `gradle/harness.gradle` and applies it from the build file; then run `./gradlew spotlessApply` and `./gradlew build`.

### Step 5: Apply the matching assets

Use the bundled templates from `assets/` and replace placeholders only after the package and module names are settled.

#### Placeholder convention

Every template uses `{{TOKEN}}` placeholders. Resolve all of them before applying. The templates do not compile until every placeholder is replaced. The full set used across `assets/`:

| Placeholder | Replace with | Example |
|-------------|--------------|---------|
| `{{PACKAGE}}` | Base Java package | `com.acme.shop` |
| `{{MODULE}}` | Feature/module name (lowercase) | `orders` |
| `{{NAME}}` | Domain type name (PascalCase) | `Order`, `ProductSKU` |
| `{{TYPE}}` | Wrapped scalar type inside a value object | `String`, `Long`, `BigDecimal` |
| `{{FIELD}}` | Record field name (camelCase) | `code`, `amount` |
| `{{TABLE_NAME}}` | Database table name (used in JPA `@Table`) | `orders` |
| `{{TABLE}}` | Same meaning as `{{TABLE_NAME}}`. A legacy variant, used only in `flyway-migration.sql` | `orders` |
| `{{PROJECT_NAME}}` | Project artifactId / docker prefix (used only in `docker-compose.yml`) | `shop-api` |
| `{{name}}` | HTTP service group identifier, **not** a lowercase variant of `{{NAME}}`. Appears only in commented `@ImportHttpServices(group = "...")` examples. | `orders` |

If a template uses a placeholder not listed here, treat it as a typo and confirm the intended value before applying.

Core project templates:

- `assets/controller.java`
- `assets/repository.java`
- `assets/base-entity.java`
- `assets/rich-entity.java`
- `assets/value-object.java`
- `assets/spring-converter.java`
- `assets/service-cqrs.java`
- `assets/exception-handler.java`: copy it for the global handler instead of writing one, and change its statuses to the API contract's. Without Spring Security in the project, delete its one method for it, or it doesn't compile
- `assets/flyway-migration.sql`
- `assets/docker-compose.yml`

Boot 4 and modularity templates:

- `assets/http-service-client.java`
- `assets/api-versioning-config.java`
- `assets/resttestclient-test.java`
- `assets/package-info-jspecify.java`
- `assets/modularity-test.java`: only to generate module diagrams. Leave out its `verify()` test, which the harness's `ModuleBoundariesTests` already covers
- `assets/resilience-service.java`
- `assets/pom-additions.xml`
- `assets/testcontainers-test.java`: its tests carry `@IntegrationTest` and `@PersistenceTest`; where the harness didn't add them, copy them from `writing-springboot-tests` (`integration-test-annotation.java`, `persistence-test-annotation.java`)

### Step 6: Fill in architecture-specific pieces

For package structure, read the chosen pattern's part of "Package Structures" in `references/architecture-guide.md`. In a project installed with `--modules`, also follow steps 2 to 4 of `../spring-boot-team-harness/assets/project-skills/add-module/SKILL.template.md` for each module: what is public, when to call another module and when to use an event, and how to avoid a cycle. Then apply the matching templates:

- `layered`: keep modules simple and avoid premature DDD abstractions
- `package-by-module`: group by feature and keep shared code minimal
- `modular-monolith`: add explicit module APIs. If an event must survive a crash, add `spring-modulith-starter-jdbc` and create the `event_publication` table in a Flyway migration: the starter doesn't create it unless `spring.modulith.events.jdbc.schema-initialization.enabled=true`. Set `spring.modulith.events.completion-mode=delete` too, or the table keeps every completed event, and have failed events run again: by default nothing does. "Event publication in production" in `../code-reviewer/references/architecture-patterns.md` says how
- `tomato`: add value objects and rich domain entities where they protect important invariants
- `ddd-hexagonal`: separate application, domain, and infrastructure explicitly, and add the `onionArchitecture()` test from `assets/pom-additions.xml`

### Step 7: Finish the agent setup

Once the modules have settled, add the hooks:

```bash
python3 "${CLAUDE_SKILL_DIR}/../spring-boot-team-harness/scripts/apply_harness.py" /path/to/project --guardrails
```

It keeps the choices of Step 4. The hooks come last because they refuse an edit to a module's `package-info.java` once it declares the module's dependencies.

Then draft the `Modules`, `Run and test` and `Team conventions` sections of `AGENTS.md` from the code, as the harness skill's step 4 describes, and go through them with the user.

### Step 8: Check the project

Fix every `FAIL` before you hand the project over:

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/check_new_project.py" /path/to/project
```

It fails on unresolved `{{PLACEHOLDER}}` tokens, a Spring Boot version before 4.x, a missing ArchUnit test or dependency, a test-scoped ArchUnit beside Spring Modulith, and Boot 3 starter or Testcontainers 1 names. It warns on an older 4.x line and on H2. Then run the build (`./mvnw verify` or `./gradlew build`).

Then start the packaged jar (`java -jar target/*.jar`, or `build/libs` on Gradle) against a throwaway database, such as the Docker Compose one, and check that it reports ready over HTTP. A green build runs the tests on the test classpath, so a dependency the tests have and the jar lacks shows only here: in an eval, every test passed and the jar failed to start.

### Step 9: Hand off specialized concerns when needed

- Use `springboot-migration` for upgrades of existing applications rather than new-project setup.
- Use `writing-springboot-tests` for tests at the service's edges (HTTP clients, messaging, published events): it has verified Boot 4 templates and the traps that make such tests pass without proving anything.

## Reference loading guide

- Package structures, anti-patterns, and upgrade paths: `references/architecture-guide.md`
- Spring Boot 4 feature-specific guidance: `references/spring-boot-4-features.md`
- Java version choice, preview-API changes, JDK 26/27 runtime changes: `references/java-version-policy.md`

## Available script

- `scripts/check_new_project.py`: checks the finished project against this skill (Step 8). Exit 1 means at least one failure.

## Output format

When the user asks for a plan or scaffold recommendation, return:

```markdown
## Recommended architecture
- Pattern:
- Why:

## Initial setup
- Generator: Spring Initializr
- Build tool:
- Java version:
- Spring Boot version:
- Core dependencies:

## Assets to apply
- `assets/...`

## Next implementation steps
1. ...
2. ...
3. ...
```

## When not to use this skill

- Migrating an existing Boot project
- Deep repository and query tuning without broader project-creation work
- Generic Spring Boot feature Q&A with no need for the bundled templates
