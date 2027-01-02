#!/usr/bin/env python3
"""Add the team harness to a Maven or Gradle Spring Boot project: AGENTS.md, Claude Code and Codex hooks, and build gates.

Usage:
    python3 apply_harness.py <project-dir> [--base-package com.example.app] [--nullaway all|marked] [--modules [NAMES]] [--no-modules]
        [--guardrails] [--observability] [--areas modules,design,...] [--dry-run]

The pom gets Spotless with palantir-java-format and ArchUnit. Five tests are added: ConfigurationKeysTests,
CodeRulesTests, DesignRulesTests, BuildSetupTests and UnusedCodeTests, with HarnessSupport, which they share.
ModuleBoundariesTests, with Spring Modulith's test starter, comes where the project declares modules or --modules asks. A GitHub Actions workflow that runs ./mvnw verify is added when no
workflow runs it on every pull request.
--nullaway adds NullAway (JSpecify mode, main code only; every class under the base package, or with marked only
@NullMarked packages) through Error Prone.
--guardrails adds Claude Code and Codex hooks that run the fast gates when a turn ends, and block destructive git
commands, edits to migrations already on main, and edits to the rule tests, with a CI check behind them.
A REVIEW.md template tells reviewers what the code doesn't show; the team fills it in.
Files that already exist are left alone and reported, except CLAUDE.md, which gets an `@AGENTS.md` import as its
first line, and the files the harness owns (hooks, tests, project skills, its workflow): .claude/harness.lock records
what was written, and a rerun updates each one nobody has edited since and leaves out each one the team deleted.
Running it twice changes nothing.
--observability also adds the observability pack: dependencies, safe defaults, a local Grafana stack and dashboards.
Telemetry stays off in deployments until OTLP_EXPORT_ENABLED is set. A first install leaves it out; LogLeakCheck, a
test check on logged emails and credentials, comes with every install.

--areas installs only some parts: of modules, design, correctness, null-safety, tests, determinism and observability.
Without modules it is --no-modules, without null-safety it adds no NullAway, without observability --no-observability,
and a build without a formatter gets none unless --formatter asks;
the rule tests keep only the rules of the areas named. On a rerun --areas adds to the rule areas installed, and a part
it doesn't name keeps its last choice; --replace-areas makes it name the whole set, as on a first install. A rerun
without --areas keeps the rule areas installed, and one without --modules or --no-modules (--observability or
--no-observability) keeps the last install's choice.

On a single-project Gradle build (Groovy or Kotlin DSL), the same gates live in gradle/harness.gradle, which the
harness owns like its tests, and the build file gets one line that applies it. ./gradlew build runs them.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from differences import differences, with_differences  # noqa: E402

ASSETS = Path(__file__).resolve().parent.parent / "assets"
MARKER = "harness:begin"
TAG = re.compile(r"<!--.*?-->|<(/?)([\w.:-]+)[^>]*?(/?)>", re.S)
ITEM = re.compile(r"^ *<(?P<kind>dependency|plugin)>.*?^ *</(?P=kind)>\n|^ *<(?P<property>[\w.-]+)>[^<]*</(?P=property)>\n",
                  re.S | re.M)
MODULE_BLOCK = re.compile(r"<!-- modules:begin -->\n(.*?)<!-- modules:end -->\n", re.S)
PACK_BLOCK = re.compile(r"<!-- (observability|failure-filter|leak-check|fresh-entities|shared-tests|parallel-tests|nullaway|guardrails|flyway"
                        r"|(?:design|correctness|tests|determinism|observability)-area):begin -->(\n)?(.*?)<!-- \1:end -->(?(2)\n)", re.S)
BUILD_BLOCK = re.compile(r"<!-- (maven|gradle):begin -->\n(.*?)<!-- \1:end -->\n", re.S)
GRADLE_BLOCK = re.compile(r"^ *// ([\w-]+):begin\n(.*?)^ *// \1:end\n", re.S | re.M)
SKILL_DIRS = (".claude/skills", ".agents/skills")


def declares(artifacts: str) -> re.Pattern:
    """An artifact as a pom's <artifactId>, or in a Gradle coordinate or version catalog entry ("group:artifact")."""
    return re.compile(rf"<artifactId>\s*(?:{artifacts})\s*</artifactId>|[:\"'](?:{artifacts})[:\"']")


ARCHUNIT = declares(r"taikai|archunit[\w-]*")
WORKFLOW = ".github/workflows/verify.yml"
HOOKS = (".claude/hooks/guard.sh", ".claude/hooks/verify-on-stop.sh")
# The CI backstop for the guard hook: it runs for every tool, and its files don't depend on the project.
INTEGRITY = (".github/workflows/harness-integrity.yml", ".github/harness/check-protected.sh",
             ".github/harness/check-file-size.sh")
PROJECT_SKILLS = ("harness-gates", "test-conventions", "finish-change", "add-rule")


def skill_template(skill: str) -> Path:
    """Not named SKILL.md: Codex lists every file of that name under a skills folder as a skill of its own."""
    return ASSETS / "project-skills" / skill / "SKILL.template.md"


# Project skills earlier releases copied into each project; fix-audit and move-code are plugin skills now.
RETIRED_SKILLS = ("fix-audit", "move-code", "db-migration")
LOCK = ".claude/harness.lock"
# The part of the harness each rule belongs to. --areas installs by it, and assess.py groups its findings by it.
AREAS = ("modules", "design", "correctness", "null-safety", "tests", "determinism", "observability")
RULE_TEST_FILES = ("CodeRulesTests.java", "DesignRulesTests.java", "UnusedCodeTests.java", "BuildSetupTests.java")
# Each rule test names its rules and holds no more, so an agent that reads it reads the rules: how they check is in a
# support class beside it.
SUPPORT_OF = {name: name.replace("Tests.java", "Support.java")
              for name in (*RULE_TEST_FILES, "ConfigurationKeysTests.java", "ModuleBoundariesTests.java")}
TEST_RULES = {"testsUseJUnit5", "testsAreNotDisabled", "testsWaitForWhatTheyNeed", "unitTestsRunTheirOwnModulesServices",
              "testsLeaveTheContextClean", "springTestsTakeContainersFromTheContext",
              "controllerTestsGoThroughSpringMvc", "testsWaitWithADeadline", "webTestsLoadOnlyTheWebLayer",
              "webSlicesUseTheAppsSecurity", "springBootTestsShareOneConfiguration", "integrationTestsCleanUpInsteadOfRollingBack",
              "springTestsHoldTheContextLock", "testsThatChangeGlobalStateHoldItsLock",
              "parallelSettingsLiveInOneFile",
              "testsRunOnTheProductionDatabase", "testsRunTheMigrations", "testsRunInTheBuild"}
AREA_OF_RULE = {"settingsAreRead": "correctness", "columnsAreFilled": "correctness", "flagsAreChecked": "correctness",
                "statusesAreReached": "correctness",
                "timeComesFromAClock": "determinism", "threadsComeFromTheExecutor": "determinism",
                "codeLogsInsteadOfPrinting": "observability", "exceptionsGoToTheLogger": "observability"}
AREA_OF_CLASS = {"CodeRulesTests": "correctness", "DesignRulesTests": "design", "UnusedCodeTests": "design",
                 "BuildSetupTests": "correctness", "ConfigurationKeysTests": "correctness"}
# These check the build and its config, not the code: every install keeps their rules outside the tests area, whatever
# --areas says.
ALWAYS_INSTALLED = {"BuildSetupTests", "ConfigurationKeysTests"}
# Boot 3 mode, for a build that declares Spring Boot 3 or with --boot3: no rules that only hold on Boot 4, and the last
# Spring Modulith that supports Boot 3 (1.4.x, checked on Maven Central, December 2026).
BOOT4_ONLY_RULES = frozenset({"jsonUsesJackson3", "flywayMigrationsRun", "nullnessUsesJSpecify"})
BOOT3_MODULITH = "1.4.14"
# Versions built for each Boot 4 line, which Boot itself doesn't manage (Maven Central, December 2026). Spring
# Modulith 2.2 is built on Framework 7.1, and each logback appender on one OpenTelemetry API (2.28 on 1.62, Boot 4.1's;
# 2.34 on 1.68, Boot 4.2's). A mismatch builds but fails at startup. A Boot line not listed gets the assets' versions.
PINS_FOR_BOOT = {(4, 0): {"spring-modulith.version": "2.0.10", "opentelemetry-logback-appender.version": "2.21.0-alpha"},
                 (4, 1): {"spring-modulith.version": "2.1.3", "opentelemetry-logback-appender.version": "2.28.1-alpha"}}
ASSETS_BOOT_LINE = (4, 2)
GRADLE_PINS = {"spring-modulith.version": r"(spring-modulith-bom:)[\w.-]+",
               "opentelemetry-logback-appender.version": r"(opentelemetry-logback-appender-1\.0:)[\w.-]+"}
IMPORT = re.compile(r"^import (?:static )?([\w.*]+);\n", re.M)
TEXT_OR_COMMENT = re.compile(r'"""[\s\S]*?"""|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'|'
                             r'//[^\n]*(?:\n[ \t]*//[^\n]*)*|/\*[\s\S]*?\*/')
RULE_METHOD = re.compile(r"\n    @Test\n    void (\w+)\(\)(?: throws [\w, ]+)? \{\n.*?\n    \}\n", re.S)
USES_JDBC = declares(r"spring-boot-starter-(?:jdbc|data-jpa|data-jdbc|jooq)")
USES_TOMCAT = declares(r"spring-boot-starter-(?:web|webmvc)")
USES_WEB = declares(r"spring-boot-starter-(?:web|webmvc|webflux)")
WRITING_TESTS_ASSETS = ASSETS.parent.parent / "writing-springboot-tests" / "assets"
# The production database's driver -> (Testcontainers container class, its module, the image when compose names none).
DATABASE_CONTAINERS = {
    "postgresql": ("org.testcontainers.postgresql.PostgreSQLContainer", "testcontainers-postgresql",
                   "postgres:18-alpine"),
    "mysql-connector-j": ("org.testcontainers.mysql.MySQLContainer", "testcontainers-mysql", "mysql:8.4"),
    "mariadb-java-client": ("org.testcontainers.mariadb.MariaDBContainer", "testcontainers-mariadb", "mariadb:11.4"),
}
# Images built on a database's own, which Testcontainers accepts once told they stand in for it.
SUBSTITUTE_IMAGES = {"postgres": ("postgresql", "pgvector", "postgis", "timescaledb", "timescaledb-ha")}
# The persistence slice for the data starter the project declares, and the Boot 4 test module that brings it.
PERSISTENCE_SLICES = (
    ("spring-boot-starter-data-jpa", "org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest",
     "spring-boot-starter-data-jpa-test"),
    ("spring-boot-starter-data-jdbc", "org.springframework.boot.data.jdbc.test.autoconfigure.DataJdbcTest",
     "spring-boot-starter-data-jdbc-test"),
    ("", "org.springframework.boot.jdbc.test.autoconfigure.JdbcTest", "spring-boot-starter-jdbc-test"))
PERSISTENCE_SLICE = re.compile(r"@(?:DataJpaTest|DataJdbcTest|JdbcTest|JooqTest|DataR2dbcTest)\b")
SEEDED_TESTS = {"IntegrationTest.java": "integration-test-annotation.java",
                "PersistenceTest.java": "persistence-test-annotation.java",
                "TestcontainersConfiguration.java": "testcontainers-configuration.java"}
# A test configuration the team already shares: a composed annotation or abstract base class, or declared containers.
SHARED_SPRING_TEST = re.compile(r"@(?:SpringBootTest|DataJpaTest|DataJdbcTest|JdbcTest)\b[\s\S]*?"
                                r"(?:@interface|abstract\s+class)\s+(\w+)")
# The application test Initializr generates with Testcontainers, while nobody has edited it: its own @Import breaks the
# rule that Spring tests share one configuration.
INITIALIZR_TEST = re.compile(r"@Import\(TestcontainersConfiguration\.class\)\s*@SpringBootTest(\s+class \w+\s*\{\s*"
                             r"@Test\s+void contextLoads\(\)\s*\{\s*\}\s*\}\s*)\Z")
INITIALIZR_IMPORTS = re.compile(r"^import org\.springframework\.(?:boot\.test\.context\.SpringBootTest"
                                r"|context\.annotation\.Import);\n", re.M)
# A container declared as a bean: @Bean and @ServiceConnection on one method, in either order.
CONTAINER_BEAN = re.compile(r"@Bean\b(?:\s*@\w+(?:\([^)]*\))?)*\s*@ServiceConnection\b"
                            r"|@ServiceConnection\b(?:\([^)]*\))?(?:\s*@\w+(?:\([^)]*\))?)*\s*@Bean\b")
OTEL_APPENDER = re.compile(r"<appender\b[^>]*OpenTelemetryAppender[^>]*?(?:/>|[^/]>.*?</appender>)", re.S)
OTEL_APPENDER_OPEN = re.compile(r"<appender\b[^>]*>\s*")
OTEL_APPENDER_BODY = re.compile(r"<appender\b[^>]*>(.*)</appender>", re.S)
CONDITIONAL_DEFAULTS = (
    (declares(r"spring-boot-starter-webflux"),
     "  reactor:\n    context-propagation: auto\n"),
    (declares(r"spring-boot-starter-kafka"),
     "  kafka:\n    listener:\n      observation-enabled: true\n    template:\n      observation-enabled: true\n"),
    (declares(r"spring-boot-starter-(?:amqp|rabbitmq)"),
     "  rabbitmq:\n    listener:\n      simple:\n        observation-enabled: true\n"
     "    template:\n      observation-enabled: true\n"),
)
OBSERVABILITY_IMPORT = "application-observability-defaults.yml"
YAML_KEY = re.compile(r"^( *)([\w.-]+):(?:[ \t]+(.*?))?[ \t]*$", re.M)
YAML_IMPORT_SCALAR = re.compile(r"""(?:(?P<quote>["'])(?P<quoted>[^"'\\]*)(?P=quote)|(?P<plain>[^\s"'\[\]{}|>&*!#][^#]*?))"""
                                r"""(?P<comment>[ \t]+#.*)?""")
YAML_IMPORT_LIST = re.compile(r"\[(?P<items>[^\[\]#]*[^\[\]#\s])\s*\](?P<comment>[ \t]+#.*)?")
PROPERTIES_IMPORT = re.compile(r"^(\s*spring\.config\.import\s*[=:][ \t]*)(\S.*)$", re.M)
SAFE_EXPORT_LEVELS = {"INFO", "WARN", "ERROR", "OFF"}
OTEL_THRESHOLD = re.compile(r"<filter\b[^>]*ThresholdFilter[^>]*>.*?<level>\s*(.*?)\s*</level>", re.S)
AUTODETECTION = re.compile(r"^\s*junit\.jupiter\.extensions\.autodetection\.enabled\s*[=:]\s*(\S*)", re.M)
# --parallel-tests: classes side by side, a class's methods in its own thread, in order. The rules that make Spring
# tests take turns read these from junit-platform.properties, so a build file that sets them is refused.
PARALLEL_TESTS = {"junit.jupiter.execution.parallel.enabled": "true",
                  "junit.jupiter.execution.parallel.mode.default": "same_thread",
                  "junit.jupiter.execution.parallel.mode.classes.default": "concurrent"}
PARALLEL_KEY = re.compile(r"junit\.jupiter\.execution\.parallel\.[\w.-]+")
EXPOSED_RISKS = {"*", "env", "configprops", "beans", "heapdump", "threaddump", "logfile", "loggers", "shutdown"}
COMPILER_PLUGIN = re.compile(r"<artifactId>\s*maven-compiler-plugin\s*</artifactId>")
HARNESS_PLUGINS = re.compile(r"<!-- harness:begin plugins -->.*?<!-- harness:end plugins -->", re.S)
# javac finds these on the classpath until a build lists annotationProcessorPaths, and then runs only those listed.
# shortcut: common processors only; add one here when a project's own processor stops running under the harness.
CLASSPATH_PROCESSORS = (("org.projectlombok", "lombok"), ("org.projectlombok", "lombok-mapstruct-binding"),
                        ("org.mapstruct", "mapstruct-processor"),
                        ("org.springframework.boot", "spring-boot-configuration-processor"),
                        ("org.hibernate.orm", "hibernate-jpamodelgen"), ("org.hibernate.orm", "hibernate-processor"))
NULLAWAY_OPTION = re.compile(r"-XepOpt:NullAway:(?:AnnotatedPackages=\S+?|OnlyNullMarked=true)(?=\s|<)")
EDITORCONFIG = re.compile(r"editorconfig-maven-plugin|org\.ec4j\.editorconfig")
CHECKSTYLE = re.compile(r"maven-checkstyle-plugin|id\s*\(?\s*[\"']checkstyle[\"']|^\s*checkstyle\s*$", re.M)
NULLABILITY_PLUGIN = re.compile(r"<artifactId>\s*nullability-maven-plugin\s*</artifactId>")
NULL_MARKED = re.compile(r"^\s*@(?:org\.jspecify\.annotations\.)?NullMarked\b", re.M)
# Hooks released before the lock file existed, by SHA-256 of their LF content: safe to replace on a rerun.
RELEASED = {
    ".claude/hooks/guard.sh": {"0eca37c90909f462612b1394097b51ee6fc9d3996b142bebd7e8ef6766f180e3",
                               "f47c311d55ed31b41cf3b3775ab6a6388a885b72a66cff05b3ae2b5cc836f597"},
    ".claude/hooks/verify-on-stop.sh": {"88ded00535a3c13dd5e1df5e8545c31fa1989b0c6cc37d21478fa87e96aa9448",
                                        "286d721ca822c4ee6c36e4535d4d0014d248764e8d11f42daa24623920290b4f"},
}


def digest(text: str) -> str:
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def java_fingerprint(text: str) -> str:
    """The original lock format ignores layout and import order."""
    lines = text.replace("\r\n", "\n").split("\n")
    imports = sorted(line.strip() for line in lines if line.strip().startswith("import "))
    body = "".join(line for line in lines if not line.strip().startswith("import "))
    return digest("\n".join(imports) + re.sub(r"\s+", "", body))


def fingerprint(relative: str, text: str) -> str:
    if not relative.endswith(".java"):
        return digest(text)

    def token(match: re.Match) -> str:
        value = match.group()
        if value.startswith("//"):
            value = re.sub(r"\n[ \t]*//", " ", value)
        elif value.startswith("/*"):
            value = re.sub(r"\n[ \t]*\*(?!/)", " ", value)
        else:
            return digest(value)
        # A formatter can also move a Javadoc tag like <p> to a line of its own.
        return digest(" ".join(re.findall(r"\w+|[^\w\s]", value)))

    return java_fingerprint(TEXT_OR_COMMENT.sub(token, text.replace("\r\n", "\n")))


def element_spans(pom: str) -> dict[tuple[str, ...], list[tuple[int, int]]]:
    """Map each element path, such as ('project', 'dependencies'), to the (start, end) offsets of its closing tags."""
    stack: list[str] = []
    spans: dict[tuple[str, ...], list[tuple[int, int]]] = {}
    for match in TAG.finditer(pom):
        closing, name, self_closing = match.group(1), match.group(2), match.group(3)
        if name is None or self_closing or name.startswith("?"):
            continue
        if closing:
            if stack and stack[-1] == name:
                spans.setdefault(tuple(stack), []).append((match.start(), match.end()))
                stack.pop()
        else:
            stack.append(name)
    return spans


def insert_before_close(pom: str, path: tuple[str, ...], fragment: str) -> str | None:
    closes = element_spans(pom).get(path)
    if not closes:
        return None
    start = closes[0][0]
    line_start = pom.rfind("\n", 0, start) + 1
    before = pom[line_start:start]
    if before.strip():
        # Written on one line, as <properties><java.version>25</java.version></properties>: the tag gets a new one.
        indent = before[:len(before) - len(before.lstrip())]
        return f"{pom[:start]}\n{fragment}{indent}{pom[start:]}"
    return pom[:line_start] + fragment + pom[line_start:]


def wrap(fragment: str, *tags: str, indent: str) -> str:
    opening = "".join(f"{indent}{'  ' * i}<{tag}>\n" for i, tag in enumerate(tags))
    closing = "".join(f"{indent}{'  ' * i}</{tag}>\n" for i, tag in reversed(list(enumerate(tags))))
    return opening + fragment + closing


def missing_items(fragment: str, pom: str) -> str:
    """Keep only the fragment's properties, dependencies and plugins that the pom doesn't declare yet."""
    kept = []
    for item in ITEM.finditer(fragment):
        block = item.group(0)
        artifact = re.search(r"<artifactId>([^<]+)</artifactId>", block)
        if artifact:
            present = re.search(rf"<artifactId>\s*{re.escape(artifact.group(1))}\s*</artifactId>", pom)
        else:
            present = re.search(rf"<{re.escape(item.group('property'))}>", pom)
        if not present:
            kept.append(block)
    if not kept:
        return ""
    begin, end = fragment.splitlines(keepends=True)[0], fragment.splitlines(keepends=True)[-1]
    return begin + "".join(kept) + end


TEAM_FORMATTERS = ((re.compile(r"<artifactId>\s*spring-javaformat-maven-plugin\s*</artifactId>"), "Spring Java Format",
                    "spring-javaformat:apply"),
                   (re.compile(r"<artifactId>\s*formatter-maven-plugin\s*</artifactId>"), "formatter-maven-plugin",
                    "formatter:format"),
                   (re.compile(r"<artifactId>\s*spotless-maven-plugin\s*</artifactId>"), "Spotless", "spotless:apply"))


def formatter(pom: str) -> tuple[str, str]:
    """The project's formatter and the goal that applies it, or two empty strings. A project on Spring Java Format or
    formatter-maven-plugin keeps it, since two formatters disagree on every file. Spotless that is only managed
    formats nothing."""
    pom = re.sub(r"<!--.*?-->", "", pom, flags=re.S)
    active = re.sub(r"<pluginManagement>.*?</pluginManagement>", "", pom, flags=re.S)
    return next(((name, goal) for pattern, name, goal in TEAM_FORMATTERS
                 if pattern.search(active if name == "Spotless" else pom)), ("", ""))


def nullaway_scope(nullaway: str) -> str:
    """The Error Prone option that says which code NullAway checks. NullAway takes exactly one of the two."""
    return "-XepOpt:NullAway:OnlyNullMarked=true" if nullaway == "marked" \
        else "-XepOpt:NullAway:AnnotatedPackages=${harness.base-package}"


def nullaway_mode(pom: str) -> str:
    """The mode a pom the harness already patched uses; 'marked' for a pom on nullability-maven-plugin, which sets
    OnlyNullMarked itself; 'all' otherwise."""
    option = NULLAWAY_OPTION.search("".join(HARNESS_PLUGINS.findall(pom)))
    if option:
        return "marked" if option.group(0).endswith("OnlyNullMarked=true") else "all"
    return "marked" if NULLABILITY_PLUGIN.search(re.sub(r"<!--.*?-->", "", pom, flags=re.S)) else "all"


def nullaway_checked(nullaway: str, base_package: str) -> str:
    """What AGENTS.md says NullAway checks."""
    return ("Code in a `@NullMarked` package (give each new package a `package-info.java` annotated "
            "`@org.jspecify.annotations.NullMarked`)") if nullaway == "marked" else f"Code under `{base_package}`"


GRADLE_BUILD_FILES = ("build.gradle.kts", "build.gradle")
DUAL_BUILD_LIMIT = ("The rule tests in shared src/test/java import ArchUnit. The installer adds it to only one "
                    "build, so the other build would fail to compile the tests.")
GRADLE_SCRIPT = "gradle/harness.gradle"
GRADLE_INCLUDE = re.compile(r"^\s*include(?:Build)?\b", re.M)
GRADLE_COMMENT = re.compile(r"/\*.*?\*/|(?<![:\"'])//[^\n]*|^\s*#[^\n]*", re.S | re.M)
GRADLE_ERROR_PRONE = re.compile(r"net\.ltgt\.errorprone|gradle-errorprone-plugin")
GRADLE_SPOTLESS = re.compile(r"com\.diffplug\.spotless|spotless-plugin-gradle")


def build_of(project: Path) -> tuple[str, Path]:
    """The project's build tool and build file."""
    pom = project / "pom.xml"
    gradle = next((project / name for name in GRADLE_BUILD_FILES if (project / name).exists()), None)
    if pom.exists() and gradle:
        sys.exit(f"ERROR: both pom.xml and {gradle.name}. {DUAL_BUILD_LIMIT} You can still run assess.py.")
    if pom.exists():
        return "maven", pom
    if gradle:
        return "gradle", gradle
    sys.exit("ERROR: no pom.xml, build.gradle or build.gradle.kts. The harness supports Maven and Gradle projects.")


def used_catalog_entries(catalog: str, build: str) -> str:
    """The version catalog's versions, and the libraries and plugins the build refers to (libs.x.y, libs.plugins.x,
    or through libs.bundles.x). An entry the build never refers to isn't on its classpath."""
    sections = dict(re.findall(r"^\s*\[(\w+)\]\s*$(.*?)(?=^\s*\[\w+\]\s*$|\Z)", catalog, re.M | re.S))

    def entries(section: str) -> list[tuple[str, str]]:
        return re.findall(r"^\s*([\w.-]+)\s*=(.*)$", sections.get(section, ""), re.M)

    def referenced(accessor: str) -> bool:
        return bool(re.search(re.escape(accessor) + r"(?![\w-]|\.(?!get\b)\w)", build))

    def accessor(prefix: str, alias: str) -> str:
        return prefix + re.sub(r"[-_.]", ".", alias)

    bundled = {name for alias, members in entries("bundles") if referenced(accessor("libs.bundles.", alias))
               for name in re.findall(r"[\"']([\w.-]+)[\"']", members)}
    used = [line for alias, line in entries("libraries")
            if alias in bundled or referenced(accessor("libs.", alias))]
    used += [line for alias, line in entries("plugins") if referenced(accessor("libs.plugins.", alias))]
    return sections.get("versions", "") + "\n" + "\n".join(used)


def gradle_declared(project: Path, build_file: Path) -> str:
    """The build file without comments, and what it uses from the version catalog: where the dependencies and
    plugins are declared."""
    build = GRADLE_COMMENT.sub("", build_file.read_text(encoding="utf-8"))
    catalog = project / "gradle" / "libs.versions.toml"
    if not catalog.exists():
        return build
    return build + "\n" + used_catalog_entries(GRADLE_COMMENT.sub("", catalog.read_text(encoding="utf-8")), build)


def gradle_formatter(declared: str, script: str = "") -> tuple[str, str]:
    """The project's formatter and the task that applies it, or two empty strings. The harness's own is in its script."""
    if "io.spring.javaformat" in declared or "spring-javaformat-gradle-plugin" in declared:
        return "Spring Java Format", "format"
    return ("Spotless", "spotlessApply") if GRADLE_SPOTLESS.search(declared + script) else ("", "")


def gradle_nullaway_mode(script: str) -> str:
    """The mode a harness script already written uses; 'all' for a project without one."""
    return "marked" if '"NullAway:OnlyNullMarked"' in script else "all"


def gradle_script(template: str, base_package: str, modules: bool, nullaway: str, observability: bool,
                  declared: str, build_file: str, add_formatter: bool = True) -> str:
    # A build with its own Spotless keeps it, as on Maven: loading the plugin twice fails at configuration time.
    own = gradle_formatter(declared)[0]
    wanted = {"spotless": not own and add_formatter, "own-spotless": own == "Spotless",
              "no-formatter": not own and not add_formatter, "modules": modules,
              "archunit": not ARCHUNIT.search(declared), "observability": observability,
              "datasource-observation": observability and bool(USES_JDBC.search(declared)),
              "nullaway": nullaway != "off"}
    option, value = (("NullAway:OnlyNullMarked", "true") if nullaway == "marked"
                     else ("NullAway:AnnotatedPackages", base_package))
    script = GRADLE_BLOCK.sub(lambda block: block.group(2) if wanted[block.group(1)] else "", template)
    return (script.replace("{{NULLAWAY_OPTION}}", option).replace("{{NULLAWAY_VALUE}}", value)
            .replace("{{BUILD_FILE}}", build_file))


def gradle_apply_line(build_file: Path) -> str:
    return (f'apply(from = "{GRADLE_SCRIPT}")' if build_file.suffix == ".kts" else f'apply from: "{GRADLE_SCRIPT}"')


def check_gradle_build(project: Path):
    """Stop on the builds the script can't join: more than one project."""
    settings = next((project / name for name in ("settings.gradle.kts", "settings.gradle") if (project / name).exists()),
                    None)
    if settings and GRADLE_INCLUDE.search(GRADLE_COMMENT.sub("", settings.read_text(encoding="utf-8"))):
        sys.exit(f"ERROR: {settings.name} includes other projects. The harness supports single-project Gradle builds "
                 "only.")


def own_error_prone(project: Path, build_file: Path, gradle: bool) -> str:
    """The text that runs the build's own Error Prone, outside the harness's blocks, or empty without one: in a
    Maven profile or a parent pom beside it too, and on Gradle a plugin the build applies."""
    if gradle:
        # A plugin declared with apply false is only put on the classpath, for other projects to apply.
        build = re.sub(r"^.*\bapply\s*\(?\s*false\b.*$", "", GRADLE_COMMENT.sub("", build_file.read_text(encoding="utf-8")),
                       flags=re.M)
        catalog = project / "gradle" / "libs.versions.toml"
        declared = build + ("\n" + used_catalog_entries(GRADLE_COMMENT.sub("", catalog.read_text(encoding="utf-8")), build)
                            if catalog.exists() else "")
        return declared if GRADLE_ERROR_PRONE.search(declared) else ""
    # The harness's blocks first: comments mark where they begin and end.
    own = "\n".join([re.sub(r"<!--.*?-->", "", HARNESS_PLUGINS.sub("", build_file.read_text(encoding="utf-8")), flags=re.S),
                     *with_parents(project)[1:]])
    return own if "-Xplugin:ErrorProne" in own else ""


def refuse_second_error_prone(gradle: bool, installed: bool):
    """Stop where the harness's NullAway would run beside the build's own Error Prone, asked for or installed
    before: javac fails with 'plug-in not found: ErrorProne' when a second argument names it, and Gradle on a second
    copy of the plugin."""
    where = "the build already applies" if gradle else "pom.xml already runs"
    ours = (f"the last install put the harness's Error Prone, with NullAway, in {GRADLE_SCRIPT if gradle else 'pom.xml'}"
            if installed else f"the harness brings its own with NullAway")
    fails = "two copies fail at configuration time" if gradle else "javac fails on two -Xplugin:ErrorProne arguments"
    way_out = ("Remove yours and rerun, or remove the harness's "
               + ("nullaway blocks from gradle/harness.gradle" if gradle else "maven-compiler-plugin from its plugins block")
               + " and rerun without --nullaway" if installed else
               "Rerun without --nullaway to keep yours, or remove yours and rerun")
    sys.exit(f"ERROR: {where} Error Prone of its own, and {ours}; {fails}. {way_out}, or merge "
             f"{ASSETS / ('gradle/harness.gradle' if gradle else 'pom/plugins.xml')} by hand.")


def harness_error_prone(project: Path, pom: str, gradle: bool) -> bool:
    """Whether an earlier install put the harness's Error Prone, with NullAway, in the build."""
    if gradle:
        return runs_nullaway(project, "", True)
    return any("-Xplugin:ErrorProne" in block.group(0) for block in HARNESS_PLUGINS.finditer(pom))


def gradle_value(text: str, patterns: tuple[str, ...], default: str) -> str:
    for pattern in patterns:
        if match := re.search(pattern, text):
            return match.group(1).strip()
    return default


def declared_part(pom: str) -> str:
    """What the build actually uses: managed versions and inactive profiles add nothing to the classpath."""
    return re.sub(r"<!--.*?-->|<dependencyManagement>.*?</dependencyManagement>|"
                  r"<pluginManagement>.*?</pluginManagement>|<profiles>.*?</profiles>", "", pom, flags=re.S)


RULES_DEPENDENCIES = re.compile(r" *<!-- harness:begin rules-dependencies -->.*?<!-- harness:end rules-dependencies -->\n?",
                               re.S)


EXCLUSIONS = re.compile(r"<exclusions>.*?</exclusions>", re.S)
# The Spring Modulith artifacts whose compile or runtime dependencies reach ArchUnit, from their POMs (2.0 to 2.2); the
# API, events and moments artifacts don't.
BRINGS_ARCHUNIT = re.compile(r"<artifactId>\s*spring-modulith-(?:core|runtime|actuator|observability-core|docs|test"
                             r"|starter-[\w-]+)\s*</artifactId>")


def runs_modulith(declared: str) -> bool:
    """Whether the application itself runs Spring Modulith, whose core needs ArchUnit at runtime. A direct test-scoped
    ArchUnit would win Maven's mediation and leave it out of the packaged jar, which then fails to start."""
    return any(re.search(r"<groupId>\s*org\.springframework\.modulith\s*</groupId>", dependency)
               and BRINGS_ARCHUNIT.search(EXCLUSIONS.sub("", dependency))
               and not re.search(r"<artifactId>\s*archunit\s*</artifactId>", dependency)
               and not re.search(r"<scope>\s*test\s*</scope>", dependency)
               for dependency in re.findall(r"<dependency>.*?</dependency>", declared, re.S))


def configures_compiler(pom: str) -> bool:
    """Whether the team's own compiler plugin stands where the harness's would go, also on a rerun that adds NullAway."""
    ours = any(COMPILER_PLUGIN.search(block) for block in HARNESS_PLUGINS.findall(pom))
    return not ours and bool(COMPILER_PLUGIN.search(declared_part(pom)))


def fails_on_warnings(pom: str) -> bool:
    """Whether a compiler warning fails the build, also in one profile. Other plugins have a failOnWarning too."""
    bare = re.sub(r"<!--.*?-->", "", pom, flags=re.S)
    return bool(re.search(r"-Werror\b|<maven\.compiler\.failOnWarning>\s*true\b", bare)) or any(
        COMPILER_PLUGIN.search(plugin) and re.search(r"<failOnWarning>\s*true\b", plugin)
        for plugin in re.findall(r"<plugin>.*?</plugin>", bare, re.S))


def with_warnings_off(plugins: str) -> str:
    return re.sub(r"-Xplugin:ErrorProne (?!-XepDisableAllWarnings )", "-Xplugin:ErrorProne -XepDisableAllWarnings ", plugins)


def compiler_plugin_managed(pom: str) -> str:
    """Move the project's maven-compiler-plugin from <build><plugins> to <pluginManagement>. The harness's plugin
    block appends its compiler arguments and processor paths to it there (combine.children="append"), so MapStruct
    or Lombok settings stay as they are."""
    found = plugin_span(pom, ("project", "build", "plugins", "plugin"))
    # plugin_span gives whole lines, and only the plugin may move.
    alone = found and re.fullmatch(r"\s*<plugin>.*</plugin>\s*", re.sub(r"<!--.*?-->", "", pom[slice(*found)], flags=re.S),
                                   re.S) and pom[slice(*found)].count("</plugin>") == 1
    if not alone or plugin_span(pom, ("project", "build", "pluginManagement", "plugins", "plugin")):
        sys.exit(f"ERROR: pom.xml configures maven-compiler-plugin where the script can't merge it. Merge its part "
                 f"of {ASSETS / 'pom' / 'plugins.xml'} by hand.")
    start, end = found
    block = "".join("  " + line if line.strip() else line for line in pom[start:end].splitlines(keepends=True))
    pom = pom[:start] + pom[end:]
    patched = insert_before_close(pom, ("project", "build", "pluginManagement", "plugins"), block)
    if patched is None:
        patched = insert_before_close(pom, ("project", "build", "pluginManagement"), wrap(block, "plugins", indent="      "))
    if patched is None:
        patched = insert_before_close(pom, ("project", "build"), wrap(block, "pluginManagement", "plugins", indent="    "))
    return patched


def plugin_span(pom: str, path: tuple[str, ...]) -> tuple[int, int] | None:
    """The whole lines of the maven-compiler-plugin element at this path, or None."""
    stack: list[tuple[str, int]] = []
    for match in TAG.finditer(pom):
        closing, name, self_closing = match.group(1), match.group(2), match.group(3)
        if name is None or self_closing or name.startswith("?"):
            continue
        if not closing:
            stack.append((name, match.start()))
        elif stack and stack[-1][0] == name:
            opened = stack.pop()[1]
            if (tuple(tag for tag, _ in stack) + (name,) == path
                    and COMPILER_PLUGIN.search(pom[opened:match.end()])):
                end = pom.find("\n", match.end())
                return pom.rfind("\n", 0, opened) + 1, len(pom) if end < 0 else end + 1
    return None


def classpath_processors(pom: str) -> str:
    """The <path> elements for the processors javac finds on the project's classpath, which the harness's
    annotationProcessorPaths would switch off; none when the project lists its own processors."""
    if "<annotationProcessorPaths" in re.sub(r"<!--.*?-->", "", pom, flags=re.S):
        return ""
    paths = []
    for group, artifact in CLASSPATH_PROCESSORS:
        for dependency in re.findall(r"<dependency>.*?</dependency>", declared_part(pom), re.S):
            if (re.search(rf"<groupId>\s*{re.escape(group)}\s*</groupId>", dependency)
                    and re.search(rf"<artifactId>\s*{re.escape(artifact)}\s*</artifactId>", dependency)
                    and not re.search(r"<scope>\s*test\s*</scope>", dependency)):
                version = re.search(r"<version>[^<]+</version>", dependency)
                paths.append(f"            <path>\n              <groupId>{group}</groupId>\n"
                             f"              <artifactId>{artifact}</artifactId>\n"
                             + (f"              {version.group(0)}\n" if version else "") + "            </path>\n")
                break
    return "".join(paths)


def patch_pom(pom: str, base_package: str, modules: bool, nullaway: str = "all", observability: bool = True,
              pins: dict[str, str] | None = None, add_formatter: bool = True, jspecify: bool = True) -> str:
    if runs_modulith(declared_part(pom)):
        # Spring Modulith brings ArchUnit to the tests too; an earlier release declared it here, at test scope.
        pom = RULES_DEPENDENCIES.sub("", pom)
    processors = classpath_processors(pom) if nullaway != "off" else ""
    if nullaway != "off" and configures_compiler(pom):
        pom = compiler_plugin_managed(pom)
    declared = declared_part(pom)
    # A rerun with another --nullaway switches the scope in place, in the harness's own plugins blocks only;
    # missing_items would skip the compiler plugin.
    pom = HARNESS_PLUGINS.sub(lambda block: NULLAWAY_OPTION.sub(lambda _: nullaway_scope(nullaway), block.group(0),
                                                                count=1), pom)

    if fails_on_warnings(pom):
        # The checks that fail the build stay on; Error Prone's warnings would fail it too.
        pom = HARNESS_PLUGINS.sub(lambda block: with_warnings_off(block.group(0)), pom)

    fragments = {name: (ASSETS / "pom" / f"{name}.xml").read_text(encoding="utf-8")
                 .replace("{{NULLAWAY_SCOPE}}", nullaway_scope(nullaway)).replace("{{BASE_PACKAGE}}", base_package)
                 for name in ("properties", "dependencies", "modules-dependencies", "managed-dependencies", "plugins",
                              "rules-dependencies", "observability-dependencies")}
    if fails_on_warnings(pom):
        fragments["plugins"] = with_warnings_off(fragments["plugins"])
    if not jspecify:
        fragments["properties"] = re.sub(r".*jspecify\.version.*\n", "", fragments["properties"])
    if not modules:
        fragments["properties"] = re.sub(r".*spring-modulith\.version.*\n", "", fragments["properties"])
    if nullaway == "off":
        fragments["plugins"] = re.sub(r" *<plugin>\n *<groupId>org\.apache\.maven\.plugins</groupId>\n"
                                      r" *<artifactId>maven-compiler-plugin</artifactId>.*?</plugin>\n", "",
                                      fragments["plugins"], flags=re.S)
        fragments["properties"] = re.sub(r".*(error-prone|nullaway)\.version.*\n", "", fragments["properties"])
    for name, version in (pins or {}).items():
        fragments["properties"] = re.sub(rf"(<{re.escape(name)}>)[^<]+(</{re.escape(name)}>)", rf"\g<1>{version}\g<2>",
                                         fragments["properties"])
    if processors:
        # Versions the project leaves to Spring Boot's dependency management (maven-compiler-plugin 3.12 or later).
        fragments["plugins"] = fragments["plugins"].replace(
            '<annotationProcessorPaths combine.children="append">\n',
            '<annotationProcessorPathsUseDepMgmt>true</annotationProcessorPathsUseDepMgmt>\n'
            '          <annotationProcessorPaths combine.children="append">\n' + processors, 1)
    if formatter(pom)[0] != "Spotless" and (formatter(pom)[0] or not add_formatter):
        fragments["plugins"] = re.sub(r" *<plugin>\n *<groupId>com\.diffplug\.spotless</groupId>.*?</plugin>\n", "",
                                      fragments["plugins"], flags=re.S)
        fragments["properties"] = re.sub(r".*(spotless|palantir-java-format)\.version.*\n", "", fragments["properties"])
    dependencies = missing_items(fragments["dependencies"], declared) if jspecify else ""
    if modules:
        dependencies += missing_items(fragments["modules-dependencies"], declared)
    if observability:
        wanted = fragments["observability-dependencies"]
        if not USES_JDBC.search(declared):
            wanted = re.sub(r" *<dependency>\n *<groupId>net\.ttddyy\.observation.*?</dependency>\n", "", wanted, flags=re.S)
            fragments["properties"] = re.sub(r".*datasource-micrometer\.version.*\n", "", fragments["properties"])
        dependencies += missing_items(wanted, declared)
    else:
        fragments["properties"] = re.sub(r".*(datasource-micrometer|opentelemetry-logback-appender)\.version.*\n", "",
                                         fragments["properties"])
    properties = missing_items(fragments["properties"], pom)
    if not ARCHUNIT.search(EXCLUSIONS.sub("", declared)) and not runs_modulith(declared):
        dependencies += fragments["rules-dependencies"]
    managed = missing_items(fragments["managed-dependencies"], pom) if modules else ""
    plugins = missing_items(fragments["plugins"], declared)

    if properties:
        patched = insert_before_close(pom, ("project", "properties"), properties)
        pom = patched or insert_before_close(pom, ("project",), wrap(properties, "properties", indent="  "))
    if dependencies:
        patched = insert_before_close(pom, ("project", "dependencies"), dependencies)
        pom = patched or insert_before_close(pom, ("project",), wrap(dependencies, "dependencies", indent="  "))
    if managed:
        patched = insert_before_close(pom, ("project", "dependencyManagement", "dependencies"), managed)
        if patched is None:
            patched = insert_before_close(pom, ("project",), wrap(managed, "dependencyManagement", "dependencies", indent="  "))
        pom = patched
    if plugins:
        patched = insert_before_close(pom, ("project", "build", "plugins"), plugins)
        if patched is None:
            patched = insert_before_close(pom, ("project", "build"), wrap(plugins, "plugins", indent="    "))
        if patched is None:
            patched = insert_before_close(pom, ("project",), wrap(plugins, "build", "plugins", indent="  "))
        pom = patched
    return pom


VERSIONED = (("properties", re.compile(r"(<(?P<name>[\w.-]+\.version)>)(?P<version>[^<$]+)(</(?P=name)>)")),
             ("rules-dependencies", re.compile(r"(<artifactId>(?P<name>[^<]+)</artifactId>\s*<version>)(?P<version>[^<$]+)"
                                               r"(</version>)")))


def boot_version_of(declared: str, gradle: bool) -> str:
    """The Spring Boot version the build declares, or "" when it can't be read from it. A parent or BOM that isn't
    Spring Boot's says nothing about Boot's version."""
    if gradle:
        version = gradle_value(declared, (r"org\.springframework\.boot[\"')]*\s+version\s*\(?\s*[\"']([^\"']+)",
                                          r"id\s*=\s*\"org\.springframework\.boot\"\s*,\s*version\s*=\s*\"([^\"]+)\""), "")
        if not version and (ref := re.search(r"id\s*=\s*\"org\.springframework\.boot\"\s*,\s*version\.ref\s*=\s*"
                                             r"\"([\w.-]+)\"", declared)):
            version = gradle_value(declared, (rf"(?m)^\s*{re.escape(ref[1])}\s*=\s*\"([^\"]+)\"",), "")
        version = version or gradle_value(declared, (r"(?m)^\s*spring-?[bB]oot\s*=\s*\"([^\"]+)\"",), "")
        return "" if "$" in version else version
    pom = re.sub(r"<!--.*?-->", "", declared, flags=re.S)
    blocks = re.findall(r"<parent>(.*?)</parent>", pom, re.S) + re.findall(
        r"<dependency>((?:(?!</dependency>).)*?<artifactId>spring-boot-dependencies</artifactId>.*?)</dependency>",
        pom, re.S)
    version = next((pom_value(block, r"<version>([^<]+)</version>", "") for block in blocks
                    if "<groupId>org.springframework.boot</groupId>" in block), "")
    if prop := re.fullmatch(r"\$\{([\w.-]+)\}", version):
        version = pom_value(pom, rf"<{re.escape(prop[1])}>([^<$]+)</{re.escape(prop[1])}>", "")
    return "" if "$" in version else version


def modulith_pin(poms: str) -> str:
    """The Spring Modulith version these poms import where the harness can't raise it, or "". It raises the property
    spring-modulith.version; on Gradle its own newer test platform wins."""
    poms = re.sub(r"<!--.*?-->", "", poms, flags=re.S)
    managed = next((block for block in re.findall(r"<dependency>(.*?)</dependency>", poms, re.S)
                    if "<artifactId>spring-modulith-bom</artifactId>" in block), "")
    version = pom_value(managed, r"<version>([^<]+)</version>", "").strip()
    if prop := re.fullmatch(r"\$\{([\w.-]+)\}", version):
        version = "" if prop[1] == "spring-modulith.version" else pom_value(
            poms, rf"<{re.escape(prop[1])}>([^<$]+)</{re.escape(prop[1])}>", "")
    return "" if "$" in version else version


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(number) for number in re.findall(r"\d+", version.split("-")[0]))


def raised_versions(pom: str, pins: dict[str, str] | None = None) -> tuple[str, list[str]]:
    """Raise the versions the harness pinned in its own pom blocks to this release's, and name each one it raised.
    A version the team raised past the harness's is kept. pins replace the shipped versions they name."""
    notes = []
    for block, pattern in VERSIONED:
        shipped = {match["name"]: match["version"]
                   for match in pattern.finditer((ASSETS / "pom" / f"{block}.xml").read_text(encoding="utf-8"))}
        shipped.update({name: version for name, version in (pins or {}).items() if name in shipped})

        def raise_one(match: re.Match) -> str:
            wanted = shipped.get(match["name"])
            if not wanted or not version_key(match["version"]) or version_key(match["version"]) >= version_key(wanted):
                return match.group(0)
            notes.append(f"{match['name']} {match['version']} -> {wanted}")
            return match.group(1) + wanted + match.group(4)

        pom = re.sub(rf"<!-- harness:begin {block} -->.*?<!-- harness:end {block} -->",
                     lambda found: pattern.sub(raise_one, found.group(0)), pom, flags=re.S)
    return pom, notes


def merge_settings(current: dict, wanted: dict, scripts: tuple[str, ...] = HOOKS) -> dict:
    """Add the harness's permissions, marketplace and plugin to existing settings, and replace its hooks (the ones that
    run one of the scripts) with the template's, in place. The team's own entries stay as they are."""
    owned = re.compile(rf"(?<![\w.-])(?:{'|'.join(map(re.escape, scripts))})(?![\w.-])")

    def owned_hook(hook: dict) -> bool:
        return bool(owned.search(str(hook.get("command", ""))))

    merged = json.loads(json.dumps(current))
    for kind, rules in wanted.get("permissions", {}).items():
        present = merged.setdefault("permissions", {}).setdefault(kind, [])
        present.extend(rule for rule in rules if rule not in present)
    hooks = merged.setdefault("hooks", {})
    for event in list(hooks) + [event for event in wanted.get("hooks", {}) if event not in hooks]:
        groups = hooks.get(event, [])
        first_owned = next((i for i, group in enumerate(groups)
                            if any(owned_hook(hook) for hook in group.get("hooks", []))), len(groups))
        kept = []
        for group in groups:
            own = [hook for hook in group.get("hooks", []) if not owned_hook(hook)]
            if len(own) == len(group.get("hooks", [])):
                kept.append(group)
            elif own:
                kept.append({**group, "hooks": own})
        # Every group before the first harness one is the team's and kept whole, so the harness's go back there.
        kept[first_owned:first_owned] = wanted.get("hooks", {}).get(event, [])
        if kept:
            hooks[event] = kept
        else:
            hooks.pop(event, None)
    for name, entry in wanted.get("extraKnownMarketplaces", {}).items():
        present = merged.setdefault("extraKnownMarketplaces", {}).setdefault(name, {})
        for field, value in entry.items():
            present.setdefault(field, value)
    for name, value in wanted.get("enabledPlugins", {}).items():
        merged.setdefault("enabledPlugins", {}).setdefault(name, value)
    return merged


def repository_root(project: Path) -> Path:
    result = subprocess.run(["git", "-C", str(project), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    root = Path(result.stdout.strip()).resolve() if result.returncode == 0 and result.stdout.strip() else project
    return root if project.is_relative_to(root) else project


# @Modulith is Spring Modulith's @SpringBootApplication. A line that has a * or / before it is a comment.
APPLICATION = re.compile(r"(?m)^[^*/\n]*@(?:[\w.]+\.)?(?:SpringBootApplication|Modulith)\b")


def find_application(project: Path) -> tuple[str, str]:
    for source in sorted((project / "src" / "main" / "java").rglob("*.java")):
        text = source.read_text(encoding="utf-8", errors="replace")
        if APPLICATION.search(text):
            package = re.search(r"^\s*package\s+([\w.]+)\s*;", text, re.M)
            if package:
                return package.group(1), source.stem
    return "", ""


MODULE_DECLARED = re.compile(r"@(?:[\w.]+\.)?(?:ApplicationModule|ApplicationModuleTest|NamedInterface|Modulith|Modulithic)\b"
                             r"|\bApplicationModules\s*\.\s*of\b|\borg\.jmolecules\.ddd\.annotation\.Module\b")
# The event log and its starters say nothing about modules, and the harness adds the bom and starter-test itself.
MODULITH_ARTIFACT = re.compile(r"\bspring-modulith-(?:starter-core|starter-insight|core|api|apt|docs|actuator|observability|runtime)\b")


def declares_modules(project: Path) -> bool:
    """Whether the project says that it has modules. Package names say nothing: they can be layers."""
    tool, build_file = build_of(project)
    build = (gradle_declared(project, build_file) if tool == "gradle"
             else "\n".join(declared_part(pom) for pom in with_parents(project)))
    return bool(MODULITH_ARTIFACT.search(build)) or any(
        MODULE_DECLARED.search(TEXT_OR_COMMENT.sub(" ", source.read_text(encoding="utf-8", errors="replace")))
        for source in (project / "src").rglob("*") if source.suffix in (".java", ".kt") and source.is_file())


NAMED_LIST = re.compile(r"\bList<String>\s+(NOT_)?MODULES\s*=\s*List\s*\.\s*of\s*\(([^)]*)\)")


def named_modules(test: Path) -> tuple[list[str], list[str]]:
    """The packages an installed ModuleBoundariesTests names as modules, and those beside them that aren't."""
    text = test.read_text(encoding="utf-8", errors="replace") if test.is_file() else ""
    lists = {bool(found[1]): re.findall(r'"([\w.]+)"', found[2]) for found in NAMED_LIST.finditer(text)}
    if "NOT_MODULES" in text and len(lists) < 2:
        sys.exit(f"ERROR: can't read which packages {test.as_posix()} checks. Write both lists as "
                 'List.of("orders", "modules.billing").')
    return lists.get(False, []), lists.get(True, [])


def packages_beside(sources: Path, names: list[str]) -> list[str]:
    """The packages next to these that aren't named: shared code, layers, or one that only groups modules."""
    def packages(parent: str) -> list[str]:
        folder = sources / Path(*parent.split(".")) if parent else sources
        return [f"{parent}.{child.name}" if parent else child.name for child in sorted(folder.iterdir())
                if child.is_dir() and any(child.rglob("*.java"))] if folder.is_dir() else []
    unknown = [name for name in names if name not in packages(name.rpartition(".")[0])]
    if unknown:
        sys.exit(f"ERROR: no package {', '.join(unknown)} with classes under {sources.as_posix()}. It has "
                 f"{', '.join(packages('')) or 'none'}. assess.py --packages . lists them with what is inside.")
    return [name for parent in dict.fromkeys(name.rpartition(".")[0] for name in names)
            for name in packages(parent) if name not in names]


def module_list(text: str) -> list[str]:
    names = [name.strip() for name in text.split(",")]
    if not all(re.fullmatch(r"[a-zA-Z_]\w*(\.[a-zA-Z_]\w*)*", name) for name in names):
        raise argparse.ArgumentTypeError(f"{text} is no list of packages, such as orders,modules.billing")
    return list(dict.fromkeys(names))


def checks_modules(project: Path, base_package: str) -> bool:
    """Whether an install without a choice of its own checks module boundaries. The test is there without a lock where git
    ignores the lock."""
    return ((project / "src/test/java" / Path(*base_package.split(".")) / "ModuleBoundariesTests.java").is_file()
            or declares_modules(project))


def maven_model(pom: Path) -> ElementTree.Element | None:
    try:
        return ElementTree.parse(pom).getroot() if pom.is_file() else None
    except ElementTree.ParseError:
        return None


def child_text(element: ElementTree.Element, path: str, default: str = "") -> str:
    return (element.findtext("/".join(f"{{*}}{name}" for name in path.split("/"))) or default).strip()


def coordinates(model: ElementTree.Element) -> tuple[str, str, str]:
    """Group, artifact and version; a module can leave the first and last to its parent."""
    return (child_text(model, "groupId") or child_text(model, "parent/groupId"), child_text(model, "artifactId"),
            child_text(model, "version") or child_text(model, "parent/version"))


def modules_of(model: ElementTree.Element | None) -> list[str]:
    return [] if model is None else sorted(module.text.strip() for module in model.iterfind("{*}modules/{*}module")
                                           if module.text)


def no_application(project: Path) -> str:
    """Why a project without an application can't take the harness, and which of its modules can."""
    modules = modules_of(maven_model(project / "pom.xml"))
    if not modules:
        return "ERROR: no @SpringBootApplication or @Modulith class under src/main/java."
    able = [module for module in modules if find_application(project / module)[0]]
    unable = [module for module in modules if module not in able]
    if not able:
        return f"ERROR: this pom only groups modules. None of them has an application: {', '.join(unable)}."
    return (f"ERROR: this pom only groups modules. Run it on one that has an application: {', '.join(able)}."
            + (f" {', '.join(unable)} {'has' if len(unable) == 1 else 'have'} none, so the harness doesn't check "
               f"{'it' if len(unable) == 1 else 'them'}." if unable else ""))


def with_parents(project: Path) -> list[str]:
    """The project's pom and the parent poms Maven finds beside it, nearest first, without comments and profiles. Maven
    takes a parent from the repository, which isn't read here, when the pom at that place is another one."""
    texts, seen, path, wanted = [], set(), project / "pom.xml", None
    while path.is_file() and path.resolve() not in seen:
        seen.add(path.resolve())
        model = maven_model(path)
        if wanted and (model is None or coordinates(model) != wanted):
            break
        texts.append(re.sub(r"<!--.*?-->|<profiles>.*?</profiles>", "", path.read_text(encoding="utf-8", errors="replace"),
                            flags=re.S))
        parent = None if model is None else model.find("{*}parent")
        relative = "" if parent is None else (parent.findtext("{*}relativePath", "../pom.xml") or "").strip()
        if not relative:
            break
        wanted = coordinates(parent)
        path = path.parent / relative
        path = path / "pom.xml" if path.is_dir() else path
    return texts


def maven_boot_version(project: Path) -> str:
    return boot_version_of("\n".join(with_parents(project)), False)


def maven_java_target(project: Path) -> str:
    return next(filter(None, (java_target(pom, False) for pom in with_parents(project))), "")


def skips_tests(project: Path) -> str:
    """The property that keeps every test from running, or ""."""
    properties = "".join(re.findall(r"<properties>.*?</properties>", "\n".join(with_parents(project)), re.S))
    return next((name for name in ("skipTests", "maven.test.skip")
                 if pom_value(properties, rf"<{re.escape(name)}>([^<]*)<", "") == "true"), "")


def modules_needed(project: Path) -> list[str]:
    """The modules beside this one that it depends on, by the parent pom in the folder above."""
    model = maven_model(project / "pom.xml")
    if model is None:
        return []
    beside = [maven_model(project.parent / name / "pom.xml") for name in modules_of(maven_model(project.parent / "pom.xml"))
              if name != project.name]
    known = {coordinates(module)[:2] for module in beside if module is not None}
    own = coordinates(model)[0]
    return sorted({child_text(needed, "artifactId") for needed in model.iterfind("{*}dependencies/{*}dependency")
                   if (re.sub(r"^\$\{(project\.)?(parent\.)?groupId\}$", own, child_text(needed, "groupId")),
                       child_text(needed, "artifactId")) in known})


def pom_value(pom: str, pattern: str, default: str) -> str:
    match = re.search(pattern, pom, re.S)
    return match.group(1).strip() if match else default


# Error Prone needs JDK 21.0.8 or later, whatever release the sources target.
BUILD_JDK = 25
MIN_ERROR_PRONE_JDK = 21


def local_jdk() -> tuple[int, ...] | None:
    """The JDK a build started here compiles on, found as the Maven and Gradle wrappers find it: JAVA_HOME, else java on
    the PATH. None when there is none to ask."""
    home = os.environ.get("JAVA_HOME")
    if home and (Path(home) / "release").is_file():
        text = (Path(home) / "release").read_text(encoding="utf-8", errors="replace")
    elif java := shutil.which("java"):
        try:
            text = subprocess.run([java, "-version"], capture_output=True, text=True, timeout=60).stderr
        except (OSError, subprocess.SubprocessError):
            return None
    else:
        return None
    found = re.search(r'(?:JAVA_VERSION=|version )"(\d+(?:\.\d+)*)', text)
    return tuple(int(part) for part in found.group(1).split(".")) if found else None


# The files a JDK manager reads the team's JDK from, each with the pattern of its java entry.
JDK_FILES = ((".sdkmanrc", r"^\s*java\s*=\s*([^\s#]+)"),
             ("mise.toml", r'^\s*java\s*=\s*(?:\{[^}]*?version\s*=\s*)?"([^"]+)"'),
             (".mise.toml", r'^\s*java\s*=\s*(?:\{[^}]*?version\s*=\s*)?"([^"]+)"'),
             (".tool-versions", r"^\s*java\s+(\S+)"),
             (".java-version", r"^\s*(\S+)"))


def committed_jdk(project: Path) -> tuple[str, str, tuple[int, ...]] | None:
    """The JDK the repository asks SDKMAN, mise, asdf or jenv for: the file, its entry, and the version in it. The
    project's folder first, then the repository root; None when no file names a version."""
    for folder in dict.fromkeys((project, repository_root(project))):
        for name, pattern in JDK_FILES:
            path = folder / name
            entry = re.search(pattern, path.read_text(encoding="utf-8", errors="replace"), re.M) \
                if path.is_file() else None
            # A number glued to letters is part of a name, such as the 64 of temurin64-21.0.8.
            version = re.search(r"(?<![A-Za-z\d.])(\d+(?:\.\d+)*)", entry.group(1)) if entry else None
            if version:
                return name, entry.group(1), tuple(int(part) for part in version.group(1).split("."))
    return None


def java_target(declared: str, gradle: bool) -> str:
    """The Java release the build itself sets; empty when it sets none, such as one taken from Spring Boot's parent."""
    if gradle:
        target = gradle_value(declared, (r"JavaLanguageVersion\.of\(\s*(\d+)\s*\)",
                                         r"sourceCompatibility\s*=\s*(?:JavaVersion\.VERSION_)?[\"']?(\d+)"), "")
        return target if target.isdigit() else ""
    bare = re.sub(r"<!--.*?-->", "", declared, flags=re.S)
    return next((value for value in (pom_value(bare, rf"<{name}>([^<]+)</{name}>", "")
                                     for name in ("java.version", "maven.compiler.release", "release"))
                 if value.isdigit()), "")


def last_install_options(project: Path) -> dict:
    """The options the last install recorded in the lock for this project."""
    root = repository_root(project)
    lock = root / LOCK
    folder = project.relative_to(root).as_posix() if root != project else ""
    try:
        recorded = json.loads(lock.read_text(encoding="utf-8")) if lock.exists() else {}
    except json.JSONDecodeError:
        return {}
    return recorded.get(f"options:{folder}" if folder else "options", {})


def nullaway_stays_out(project: Path, last: dict) -> str:
    """Why a plain install leaves NullAway out of this build, or empty when it goes in. Error Prone compiles only on JDK
    21.0.8 or later: out on a build that targets an older Java; and on one with no target of its own, out where the
    repository's SDKMAN, mise, asdf or jenv file asks for an older JDK, or else where the last install left it out, so
    one developer's newer JDK doesn't change the team's build, or else where this machine's JDK is older. A build that
    already runs NullAway keeps it."""
    tool, build_file = build_of(project)
    gradle = tool == "gradle"
    if gradle:
        script = project / GRADLE_SCRIPT
        if script.exists() and "NullAway" in script.read_text(encoding="utf-8"):
            return ""
        declared = gradle_declared(project, build_file)
    else:
        declared = build_file.read_text(encoding="utf-8")
        if NULLAWAY_OPTION.search(declared):
            return ""
    target = java_target(declared, True) if gradle else maven_java_target(project)
    if target:
        return f"the build targets Java {target}" if int(target) < MIN_ERROR_PRONE_JDK else ""
    if committed := committed_jdk(project):
        name, entry, version = committed
        # A major alone, such as temurin-21, installs that major's latest release.
        return (f"{name} asks for JDK {entry}" if (version if len(version) > 1 else (version[0], 99))
                < (MIN_ERROR_PRONE_JDK, 0, 8) else "")
    if last.get("nullaway") is False:
        return "the last install left it out, and the build sets no Java target of its own"
    jdk = local_jdk()
    return f"the build runs on JDK {'.'.join(map(str, jdk))}" if jdk and jdk < (MIN_ERROR_PRONE_JDK, 0, 8) else ""


def runs_nullaway(project: Path, declared: str, gradle: bool) -> bool:
    """Whether the build already runs NullAway, the harness's or the team's own."""
    script = project / GRADLE_SCRIPT
    return ("NullAway" in script.read_text(encoding="utf-8") if script.exists() else False) if gradle \
        else bool(NULLAWAY_OPTION.search(declared))


def build_jdk(release: str) -> str:
    """The JDK CI builds on: the source release, raised to one Error Prone runs on."""
    return release if release.isdigit() and int(release) > BUILD_JDK else str(BUILD_JDK)


# A push trigger alone (often main only) checks code after it merges; pull_request_target builds the base branch.
CI_TRIGGER = re.compile(r"^\s*(?:on\s*:.*\b(?:pull_request|merge_group)\b(?!_)|(?:pull_request|merge_group)\s*:)", re.M)
# shortcut: a # inside a quoted string also starts a comment here; parse the YAML if that ever misleads.
YAML_COMMENT = re.compile(r"(?:^|\s)#.*$", re.M)
GATE_COMMAND = {False: re.compile(r"\bmvnw?\b.*\s(?:verify|install|deploy)(?![\w:.=-])"),
                True: re.compile(r"\bgradlew?\b.*\b(?:build|check)\b")}
SKIPS_GATES = re.compile(r"-DskipTests\b|-Dmaven\.test\.skip|-Dspotless\.check\.skip|-x\s*:?(?:test|check)\b|"
                         r"--exclude-task\s*:?(?:test|check)\b")


# The whole command, since a flag this doesn't know, a cd before it or a || after it can leave tests out.
QUIET_FLAGS = (r"(?:\s+(?:clean|-B|--batch-mode|-ntp|--no-transfer-progress|-q|--quiet|-U|--update-snapshots|-e|--errors|"
               r"-V|--show-version))*")
TEST_COMMAND = re.compile(rf"[\s-]*(?:run\s*:\s*)?(?:\./)?mvnw?{QUIET_FLAGS}\s+test{QUIET_FLAGS}\s*")
# On a step, its job or the workflow: a pull request may not run the command (a job that needs a skipped one is skipped
# too), may pass when it fails, or runs it somewhere else.
MAY_NOT_COUNT = re.compile(r"[\s-]*(?:if|needs|continue-on-error|working-directory|defaults)\s*:")
# Flags the command doesn't show.
FLAGS_ELSEWHERE = re.compile(r"\bMAVEN_(?:ARGS|CONFIG)\b|"
                             r"\b(?:MAVEN_OPTS|JAVA_TOOL_OPTIONS|JDK_JAVA_OPTIONS|_JAVA_OPTIONS)\b.*-D")
# A command's flags on the lines under it, after a backslash or in a folded block.
MORE_FLAGS = re.compile(r"[ \t]*\\?\n[ \t]+(?=--?[A-Za-z])")


def always_runs(lines: list[str], at: int) -> bool:
    """Whether the command on this line is all a step runs, and nothing on the step, its job or the workflow may skip it,
    forgive it or move it. Reads the YAML by its indentation: a list item's keys start after its dash."""
    def column(line: str) -> int:
        return len(line) - len(line.lstrip(" -"))

    def parent(of: int) -> int | None:
        return next((i for i in range(of - 1, -1, -1) if column(lines[i]) < column(lines[of])), None)

    def starts_item(i: int, level: int) -> bool:
        return column(lines[i]) == level and lines[i].lstrip().startswith("- ")

    if not re.match(r"[\s-]*run\s*:", lines[at]):
        command, at = at, parent(at)
        if at is None or not re.match(r"[\s-]*run\s*:", lines[at]):
            return False
        # Another command in the block can change the folder, set the flags or hide a failure.
        if command != at + 1 or command + 1 < len(lines) and column(lines[command + 1]) > column(lines[at]):
            return False
    while at is not None:
        level, first, last = column(lines[at]), at, at + 1
        while not starts_item(first, level) and first > 0 and column(lines[first - 1]) >= level:
            first -= 1
        while last < len(lines) and column(lines[last]) >= level and not starts_item(last, level):
            last += 1
        if any(column(line) == level and MAY_NOT_COUNT.match(line) for line in lines[first:last]):
            return False
        at = parent(first)
    return True


def runs_gates(workflow: str, gradle: bool, folder: str, tests_are_enough: bool = False) -> bool:
    """Whether a workflow runs the gates on every pull request: a pull_request or merge_group trigger, the build
    through verify (Maven) or build or check (Gradle) without a flag that skips tests or checks, and the project's
    folder named, all outside comments. With tests_are_enough, a step that always runs mvn test on the whole suite
    counts too, for a project at the repository's root."""
    workflow = MORE_FLAGS.sub(" ", YAML_COMMENT.sub("", workflow))
    lines = [line for line in workflow.splitlines() if line.strip()]
    tests_are_enough = tests_are_enough and not folder and not FLAGS_ELSEWHERE.search(workflow)
    return (bool(CI_TRIGGER.search(workflow)) and (not folder or folder in workflow)
            and any(GATE_COMMAND[gradle].search(line) and not SKIPS_GATES.search(line)
                    or tests_are_enough and TEST_COMMAND.fullmatch(line) and always_runs(lines, at)
                    for at, line in enumerate(lines)))


# Maven's phases up to test. A check bound to a later one runs in verify and not in test.
PHASES_THROUGH_TEST = {"none", "validate", "initialize", "generate-sources", "process-sources", "generate-resources",
                       "process-resources", "compile", "process-classes", "generate-test-sources",
                       "process-test-sources", "generate-test-resources", "process-test-resources", "test-compile",
                       "process-test-classes", "test"}
# Goals that say in the plugin, not in the pom, that they run by then, and repackage, which checks nothing.
GOALS_THROUGH_TEST = {"build-info", "compile", "enforce", "prepare-agent", "repackage", "resources", "revision",
                      "testCompile", "testResources"}
# Spring Boot's parent gives these executions after test as soon as a pom names the plugin.
LATER_IN_BOOTS_PARENT = {"maven-failsafe-plugin", "maven-shade-plugin"}


def ends_at_test(pom: str) -> bool:
    """Whether verify checks nothing that test doesn't, as far as this pom shows. What it can't show counts as a
    check: another parent, modules, a phase in a property, a goal it doesn't know. Profiles count as if active."""
    try:
        project = ElementTree.fromstring(pom.strip().encode("utf-8"))
    except ElementTree.ParseError:
        return False
    for element in project.iter():
        element.tag = str(element.tag).rpartition("}")[2]
    if (project.findtext("parent/artifactId", "spring-boot-starter-parent").strip() != "spring-boot-starter-parent"
            or project.find(".//modules") is not None):
        return False
    for plugin in (plugin for build in project.iter("build") for plugin in build.iter("plugin")):
        if (plugin.findtext("artifactId", "").strip() in LATER_IN_BOOTS_PARENT
                or plugin.findtext("extensions", "false").strip() != "false"):
            return False
        for execution in plugin.iter("execution"):
            phase = execution.findtext("phase", "").strip()
            goals = {(goal.text or "").strip() for goal in execution.iter("goal")}
            if not (phase in PHASES_THROUGH_TEST if phase else goals <= GOALS_THROUGH_TEST):
                return False
    return True


def old_jdks(workflow: str) -> list[str]:
    """The Java versions below 21 that a workflow sets up, from java-version or a java matrix."""
    values = re.findall(r"^\s*(?:java-version|java)\s*:\s*(.+)$", workflow, re.M)
    majors = re.findall(r"(?<![\d.])(\d+)(?:\.\d+)*", re.sub(r"\$\{\{.*?\}\}", "", " ".join(values)))
    return sorted({major for major in majors if int(major) < 21}, key=int)


def collapse_installed(attributes: str, current: set[str], locked: set[str], folder: str) -> str:
    """.gitattributes with the harness's own test files in this folder marked as generated, which GitHub collapses in a
    pull request: thousands of lines nobody wrote there hide the few to review. A file the team edited stays open.
    Only lines naming a file the harness wrote change, and the rest keep their place."""
    def marks(keys: set[str]) -> list[str]:
        return [(f'"{key}"' if " " in key else key) + " linguist-generated" for key in sorted(keys)
                if key.startswith(folder) and key.endswith(".java")]
    stale = marks(locked - current)
    kept = [line for line in attributes.splitlines() if line not in stale]
    return "".join(line + "\n" for line in kept + [mark for mark in marks(current) if mark not in kept])


class Changes:
    def __init__(self, project: Path, root: Path, dry_run: bool):
        self.project, self.root, self.dry_run, self.lines = project, root, dry_run, []
        self.asked = set()  # Files of a part this run's flags name: added again even when the team deleted them.
        lock = root / LOCK
        try:
            self.lock = json.loads(lock.read_text(encoding="utf-8")) if lock.exists() else {}
        except json.JSONDecodeError:
            self.lock = {}
        self.locked = dict(self.lock)
        self.current = set()  # The keys of files that now read as the harness ships them, so not the ones a team edited.

    def left_out(self, relative: str) -> bool:
        """Whether the team deleted this file of the harness and this run doesn't ask for it."""
        key = Path(os.path.relpath(self.project / relative, self.root)).as_posix()
        return not (self.project / relative).exists() and key in self.lock and key not in self.asked

    def matches_lock(self, key: str, content: str, printed: str) -> bool:
        locked = self.lock.get(key)
        return locked in (printed, digest(content)) or key.endswith(".java") and locked == java_fingerprint(content)

    def verdict(self, relative: str, text: str, source: Path) -> tuple[str, str]:
        """What owning this file does: added, up to date or updated; or, with the reason, left out or kept."""
        target = self.project / relative
        key = Path(os.path.relpath(target, self.root)).as_posix()
        if self.left_out(relative):
            return "left out", f"deleted since the harness wrote it, so left out; remove its line in {LOCK} to get it back"
        if not target.exists():
            return "added", ""
        content = target.read_text(encoding="utf-8")
        printed = fingerprint(relative, content)
        # A copy from before a rule asked for its level doesn't name the rule.
        named = re.compile(r'"(\w+Tests\.\w+|LogLeakCheck\.[\w-]+)"')
        unread = sorted(set(named.findall(text)) - set(named.findall(content)))
        older = ("; the rule tests don't compile until then"
                 if relative.endswith("RuleChoices.java") and "ArchRule chosen(" not in content else
                 f"; until then harness-rules.properties doesn't reach "
                 f"{', '.join(unread) if len(unread) < 4 else 'its rules'}" if unread else "")
        if printed == fingerprint(relative, text):
            return "up to date", ""
        if self.matches_lock(key, content, printed) or digest(content) in RELEASED.get(key, ()):
            return "updated", ""
        if key in self.lock:
            return "kept", f"edited since the harness wrote it; merge {source} by hand{older}"
        return "kept", f"not written by this harness; to take {source}, delete it and rerun{older}"

    def own(self, relative: str, text: str, source: Path):
        """Write a file the harness owns: add it, or update it while nobody has edited the copy the harness wrote."""
        self.own_together([(relative, text, source)])

    def own_together(self, files: list[tuple[str, str, Path]]):
        """Own files that only compile together, such as a rule test and its support class: write them all, or, while
        the team's copy of one stays, none, so no two come from different versions. When the team deleted the first,
        the others go too."""
        verdicts = [self.verdict(*file) for file in files]
        held = next((i for i, (action, _) in enumerate(verdicts) if action in ("left out", "kept")), None)
        for i, ((relative, text, _), (action, reason)) in enumerate(zip(files, verdicts)):
            key = Path(os.path.relpath(self.project / relative, self.root)).as_posix()
            if action in ("left out", "kept"):
                self.keep(relative, reason)
                continue
            if held is not None and verdicts[0][0] == "left out":
                self.disown(relative, text, f"{Path(files[0][0]).name} was deleted")
                continue
            if held is not None and action != "up to date":
                if action == "updated":
                    self.keep(relative, f"not updated: {Path(files[held][0]).name} beside it is kept, and the two "
                                        "only compile from one version")
                continue
            if action == "up to date":
                self.keep(relative, "up to date")
            else:
                self.write(relative, text, action)
            self.locked[key] = fingerprint(relative, text)
            self.current.add(key)

    def edited(self, relative: str, text: str) -> bool:
        """Whether the file is there and differs both from what the harness wrote and from this text."""
        target = self.project / relative
        if not target.exists():
            return False
        key = Path(os.path.relpath(target, self.root)).as_posix()
        content = target.read_text(encoding="utf-8")
        printed = fingerprint(relative, content)
        return not self.matches_lock(key, content, printed) and printed != fingerprint(relative, text)

    def disown(self, relative: str, text: str, reason: str):
        """Remove a file the harness wrote and no longer wants, unless someone has edited it."""
        self.disown_together([(relative, text)], reason)

    def disown_together(self, files: list[tuple[str, str]], reason: str):
        """Remove files that only compile together, unless someone has edited one of them: then all of them stay."""
        edited = [relative for relative, text in files if self.edited(relative, text)]
        for relative, text in files:
            target = self.project / relative
            key = Path(os.path.relpath(target, self.root)).as_posix()
            if relative in edited:
                self.keep(relative, f"edited since the harness wrote it; {reason}, so delete it by hand")
                continue
            if edited:
                if target.exists():
                    self.keep(relative, f"{reason}, but {Path(edited[0]).name} beside it is edited and calls it, "
                                        "so delete the two by hand")
                continue
            if target.exists():
                if not self.dry_run:
                    target.unlink()
                    if not any(target.parent.iterdir()):
                        target.parent.rmdir()
                self.lines.append(f"{'removed':8} {relative}")
            self.locked.pop(key, None)

    def save_lock(self):
        if self.locked != self.lock:
            text = json.dumps(dict(sorted(self.locked.items())), indent=2) + "\n"
            self.write(Path(os.path.relpath(self.root / LOCK, self.project)).as_posix(), text,
                       "patched" if self.lock else "added")

    def write(self, relative: str, text: str, note: str):
        target = self.project / relative
        if not self.dry_run:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
        self.lines.append(f"{note:8} {relative}")

    def keep(self, relative: str, reason: str):
        self.lines.append(f"{'kept':8} {relative} ({reason})")


def upgraded_otel_appender(text: str, shipped: str) -> str | None:
    """Add what a project's OTEL appender lacks: the INFO cap, without which DEBUG lines are exported, and key-values."""
    found = OTEL_APPENDER.search(text)
    if not found or "ThresholdFilter" in found[0]:
        return None
    settings = OTEL_APPENDER_BODY.search(OTEL_APPENDER.search(shipped)[0])[1]
    if found[0].endswith("/>"):
        block = found[0][:-2].rstrip() + ">" + settings + "    </appender>"
    else:
        block = OTEL_APPENDER_OPEN.sub(lambda opening: opening[0].rstrip() + settings.rstrip(), found[0], count=1)
        if "captureKeyValuePairAttributes" in found[0]:
            block = block.replace("        <captureKeyValuePairAttributes>true</captureKeyValuePairAttributes>\n", "", 1)
    return text[:found.start()] + block + text[found.end():]


def otel_cap_note(text: str) -> str:
    """What the export cap of an appender that needs no patch is; upgraded_otel_appender leaves such a file alone."""
    threshold = OTEL_THRESHOLD.search(found[0]) if (found := OTEL_APPENDER.search(text)) else None
    if threshold and threshold[1].upper() in SAFE_EXPORT_LEVELS:
        return f"the OTEL appender already stops at {threshold[1].upper()}"
    level = threshold[1] if threshold else "not readable here"
    return f"the OTEL appender's ThresholdFilter level is {level}: set it to INFO by hand, or DEBUG lines can be exported"


def line_added(text: str, line: str) -> str:
    return text + ("" if not text or text.endswith("\n") else "\n") + line + "\n"


def main_config(project: Path) -> Path | None:
    resources = project / "src" / "main" / "resources"
    return next((path for path in (resources / name for name in
                                   ("application.properties", "application.yml", "application.yaml")) if path.exists()),
                None)


def yaml_import_values(text: str) -> list[re.Match]:
    """The value of every spring.config.import key, in nested or dotted form; a multi-document file can hold several."""
    path: list[tuple[int, str]] = []
    values = []
    for line in YAML_KEY.finditer(text):
        indent = len(line[1])
        while path and path[-1][0] >= indent:
            path.pop()
        path.append((indent, line[2]))
        if ".".join(key for _, key in path) == "spring.config.import":
            values.append(line)
    return values


def joined_yaml_import(text: str, value: re.Match, location: str) -> str | None:
    """Add the location inside the YAML form the import uses, or None for a form this can't edit safely."""
    scalar = YAML_IMPORT_SCALAR.fullmatch(value[3] or "")
    items = YAML_IMPORT_LIST.fullmatch(value[3] or "")
    if scalar and scalar["quote"]:
        edited = f"{scalar['quote']}{scalar['quoted']},{location}{scalar['quote']}{scalar['comment'] or ''}"
    elif scalar:
        edited = f"{scalar['plain']},{location}{scalar['comment'] or ''}"
    elif items:
        edited = f"[{items['items']}, {location}]{items['comment'] or ''}"
    else:
        return None
    return text[:value.start(3)] + edited + text[value.end(3):]


def import_observability_defaults(text: str, yaml: bool) -> str | None:
    """Add the import to the main config, joining any import already there, or None when it needs merging by hand."""
    location = f"optional:classpath:{OBSERVABILITY_IMPORT}"
    if not yaml:
        if "spring.config.import[" in text:
            return None
        found = PROPERTIES_IMPORT.findall(text)
        if len(found) > 1 or (found and found[0][1].endswith("\\")):
            return None
        if found:
            return PROPERTIES_IMPORT.sub(lambda match: f"{match[1]}{match[2]},{location}", text, count=1)
        return f"spring.config.import={location}\n" + text
    values = yaml_import_values(text)
    if len(values) > 1:
        return None
    if values:
        return joined_yaml_import(text, values[0], location)
    if re.search(r"^  config:", text, re.M):
        return None
    line = f"  config:\n    import: {location}\n"
    spring = re.search(r"^spring:.*\n?", text, re.M)
    if not spring:
        return f"spring:\n{line}\n" + text
    # The new lines use two spaces, so a block indented any other way, or with a comment on its key, needs a person.
    if not re.match(r"spring:\n {2}\S", text[spring.start():]):
        return None
    return text[:spring.end()] + line + text[spring.end():]


def narrowed_exposure(text: str) -> str:
    """Generators often expose env and friends on the public port; keep only what is safe there."""
    if "management.server.port" in text:
        return text
    def narrow(match: re.Match) -> str:
        kept = [item for item in re.split(r"\s*,\s*", match.group(2).strip()) if item not in EXPOSED_RISKS]
        return match.group(1) + (",".join(kept) or "health")
    return re.sub(r"(management\.endpoints\.web\.exposure\.include\s*[=:]\s*)(.+)", narrow, text)


METER_NAME = re.compile(
    r"""(?:(?:Counter|Timer|Gauge|DistributionSummary|LongTaskTimer)\.builder|\.(?:counter|timer|gauge|summary)|"""
    r"""@(?:Timed|Counted|Observed)\s*)\(\s*(?:(?:value|name)\s*=\s*)?"([^"]+)\"""")
METER_API = re.compile(r"(?:Counter|Timer|Gauge|DistributionSummary)\.builder\(|@(?:Timed|Counted|Observed)\b"
                       r"|MeterRegistry\b")


def custom_meters(project: Path) -> list[tuple[str, str]]:
    """(relative path, meter name or '?') for every meter the project's own code registers."""
    found = []
    for source in sorted((project / "src" / "main").rglob("*.java")):
        text = source.read_text(encoding="utf-8", errors="replace")
        names = [match[1] for match in METER_NAME.finditer(text)]
        if not names and METER_API.search(text):
            names = ["?"]
        found.extend((source.relative_to(project).as_posix(), name) for name in dict.fromkeys(names))
    return found


# Meters a declared dependency publishes that the allow-list in the observability defaults leaves out.
DROPPED_FRAMEWORK_METERS = (
    (declares(r"spring-boot-starter-(?:restclient|webclient|webflux)"), "outbound HTTP calls", ("http.client.requests",)),
    (declares(r"spring-boot-starter-cache"), "caches", ("cache",)),
    (declares(r"spring-boot-starter-data-(?:jpa|jdbc|mongodb|redis)"), "repository calls",
     ("spring.data.repository.invocations",)),
    (declares(r"spring-boot-starter-kafka"), "Kafka", ("spring.kafka", "kafka")),
    (declares(r"spring-boot-starter-(?:amqp|rabbitmq)"), "RabbitMQ", ("spring.rabbit", "rabbitmq")),
    (declares(r"resilience4j[\w-]*|spring-cloud-starter-circuitbreaker-resilience4j"), "Resilience4j",
     ("resilience4j",)),
)


def dropped_framework_meters(declared: str) -> list[tuple[str, tuple[str, ...]]]:
    """(what, meter prefixes) for each declared dependency whose meters the defaults stop exporting."""
    return [(what, meters) for pattern, what, meters in DROPPED_FRAMEWORK_METERS if pattern.search(declared)]


def check_parallel_keys(build_file: Path):
    """Stop when the build file sets JUnit's parallel keys: Surefire's configurationParameters and a Gradle
    systemProperty win over junit-platform.properties, where the lock rules read them."""
    text = build_file.read_text(encoding="utf-8")
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S) if build_file.suffix == ".xml" else GRADLE_COMMENT.sub("", text)
    if found := PARALLEL_KEY.search(text):
        sys.exit(f"ERROR: {build_file.name} sets {found[0]}, which wins over src/test/resources/junit-platform.properties"
                 f" where --parallel-tests writes it and the rules that make Spring tests take turns read it. Move the "
                 f"setting to that file, or remove it, and rerun.")


def with_settings(text: str, settings: dict[str, str]) -> str:
    """The properties text with each key set to its value: in place when present, else added at the end."""
    for key, value in settings.items():
        line = re.compile(rf"^[ \t]*{re.escape(key)}[ \t]*[=:].*$", re.M)
        text = line.sub(f"{key}={value}", text, count=1) if line.search(text) else line_added(text, f"{key}={value}")
    return text


def apply_leak_check(project: Path, changes: "Changes", render, parallel: bool | None = None):
    """LogLeakCheck runs around every test with the gates; it needs no part of the runtime pack. parallel True writes
    the --parallel-tests settings beside its autodetection switch, False turns parallel execution off, None leaves
    the team's settings alone."""
    source = ASSETS / "observability"
    check = Path("src/test/java", *render("{{BASE_PACKAGE}}").split("."), "LogLeakCheck.java")
    changes.own(check.as_posix(), render((source / "LogLeakCheck.java").read_text(encoding="utf-8")),
                source / "LogLeakCheck.java")
    gone = changes.left_out(check.as_posix())
    extension = "src/test/resources/META-INF/services/org.junit.jupiter.api.extension.Extension"
    registered = (project / extension).read_text(encoding="utf-8") if (project / extension).exists() else ""
    leak_check = render("{{BASE_PACKAGE}}.LogLeakCheck")
    listed = leak_check in (line.strip() for line in registered.splitlines())
    if gone and listed:
        # JUnit fails every test on a registered extension whose class is missing.
        changes.write(extension, "".join(line for line in registered.splitlines(keepends=True)
                                         if line.strip() != leak_check), "patched")
    elif not gone and not listed:
        changes.write(extension, line_added(registered, leak_check), "patched" if registered else "added")
    junit = project / "src" / "test" / "resources" / "junit-platform.properties"
    current = junit.read_text(encoding="utf-8") if junit.exists() else ""
    autodetection = AUTODETECTION.search(current)
    updated = current if autodetection or gone else line_added(current, "junit.jupiter.extensions.autodetection.enabled=true")
    if parallel:
        updated = with_settings(updated, PARALLEL_TESTS)
    elif parallel is False and re.search(r"^\s*junit\.jupiter\.execution\.parallel\.enabled\s*[=:]\s*true", updated,
                                         re.M | re.I):
        updated = with_settings(updated, {"junit.jupiter.execution.parallel.enabled": "false"})
    if updated != current:
        changes.write("src/test/resources/junit-platform.properties", updated, "patched" if current else "added")
    if not gone and autodetection and autodetection[1].lower() != "true":
        changes.keep("src/test/resources/junit-platform.properties",
                     "extension autodetection is off, so LogLeakCheck doesn't run; set it to true")


FRESH_ENTITIES = "FreshEntitiesPerRequest"
FRESH_ENTITIES_KEYS = tuple(f"org.springframework.test.context.{name}"
                            for name in ("ContextCustomizerFactory", "TestExecutionListener"))
SPRING_FACTORIES = "src/test/resources/META-INF/spring.factories"
# What the class compiles against: JPA, Spring MVC and Spring's test support.
FRESH_ENTITIES_NEEDS = (declares(r"spring-boot-starter-data-jpa"), declares(r"spring-boot-starter-(?:web|webmvc)"),
                        declares(r"spring-boot-starter-(?:[\w-]+-)?test"))


# An assignment in a properties file, over its continued lines: the key, the separator (a space will do) and the value.
PROPERTY = re.compile(r"^(?P<start>[ \t]*(?P<key>[^\s#!=:][^\s=:]*)(?:[ \t]*[=:]|[ \t])[ \t]*(?:\\\r?\n[ \t]*)?)"
                      r"(?P<value>(?:[^\\\n]|\\.|\\\r?\n)*)", re.M)


def factory_line(text: str, key: str) -> re.Match | None:
    """Where spring.factories sets this key. The last assignment wins."""
    return next((match for match in reversed([*PROPERTY.finditer(text)]) if match["key"] == key), None)


def has_factory(text: str, key: str, name: str) -> bool:
    line = factory_line(text, key)
    return bool(line) and name in re.split(r"[\s,\\]+", line["value"])


def with_factory(text: str, key: str, name: str) -> str:
    """spring.factories with this class under the key, beside what the team has there."""
    line = factory_line(text, key)
    if not line or not line["value"].strip():
        return line_added(text, f"{key}={name}")
    return text[:line.start("value")] + name + "," + text[line.start("value"):]


def without_factory(text: str, name: str) -> str:
    """spring.factories without this class, and without a key that named only it."""
    text = re.sub(rf"^[^#\n=:]*[=:][ \t]*{re.escape(name)}[ \t]*(?:\n|\Z)", "", text, flags=re.M)
    return re.sub(rf"(?<![\w.]){re.escape(name)}[ \t]*,|,(?:[ \t]|\\\r?\n)*{re.escape(name)}(?![\w.$])", "", text)


def apply_fresh_entities(project: Path, changes: "Changes", render, wanted: bool):
    """Each MockMvc request of a test that rolls back loads its own entities. Spring finds the class through
    spring.factories, so no test changes."""
    source = ASSETS / "tests" / f"{FRESH_ENTITIES}.java"
    target = Path("src/test/java", *render("{{BASE_PACKAGE}}").split("."), source.name).as_posix()
    text = render(source.read_text(encoding="utf-8"))
    if wanted:
        changes.own(target, text, source)
    else:
        changes.disown(target, text, "it needs JPA, Spring MVC and the tests area")
    name = f"{render('{{BASE_PACKAGE}}')}.{FRESH_ENTITIES}"
    path = project / SPRING_FACTORIES
    current = path.read_text(encoding="utf-8") if path.exists() else ""
    updated = without_factory(current, name)
    if wanted and not changes.left_out(target):
        if all(has_factory(current, key, name) for key in FRESH_ENTITIES_KEYS):
            return
        for key in FRESH_ENTITIES_KEYS:
            updated = with_factory(updated, key, name)
    if updated != current and updated.strip():
        changes.write(SPRING_FACTORIES, updated, "patched" if current else "added")
    elif updated != current:
        # Spring can't build a test's context when the file names a class that is gone.
        if not changes.dry_run:
            path.unlink()
        changes.lines.append(f"{'removed':8} {SPRING_FACTORIES}")


def apply_observability(project: Path, changes: "Changes", render, pom: str):
    source = ASSETS / "observability"
    for what, meters in dropped_framework_meters(pom):
        keys = ", ".join(f"management.metrics.enable.[{meter}]: true" for meter in meters)
        changes.lines.append(f"{'note':8} the build publishes meters for {what} ({', '.join(meters)}), and the "
                             f"defaults export only listed meters, so they stop leaving the process at the next "
                             f"deploy. If an alarm or panel reads one, add {keys} to a profile file")
    for relative, name in custom_meters(project):
        key = f"management.metrics.enable.[{name}]: true" if name != "?" else "management.metrics.enable.<name>: true"
        changes.lines.append(f"{'note':8} {relative} registers the meter {name}. The defaults export only listed "
                             f"meters, so it stops leaving the process at the next deploy, and an alarm on it with "
                             f"missing data not breaching goes quiet. To keep it, add {key} to a profile file, "
                             f"with the alarm or panel that reads it; otherwise delete it")
    for relative, asset in (("src/main/resources/application-observability-defaults.yml",
                             "application-observability-defaults.yml"),
                            ("src/main/resources/application-observability.yml", "application-observability.yml"),
                            ("compose.observability.yml", "compose.observability.yml"),
                            ("observability/grafana-provider.yaml", "grafana-provider.yaml"),
                            ("observability/check_dashboards.py", "check_dashboards.py"),
                            ("observability/check_request.py", "check_request.py"),
                            ("observability/dashboards/service-health.json", "dashboards/service-health.json"),
                            ("observability/dashboards/jvm-resources.json", "dashboards/jvm-resources.json"),
                            ("docs/observability.md", "observability.md")):
        text = render((source / asset).read_text(encoding="utf-8"))
        if asset == "application-observability-defaults.yml" and not USES_TOMCAT.search(pom):
            text = re.sub(r"^server:\n(?:  .*\n)+\n", "", text, flags=re.M)
        if asset == "application-observability-defaults.yml":
            extras = "".join(keys for starter, keys in CONDITIONAL_DEFAULTS if starter.search(pom))
            text = text.replace("spring:\n  task:", f"spring:\n{extras}  task:")
        changes.own(relative, text, source / asset)

    appender = Path("src/main/java", *render("{{BASE_PACKAGE}}").split("."), "InstallOpenTelemetryAppender.java")
    existing = next((path for path in (project / "src" / "main").rglob("InstallOpenTelemetryAppender.java")), None)
    if existing and existing != project / appender:
        changes.keep(existing.relative_to(project).as_posix(), "already installs the log appender; it needs "
                     "@Lazy(false), or spring.main.lazy-initialization stops logs reaching OTLP")
    else:
        changes.own(appender.as_posix(), render((source / "InstallOpenTelemetryAppender.java").read_text(encoding="utf-8")),
                    source / "InstallOpenTelemetryAppender.java")
    if USES_TOMCAT.search(pom):
        changes.own(appender.with_name("HandledFailureFilter.java").as_posix(),
                    render((source / "HandledFailureFilter.java").read_text(encoding="utf-8")),
                    source / "HandledFailureFilter.java")
    logback = project / "src" / "main" / "resources" / "logback-spring.xml"
    if logback.exists():
        text = logback.read_text(encoding="utf-8")
        upgraded = upgraded_otel_appender(text, (source / "logback-spring.xml").read_text(encoding="utf-8"))
        if "OpenTelemetryAppender" not in text:
            changes.keep("src/main/resources/logback-spring.xml",
                         f"add the OTEL appender from {source / 'logback-spring.xml'}")
        elif upgraded is None:
            changes.keep("src/main/resources/logback-spring.xml", otel_cap_note(text))
        else:
            changes.write("src/main/resources/logback-spring.xml", upgraded, "patched")
    else:
        changes.write("src/main/resources/logback-spring.xml", (source / "logback-spring.xml").read_text(encoding="utf-8"),
                      "added")

    config = main_config(project)
    if config is None:
        changes.write("src/main/resources/application.properties",
                      import_observability_defaults("", False) + f"spring.application.name={project.name}\n", "added")
        return
    relative = config.relative_to(project).as_posix()
    text = config.read_text(encoding="utf-8")
    if not re.search(r"spring\.application\.name|^\s+application:\s*\n\s+name:", text, re.M):
        changes.lines.append(f"{'note':8} {relative} has no spring.application.name, which names the service on every "
                             "dashboard; add it")
    updated = text if OBSERVABILITY_IMPORT in text else import_observability_defaults(text, config.suffix != ".properties")
    if updated is None:
        changes.keep(relative, f"add optional:classpath:{OBSERVABILITY_IMPORT} to spring.config.import by hand")
        updated = text
    updated = narrowed_exposure(updated)
    if updated != text:
        changes.write(relative, updated, "patched")
    else:
        changes.keep(relative, "imports the observability defaults")
    if re.search(r"grafana/otel-lgtm", (project / "compose.yml").read_text(encoding="utf-8")
                 if (project / "compose.yml").exists() else ""):
        changes.lines.append(f"{'note':8} compose.yml already runs otel-lgtm, on the ports compose.observability.yml uses; "
                             "remove that service")


CREATED_TABLE = re.compile(r"\bcreate\s+table\s+(?:if\s+not\s+exists\s+)?([\w.\"]+)", re.I)
# What a migration does to a table, in the order it does it: create, drop (a list) or rename.
TABLE_CHANGE = re.compile(r"\bcreate\s+table\s+(?:if\s+not\s+exists\s+)?(?P<created>[\w.\"]+)"
                          r"|\bdrop\s+table\s+(?:if\s+exists\s+)?(?P<dropped>[\w.\"]+(?:\s*,\s*[\w.\"]+)*)"
                          r"|\balter\s+table\s+(?:if\s+exists\s+)?(?P<renamed>[\w.\"]+)\s+rename\s+to\s+(?P<to>[\w.\"]+)",
                          re.I)
SQL_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)
FILLED_TABLE = re.compile(r"\binsert\s+into\s+([\w.\"]+)", re.I)
KEPT_TABLES = {"flyway_schema_history", "event_publication", "event_publication_archive"}
RESET_LINES = re.compile(r"^(?:import(?: static)? org\.springframework\.test\.context\.jdbc\.Sql.*|@Sql\(.*|"
                         r"// The server commits(?:.*\n// )*?.*wipe its rows\.|.*WHOLE_SCRIPT.*|.*end-of-script marker.*)\n",
                         re.M)


def reset_script(project: Path) -> tuple[str | None, str]:
    """reset.sql for a Postgres project from the tables its Flyway migrations create, and a note. Tables a migration
    also inserts into hold reference data and are kept; so are the migration history and the event publication
    table. None, with the reason, when there are no SQL migrations to read."""
    def version(path: Path) -> tuple:
        # Flyway's order: V2 before V10; repeatable and other scripts after the versioned ones.
        found = re.match(r"V(\d+(?:[._]\d+)*)__", path.name)
        return (0, [int(part) for part in re.split(r"[._]", found.group(1))]) if found else (1, [path.name])

    migrations = sorted((project / "src/main/resources/db").rglob("*.sql"), key=version) \
        if (project / "src/main/resources/db").is_dir() else []
    text = SQL_COMMENT.sub("", "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in migrations))
    clean = lambda table: table.strip().replace('"', "").lower()
    existing: dict[str, None] = {}
    for change in TABLE_CHANGE.finditer(text):
        if change["created"]:
            existing[clean(change["created"])] = None
        elif change["dropped"]:
            for table in change["dropped"].split(","):
                existing.pop(clean(table), None)
        elif existing.pop(clean(change["renamed"]), "gone") is None:
            existing[clean(change["to"])] = None
    created = list(existing)
    filled = {clean(match.group(1)) for match in FILLED_TABLE.finditer(text)}
    tables = [table for table in created if table not in filled and table.rsplit(".", 1)[-1] not in KEPT_TABLES]
    if not tables:
        return None, (f"{'note':8} no SQL migrations under src/main/resources/db to list the tables from, so "
                      "IntegrationTest has no reset; add src/test/resources/sql/reset.sql (writing-springboot-tests: "
                      "reset.sql) and its @Sql line, or each test's rows reach the next")
    kept = [table for table in created if table in filled]
    template = (WRITING_TESTS_ASSETS / "reset.sql").read_text(encoding="utf-8")
    return template.replace("{{TABLES}}", ", ".join(tables)), (
        f"{'note':8} src/test/resources/sql/reset.sql empties {len(tables)} tables before each IntegrationTest class and after each test; it "
        + (f"keeps {', '.join(kept)}, which a migration fills with reference data: check no test changes them"
           if kept else "keeps no table"))


def seed_test_configuration(project: Path, test_dir: Path, declared: str,
                            base_package: str) -> tuple[dict[str, str], list[str], str]:
    """The shared test configuration for a project on a server database that has none: the files to add, the test
    dependencies to declare ("group:artifact") and a note. Rendered from writing-springboot-tests' templates."""
    driver = next((name for name in DATABASE_CONTAINERS if declares(re.escape(name)).search(declared)), None)
    if not driver:
        return {}, [], ""
    sources = sorted((project / "src" / "test" / "java").rglob("*.java")) if (project / "src/test/java").is_dir() else []
    generated = {source: text for source in sources if source.parent == project / test_dir
                 and INITIALIZR_TEST.search(text := source.read_text(encoding="utf-8", errors="replace"))}
    initializr_containers = project / test_dir / "TestcontainersConfiguration.java"
    for source in sources:
        if generated and source == initializr_containers:
            continue
        text = TEXT_OR_COMMENT.sub(" ", source.read_text(encoding="utf-8", errors="replace"))
        shared = SHARED_SPRING_TEST.search(text)
        taken = source.relative_to(project).as_posix() in {(test_dir / name).as_posix() for name in SEEDED_TESTS}
        if shared or taken or CONTAINER_BEAN.search(text) or re.search(r"\bclass\s+TestcontainersConfiguration\b", text):
            slices = any(PERSISTENCE_SLICE.search(TEXT_OR_COMMENT.sub(" ", other.read_text(
                encoding="utf-8", errors="replace"))) for other in sources)
            return {}, [], (f"{'note':8} {source.relative_to(project).as_posix()} already shares test configuration "
                            f"({shared[1] if shared else source.stem}), so none is seeded; the test rules accept it"
                            + ("" if slices else ". No test uses a database slice, so repository tests start the whole "
                               "app: writing-springboot-tests' persistence-test-annotation.java is a shared one"))
    container, module, image = DATABASE_CONTAINERS[driver]
    compose = next((project / name for name in ("compose.yaml", "compose.yml", "docker-compose.yml",
                                                 "docker-compose.yaml") if (project / name).is_file()), None)
    stem = image.split(":")[0]
    composed = compose.read_text(encoding="utf-8") if compose else ""
    pinned = re.search(rf"image:\s*['\"]?((?:[\w./-]+/)?{stem}:(?!latest\b)[\w.-]+)", composed)
    substitute = None if pinned else re.search(
        rf"image:\s*['\"]?((?:[\w./-]+/)?(?:{'|'.join(SUBSTITUTE_IMAGES.get(stem, ('(?!)',)))}):[\w.-]+)", composed)
    parse_image = (f'parse("{substitute[1]}").asCompatibleSubstituteFor("{stem}")' if substitute
                   else f'parse("{pinned[1] if pinned else image}")')
    simple = container.rsplit(".", 1)[1]
    slice_, slice_module = next((annotation, test_module) for starter, annotation, test_module in PERSISTENCE_SLICES
                                if not starter or declares(starter).search(declared))
    web = bool(USES_WEB.search(declared))
    profile = any((project / "src/test/resources").glob("application-test.*"))
    files, note = {}, ""
    reset = None
    if (project / "src/test/resources/sql/reset.sql").exists():
        reset = ""
    elif driver == "postgresql":
        reset, note = reset_script(project)
    else:
        note = (f"{'note':8} IntegrationTest has no reset for {driver}; add src/test/resources/sql/reset.sql for this "
                "database and its @Sql line (writing-springboot-tests: reset.sql), or each test's rows reach the next")
    if reset:
        files["src/test/resources/sql/reset.sql"] = reset
    for source, text in generated.items():
        files[source.relative_to(project).as_posix()] = INITIALIZR_IMPORTS.sub(
            "", INITIALIZR_TEST.sub(r"@IntegrationTest\1", text))
    for name, asset in SEEDED_TESTS.items():
        if name == "TestcontainersConfiguration.java" and initializr_containers.exists():
            # postgres:latest lacks old timezone names such as Asia/Calcutta, which Java on Windows sends.
            kept = initializr_containers.read_text(encoding="utf-8")
            if (text := kept.replace(f'parse("{stem}:latest")', parse_image)) != kept:
                files[(test_dir / name).as_posix()] = text
            continue
        text = (WRITING_TESTS_ASSETS / asset).read_text(encoding="utf-8").replace("{{PACKAGE}}", base_package)
        if name == "TestcontainersConfiguration.java":
            text = (text.replace("org.testcontainers.postgresql.PostgreSQLContainer", container)
                    .replace("PostgreSQLContainer postgres()", f"{simple} {stem}()")
                    .replace("new PostgreSQLContainer(", f"new {simple}(")
                    .replace('parse("postgres:18-alpine")', parse_image)
                    .replace("org.testcontainers:testcontainers-postgresql", f"org.testcontainers:{module}"))
        if name == "PersistenceTest.java":
            short = slice_.rsplit(".", 1)[1]
            text = (text.replace("org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest", slice_)
                    .replace("@DataJpaTest\n", f"@{short}\n")
                    .replace("spring-boot-starter-data-jpa-test.", f"{slice_module}."))
        if name == "IntegrationTest.java":
            if not web:
                text = re.sub(r".*(?:AutoConfigureRestTestClient|RANDOM_PORT).*\n", "", text)
                text = text.replace("@Import(TestcontainersConfiguration.class)",
                                    "@SpringBootTest\n@Import(TestcontainersConfiguration.class)")
                text = text.replace("spring-boot-resttestclient, ", "")
            if not profile:
                text = re.sub(r".*ActiveProfiles.*\n", "", text)
            if reset is None:
                text = RESET_LINES.sub("", text)
        files[(test_dir / name).as_posix()] = text
    wanted = ["org.springframework.boot:spring-boot-testcontainers", "org.testcontainers:testcontainers-junit-jupiter",
              f"org.testcontainers:{module}", f"org.springframework.boot:{slice_module}"]
    wanted += ["org.springframework.boot:spring-boot-resttestclient"] if web else []
    return files, [item for item in wanted if not declares(re.escape(item.split(":")[1])).search(declared)], note


def with_test_dependencies(pom: str, dependencies: list[str]) -> str:
    block = "".join(f"    <dependency>\n      <groupId>{group}</groupId>\n      <artifactId>{artifact}</artifactId>\n"
                    f"      <scope>test</scope>\n    </dependency>\n"
                    for group, artifact in (item.split(":") for item in dependencies))
    return insert_before_close(pom, ("project", "dependencies"), block) or insert_before_close(
        pom, ("project",), wrap(block, "dependencies", indent="  "))


def null_marked_packages(project: Path, base_package: str) -> tuple[int, int]:
    """(packages with @NullMarked in package-info.java, packages with Java sources) under the base package."""
    base = project / "src" / "main" / "java" / Path(*base_package.split("."))
    packages = {source.parent for source in base.rglob("*.java")} if base.is_dir() else set()
    marked = {package for package in packages if (package / "package-info.java").exists()
              and NULL_MARKED.search((package / "package-info.java").read_text(encoding="utf-8", errors="replace"))}
    return len(marked), len(packages)


def app_reference(app_package: str | None, app_class: str | None) -> str:
    """How the module test names the application class: by its simple name, which a formatter that shortens qualified
    names leaves alone, unless the file already uses that name for another type; then qualified, which no formatter
    can shorten."""
    template = TEXT_OR_COMMENT.sub(" ", (ASSETS / "tests" / "ModuleBoundariesSupport.java").read_text(encoding="utf-8"))
    taken = app_class is None or re.search(rf"\b{re.escape(app_class)}\b", template.replace("{{APP_CLASS}}", ""))
    return f"{app_package}.{app_class}" if taken else app_class


def rule_area(test_class: str, rule: str) -> str:
    return "tests" if rule in TEST_RULES else AREA_OF_RULE.get(rule, AREA_OF_CLASS.get(test_class, "design"))


def always_installed(test_class: str, rule: str) -> bool:
    return test_class in ALWAYS_INSTALLED and rule not in TEST_RULES


def keep_rules(text: str, test_class: str, areas: set[str] | frozenset[str],
               dropped: frozenset[str] = frozenset()) -> str:
    """The rule test with only the rules of the given areas, less the dropped ones, and without the imports only the
    others used, which Spotless's check would reject."""
    text = RULE_METHOD.sub(lambda rule: rule.group(0) if (rule_area(test_class, rule.group(1)) in areas
                                                          or always_installed(test_class, rule.group(1)))
                           and rule.group(1) not in dropped else "", text)
    return without_unused_imports(without_unused_members(text))


def without_unused_imports(text: str) -> str:
    """The class without the imports nothing in it uses, which Spotless's check would reject."""
    # A name in a comment or a .because text isn't a use: "classes" is also an English word. Nor is a local variable
    # of the same name a use of a static method: a static method is used where it is called.
    body = TEXT_OR_COMMENT.sub(" ", IMPORT.sub("", text))

    def used(line: re.Match) -> bool:
        name = line.group(1).rsplit(".", 1)[-1]
        if line.group(0).startswith("import static ") and name[0].islower():
            return re.search(rf"(?<![.\w]){re.escape(name)}\s*\(", body) is not None
        return re.search(rf"\b{re.escape(name)}\b", body) is not None

    return IMPORT.sub(lambda line: line.group(0) if line.group(1).endswith("*") or used(line) else "", text)


def without_unused_members(text: str) -> str:
    """The class without the private members nothing in it uses, such as a helper of a rule that was left out."""
    blank = TEXT_OR_COMMENT.sub(lambda found: re.sub(r"[^\n]", " ", found.group(0)), text)
    lines, bare = text.split("\n"), blank.split("\n")
    start = next(i for i, line in enumerate(bare) if re.match(r"(?:final )?class ", line)) + 1
    members, begin, depth = [], None, 0
    for i in range(start, len(lines)):
        if begin is None:
            if not lines[i].startswith("    "):
                continue
            begin = i
        depth += sum(bare[i].count(c) for c in "{(") - sum(bare[i].count(c) for c in "})")
        if depth == 0 and bare[i].rstrip().endswith((";", "}")):
            members.append((begin, i + 1))
            begin = None
    names = {}
    for begin, end in members:
        head = re.sub(r"@\w+(?:\([^)]*\))?", " ", "\n".join(bare[begin:end]))
        named = re.match(r"\s*private\b[^=({;]*?(\w+)\s*[=({;]", head)
        if named:
            names.setdefault(named.group(1), []).append((begin, end))
    dropped: set[int] = set()
    while unused := [name for name, spans in names.items() if not re.search(rf"\b{name}\b", "\n".join(
            line for i, line in enumerate(bare) if i not in dropped
            and not any(begin <= i < end for begin, end in spans)))]:
        for name in unused:
            for begin, end in names.pop(name):
                # The blank line above goes with it.
                dropped.update(range(begin - (not lines[begin - 1].strip()), end))
    return "\n".join(line for i, line in enumerate(lines) if i not in dropped)


def without_unused_support(support: str, tests: str) -> str:
    """The support class without the members neither it nor its rule test uses, such as the condition of a rule that
    was left out, and without the imports only those used."""
    blank = TEXT_OR_COMMENT.sub(lambda found: re.sub(r"[^\n]", " ", found.group(0)), support)
    lines, bare = support.split("\n"), blank.split("\n")
    start = next(i for i, line in enumerate(bare) if re.match(r"(?:final )?class ", line)) + 1
    members, begin, depth = [], None, 0
    for i in range(start, len(lines)):
        if begin is None:
            if not lines[i].startswith("    ") or not bare[i].strip():
                continue
            begin = i
        depth += sum(bare[i].count(c) for c in "{(") - sum(bare[i].count(c) for c in "})")
        if depth == 0 and bare[i].rstrip().endswith((";", "}")):
            members.append((begin, i + 1))
            begin = None
    names = {}
    for begin, end in members:
        head = re.sub(r"@\w+(?:\([^)]*\))?", " ", "\n".join(bare[begin:end]))
        named = re.match(r"\s*(?:(?:private|static|final)\s+)*(?!private\b)[^=({;]*?(\w+)\s*[=({;]", head)
        if named and not head.lstrip().startswith("private "):
            names.setdefault(named.group(1), []).append((begin, end))
    tests_code = TEXT_OR_COMMENT.sub(" ", tests)
    dropped: set[int] = set()
    while unused := [name for name, spans in names.items() if not re.search(rf"\b{name}\b", tests_code)
                     and not re.search(rf"\b{name}\b", "\n".join(
                         line for i, line in enumerate(bare) if i not in dropped
                         and not any(begin <= i < end for begin, end in spans)))]:
        for name in unused:
            for begin, end in names.pop(name):
                # The comments and the blank line above go with it.
                while begin > start and lines[begin - 1].strip().startswith(("//", "/*", "*")):
                    begin -= 1
                dropped.update(range(begin - (not lines[begin - 1].strip()), end))
    return without_unused_imports("\n".join(line for i, line in enumerate(lines) if i not in dropped))


def areas_in(source: Path) -> set[str]:
    """The areas a rule test holds rules of, less those every install gets."""
    # Loose on layout: a formatter run over the installed tests moves the annotation and the braces.
    return {rule_area(source.stem, rule)
            for rule in re.findall(r"@Test\s+(?:public\s+)?void\s+(\w+)\s*\(\s*\)", source.read_text(encoding="utf-8"))
            if not always_installed(source.stem, rule)}


def installed_rule_areas(test_dir: Path) -> set[str] | None:
    """The areas whose rules the installed rule tests hold, or None before the first install."""
    sources = [test_dir / name for name in RULE_TEST_FILES if (test_dir / name).exists()]
    return set().union(*map(areas_in, sources)) if sources else None


def apply(project: Path, base_package: str | None, dry_run: bool, modules: bool | list[str] | None = None,
          nullaway: str | None = None, observability: bool | None = None, areas: set[str] | None = None,
          boot3: bool = False, parallel_tests: bool | None = None, replace_areas: bool = False,
          guardrails: bool | None = None, add_formatter: bool | None = None) -> list[str]:
    tool, build_file = build_of(project)
    gradle = tool == "gradle"
    pom = "" if gradle else build_file.read_text(encoding="utf-8")
    declared = gradle_declared(project, build_file) if gradle else pom
    if gradle:
        check_gradle_build(project)
    app_package, app_class = find_application(project)
    if not (base_package or app_package):
        reason = no_application(project)
        sys.exit(reason if "only groups modules" in reason else f"{reason} Add one, or pass --base-package, with --no-modules if the project declares modules.")
    base_package = base_package or app_package
    base_path = Path("src/{}/java", *base_package.split(".")).as_posix()
    in_test = named_modules(project / base_path.format("test") / "ModuleBoundariesTests.java")
    names, others = ((modules, packages_beside(project / base_path.format("main"), modules)) if isinstance(modules, list)
                     else ([], []) if modules is not None else in_test)
    # What the project has, whether or not this install checks it: --areas can leave the module test out.
    support = project / base_path.format("test") / "HarnessSupport.java"
    had_modules = re.search(r"HAS_MODULES = (true|false);", support.read_text(encoding="utf-8", errors="replace")) if support.is_file() else None
    has_modules = modules is not False and (bool(modules) or (had_modules[1] == "true" if had_modules
                                                              else checks_modules(project, base_package)))
    modules = bool(modules) if modules is not None else None
    parents = {name.rpartition(".")[0] for name in names}
    module_parent = ".".join(filter(None, (base_package, parents.pop() if len(parents) == 1 else "")))
    script_path = project / GRADLE_SCRIPT
    # Spring Boot's parent sets Java 17 when the pom doesn't.
    java_version = (java_target(declared, True) if gradle else maven_java_target(project)) or (
        "17" if not gradle and any("spring-boot-starter-parent" in text for text in with_parents(project))
                                                     else "25")
    boot_version = boot_version_of(declared, True) if gradle else maven_boot_version(project)
    pins = PINS_FOR_BOOT.get(tuple(version_key(boot_version)[:2]), {})
    # CI, Claude Code settings and hooks only work at the repository root, which can be above the build's folder.
    root = repository_root(project)
    changes = Changes(project, root, dry_run)
    # A rerun without --modules or --observability keeps the last install's choice: saved in the lock, or for a lock
    # from before that, read from the module files it owns and the pack's docs.
    folder = project.relative_to(root).as_posix() if root != project else ""
    options = f"options:{folder}" if folder else "options"
    # Asked for, with --nullaway or by naming null-safety in --areas, NullAway goes in: the team builds on a newer JDK.
    asked_for_nullaway = nullaway is not None or (areas is not None and "null-safety" in areas)
    without_nullaway_why = "" if asked_for_nullaway else nullaway_stays_out(project, changes.lock.get(options, {}))
    # Null checks need work in every package, so they come only when asked for, and stay once the build runs them.
    if without_nullaway_why or not asked_for_nullaway and not runs_nullaway(project, declared, gradle):
        nullaway = "off"
    # A build that runs Error Prone of its own keeps it, and its NullAway if it has one: a second copy fails the build.
    own_checks = own_error_prone(project, build_file, gradle)
    if own_checks:
        installed = harness_error_prone(project, pom, gradle)
        if asked_for_nullaway or installed:
            refuse_second_error_prone(gradle, installed)
        nullaway = "off"
    test_folder = Path(folder) / "src/test/java" / Path(*base_package.split("."))
    changes.asked |= {(test_folder / file).as_posix() for name in RULE_TEST_FILES
                      if areas and areas & areas_in(ASSETS / "tests" / name) for file in (name, SUPPORT_OF[name])}
    if areas and "tests" in areas:
        changes.asked.add((test_folder / f"{FRESH_ENTITIES}.java").as_posix())
    if modules or (areas and "modules" in areas):
        changes.asked |= {(test_folder / "ModuleBoundariesTests.java").as_posix(),
                          (test_folder / SUPPORT_OF["ModuleBoundariesTests.java"]).as_posix(),
                          *((Path(folder) / skills / "add-module/SKILL.md").as_posix() for skills in SKILL_DIRS)}
    asked_for_pack = observability or (areas and "observability" in areas)
    # The other rule tests don't compile without the first, and the build file applies the second.
    changes.asked |= {(test_folder / "HarnessSupport.java").as_posix(), (Path(folder) / GRADLE_SCRIPT).as_posix()}
    # The agent hooks and the CI check behind them. The files say whether a team that installed them kept them.
    guarded = any((root / hook).exists() and (hook in changes.lock or digest(
        (root / hook).read_text(encoding="utf-8")) in RELEASED.get(hook, ())) for hook in HOOKS)
    if guardrails:
        changes.asked |= {*HOOKS, *INTEGRITY}
    ungoverned = guardrails is False
    # A team's own script can have the name of one of ours: only these are the harness's to unregister.
    unregistered = tuple(hook for hook in HOOKS if hook in changes.lock or not (root / hook).exists() or digest(
        (root / hook).read_text(encoding="utf-8")) in RELEASED.get(hook, ()))
    # Hooks deleted by hand leave registrations that fail at every turn.
    dangling = guardrails is None and not guarded and any(hook in changes.lock for hook in HOOKS)
    guardrails = guarded if guardrails is None else guardrails
    # On a rerun --areas adds to the rule areas installed, so asking for one part never drops another; --replace-areas
    # names the whole set. Only a part it names switches modules, observability or the NullAway mode.
    added_to = []
    if areas is not None:
        installed = installed_rule_areas(project / Path("src/test/java", *base_package.split(".")))
        keep = installed is not None and not replace_areas
        if keep and installed - areas:
            added_to = sorted(installed - areas)
        if modules is None and ("modules" in areas or not keep):
            modules = "modules" in areas
        if observability is None and ("observability" in areas or not keep):
            observability = "observability" in areas
        if nullaway is None and "null-safety" not in areas and not keep:
            nullaway = "marked"
        areas = areas | installed if keep else areas
    # The runtime pack changes what the app does, so a first install leaves it out until --observability asks.
    # A lock from before it kept the options has this folder's tests, not only another module's.
    installed_here = options in changes.lock or any(key.startswith(f"{folder}/src/" if folder else "src/")
                                                    for key in changes.lock)
    chosen = changes.lock.get(options, {}) if installed_here else {"modules": checks_modules(project, base_package),
                                                                            "observability": False}
    # Read on every run, so a rerun without --boot3 doesn't move a Boot 3 project onto Boot 4's versions and rules; a
    # version the build doesn't show keeps the last install's mode.
    major = version_key(boot_version)[:1]
    detected = not boot3 and (major == (3,) or not major and chosen.get("boot3", False))
    boot3 = boot3 or detected
    if boot3:
        observability = False
    if detected:
        changes.lines.append(f"{'note':8} " + (f"Spring Boot {boot_version}" if major else
                                               "no Spring Boot version in the build, so as the last install")
                             + ": Spring Modulith 1.4, no observability pack, and none of the rules that only hold on Boot 4")
    elif major and major < (3,):
        changes.lines.append(f"{'note':8} Spring Boot {boot_version} isn't supported: the harness targets Boot 4, and "
                             "Boot 3 mode Boot 3. Migrate first; the springboot-migration skill can plan it")
    elif not major and not boot3:
        changes.lines.append(f"{'note':8} no Spring Boot version in the build: installed for Boot 4. On Boot 3, rerun "
                             "with --boot3")
    if skipping := "" if gradle else skips_tests(project):
        changes.lines.append(f"{'note':8} the build sets {skipping}=true, so no rule would run. Set "
                             f"<{skipping}>false</{skipping}> in this pom's properties")
    if needed := [] if gradle else modules_needed(project):
        changes.lines.append(f"{'note':8} {folder or project.name} needs {', '.join(needed)}, "
                             f"{'a module' if len(needed) == 1 else 'modules'} beside it, and the harness builds one module "
                             "on its own. Run mvn install -DskipTests in the folder above first, and add that step to the CI job")
    kept = []
    if modules is None:
        modules = chosen.get("modules", any(key.startswith(f"{folder}/" if folder else "")
                                            and key.endswith(("add-module/SKILL.md", "ModuleBoundariesTests.java"))
                                            for key in changes.lock))
        kept += [] if modules or not installed_here else ["--no-modules"]
        if not modules and not installed_here:
            changes.lines.append(f"{'note':8} module boundaries aren't checked: nothing in the project declares modules. "
                                 f"assess.py --packages . lists the packages; pass --modules if they are modules")
    if (set(names) != set(in_test[0]) or modules and had_modules and had_modules[1] == "false") and any(
            (project / "src/test/resources" / store).exists() for store in ("modulith_store", "archunit_store")):
        changes.lines.append(f"{'note':8} other modules than before, and the records under src/test/resources name the old ones. "
                             "Run baseline.py --adopt, which records today's problems afresh, once the team agrees")
    if modules and not app_class:
        sys.exit("ERROR: no @SpringBootApplication or @Modulith class under src/main/java, and the module boundary test starts "
                 "from it. Add one, or rerun with --no-modules.")
    older = modulith_pin("\n".join(with_parents(project))) if modules and not gradle else ""
    if older and version_key(older) < (1, 4):
        sys.exit(f"ERROR: the build uses Spring Modulith {older}, and the module boundary test needs 1.4 or later. Raise "
                 "spring-modulith-bom, or rerun with --no-modules.")
    # The pack is installed when the harness wrote its doc, as the lock records, not when the team has a doc of that name.
    wrote_pack = Path(os.path.relpath(project / "docs" / "observability.md", root)).as_posix() in changes.lock
    if observability is None:
        observability = chosen.get("observability", wrote_pack)
    parallel = parallel_tests if parallel_tests is not None else chosen.get("parallel-tests", False)
    if parallel:
        check_parallel_keys(build_file)
    changes.locked[options] = {"modules": modules, "observability": observability, "parallel-tests": parallel,
                               "boot3": boot3,
                               # False only where the JDK keeps NullAway out, not where nobody asked for it.
                               "nullaway": nullaway != "off" or not without_nullaway_why}
    # A rerun with --no-observability leaves an installed pack in place, so its dependencies and docs stay.
    has_pack = observability or wrote_pack
    if gradle:
        nullaway = nullaway or gradle_nullaway_mode(script_path.read_text(encoding="utf-8")
                                                    if script_path.exists() else "")
    else:
        nullaway = nullaway or nullaway_mode(pom)
    if added_to:
        changes.lines.append(f"{'note':8} kept the installed {', '.join(added_to)} rules beside --areas; pass "
                             "--replace-areas to remove them")
    if kept:
        changes.lines.append(f"{'note':8} kept {' '.join(kept)} from the last install; pass "
                             f"{' '.join(flag.replace('--no-', '--') for flag in kept)} to add them")

    def at_root(relative: str | Path) -> str:
        return Path(os.path.relpath(root / relative, project)).as_posix()

    seed_dir = Path("src/test/java", *base_package.split("."))
    before = installed_rule_areas(project / seed_dir)
    described = areas if areas is not None else before if before is not None else set(AREAS)
    tests_chosen = "tests" in described
    if parallel and not tests_chosen:
        sys.exit("ERROR: --parallel-tests needs the tests area: its rules make Spring tests and tests that change "
                 "JVM-wide state take turns, and without them tests run side by side unchecked. Add tests to --areas.")
    seeded, seed_dependencies, seed_note = (seed_test_configuration(project, seed_dir, declared, base_package)
                                            if tests_chosen and not boot3 else ({}, [], ""))

    # A formatter rewrites most files of a codebase that has none, so a team that adopts some parts gets one only by
    # asking, and a rerun adds none the last install left out.
    written = script_path.read_text(encoding="utf-8") if gradle and script_path.exists() else ""
    formats = bool((gradle_formatter(declared, written) if gradle else formatter(pom))[0])
    if add_formatter is None:
        add_formatter = formats or areas is None and options not in changes.lock and before is None
    if not (formats or add_formatter):
        changes.lines.append(f"{'note':8} left the formatter out: --formatter adds Spotless, whose first run rewrites "
                             "most files")
    elif not formats:
        changes.lines.append(f"{'note':8} adds Spotless with palantir-java-format, whose first run rewrites most files: "
                             "--no-formatter leaves it out")
        if EDITORCONFIG.search(declared):
            changes.lines.append(f"{'note':8} the build checks .editorconfig: check it agrees with palantir-java-format "
                                 "(4-space indent, 120 columns), or Spotless's output fails that check")
    # On Boot 4 it comes with Spring; on Boot 3 only NullAway's marks need it.
    jspecify = nullaway != "off" or not boot3
    if gradle:
        template = ASSETS / "gradle" / "harness.gradle"
        script = gradle_script(template.read_text(encoding="utf-8"), base_package, modules, nullaway, has_pack,
                               declared, build_file.name, add_formatter or formats)
        if not jspecify:
            script = re.sub(r".*org\.jspecify:jspecify.*\n", "", script)
        if boot3:
            script = re.sub(r"(spring-modulith-bom:)[\d.]+", rf"\g<1>{BOOT3_MODULITH}", script)
        for name, version in pins.items():
            if not (boot3 and name == "spring-modulith.version"):
                script = re.sub(GRADLE_PINS[name], rf"\g<1>{version}", script)
        changes.own(GRADLE_SCRIPT, script, template)
        build_text = build_file.read_text(encoding="utf-8")
        patched_build = (build_text if GRADLE_SCRIPT in GRADLE_COMMENT.sub("", build_text)
                         else line_added(build_text, "\n" + gradle_apply_line(build_file)))
        if seed_dependencies:
            patched_build = (patched_build.rstrip("\n") + "\n\ndependencies {\n"
                             + "".join(f'    testImplementation("{item}")\n' for item in seed_dependencies) + "}\n")
        if patched_build == build_text:
            changes.keep(build_file.name, f"applies {GRADLE_SCRIPT}")
        else:
            changes.write(build_file.name, patched_build, "patched")
        format_name, format_apply = gradle_formatter(declared, script)
    else:
        patched, raised = raised_versions(patch_pom(pom, base_package, modules, nullaway, observability, pins,
                                                   add_formatter, jspecify), pins)
        if boot3:
            patched = re.sub(r"(<spring-modulith\.version>)[^<]+(</spring-modulith\.version>)",
                             rf"\g<1>{BOOT3_MODULITH}\g<2>", patched)
            raised = [note for note in raised if not note.startswith("spring-modulith")]
        if seed_dependencies:
            patched = with_test_dependencies(patched, seed_dependencies)
        if patched == pom:
            changes.keep("pom.xml", "harness already present")
        else:
            changes.write("pom.xml", patched, "patched")
        if raised:
            changes.lines.append(f"{'note':8} raised {', '.join(raised)}; run ./mvnw verify, since a newer checker "
                                 "can find new errors")
        if nullaway != "off" and configures_compiler(pom):
            changes.lines.append(f"{'note':8} moved your maven-compiler-plugin to <pluginManagement>; the harness's "
                                 "plugin block appends Error Prone and NullAway to its arguments and processor paths. "
                                 "Test compiles run without compilerArgs, yours included: add any a test needs to the "
                                 "default-testCompile execution")
        format_name, format_apply = formatter(patched)
    boot_line = tuple(version_key(boot_version)[:2])
    if has_pack and not boot3 and boot_line not in PINS_FOR_BOOT and boot_line != ASSETS_BOOT_LINE:
        changes.lines.append(f"{'note':8} Spring Boot {boot_version} is a line this harness doesn't know: set "
                             "opentelemetry-logback-appender.version to the opentelemetry-logback-appender-1.0 "
                             "release built for the "
                             "opentelemetry.version Boot manages (appender 2.N for API 1.(N+34))")
    if format_name == "Spotless" and "spotless" not in declared and CHECKSTYLE.search(declared):
        changes.lines.append(f"{'note':8} the build runs Checkstyle: check its rules agree with palantir-java-format "
                             "(4-space indent, 120 columns), or Spotless and Checkstyle fail each other's output")
    if own_checks:
        changes.lines.append(
            f"{'note':8} kept {'the build' if gradle else 'pom.xml'}'s own Error Prone, so the harness adds neither its "
            "Error Prone nor its NullAway"
            + ("; yours turns off Error Prone's own checks (-XepDisableAllChecks), such as equals without hashCode, "
               "which the harness's rules leave to Error Prone" if re.search(r"(?i)disableAllChecks", own_checks) else "")
            + ". To take the harness's instead, remove yours and rerun with --nullaway all")
    elif nullaway == "off":
        changes.lines.append(f"{'note':8} left NullAway out: {without_nullaway_why}, and Error Prone compiles only on "
                             "JDK 21.0.8 or later. Building on JDK 21.0.8 or later already? Rerun with --nullaway all, "
                             "or --nullaway marked" if without_nullaway_why else
                             f"{'note':8} left NullAway out: --nullaway all checks every class for nulls at compile, "
                             "--nullaway marked only @NullMarked packages")
    if not guardrails:
        changes.lines.append(f"{'note':8} left the agent guardrails out: --guardrails adds the hooks that run the rules "
                             "when an agent's turn ends and refuse edits to them, and the CI check behind them")
    if nullaway == "marked":
        marked, total = null_marked_packages(project, base_package)
        changes.lines.append(f"{'note':8} NullAway checks only @NullMarked packages: {marked} of {total} under "
                             f"{base_package} are marked" + ("; nothing is checked until one is" if not marked else "")
                             + "; pass --nullaway all to check every class")

    existing_boundary_test = next((path for path in (project / "src" / "test").rglob("*.java")
                                   if path.name != "ModuleBoundariesTests.java"
                                   and not (path.name == SUPPORT_OF["ModuleBoundariesTests.java"]
                                            and (path.parent / "ModuleBoundariesTests.java").exists())
                                   and "ApplicationModules.of(" in path.read_text(encoding="utf-8", errors="replace")),
                                  None)
    if gradle:
        settings = "\n".join((project / name).read_text(encoding="utf-8")
                             for name in ("settings.gradle.kts", "settings.gradle") if (project / name).exists())
        project_name = gradle_value(settings, (r"rootProject\.name\s*=\s*[\"']([^\"']+)",), project.name)
    else:
        model = maven_model(build_file)
        project_name = project.name if model is None else model.findtext("{*}artifactId", project.name).strip()
    values = {
        "{{PROJECT_NAME}}": project_name,
        "{{BOOT_VERSION}}": boot_version or ("3" if boot3 else "4"),
        "{{JAVA_VERSION}}": java_version,
        "{{BUILD_JDK}}": build_jdk(java_version) if nullaway != "off" or own_checks else java_version,
        "{{BASE_PACKAGE}}": base_package,
        "{{TEST_PACKAGE}}": base_package,
        "{{APP_CLASS}}": app_reference(app_package, app_class),
        "{{HAS_MODULES}}": str(modules or has_modules).lower(),
        "{{MODULES}}": ", ".join(f'"{name}"' for name in names),
        "{{NOT_MODULES}}": ", ".join(f'"{name}"' for name in others),
        "{{MODULES_ARE}}": (f"The modules, under `{base_package}`, are " + ", ".join(f"`{name}`" for name in names)
                            + ", and each package added beside one." if names
                            else f"Each direct subpackage of `{base_package}` is a module."),
        "{{MODULE_PARENT}}": module_parent,
        "{{MODULE_PARENT_PATH}}": module_parent.replace(".", "/"),
        "{{BASE_PATH}}": base_package.replace(".", "/"),
        "{{PROJECT_DIR}}": folder or ".",
        "{{NULLAWAY_CHECKED}}": nullaway_checked(nullaway, base_package),
        "{{FORMATTER}}": format_name,
        "{{FORMAT_APPLY}}": format_apply,
        "{{BUILD_TOOL}}": tool,
        "{{BUILD_FILE}}": build_file.name,
        "{{WRAPPER}}": "./gradlew" if gradle else "./mvnw",
        "{{WRAPPER_WINDOWS}}": "./gradlew.bat" if gradle else "./mvnw.cmd",
        "{{VERIFY}}": "./gradlew build" if gradle else "./mvnw verify",
        "{{VERIFY_WINDOWS}}": "gradlew.bat build" if gradle else "mvnw.cmd verify",
        "{{CI_VERIFY}}": "./gradlew build" if gradle else "./mvnw -B verify",
        "{{RUN_WITH_PROFILE}}": ("./gradlew bootRun --args='--spring.profiles.active=observability'" if gradle
                                 else "./mvnw spring-boot:run -Dspring-boot.run.profiles=observability"),
    }
    # What AGENTS.md and the project skills say follows the areas this run leaves installed.
    # This run may be the one that adds the test starter.
    builds_with = (declared if gradle else declared_part(declared)) + "".join(f'\n"{item}"' for item in seed_dependencies)
    fresh_entities = "tests" in described and all(needed.search(builds_with) for needed in FRESH_ENTITIES_NEEDS)
    installed = {"observability": has_pack, "failure-filter": bool(has_pack and USES_TOMCAT.search(declared)),
                 "leak-check": True, "fresh-entities": fresh_entities and not changes.left_out(
                     f"src/test/java/{base_package.replace('.', '/')}/{FRESH_ENTITIES}.java"),
                 "shared-tests": tests_chosen, "parallel-tests": parallel,
                 "nullaway": nullaway != "off", "guardrails": guardrails, "flyway": "flyway" in declared.lower(),
                 **{f"{area}-area": area in described for area in AREAS}}

    def render(text: str, with_modules: bool = modules) -> str:
        text = MODULE_BLOCK.sub(lambda match: match.group(1) if with_modules else "", text)
        text = PACK_BLOCK.sub(lambda match: match.group(3) if installed[match.group(1)] else "", text)
        text = BUILD_BLOCK.sub(lambda match: match.group(2) if match.group(1) == tool else "", text)
        if not format_name:
            text = re.sub(r".*\{\{FORMATTER}}.*\n", "", text)
        text = re.sub(r"^\{\{APP_IMPORT}}\n", f"import {app_package}.{app_class};\n"
                      if app_package != base_package and app_reference(app_package, app_class) == app_class else "",
                      text, flags=re.M)
        for placeholder, value in values.items():
            text = text.replace(placeholder, value)
        return text

    facts = differences(project)
    agents_template = with_differences(render((ASSETS / "project" / "AGENTS.md").read_text(encoding="utf-8")), facts)
    agents = project / "AGENTS.md"
    if not agents.exists():
        changes.write("AGENTS.md", agents_template, "added")
    elif "## Done means verify passes" in (current := agents.read_text(encoding="utf-8")):
        updated = render(current)
        # The line naming the Java and the JDK, and the one on null checks, follow the build.
        header = re.compile(r"^Spring Boot .+ on Java .+, built on JDK .+\. Base package: .+$", re.M)
        updated = header.sub(lambda _: header.search(agents_template).group(0), updated, count=1)
        old_layout = "| Gate | Fails when | Fix |" in updated
        checked = [nullaway_checked(mode, base_package) for mode in ("all", "marked")]
        if nullaway == "off":
            scope = "|".join(map(re.escape, checked))
            updated = re.sub(rf"^(?:Null checks: (?:{scope}) .*\n\n|\| NullAway, at compile \| (?:{scope}) .*\n)", "", updated,
                             flags=re.M)
        else:
            updated = re.sub(rf"^(Null checks: |\| NullAway, at compile \| )(?:{'|'.join(map(re.escape, checked))}) ",
                             lambda found: f"{found[1]}{nullaway_checked(nullaway, base_package)} ", updated, flags=re.M)
            null_checks = next(line for line in agents_template.splitlines() if line.startswith("Null checks: "))
            if not old_layout and "Null checks: " not in updated:
                # Before the paragraph on logging, which began with "Log ERROR when" up to 2.11.
                updated = re.sub(r"^(?=Log (?:ERROR when|internal ids))", lambda _: f"{null_checks}\n\n", updated, count=1, flags=re.M)
        migrations = next((line for line in agents_template.splitlines() if line.startswith("- Never edit a migration")), "")
        if migrations and "- Never edit a migration" not in updated:
            # In a team's own file the harness's section ends before "How to work here".
            at = next((place for heading in ("<!-- harness:end -->", "\n## How to work here")
                       if (place := updated.find(heading)) >= 0), len(updated))
            updated = f"{updated[:at]}{migrations}\n{updated[at:]}"
        # The rerun removes this skill, so nothing may point to it.
        updated = re.sub(r"^- .*: `db-migration`\n", "", updated, flags=re.M)
        updated = with_differences(updated, facts)
        if updated != current:
            changes.write("AGENTS.md", updated, "patched")
        elif not modules and "A module's top-level package is its API" in current:
            changes.keep("AGENTS.md", "has the harness section; remove its Modules section by hand")
        else:
            changes.keep("AGENTS.md", "has the harness section")
        if old_layout:
            changes.lines.append(f"{'note':8} AGENTS.md still explains every gate, and reruns no longer add or change its gates. The project "
                                 f"skills {', '.join(PROJECT_SKILLS[:3])} hold them now: shorten the harness's sections to those in "
                                 f"{(ASSETS / 'project' / 'AGENTS.md').as_posix()} and keep what the team wrote")
        if has_pack and "docs/observability.md" not in current:
            changes.lines.append(f"{'note':8} AGENTS.md doesn't mention the observability pack; add its lines "
                                 "from the template by hand")
    else:
        # A team with its own AGENTS.md has its own way of working: it gets the gates and how to write tests here.
        section = agents_template[agents_template.index("## Done means"):agents_template.index("## How to work here")]
        existing = agents.read_text(encoding="utf-8").rstrip("\n")
        changes.write("AGENTS.md", f"{existing}\n\n<!-- harness:begin -->\n{section.rstrip()}\n<!-- harness:end -->\n",
                      "patched")

    if folder:
        pointer = (f"The rules and build gates for `{folder}/` are in `{folder}/AGENTS.md`. Read it before you change "
                   "anything there.\n")
        root_agents = root / "AGENTS.md"
        present = root_agents.read_text(encoding="utf-8") if root_agents.exists() else ""
        if f"{folder}/AGENTS.md" in present:
            changes.keep(at_root("AGENTS.md"), f"points to {folder}/AGENTS.md")
        else:
            lead = present.rstrip("\n") + "\n\n" if present else ""
            changes.write(at_root("AGENTS.md"), lead + pointer, "patched" if present else "added")

    # Claude Code's settings and Codex's hooks file register the same two scripts, merged into what the team has.
    templates = (ASSETS / "project" / ".claude" / "settings.json", ASSETS / "project" / ".codex" / "hooks.json")
    for template in templates if guardrails else ():
        wanted_settings = json.loads(render(template.read_text(encoding="utf-8")))
        gone = [hook for hook in HOOKS if changes.left_out(at_root(hook))]
        wanted_settings["hooks"] = {event: kept for event, groups in wanted_settings["hooks"].items() if (kept := [
            group for group in groups if not any(name in hook["command"] for name in gone for hook in group["hooks"])])}
        if folder:
            for event in ("SessionStart", "Stop"):
                for group in wanted_settings["hooks"].get(event, []):
                    for hook in group["hooks"]:
                        hook["command"] += f' "{folder}"'
        settings = at_root(template.relative_to(ASSETS / "project"))
        if not (project / settings).exists():
            changes.write(settings, json.dumps(wanted_settings, indent=2) + "\n", "added")
            continue
        try:
            current = json.loads((project / settings).read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            current = None
        if not isinstance(current, dict):
            changes.keep(settings, f"not valid JSON; merge {template} by hand")
            continue
        merged = merge_settings(current, wanted_settings)
        if merged == current:
            changes.keep(settings, "has the harness entries")
        else:
            changes.write(settings, json.dumps(merged, indent=2) + "\n", "patched")
    for hook in HOOKS if guardrails else ():
        changes.own(at_root(hook), (ASSETS / "project" / hook).read_text(encoding="utf-8"), ASSETS / "project" / hook)
    if (ungoverned or dangling) and unregistered:
        for template in templates:
            settings = root / template.relative_to(ASSETS / "project")
            current = json.loads(settings.read_text(encoding="utf-8")) if settings.exists() else {}
            merged = merge_settings(current, {}, unregistered)
            if merged.get("hooks") != current.get("hooks", {}):
                changes.write(at_root(settings.relative_to(root)), json.dumps(merged, indent=2) + "\n", "patched")
    if ungoverned:
        for owned in (*HOOKS, *INTEGRITY):
            changes.disown(at_root(owned), (ASSETS / "project" / owned).read_text(encoding="utf-8"),
                           "--no-guardrails doesn't use it")
        if any("springboot-architecture" in (root / name).read_text(encoding="utf-8")
               for name in [".claude/settings.json"] if (root / name).exists()):
            changes.lines.append(f"{'note':8} .claude/settings.json still allows the wrapper and lists this plugin; remove "
                                 "those entries by hand if the team doesn't want them")

    if (root / "REVIEW.md").exists():
        changes.keep(at_root("REVIEW.md"), "the team's review guide")
    else:
        changes.write(at_root("REVIEW.md"), render((ASSETS / "project" / "REVIEW.md").read_text(encoding="utf-8")), "added")

    claude_md = project / "CLAUDE.md"
    if not claude_md.exists():
        changes.write("CLAUDE.md", "@AGENTS.md\n", "added")
    elif "@AGENTS.md" in claude_md.read_text(encoding="utf-8"):
        changes.keep("CLAUDE.md", "already imports AGENTS.md")
    else:
        changes.write("CLAUDE.md", "@AGENTS.md\n\n" + claude_md.read_text(encoding="utf-8"), "patched")

    # Gradle's Error Prone plugin forks the compiler with these flags itself.
    if not gradle and nullaway != "off":
        jvm_config = project / ".mvn" / "jvm.config"
        wanted = (ASSETS / "project" / ".mvn" / "jvm.config").read_text(encoding="utf-8").splitlines()
        present = jvm_config.read_text(encoding="utf-8").splitlines() if jvm_config.exists() else []
        missing = [line for line in wanted if line not in present]
        if missing:
            changes.write(".mvn/jvm.config", "\n".join(present + missing) + "\n", "patched" if present else "added")
        else:
            changes.keep(".mvn/jvm.config", "has the Error Prone flags")

    test_dir = Path("src/test/java", *base_package.split("."))
    tests = ["HarnessSupport.java", "RuleChoices.java", "ConfigurationKeysTests.java", "CodeRulesTests.java", "DesignRulesTests.java",
             "BuildSetupTests.java", "UnusedCodeTests.java"]
    if modules:
        tests.append("ModuleBoundariesTests.java")
        if others:
            changes.lines.append(f"{'note':8} not checked as modules: {', '.join(others)}")
        if existing_boundary_test:
            changes.lines.append(
                f"{'note':8} {existing_boundary_test.relative_to(project).as_posix()} also verifies modules. "
                "ModuleBoundariesTests adds the violation record and the unused allowedDependencies check; remove "
                "the other test's verify() call, and keep it only for Documenter or module tests")
    else:
        changes.disown_together([((test_dir / name).as_posix(), render((ASSETS / "tests" / name).read_text(encoding="utf-8"), True))
                                 for name in ("ModuleBoundariesTests.java", SUPPORT_OF["ModuleBoundariesTests.java"])],
                                "--no-modules doesn't use it")
    rule_areas = areas if areas is not None else installed_rule_areas(project / test_dir)
    for test in tests:
        text = render((ASSETS / "tests" / test).read_text(encoding="utf-8"))
        if test in RULE_TEST_FILES and rule_areas is not None:
            if not rule_areas & {"tests", "design"}:
                # Only those parts read the test classes, which takes seconds: not worth it for this one rule.
                text = text.replace(".check(productionAndTests())", ".check(MAIN)")
            text = keep_rules(text, test.removesuffix(".java"), rule_areas)
        if boot3:
            text = keep_rules(text, test.removesuffix(".java"), frozenset(AREAS), BOOT4_ONLY_RULES)
        support = SUPPORT_OF.get(test)
        support_text = (without_unused_support(render((ASSETS / "tests" / support).read_text(encoding="utf-8")), text)
                        if support else "")
        if test in RULE_TEST_FILES and "@Test" not in text:
            changes.disown_together([((test_dir / test).as_posix(), text), ((test_dir / support).as_posix(), support_text)],
                                    "none of the areas chosen has a rule in it")
            continue
        changes.own_together([((test_dir / test).as_posix(), text, ASSETS / "tests" / test)]
                             + ([((test_dir / support).as_posix(), support_text, ASSETS / "tests" / support)] if support else []))
    for relative, text in seeded.items():
        changes.write(relative, text, "patched" if (project / relative).exists() else "added")
    if seed_note:
        changes.lines.append(seed_note)
    if rule_areas is not None and set(AREAS) - rule_areas - {"modules", "null-safety"}:
        changes.lines.append(f"{'note':8} rule tests leave out "
                             f"{', '.join(sorted(set(AREAS) - rule_areas - {'modules', 'null-safety'}))}; "
                             "rerun with --areas to add them")

    properties = Path("src/test/resources/archunit.properties")
    wanted = (ASSETS / "tests" / "archunit.properties").read_text(encoding="utf-8").splitlines()
    present = (project / properties).read_text(encoding="utf-8").splitlines() if (project / properties).exists() else []
    keys = {line.split("=", 1)[0].strip() for line in present if "=" in line}
    missing = [line for line in wanted if line.split("=", 1)[0] not in keys]
    if missing:
        changes.write(properties.as_posix(), "\n".join(present + missing) + "\n", "patched" if present else "added")
    elif any(line.replace(" ", "") == "freeze.store.default.allowStoreCreation=true" for line in present):
        changes.keep(properties.as_posix(), "allowStoreCreation=true records every new rule's violations as accepted; "
                                            "set it to false and record a baseline with baseline.py")
    else:
        changes.keep(properties.as_posix(), "configures the ArchUnit freeze store")

    workflows = root / ".github" / "workflows"
    ours = next((name for name in (WORKFLOW, ".github/workflows/harness-verify.yml") if name in changes.lock), None)
    found = sorted(workflows.glob("*.y*ml")) if workflows.is_dir() else []
    tests_are_enough = not gradle and ends_at_test(patched)
    runs_build = next((path for path in found if runs_gates(path.read_text(encoding="utf-8", errors="replace"), gradle,
                                                            folder, tests_are_enough)), None)
    partial = [path.name for path in found if path != runs_build and re.search(
        r"\bgradlew?\b" if gradle else r"\bmvnw?\b", path.read_text(encoding="utf-8", errors="replace"))]
    for integrity in INTEGRITY if guardrails else ():
        changes.own(at_root(integrity), (ASSETS / "project" / integrity).read_text(encoding="utf-8"),
                    ASSETS / "project" / integrity)
    # One job builds one folder: a second module must not take it from the first.
    builds = pom_value((root / ours).read_text(encoding="utf-8"), r"working-directory: *([^\n]+)", "").strip("\"' ") \
        if ours and (root / ours).exists() else ""
    if builds and builds != (folder or ".") and (root / builds).is_dir():
        built = "the root project" if builds == "." else builds
        changes.keep(at_root(ours), f"builds {built}")
        changes.lines.append(f"{'note':8} {Path(ours).name} builds {built}, so CI doesn't run "
                             f"{folder or 'the root project'}'s rules. Add a job for it to a workflow of the team's")
    elif ours:
        changes.own(at_root(ours), render((ASSETS / "project" / WORKFLOW).read_text(encoding="utf-8")),
                    ASSETS / "project" / WORKFLOW)
    elif runs_build:
        old = old_jdks(runs_build.read_text(encoding="utf-8", errors="replace")) if nullaway != "off" else []
        changes.keep(at_root(runs_build.relative_to(root)), f"already runs {tool.capitalize()} in CI" + (
            f", but on JDK {', '.join(old)}; Error Prone needs 21.0.8 or later, so set java-version to {BUILD_JDK}"
            if old else ""))
    else:
        target = WORKFLOW if not (root / WORKFLOW).exists() else ".github/workflows/harness-verify.yml"
        changes.own(at_root(target), render((ASSETS / "project" / WORKFLOW).read_text(encoding="utf-8")),
                    ASSETS / "project" / WORKFLOW)
        if partial:
            changes.lines.append(f"{'note':8} {', '.join(partial)} runs {tool.capitalize()} but not the gates on "
                                 f"every pull request, so {target} does")

    if not modules:
        text = render(skill_template("add-module").read_text(encoding="utf-8"), True)
        for skills_dir in SKILL_DIRS:
            changes.disown(f"{skills_dir}/add-module/SKILL.md", text, "--no-modules doesn't use it")
    for skills_dir in SKILL_DIRS:
        for skill in RETIRED_SKILLS:
            if (relative := f"{skills_dir}/{skill}/SKILL.md") in {Path(os.path.relpath(root / key, project)).as_posix()
                                                                   for key in changes.lock}:
                changes.disown(relative, "", "the harness no longer copies it into projects")
    for skill in (["add-module"] if modules else []) + [*PROJECT_SKILLS]:
        text = render(skill_template(skill).read_text(encoding="utf-8")).replace("; |", " |")
        # A rule test none of the chosen areas has a rule in isn't installed, and neither is its row.
        for name in RULE_TEST_FILES[:3]:
            if not described & areas_in(ASSETS / "tests" / name):
                text = re.sub(rf"^\| `{name.removesuffix('.java')}` \|.*\n", "", text, flags=re.M)
        if not seeded and not (project / seed_dir / "IntegrationTest.java").exists():
            # Nothing was seeded, so the project's own shared setup stands where these annotations would.
            text = text.replace(
                "a repository test `@PersistenceTest`, a test of the whole app `@IntegrationTest`",
                "a repository test or a test of the whole app the annotation or base class the project's others share").replace(
                "starts from the reset `@IntegrationTest` runs: don't add `@Transactional` to it",
                "on a real port commits what it writes: don't add `@Transactional` to it")
        for skills_dir in SKILL_DIRS:
            changes.own(f"{skills_dir}/{skill}/SKILL.md", text, skill_template(skill))
    apply_leak_check(project, changes, render, True if parallel else (False if parallel_tests is False else None))
    apply_fresh_entities(project, changes, render, fresh_entities)
    if observability:
        if asked_for_pack:
            changes.asked |= set(changes.lock)  # Only the pack's files are written from here on.
        apply_observability(project, changes, render, declared)
    attributes = root / ".gitattributes"
    present = attributes.read_text(encoding="utf-8") if attributes.exists() else ""
    lead = "" if not present or present.endswith("\n") else "\n"
    shell = "" if not guardrails or re.search(r"^\*\.sh\s.*eol=lf", present, re.M) else lead + "*.sh text eol=lf\n"
    folder = Path(os.path.relpath(project / test_dir, root)).as_posix() + "/"
    wanted = collapse_installed(present + shell, changes.current, set(changes.lock), folder)
    if wanted == present:
        changes.keep(at_root(".gitattributes"), "up to date")
    else:
        changes.write(at_root(".gitattributes"), wanted, "patched" if present else "added")
    changes.save_lock()
    if subprocess.run(["git", "-C", str(root), "check-ignore", "-q", LOCK], capture_output=True).returncode == 0:
        changes.lines.append(f"{'note':8} .gitignore leaves out {LOCK}, which says which files are the harness's: without "
                             f"it in git, a rerun from another clone updates none of them. Commit it with git add -f {LOCK}")
    return changes.lines


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("project")
    parser.add_argument("--base-package", help="Package NullAway checks; defaults to the @SpringBootApplication package")
    parser.add_argument("--dry-run", action="store_true", help="Report what would change without writing")
    parser.add_argument("--modules", nargs="?", const=True, type=module_list, metavar="NAMES",
                        help="Check the packages under the base package as Spring Modulith modules, or only NAMES, such as "
                             "orders,modules.billing. Default: only where the project declares modules. A rerun keeps the "
                             "last install's choice")
    parser.add_argument("--no-modules", dest="modules", action="store_false", default=None, help="Don't check them")
    parser.add_argument("--nullaway", choices=("all", "marked"),
                        help="Adds null checks at compile: 'all' checks every class under the base package; 'marked' "
                             "checks only packages with @NullMarked, so an existing codebase adopts it package by "
                             "package. A first install without the flag leaves them out, and a rerun without it keeps the "
                             "pom's current mode")
    parser.add_argument("--observability", action=argparse.BooleanOptionalAction,
                        help="--observability adds the observability pack, which a first install leaves out; "
                             "--no-observability doesn't add it, and a rerun with it leaves an installed "
                             "pack in place. A rerun without either flag keeps the last install's choice")
    parser.add_argument("--guardrails", action=argparse.BooleanOptionalAction,
                        help="--guardrails adds the Claude Code and Codex hooks, which run the fast gates when a turn ends "
                             "and refuse destructive git commands and edits to the rules, this plugin's entry in the "
                             "shared settings, and the CI check that fails a pull request which weakens a rule; "
                             "--no-guardrails removes them. A first install leaves them out, and a rerun without "
                             "either flag keeps what is there")
    parser.add_argument("--formatter", action=argparse.BooleanOptionalAction,
                        help="--formatter adds Spotless with palantir-java-format to a build that has no formatter; "
                             "--no-formatter doesn't. Without either flag a first install adds it, unless --areas "
                             "names parts, and a rerun keeps what is there. A build's own formatter always stays")
    parser.add_argument("--parallel-tests", action=argparse.BooleanOptionalAction,
                        help="--parallel-tests runs test classes side by side in one JVM, with Spring tests taking "
                             "turns (junit-platform.properties); off by default. --no-parallel-tests turns it off. A "
                             "rerun without either flag keeps the last install's choice")
    parser.add_argument("--areas", help="Comma-separated parts to install, of " + ",".join(AREAS) + " (default all). "
                                        "On a rerun they are added to the parts installed")
    parser.add_argument("--replace-areas", action="store_true",
                        help="With --areas on a rerun: install exactly the parts named, removing the rules of the "
                             "others, and switch off modules, observability and full NullAway unless named")
    parser.add_argument("--boot3", action="store_true",
                        help="Spring Modulith 1.4, no observability pack, and none of the rules that only hold on Boot "
                             "4; on by itself when the build declares Spring Boot 3")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    areas = None
    if args.areas:
        areas = {area.strip() for area in args.areas.split(",") if area.strip()}
        if unknown := areas - set(AREAS):
            parser.error(f"unknown areas {', '.join(sorted(unknown))}; choose from {', '.join(AREAS)}")
    elif args.replace_areas:
        parser.error("--replace-areas needs --areas")
    if args.boot3:
        args.observability = False
    for line in apply(Path(args.project).resolve(), args.base_package, args.dry_run, args.modules,
                      args.nullaway, args.observability, areas, args.boot3, args.parallel_tests, args.replace_areas,
                      args.guardrails, args.formatter):
        print(line)
    project = Path(args.project).resolve()
    tool, build_file = build_of(project)
    if tool == "gradle":
        wrapper, verify, add_wrapper = "./gradlew", "./gradlew build", "gradle wrapper"
        script = project / GRADLE_SCRIPT
        goal = gradle_formatter(gradle_declared(project, build_file),
                                script.read_text(encoding="utf-8") if script.exists() else "")[1]
    else:
        wrapper, verify, add_wrapper = "./mvnw", "./mvnw verify", "mvn wrapper:wrapper"
        goal = formatter(build_file.read_text(encoding="utf-8"))[1]
    if not (project / wrapper[2:]).exists():
        print(f"\nWARNING: no {tool.capitalize()} wrapper here, and AGENTS.md and CI call {wrapper}. "
              f"Add it with: {add_wrapper}")
    if not args.dry_run:
        built = (project / GRADLE_SCRIPT if tool == "gradle" else build_file).read_text(encoding="utf-8")
        print("\nNext: " + (f"{wrapper} {goal}, then " if goal else "") + verify
              + (", and fix what NullAway reports." if "NullAway" in built else "."))


if __name__ == "__main__":
    main()
