# Should this repo ship a Spring AI skill: research

**Status:** Research only. No code changed. Not committed.

**Goal:** Decide whether `plugins/springboot-architecture/skills/` needs a Spring AI skill: a new standalone skill, a reference file inside an existing skill, or nothing.

**Sources:** Each claim links to its owner. "Read" means the primary page was fetched in this session. "Search" means a search result summary only. "Unverified" means not checked against a primary source. Local files are cited by repo-relative path.

---

## Short answer

1. **Partial.** Do not add a standalone Spring AI skill yet. Add one reference file with the 1.x to 2.x rename and removal table to `springboot-migration`, and a Spring AI starter list to `creating-springboot-projects`.
2. Spring AI is at 2.x. Latest GA is **2.1.0** (GitHub release and Maven Central, Nov 2026). Spring AI 2.0 targets Boot 4.0 and 4.1 and Spring Framework 7.0.
3. Agents fail on Spring AI mainly by writing 1.x code: old starter names, `FunctionCallback`, the removed internal tool loop, and `ChatMemory`. These are documented renames and removals, so a table is enough to fix most of them.
4. No official Spring AI agent skill, MCP docs server, or `llms.txt` was found. The agent-skills work is a community project (`spring-ai-community/spring-ai-agent-utils`). It does not make a repo skill redundant, but it is not a coding guide either.
5. Cost: Spring AI ships a minor release every few months and deprecates APIs in each one (2.1 deprecates `ChatMemory` for removal in 3.0). A full skill would need a re-eval at each release. A reference table inside an existing skill is cheaper to keep correct.
6. Decision gate before any skill: write three eval scenarios from real agent failures (Anthropic's guidance, §5), run them without a skill, and build only if the baseline fails.

---

## 1. Current release state (Dec 2026)

- **Latest GA: 2.1.0.** The GitHub releases page marks `v2.1.0` as Latest, dated "20 Nov" (year omitted on the page) ([GitHub releases](https://github.com/spring-projects/spring-ai/releases), Read). Maven Central `spring-ai-bom` metadata lists `2.1.0` as latest and release, last updated 2026-11-19 ([repo1 metadata](https://repo1.maven.org/maven2/org/springframework/ai/spring-ai-bom/maven-metadata.xml), Read).
- **2.1.0 has no spring.io GA post found.** The 2.1.0-M1 post is dated 25 Sep 2026 and the RC1 post 23 Oct 2026 ([2.1.0-RC1 post](https://spring.io/blog/2026/10/23/spring-ai-2-1-0-RC1-available-now/), Search). Unverified: the spring.io announcement for 2.1.0 GA.
- **2.0.0 GA: 12 June 2026** ([Spring AI 2.0.0 GA post](https://spring.io/blog/2026/06/12/spring-ai-2-0-0-GA-available-now/), Read). The post says Spring AI 2.0 is "designed to be used with Spring Boot 4.0 / 4.1 and Spring Framework 7.0" (Read). The post does not give a Java minimum (Read; the Java minimum is **unverified**).
- **Boot compatibility:** "Spring AI 2.0.x supports Spring Boot 4.0.x and 4.1.x" ([getting started](https://docs.spring.io/spring-ai/reference/getting-started.html), Read). The same page has no Boot 3 statement; the claim that 2.0 cannot run on Boot 3.x is **unverified** (search snippet only).
- **Patch line:** 2.0.1 (21 Aug 2026) and 2.0.2, 2.0.3 (Oct, Nov 2026) per the [GitHub releases](https://github.com/spring-projects/spring-ai/releases) page (Read).
- **Initializr:** `start.spring.io` lists Boot 4.2.0 as default and offers `spring-ai-anthropic`, `spring-ai-openai`, `spring-ai-mcp-server`, `spring-ai-mcp-client`, `spring-ai-ollama`, `spring-ai-mistral`, `spring-ai-agent` (experimental) ([start.spring.io metadata](https://start.spring.io/metadata/client), Read). Initializr's `spring-ai-*` IDs are not Maven artifact IDs; use the starter names in §2.

---

## 2. Where agents go wrong without help

All items are from the [upgrade notes](https://docs.spring.io/spring-ai/reference/upgrade-notes.html) unless noted (Read, the reference covers 2.0.0 through 2.1.0).

| Area | Old (agents write this) | Current | Version | Source |
| --- | --- | --- | --- | --- |
| Model starter | `spring-ai-openai-spring-boot-starter` | `spring-ai-starter-model-openai` (Anthropic: `spring-ai-starter-model-anthropic`) | rename listed under "Artifact ID Changes", version not stated on the page | upgrade notes, "Common Changes Across Versions"; [Anthropic chat](https://docs.spring.io/spring-ai/reference/2.0/api/chat/anthropic-chat.html) (Read) |
| Vector store starter | `spring-ai-redis-store-spring-boot-starter` | `spring-ai-starter-vector-store-redis` | same section | upgrade notes (Read) |
| MCP starter | `spring-ai-mcp-*-spring-boot-starter` | `spring-ai-starter-mcp-*` (server: `spring-ai-starter-mcp-server`, `-webmvc`, `-webflux`) | same section | [MCP server starter](https://docs.spring.io/spring-ai/reference/2.0/api/mcp/mcp-server-boot-starter-docs.html) (Read) |
| Tool callbacks | `FunctionCallback`, `functions(...)`, `defaultFunctions` | `ToolCallback`, `tools(...)`, `defaultTools` | 2.0.0 | upgrade notes (Read) |
| Tool loop | `internalToolExecutionEnabled` on options, the model runs tools | removed from every `ChatModel`; use `ChatClient` with auto-registered `ToolCallingAdvisor`, or `ToolCallingManager` | 2.0.0 | upgrade notes (Read) |
| Advisor names | `ToolCallAdvisor`, `spring-ai-advisors-vector-store` | `ToolCallingAdvisor`, `spring-ai-vector-store-advisor` | 2.0.0 | upgrade notes (Read) |
| Options | `copy()`, `fromOptions()`, `.options` in property keys, `N()` | `mutate()`, no `.options` segment, `n()` | 2.0.0 | upgrade notes; [GA post](https://spring.io/blog/2026/06/12/spring-ai-2-0-0-GA-available-now/) (Read) |
| JSON helpers | `JsonParser`, `ModelOptionsUtils` JSON methods | `JsonHelper` | 2.0.0 | upgrade notes (Read) |
| Chat memory | `ChatMemory`, `MessageChatMemoryAdvisor`, JDBC/Cassandra/Neo4j/MongoDB/Redis memory repositories | deprecated for removal in 3.0.0, replaced by session memory | 2.1.0 | upgrade notes (Read) |
| Anthropic sampling | `spring.ai.anthropic.chat.temperature`, `top-p`, `top-k` | removed; values are discarded with a WARN | 2.1.0 | upgrade notes (Read) |
| Anthropic auth | `X-Api-Key` assumed | `Authorization: Bearer` on Anthropic Java SDK 3.4.0 | 2.1.0 | upgrade notes (Read) |
| Guardrail refusals | `entity(...)` assumed to return a value | throws `ContentFilteredException` or `GuardrailRefusalException` | 2.1.0 | upgrade notes (Read) |
| MCP annotations | `@Tool` on MCP classes assumed | MCP server docs use `@McpTool`, `@McpResource`, `@McpPrompt`, `@McpComplete` with `@McpToolParam` | 2.0 docs (RC2 stated) | [MCP server starter](https://docs.spring.io/spring-ai/reference/2.0/api/mcp/mcp-server-boot-starter-docs.html) (Read) |
| MCP exceptions | assumed to become tool errors | only `RuntimeException` becomes an error result; checked exceptions and `Error` propagate | 2.0.1 | upgrade notes (Read) |
| MCP completions | `List<SyncCompletionRegistration>` bean | `withCompletionHandler` on the prompt or template | 2.1.0 | upgrade notes (Read) |
| Tool call limits | none assumed | `DEFAULT_MAX_CALLS_PER_TOOL` = 40, `DEFAULT_MAX_TOTAL_TOOL_CALLS` = 150 | 2.0.1 | upgrade notes (Read) |
| Vector store metadata | `distance` as a free metadata key | reserved in PgVector; use `Document.getScore()` | 2.0.3 | upgrade notes (Read) |
| Semantic cache | `SemanticCacheAdvisor` built without scope | `SemanticCacheScopeResolver` required, or `build()` fails | 2.0.2 | upgrade notes (Read) |
| Anthropic provider | separate variants per model family | one SDK-based variant | 2.0.0 | [GA post](https://spring.io/blog/2026/06/12/spring-ai-2-0-0-GA-available-now/) (Read) |

Not verified: observability renames (the upgrade notes mention observation names, e.g. `decision` operation name in 2.1.0, but no observability artifact rename was found).

---

## 3. Official or vendor skill, MCP server, or llms.txt

- **Official Spring AI skill:** none found on `spring-projects` (Search, not exhaustive).
- **Official `llms.txt`:** not found for Spring AI (Search). Unverified: check `docs.spring.io/spring-ai` directly.
- **Agent skills in Spring AI:** `spring-ai-agent-utils` is a community project, not covered by Spring AI support ([Spring blog, Jan 2026](https://spring.io/blog/2026/01/13/spring-ai-generic-agent-skills/), Search; [agent utils docs](https://docs.spring.io/spring-ai/reference/2.1-SNAPSHOT/agents/agent-utils.html), Search). It is a runtime library for agents built with Spring AI, not a coding guide for them.
- **Anthropic path:** Spring AI has an Anthropic Skills API integration for document generation, Claude-only ([Spring blog, 28 Jan 2026](https://spring.io/blog/2026/01/28/apring-ai-anthropic-agentic-skills/), Search). It does not teach coding agents Spring AI APIs.
- **Third-party:** a Tessl registry entry `jbaruch/spring-ai-agent` exists ([tessl.io](https://tessl.io/registry/jbaruch/spring-ai-agent), Search). Not reviewed; not a primary source.
- **Repo:** no mention of Spring AI, `spring-ai`, `ChatClient`, or LLM in `plugins/`, `docs/`, or `README.md` (grep, this session). Only unrelated AI-tool mentions appear (the Typesafe `jev.py` script and past research notes).

Conclusion: no official artifact makes this repo's skill redundant. Community and third-party skills exist, but none is a Boot 4 or Spring AI 2.x coding guide that this repo would be duplicating.

---

## 4. Fit in this repo

Existing skills (SKILL.md frontmatter, Read): `creating-springboot-projects`, `writing-springboot-tests`, `springboot-migration` (Boot 3 to 4, starter renames, test annotations), `code-reviewer` (Spring Boot 4 and Java 25 review), and `spring-boot-team-harness`.

| Option | What it covers | Cost to maintain |
| --- | --- | --- |
| A. Standalone `building-spring-ai-apps` skill | Everything in §2, plus ChatClient patterns, advisors, MCP, structured output, testing | High: new skill, description, evals, and a re-check every Spring AI minor release (2.0, 2.0.x, 2.1, next) |
| B. Reference file in `springboot-migration` (`references/spring-ai-2x.md`) | §2 table: renames, removals, deprecations for an existing 1.x app | Low: one table, updated per Spring AI minor release. Fits the skill's "starter rename" scope |
| C. Starter list in `creating-springboot-projects` | Starter coordinates and BOM for new projects with AI | Very low: a few lines |
| D. Checks in `code-reviewer` | Flag `FunctionCallback`, `internalToolExecutionEnabled`, `ChatMemory`, `spring-ai-*-spring-boot-starter` in a diff | Low: a list of patterns; keep it to the removals in §2 |
| E. Tests in `writing-springboot-tests` | Test AI calls with stubbed `ChatModel` | Unverified: not researched here |

**Smallest option that covers the real gap: B plus C.** D is a follow-up if reviews keep finding these. A is premature until the evals in §5 show agents failing on more than renames.

---

## 5. Recommendation

**Partial. Not a standalone skill yet.**

Reasons:
1. The gap is real: Spring AI 2.x changed tool calling, advisors, options, and starters, and most of the old names still show up in training data. The §2 table is cited.
2. The gap is narrow and mechanical: renames and removals. A reference table fixes it; a skill's workflow does not add much.
3. Maintenance is the cost. Spring AI ships several releases a year, and 2.1 already deprecates a whole subsystem (`ChatMemory`) for 3.0. A standalone skill would go stale fast without evals.
4. Anthropic's skill guidance says to start from observed failures and build evaluations before writing much content (`Build evaluations first`, Read: [skill authoring best practices](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices)). Keep `SKILL.md` lean and put long tables in a one-level reference file, as in the same guide.

Next steps, in order:
1. Write three eval prompts from the §2 table (e.g. "add a Spring AI 2 Anthropic chat endpoint with a tool", "migrate this 1.x app", "add an MCP server exposing two tools"). Run them without a skill, with the model you will ship (Haiku 5.5 per the Anthropic guidance).
2. If the baseline agent output uses removed APIs, add B and C. Re-run the same three prompts.
3. Revisit a standalone skill only if the baseline shows failures beyond renames (e.g. advisor ordering, structured output, observability).

---

## 6. Gaps and unverified

- Spring AI Java minimum (Java 25 compatibility) and whether 2.x requires Boot 4.x only: **unverified** on a primary page.
- Starter rename version (1.0 vs later): the upgrade notes do not state it; **unverified**.
- 2.1.0 GA announcement on spring.io: **unverified**; GA is taken from GitHub and Maven Central.
- Observability artifact renames: **unverified** (not found in the upgrade notes).
- Testing AI calls in Spring Boot tests (option E): **not researched**.
