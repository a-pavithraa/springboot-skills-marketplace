"""Regression tests for spring-boot-team-harness/scripts/apply_harness.py.

Run from the repository root:
    python3 -m unittest discover -s tests/scripts -v
"""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import temp_folders  # removes the folders mkdtemp makes, at exit

SKILL = Path(__file__).resolve().parents[2] / "plugins/springboot-architecture/skills/spring-boot-team-harness"
SCRIPT = SKILL / "scripts/apply_harness.py"
NS = {"m": "http://maven.apache.org/POM/4.0.0"}


# What a first install leaves out until asked.
FULL = ("--guardrails", "--modules", "--nullaway", "all")


def fake_jdk(version: str) -> str:
    """A JAVA_HOME whose release file names this version, for the installer's look at the machine's JDK."""
    home = Path(tempfile.mkdtemp())
    (home / "release").write_text(f'JAVA_VERSION="{version}"\n', encoding="utf-8")
    return str(home)


def setUpModule():
    # A pom with no Java target of its own falls back to the machine's JDK: pin it, whatever this machine has.
    global SAVED_JAVA_HOME
    SAVED_JAVA_HOME = os.environ.get("JAVA_HOME")
    os.environ["JAVA_HOME"] = fake_jdk("25.0.1")


def tearDownModule():
    shutil.rmtree(os.environ["JAVA_HOME"], ignore_errors=True)
    if SAVED_JAVA_HOME is None:
        del os.environ["JAVA_HOME"]
    else:
        os.environ["JAVA_HOME"] = SAVED_JAVA_HOME


def pom(body: str) -> str:
    return textwrap.dedent("""
        <?xml version="1.0" encoding="UTF-8"?>
        <project xmlns="http://maven.apache.org/POM/4.0.0">
          <modelVersion>4.0.0</modelVersion>
          <parent>
            <groupId>org.springframework.boot</groupId>
            <artifactId>spring-boot-starter-parent</artifactId>
            <version>4.1.1</version>
          </parent>
          <artifactId>orders</artifactId>
        """).lstrip() + textwrap.dedent(body) + "</project>\n"


STANDARD = pom("""
  <properties>
    <java.version>25</java.version>
  </properties>
  <dependencies>
    <dependency>
      <groupId>org.springframework.boot</groupId>
      <artifactId>spring-boot-starter-webmvc</artifactId>
    </dependency>
  </dependencies>
  <build>
    <plugins>
      <plugin>
        <groupId>org.springframework.boot</groupId>
        <artifactId>spring-boot-maven-plugin</artifactId>
      </plugin>
    </plugins>
  </build>
""")


MAPSTRUCT_COMPILER = """      <plugin>
        <groupId>org.apache.maven.plugins</groupId>
        <artifactId>maven-compiler-plugin</artifactId>
        <configuration>
          <annotationProcessorPaths>
            <path>
              <groupId>org.mapstruct</groupId>
              <artifactId>mapstruct-processor</artifactId>
              <version>1.6.3</version>
            </path>
          </annotationProcessorPaths>
          <compilerArgs>
            <arg>-Amapstruct.defaultComponentModel=spring</arg>
          </compilerArgs>
        </configuration>
      </plugin>
"""


def plugin(name: str, executions: str = "") -> str:
    return (f"<plugin><groupId>org.example</groupId><artifactId>{name}</artifactId>"
            + (f"<executions>{executions}</executions>" if executions else "") + "</plugin>")


def with_plugins(text: str, plugins: str) -> str:
    return add_after(text, "<plugins>", plugins)


def add_after(text: str, anchor: str, addition: str) -> str:
    """Insert addition after the first anchor; fail loudly if the anchor is missing."""
    assert anchor in text, anchor
    return text.replace(anchor, anchor + addition, 1)


FLYWAY = """    <dependency>
      <groupId>org.flywaydb</groupId>
      <artifactId>flyway-core</artifactId>
    </dependency>
"""


def project_skill(root: Path, name: str = "harness-gates") -> str:
    return (root / ".claude/skills" / name / "SKILL.md").read_text(encoding="utf-8")


class ApplyHarnessTests(unittest.TestCase):

    def project(self, pom_text: str, extra: dict[str, str] | None = None) -> Path:
        root = Path(tempfile.mkdtemp())
        (root / "pom.xml").write_text(pom_text, encoding="utf-8")
        app = root / "src/main/java/com/acme/orders/OrdersApplication.java"
        app.parent.mkdir(parents=True)
        app.write_text("package com.acme.orders;\n\n@SpringBootApplication\nclass OrdersApplication {}\n", encoding="utf-8")
        for relative, text in (extra or {}).items():
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_text(text, encoding="utf-8")
        return root

    def test_a_compiler_plugin_that_shares_its_line_is_refused_and_the_pom_stays(self):
        compiler = "<plugin><artifactId>maven-compiler-plugin</artifactId></plugin>"
        for plugins in (f"<plugins>{compiler}\n    </plugins>", f"<plugins>\n      {compiler}<plugin><artifactId>x</artifactId></plugin>\n    </plugins>"):
            pom = STANDARD.replace("</project>", f"  <build>\n    {plugins}\n  </build>\n</project>") if "<build>" not in STANDARD \
                else re.sub(r"<plugins>.*?</plugins>", lambda _: plugins, STANDARD, count=1, flags=re.S)
            root = self.project(pom)
            result = self.run_script(root, "--nullaway", "all")
            self.assertEqual(1, result.returncode)
            self.assertIn("where the script can't merge it", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(pom, (root / "pom.xml").read_text(encoding="utf-8"))

    def test_error_prones_warnings_are_off_where_a_warning_fails_the_build(self):
        plugin = ("<plugin><artifactId>{}</artifactId><configuration><failOnWarning>true</failOnWarning></configuration>"
                  "</plugin>").format
        for setting, expected in ((plugin("maven-compiler-plugin"), True), (plugin("maven-dependency-plugin"), False),
                                  (f"<!-- {plugin('maven-compiler-plugin')} -->", False),
                                  ("<!-- --><arg>-Werror</arg>", True)):
            root = self.project(STANDARD.replace("</project>", "  <profiles><profile><id>strict</id><build><plugins>"
                                                 f"{setting}</plugins></build></profile></profiles>\n</project>"))
            self.assertEqual(self.run_script(root, "--nullaway", "all").returncode, 0)
            pom = (root / "pom.xml").read_text(encoding="utf-8")
            self.assertEqual(expected, "-Xplugin:ErrorProne -XepDisableAllWarnings " in pom, setting)

    def test_a_rerun_switches_the_warnings_off_once_the_build_fails_on_them(self):
        root = self.project(STANDARD)
        self.run_script(root, "--nullaway", "all")
        pom = root / "pom.xml"
        pom.write_text(pom.read_text(encoding="utf-8").replace("</project>", "  <profiles><profile><id>ci</id><properties>"
                       "<maven.compiler.failOnWarning>true</maven.compiler.failOnWarning></properties></profile></profiles>\n"
                       "</project>"), encoding="utf-8")
        for _ in range(2):
            self.assertEqual(self.run_script(root).returncode, 0)
            self.assertEqual(1, pom.read_text(encoding="utf-8").count("-XepDisableAllWarnings"))

    def run_script(self, root: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(SCRIPT), str(root), *args], capture_output=True, text=True,
                              encoding="utf-8")

    def model(self, root: Path) -> ET.Element:
        return ET.parse(root / "pom.xml").getroot()

    def test_adds_gates_to_the_project_level_sections(self):
        root = self.project(STANDARD)
        self.assertEqual(self.run_script(root, *FULL).returncode, 0)
        project = self.model(root)
        artifacts = [a.text for a in project.findall("m:dependencies/m:dependency/m:artifactId", NS)]
        self.assertIn("spring-modulith-starter-test", artifacts)
        self.assertIn("jspecify", artifacts)
        plugins = [a.text for a in project.findall("m:build/m:plugins/m:plugin/m:artifactId", NS)]
        self.assertEqual(plugins, ["spring-boot-maven-plugin", "maven-compiler-plugin", "spotless-maven-plugin"])
        bom = project.find("m:dependencyManagement/m:dependencies/m:dependency/m:artifactId", NS)
        self.assertEqual(bom.text, "spring-modulith-bom")
        self.assertEqual(project.find("m:properties/m:harness.base-package", NS).text, "com.acme.orders")

    def test_adds_a_review_guide_and_keeps_the_teams_own(self):
        root = self.project(STANDARD)
        self.run_script(root)
        self.assertIn("## Failures: report every break of these", (root / "REVIEW.md").read_text(encoding="utf-8"))

        own = self.project(STANDARD, {"REVIEW.md": "# Our review rules\n"})
        result = self.run_script(own)
        self.assertEqual((own / "REVIEW.md").read_text(encoding="utf-8"), "# Our review rules\n")
        self.assertIn("kept     REVIEW.md", result.stdout)

    def test_dependencies_inside_dependency_management_are_not_mistaken_for_the_project_list(self):
        root = self.project(pom("""
  <dependencyManagement>
    <dependencies>
      <dependency>
        <groupId>org.testcontainers</groupId>
        <artifactId>testcontainers-bom</artifactId>
        <version>2.0.5</version>
        <type>pom</type>
        <scope>import</scope>
      </dependency>
    </dependencies>
  </dependencyManagement>
  <dependencies>
    <dependency>
      <groupId>org.springframework.boot</groupId>
      <artifactId>spring-boot-starter-webmvc</artifactId>
    </dependency>
  </dependencies>
"""))
        self.assertEqual(self.run_script(root, *FULL).returncode, 0)
        project = self.model(root)
        managed = [a.text for a in project.findall("m:dependencyManagement/m:dependencies/m:dependency/m:artifactId", NS)]
        self.assertEqual(managed, ["testcontainers-bom", "spring-modulith-bom"])
        direct = [a.text for a in project.findall("m:dependencies/m:dependency/m:artifactId", NS)]
        self.assertIn("spring-modulith-starter-test", direct)
        self.assertEqual([p.text for p in project.findall("m:build/m:plugins/m:plugin/m:artifactId", NS)],
                         ["maven-compiler-plugin", "spotless-maven-plugin"])

    def test_the_projects_compiler_plugin_moves_to_plugin_management_and_keeps_its_processors(self):
        root = self.project(add_after(STANDARD, "<artifactId>spring-boot-maven-plugin</artifactId>\n    </plugin>\n",
                                      MAPSTRUCT_COMPILER))
        result = self.run_script(root, *FULL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("moved your maven-compiler-plugin to <pluginManagement>", result.stdout)
        build = ET.fromstring((root / "pom.xml").read_text(encoding="utf-8")).find("m:build", NS)
        managed = build.findall("m:pluginManagement/m:plugins/m:plugin", NS)
        self.assertEqual([p.find("m:artifactId", NS).text for p in managed], ["maven-compiler-plugin"])
        self.assertEqual(managed[0].find("m:configuration/m:annotationProcessorPaths/m:path/m:artifactId", NS).text,
                         "mapstruct-processor")
        compilers = [p for p in build.findall("m:plugins/m:plugin", NS)
                     if p.find("m:artifactId", NS).text == "maven-compiler-plugin"]
        self.assertEqual(len(compilers), 1)
        self.assertEqual(compilers[0].find("m:configuration/m:compilerArgs", NS).get("combine.children"), "append")
        self.assertEqual(compilers[0].find("m:configuration/m:annotationProcessorPaths", NS).get("combine.children"),
                         "append")

        result = self.run_script(root)
        self.assertIn("kept     pom.xml (harness already present)", result.stdout)

    def test_processors_found_on_the_classpath_keep_running(self):
        root = self.project(add_after(STANDARD, "<dependencies>\n",
                                      "    <dependency>\n      <groupId>org.projectlombok</groupId>\n"
                                      "      <artifactId>lombok</artifactId>\n      <optional>true</optional>\n"
                                      "    </dependency>\n    <dependency>\n      <groupId>org.mapstruct</groupId>\n"
                                      "      <artifactId>mapstruct-processor</artifactId>\n"
                                      "      <version>1.6.3</version>\n      <scope>provided</scope>\n"
                                      "    </dependency>\n"))
        self.assertEqual(self.run_script(root, "--nullaway", "all").returncode, 0)
        compiler = next(p for p in ET.fromstring((root / "pom.xml").read_text(encoding="utf-8"))
                        .findall("m:build/m:plugins/m:plugin", NS)
                        if p.find("m:artifactId", NS).text == "maven-compiler-plugin")
        paths = compiler.findall("m:configuration/m:annotationProcessorPaths/m:path", NS)
        self.assertEqual([p.find("m:artifactId", NS).text for p in paths],
                         ["lombok", "mapstruct-processor", "error_prone_core", "nullaway"])
        self.assertIsNone(paths[0].find("m:version", NS))
        self.assertEqual(paths[1].find("m:version", NS).text, "1.6.3")
        self.assertEqual(compiler.find("m:configuration/m:annotationProcessorPathsUseDepMgmt", NS).text, "true")

    def test_stops_when_the_compiler_plugin_is_both_configured_and_managed(self):
        pom_text = add_after(STANDARD, "<artifactId>spring-boot-maven-plugin</artifactId>\n    </plugin>\n",
                             MAPSTRUCT_COMPILER)
        pom_text = add_after(pom_text, "<build>\n", "<pluginManagement>\n<plugins>\n" + MAPSTRUCT_COMPILER
                             + "</plugins>\n</pluginManagement>\n")
        root = self.project(pom_text)
        result = self.run_script(root, *FULL)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("maven-compiler-plugin", result.stderr)
        self.assertNotIn("harness:begin", (root / "pom.xml").read_text(encoding="utf-8"))

    def test_compiler_plugin_in_plugin_management_is_not_a_conflict(self):
        root = self.project(STANDARD.replace(
            "  <build>\n",
            "  <build>\n    <pluginManagement>\n      <plugins>\n        <plugin>\n"
            "          <artifactId>maven-compiler-plugin</artifactId>\n        </plugin>\n      </plugins>\n"
            "    </pluginManagement>\n"))
        self.assertEqual(self.run_script(root).returncode, 0)

    def test_second_run_changes_nothing(self):
        root = self.project(STANDARD)
        self.run_script(root, *FULL)
        before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
        result = self.run_script(root)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(before, {p: p.read_bytes() for p in root.rglob("*") if p.is_file()})
        self.assertNotIn("added", result.stdout)

    def test_existing_instructions_are_kept_and_get_the_gate_section(self):
        root = self.project(STANDARD, {"AGENTS.md": "# Ours\n", "CLAUDE.md": "Use tabs.\n"})
        self.run_script(root)
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertTrue(agents.startswith("# Ours\n\n<!-- harness:begin -->\n## Done means verify passes"))
        self.assertNotIn("## Team conventions", agents)
        self.assertEqual((root / "CLAUDE.md").read_text(encoding="utf-8"), "@AGENTS.md\n\nUse tabs.\n")
        self.run_script(root)
        self.assertEqual((root / "AGENTS.md").read_text(encoding="utf-8"), agents)

    def test_project_keeps_its_spotless_modulith_and_boundary_test(self):
        existing_pom = add_after(STANDARD, "<java.version>25</java.version>\n",
                               "    <spotless.version>3.10.0</spotless.version>\n")
        existing_pom = add_after(existing_pom, "</dependency>\n", """    <dependency>
      <groupId>org.springframework.modulith</groupId>
      <artifactId>spring-modulith-starter-test</artifactId>
      <scope>test</scope>
    </dependency>
""")
        existing_pom = add_after(existing_pom, "</plugin>\n", """      <plugin>
        <groupId>com.diffplug.spotless</groupId>
        <artifactId>spotless-maven-plugin</artifactId>
      </plugin>
""")
        root = self.project(existing_pom, {
            "src/test/java/com/acme/orders/ModularityTests.java": "class ModularityTests { void v() { ApplicationModules.of(X.class).verify(); } }\n"})
        self.assertEqual(self.run_script(root, *FULL).returncode, 0)
        pom_text = (root / "pom.xml").read_text(encoding="utf-8")
        self.assertEqual(pom_text.count("<artifactId>spotless-maven-plugin</artifactId>"), 1)
        self.assertEqual(pom_text.count("<artifactId>spring-modulith-starter-test</artifactId>"), 1)
        self.assertEqual(pom_text.count("<spotless.version>"), 1)
        self.assertIn("<artifactId>maven-compiler-plugin</artifactId>", pom_text)
        self.assertTrue((root / "src/test/java/com/acme/orders/ModuleBoundariesTests.java").exists())

    def test_only_the_harness_own_module_test_is_taken_for_its_own(self):
        root = self.project(STANDARD, {"src/test/java/com/acme/arch/ModuleBoundariesSupport.java":
                                       "class ModuleBoundariesSupport { Object m = ApplicationModules.of(Object.class); }\n"})
        self.assertIn("src/test/java/com/acme/arch/ModuleBoundariesSupport.java also verifies modules",
                      self.run_script(root, "--modules").stdout)
        (root / "src/test/java/com/acme/arch/ModuleBoundariesSupport.java").unlink()
        self.assertNotIn("also verifies modules", self.run_script(root, "--modules").stdout,
                         "the harness's own support class beside its rule test")

    def test_a_project_on_formatter_maven_plugin_keeps_it_instead_of_getting_spotless(self):
        root = self.project(add_after(STANDARD, "</plugin>\n", """      <plugin>
        <groupId>net.revelc.code.formatter</groupId>
        <artifactId>formatter-maven-plugin</artifactId>
      </plugin>
"""))
        result = self.run_script(root)
        self.assertNotIn("spotless", (root / "pom.xml").read_text(encoding="utf-8"))
        self.assertIn("| formatter-maven-plugin | Code isn't formatted | Run `./mvnw formatter:format` |",
                      project_skill(root))
        self.assertIn("Next: ./mvnw formatter:format", result.stdout)

    def test_a_build_running_checkstyle_is_told_to_align_it_with_the_formatter(self):
        root = self.project(add_after(STANDARD, "</plugin>\n", """      <plugin>
        <groupId>org.apache.maven.plugins</groupId>
        <artifactId>maven-checkstyle-plugin</artifactId>
      </plugin>
"""))
        self.assertIn("the build runs Checkstyle", self.run_script(root).stdout)
        self.assertNotIn("Checkstyle", self.run_script(self.project(STANDARD)).stdout)

    def test_an_install_that_adds_a_formatter_says_so_and_names_an_editorconfig_check(self):
        result = self.run_script(self.project(STANDARD)).stdout
        self.assertIn("adds Spotless with", result)
        self.assertIn("--no-formatter", result)
        self.assertNotIn("EditorConfig", result)
        root = self.project(add_after(STANDARD, "</plugin>\n", """      <plugin>
        <groupId>org.ec4j.maven</groupId>
        <artifactId>editorconfig-maven-plugin</artifactId>
      </plugin>
"""))
        self.assertIn("the build checks .editorconfig", self.run_script(root, "--dry-run").stdout)
        self.assertNotIn("adds Spotless with", self.run_script(root, "--no-formatter").stdout)
        self.assertIn("adds Spotless with", self.run_script(root, "--formatter").stdout)
        self.assertNotIn("adds Spotless with", self.run_script(root).stdout, "a rerun adds nothing")

    def test_elements_written_on_one_line_get_their_items_inside(self):
        head, _, body = STANDARD.partition("?>\n")
        root = self.project(f"{head}?>\n" + re.sub(r">\s+<", "><", body))
        self.run_script(root)
        project = self.model(root)
        self.assertEqual([], [item.tag for item in project if "harness" in item.tag])
        for name in ("harness.base-package", "java.version"):
            self.assertIsNotNone(project.find(f"m:properties/m:{name}", NS), name)
        self.assertIn("archunit", [a.text for a in project.findall("m:dependencies/m:dependency/m:artifactId", NS)])
        self.assertIn("spotless-maven-plugin",
                      [a.text for a in project.findall("m:build/m:plugins/m:plugin/m:artifactId", NS)])

    def test_a_pom_already_running_error_prone_is_refused_in_a_profile_too(self):
        error_prone = """      <plugin>
        <artifactId>maven-compiler-plugin</artifactId>
        <configuration>
          <compilerArgs>
            <arg>-Xplugin:ErrorProne</arg>
          </compilerArgs>
        </configuration>
      </plugin>
"""
        for pom in (add_after(STANDARD, "</plugin>\n", error_prone),
                    STANDARD.replace("</project>", "  <profiles><profile><id>errorprone</id><build><plugins>\n"
                                     + error_prone + "</plugins></build></profile></profiles>\n</project>")):
            root = self.project(pom)
            result = self.run_script(root, *FULL)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("pom.xml already runs Error Prone", result.stderr)
            self.assertEqual((root / "pom.xml").read_text(encoding="utf-8"), pom)

    def test_the_harness_test_classes_are_left_out_of_a_teams_nullaway(self):
        # A team's own NullAway can compile the tests too, and the harness's test classes share the base package,
        # whose package-info marks it @NullMarked: an app built in an eval failed verify on 13 of their lines.
        # The harness's own NullAway checks main code only. @SuppressWarnings needs no JSpecify, so Boot 3 compiles it.
        for source in sorted((SKILL / "assets/tests").glob("*.java")) + [SKILL / "assets/observability/LogLeakCheck.java"]:
            text = source.read_text(encoding="utf-8")
            header = re.search(r"^((?:@.*\n)*)(?:public )?(?:final )?class \w+", text, re.M)
            self.assertIn('@SuppressWarnings("NullAway")', header.group(1), source.name)

    def test_a_pom_running_its_own_error_prone_keeps_it_and_gets_the_rest(self):
        # An app built in an eval set up NullAway itself: the harness's Error Prone beside it fails javac on a second
        # -Xplugin:ErrorProne, and refusing left the team no way in short of removing theirs.
        own = """      <plugin>
        <artifactId>maven-compiler-plugin</artifactId>
        <configuration>
          <compilerArgs>
            <arg>-Xplugin:ErrorProne -XepDisableAllChecks -Xep:NullAway:ERROR -XepOpt:NullAway:OnlyNullMarked=true</arg>
          </compilerArgs>
        </configuration>
      </plugin>
"""
        root = self.project(add_after(STANDARD, "</plugin>\n", own))
        result = self.run_script(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        pom = (root / "pom.xml").read_text(encoding="utf-8")
        self.assertEqual(pom.count("-Xplugin:ErrorProne"), 1)
        self.assertNotIn("nullaway.version", pom)
        self.assertIn("kept pom.xml's own Error Prone", result.stdout)
        self.assertIn("-XepDisableAllChecks", result.stdout, "the checks the harness leaves to Error Prone are off")
        self.assertNotIn("left NullAway out", result.stdout, "the team's NullAway runs")
        self.assertTrue((root / "src/test/java/com/acme/orders/CodeRulesTests.java").exists())
        self.assertEqual(self.run_script(root).returncode, 0)
        self.assertEqual((root / "pom.xml").read_text(encoding="utf-8"), pom)

        result = self.run_script(root, "--nullaway", "all")
        self.assertNotEqual(result.returncode, 0, "asked for the harness's NullAway beside the team's")
        self.assertIn("pom.xml already runs Error Prone", result.stderr)

        root = self.project(add_after(STANDARD, "</plugin>\n", own.replace(
            " -XepDisableAllChecks -Xep:NullAway:ERROR -XepOpt:NullAway:OnlyNullMarked=true", "")))
        result = self.run_script(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("kept pom.xml's own Error Prone", result.stdout)
        self.assertNotIn("-XepDisableAllChecks", result.stdout)

    def test_the_builds_own_error_prone_is_found_wherever_maven_reads_it(self):
        compiler = """      <plugin>
        <artifactId>maven-compiler-plugin</artifactId>
        <configuration>
          %s
        </configuration>
      </plugin>
"""
        for form in ("<compilerArgs><arg><![CDATA[-Xplugin:ErrorProne -XepDisableAllChecks]]></arg></compilerArgs>",
                     "<compilerArgument>-Xplugin:ErrorProne</compilerArgument>"):
            root = self.project(add_after(STANDARD, "</plugin>\n", compiler % form))
            result = self.run_script(root, "--nullaway", "all")
            self.assertNotEqual(result.returncode, 0, form)
            self.assertIn("pom.xml already runs Error Prone of its own", result.stderr)

        parent = textwrap.dedent("""\
            <project>
              <modelVersion>4.0.0</modelVersion>
              <parent>
                <groupId>org.springframework.boot</groupId>
                <artifactId>spring-boot-starter-parent</artifactId>
                <version>4.1.1</version>
              </parent>
              <groupId>com.acme</groupId>
              <artifactId>acme-parent</artifactId>
              <version>1</version>
              <packaging>pom</packaging>
              <build>
                <plugins>
            """) + compiler % "<compilerArgs><arg>-Xplugin:ErrorProne</arg></compilerArgs>" + "    </plugins>\n  </build>\n</project>\n"
        child = re.sub(r"<parent>.*?</parent>", "<parent><groupId>com.acme</groupId><artifactId>acme-parent</artifactId>"
                       "<version>1</version><relativePath>parent/pom.xml</relativePath></parent>", STANDARD, count=1, flags=re.S)
        self.assertNotEqual(child, STANDARD)
        root = self.project(child, {"parent/pom.xml": parent})
        result = self.run_script(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("kept pom.xml's own Error Prone", result.stdout)
        self.assertNotIn("-Xplugin:ErrorProne", (root / "pom.xml").read_text(encoding="utf-8"))

    def test_a_pom_that_gains_its_own_error_prone_beside_the_harnesss_is_refused_on_a_rerun(self):
        root = self.project(STANDARD)
        self.assertEqual(self.run_script(root, "--nullaway", "all").returncode, 0)
        pom = (root / "pom.xml").read_text(encoding="utf-8").replace(
            "</project>", "  <profiles><profile><id>ep</id><build><plugins><plugin>"
            "<artifactId>maven-compiler-plugin</artifactId><configuration><compilerArgs combine.children=\"append\">"
            "<arg>-Xplugin:ErrorProne</arg></compilerArgs></configuration></plugin></plugins></build></profile>"
            "</profiles>\n</project>")
        (root / "pom.xml").write_text(pom, encoding="utf-8")
        result = self.run_script(root)
        self.assertNotEqual(result.returncode, 0, "the harness's Error Prone would stay beside the team's")
        self.assertIn("the last install put the harness's Error Prone", result.stderr)
        self.assertEqual((root / "pom.xml").read_text(encoding="utf-8"), pom)

    def test_ci_builds_a_pom_with_its_own_error_prone_on_a_jdk_error_prone_runs_on(self):
        own = add_after(STANDARD.replace("<java.version>25</java.version>", "<java.version>17</java.version>"),
                        "</plugin>\n", """      <plugin>
        <artifactId>maven-compiler-plugin</artifactId>
        <configuration><compilerArgs><arg>-Xplugin:ErrorProne</arg></compilerArgs></configuration>
      </plugin>
""")
        root = self.project(own)
        self.assertEqual(self.run_script(root).returncode, 0)
        workflow = (root / ".github/workflows/verify.yml").read_text(encoding="utf-8")
        self.assertNotIn('java-version: "17"', workflow)
        self.assertIn('java-version: "25"', workflow)

    def test_a_project_on_spring_java_format_keeps_it_instead_of_getting_spotless(self):
        pom = add_after(STANDARD, "</plugin>\n", """      <plugin>
        <groupId>io.spring.javaformat</groupId>
        <artifactId>spring-javaformat-maven-plugin</artifactId>
      </plugin>
""")
        root = self.project(pom)
        result = self.run_script(root, *FULL)
        pom_text = (root / "pom.xml").read_text(encoding="utf-8")
        self.assertNotIn("spotless", pom_text)
        self.assertNotIn("palantir", pom_text)
        self.assertIn("<artifactId>maven-compiler-plugin</artifactId>", pom_text)
        self.assertIn("| Spring Java Format | Code isn't formatted | Run `./mvnw spring-javaformat:apply` |",
                      project_skill(root))
        self.assertIn("Spring Java Format checks them", (root / "REVIEW.md").read_text(encoding="utf-8"))
        self.assertIn("Next: ./mvnw spring-javaformat:apply", result.stdout)

        root = self.project(STANDARD)
        self.assertIn("Next: ./mvnw spotless:apply", self.run_script(root).stdout)
        self.assertIn("| Spotless | Code isn't formatted | Run `./mvnw spotless:apply` |",
                      project_skill(root))

    def test_a_team_that_adopts_some_parts_gets_no_new_formatter_unless_it_asks(self):
        root = self.project(STANDARD)
        result = self.run_script(root, "--areas", "correctness")
        self.assertNotIn("spotless", (root / "pom.xml").read_text(encoding="utf-8"))
        self.assertNotIn("palantir", (root / "pom.xml").read_text(encoding="utf-8"))
        self.assertNotIn("Code isn't formatted", project_skill(root))
        self.assertNotIn("Formatting and import order", (root / "REVIEW.md").read_text(encoding="utf-8"))
        self.assertIn("left the formatter out: --formatter adds Spotless", result.stdout)
        self.assertIn("Next: ./mvnw verify", result.stdout)

        self.run_script(root)
        self.assertNotIn("spotless", (root / "pom.xml").read_text(encoding="utf-8"), "a plain rerun adds none either")

        result = self.run_script(root, "--formatter")
        self.assertIn("<artifactId>spotless-maven-plugin</artifactId>", (root / "pom.xml").read_text(encoding="utf-8"))
        self.assertIn("| Spotless | Code isn't formatted | Run `./mvnw spotless:apply` |",
                      project_skill(root))
        self.assertIn("Next: ./mvnw spotless:apply", result.stdout)
        result = self.run_script(root, "--areas", "tests")
        self.assertIn("<artifactId>spotless-maven-plugin</artifactId>", (root / "pom.xml").read_text(encoding="utf-8"))
        self.assertNotIn("left the formatter out", result.stdout)

    def test_spotless_that_is_only_managed_formats_nothing_and_stays_that_way(self):
        managed = STANDARD.replace("<build>", """<build>
    <pluginManagement><plugins><plugin>
      <groupId>com.diffplug.spotless</groupId>
      <artifactId>spotless-maven-plugin</artifactId>
      <version>3.0.0</version>
    </plugin></plugins></pluginManagement>""", 1)
        self.assertIn("pluginManagement", managed)
        root = self.project(managed)
        result = self.run_script(root, "--areas", "correctness", "--no-formatter")
        self.assertEqual(1, (root / "pom.xml").read_text(encoding="utf-8").count("spotless-maven-plugin"))
        self.assertIn("Next: ./mvnw verify", result.stdout)

    def test_the_second_project_of_a_repository_gets_the_formatter_of_a_first_install(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        for name in ("one", "two"):
            shutil.copytree(self.project(STANDARD), root / name, ignore=shutil.ignore_patterns(".git"))
            self.run_script(root / name)
            self.assertIn("spotless-maven-plugin", (root / name / "pom.xml").read_text(encoding="utf-8"), name)

    def test_no_formatter_leaves_spotless_out_of_a_whole_install(self):
        root = self.project(STANDARD)
        self.run_script(root, "--no-formatter")
        self.assertNotIn("spotless", (root / "pom.xml").read_text(encoding="utf-8"))

    def test_templates_are_rendered_with_the_application_package(self):
        root = self.project(STANDARD)
        self.run_script(root, "--modules")
        boundaries = (root / "src/test/java/com/acme/orders/ModuleBoundariesTests.java").read_text(encoding="utf-8")
        self.assertIn("package com.acme.orders;", boundaries)
        # By its simple name: a formatter that shortens qualified names would otherwise change the file, and a rerun
        # would take it for the team's edit and stop updating it.
        module_support = (root / "src/test/java/com/acme/orders/ModuleBoundariesSupport.java").read_text(encoding="utf-8")
        self.assertIn("ApplicationModules.of(OrdersApplication.class)", module_support)
        self.assertNotIn("import com.acme.orders.OrdersApplication;", module_support, "the same package needs none")
        root = self.project(STANDARD, {"src/main/java/com/acme/orders/app/ShopApplication.java":
                                       "package com.acme.orders.app;\n\n@SpringBootApplication\nclass ShopApplication {}\n"})
        (root / "src/main/java/com/acme/orders/OrdersApplication.java").unlink()
        self.run_script(root, "--base-package", "com.acme.orders", "--modules")
        module_support = (root / "src/test/java/com/acme/orders/ModuleBoundariesSupport.java").read_text(encoding="utf-8")
        self.assertIn("ApplicationModules.of(ShopApplication.class)", module_support)
        self.assertIn("import com.acme.orders.app.ShopApplication;", module_support)
        # A name the file already takes stays qualified: imported, it wouldn't compile, or would mean the other type.
        for clash in ("Optional", "Key"):
            root = self.project(STANDARD, {f"src/main/java/com/acme/orders/app/{clash}.java":
                                           f"package com.acme.orders.app;\n\n@SpringBootApplication\npublic class {clash} {{}}\n"})
            (root / "src/main/java/com/acme/orders/OrdersApplication.java").unlink()
            self.run_script(root, "--base-package", "com.acme.orders", "--modules")
            module_support = (root / "src/test/java/com/acme/orders/ModuleBoundariesSupport.java").read_text(encoding="utf-8")
            self.assertIn(f"ApplicationModules.of(com.acme.orders.app.{clash}.class)", module_support)
            self.assertNotIn(f"import com.acme.orders.app.{clash};", module_support)
        support = (root / "src/test/java/com/acme/orders/HarnessSupport.java").read_text(encoding="utf-8")
        self.assertIn('BASE_PACKAGE = "com.acme.orders";', support)
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("# orders", agents)
        self.assertIn("Spring Boot 4.1.1 on Java 25", agents)
        for path in root.rglob("*"):
            if path.is_file():
                self.assertNotRegex(path.read_text(encoding="utf-8"), r"\{\{[A-Z_]+\}\}", path)

    def test_project_skills_go_to_both_claude_and_codex_folders(self):
        root = self.project(STANDARD)
        self.run_script(root, "--modules")
        for skills_dir in (".claude/skills", ".agents/skills"):
            skill = (root / skills_dir / "add-module/SKILL.md").read_text(encoding="utf-8")
            self.assertIn("src/test/java/com/acme/orders/<module>", skill)
            rule = (root / skills_dir / "add-rule/SKILL.md").read_text(encoding="utf-8")
            self.assertIn("src/test/java/com/acme/orders/<Rule>ArchRuleTests.java", rule)
            self.assertIn('resideOutsideOfPackage("com.acme.orders.access..")', rule)

    def test_an_unknown_boot_line_keeps_the_shipped_appender_and_says_so(self):
        root = self.project(STANDARD.replace("<version>4.1.1</version>", "<version>4.9.0</version>"))
        result = self.run_script(root, "--observability")
        self.assertIn("Spring Boot 4.9.0 is a line this harness doesn't know", result.stdout)
        self.assertIn("<opentelemetry-logback-appender.version>2.34.0-alpha<",
                      (root / "pom.xml").read_text(encoding="utf-8"))
        self.assertNotIn("is a line this harness doesn't know", self.run_script(self.project(STANDARD),
                                                                                "--observability").stdout)

    def test_a_first_install_adds_the_log_leak_check_but_not_the_runtime_pack(self):
        root = self.project(STANDARD)
        self.run_script(root)
        pom_text = (root / "pom.xml").read_text(encoding="utf-8")
        self.assertNotIn("opentelemetry", pom_text)
        self.assertFalse((root / "compose.observability.yml").exists())
        self.assertFalse(next(root.rglob("HandledFailureFilter.java"), None))
        self.assertFalse((root / "src/main/resources/logback-spring.xml").exists())
        self.assertTrue(next(root.rglob("LogLeakCheck.java"), None))
        self.assertIn("LogLeakCheck", (root / "AGENTS.md").read_text(encoding="utf-8"))

    def test_observability_comes_once(self):
        root = self.project(STANDARD)
        self.run_script(root, "--observability")
        self.run_script(root)
        pom_text = (root / "pom.xml").read_text(encoding="utf-8")
        self.assertEqual(pom_text.count("<artifactId>spring-boot-starter-opentelemetry</artifactId>"), 1)
        self.assertEqual(pom_text.count("<artifactId>opentelemetry-logback-appender-1.0</artifactId>"), 1)
        for path in ("compose.observability.yml", "docs/observability.md", "observability/check_dashboards.py",
                     "observability/check_request.py",
                     "observability/dashboards/service-health.json",
                     "observability/dashboards/jvm-resources.json",
                     "src/main/resources/application-observability-defaults.yml",
                     "src/main/resources/logback-spring.xml"):
            self.assertTrue((root / path).exists(), path)
        defaults = (root / "src/main/resources/application-observability-defaults.yml").read_text(encoding="utf-8")
        self.assertIn("enabled: ${OTLP_EXPORT_ENABLED:false}", defaults)
        self.assertIn("include-parameter-values: false", defaults)
        self.assertNotRegex(defaults, r"export:\s+# [^\n]*\n\s+enabled: false")
        self.assertIn("service.instance.id:", defaults)
        self.assertIn("service.version:", defaults)
        appender = next(root.rglob("InstallOpenTelemetryAppender.java")).read_text(encoding="utf-8")
        self.assertIn("@Lazy(false)", appender)
        compose = (root / "compose.observability.yml").read_text(encoding="utf-8")
        self.assertNotRegex(compose, r'- "\d+:\d+"')
        health = json.loads((root / "observability/dashboards/service-health.json").read_text(encoding="utf-8"))
        log_panels = [panel for panel in health["panels"] if panel["targets"][0].get("logql")]
        self.assertTrue(any(not panel.get("optional") for panel in log_panels))

    def test_logging_guards_are_added(self):
        root = self.project(STANDARD)
        (root / "src/test/resources").mkdir(parents=True, exist_ok=True)
        (root / "src/test/resources/junit-platform.properties").write_text("a=b\n", encoding="utf-8")
        self.run_script(root)
        self.run_script(root)
        properties = (root / "src/test/resources/junit-platform.properties").read_text(encoding="utf-8")
        self.assertEqual(properties, "a=b\njunit.jupiter.extensions.autodetection.enabled=true\n")
        self.assertTrue(next(root.rglob("LogLeakCheck.java"), None))
        service = root / "src/test/resources/META-INF/services/org.junit.jupiter.api.extension.Extension"
        self.assertRegex(service.read_text(encoding="utf-8"), r"\.LogLeakCheck$")

    def test_an_older_otel_appender_gets_the_info_cap(self):
        plain = ('<configuration>\n    <appender name="OTEL" class="io.opentelemetry.instrumentation.logback.'
                 'appender.v1_0.OpenTelemetryAppender"/>\n    <root/>\n</configuration>\n')
        tuned = plain.replace('OpenTelemetryAppender"/>', 'OpenTelemetryAppender">\n'
                              '        <captureCodeAttributes>true</captureCodeAttributes>\n    </appender>')
        for existing in (plain, tuned):
            root = self.project(STANDARD)
            logback = root / "src/main/resources/logback-spring.xml"
            logback.parent.mkdir(parents=True, exist_ok=True)
            logback.write_text(existing, encoding="utf-8")
            self.run_script(root, "--observability")
            patched = logback.read_text(encoding="utf-8")
            ET.fromstring(patched)
            self.assertEqual(patched.count("ThresholdFilter"), 1)
            self.assertEqual(patched.count("captureKeyValuePairAttributes>true"), 1)
            self.assertEqual("captureCodeAttributes" in patched, "captureCodeAttributes" in existing)
            self.run_script(root)
            self.assertEqual(logback.read_text(encoding="utf-8"), patched)

    def test_a_low_threshold_on_the_otel_appender_is_reported_not_trusted(self):
        appender = ('<configuration><appender name="OTEL" class="io.opentelemetry.instrumentation.logback.appender.v1_0.'
                    'OpenTelemetryAppender"><filter class="ch.qos.logback.classic.filter.ThresholdFilter">'
                    '<level>{}</level></filter></appender></configuration>\n')
        for level, expected in (("DEBUG", "level is DEBUG: set it to INFO by hand"), ("WARN", "already stops at WARN"),
                                ("${LEVEL}", "level is ${LEVEL}: set it to INFO by hand")):
            root = self.project(STANDARD, {"src/main/resources/logback-spring.xml": appender.format(level)})
            self.assertIn(expected, self.run_script(root, "--observability").stdout)
            self.assertEqual((root / "src/main/resources/logback-spring.xml").read_text(encoding="utf-8"),
                             appender.format(level))

    def test_names_each_custom_meter_the_allow_list_will_drop(self):
        spec = importlib.util.spec_from_file_location("apply_harness", SCRIPT)
        harness = importlib.util.module_from_spec(spec)
        sys.modules["apply_harness"] = harness
        spec.loader.exec_module(harness)
        root = self.project(STANDARD, {
            "src/main/java/com/acme/orders/JobRuns.java": textwrap.dedent("""\
                class JobRuns {
                    void run(MeterRegistry registry) {
                        Counter.builder("acme.job.run").tag("job", name).register(registry);
                        registry.counter("acme.job.run");
                        Timer.builder("acme.job.duration").register(registry);
                    }
                    @Timed(value = "acme.tickets", description = "x") void raise() {}
                    @Observed(name = "acme.sweep") void sweep() {}
                }
            """),
            "src/main/java/com/acme/orders/Dynamic.java":
                "class Dynamic { Dynamic(MeterRegistry r) { r.counter(prefix + name); } }\n",
            "src/main/java/com/acme/orders/Plain.java": "class Plain {}\n"})

        found = harness.custom_meters(root)

        self.assertEqual(found, [("src/main/java/com/acme/orders/Dynamic.java", "?"),
                                 ("src/main/java/com/acme/orders/JobRuns.java", "acme.job.run"),
                                 ("src/main/java/com/acme/orders/JobRuns.java", "acme.job.duration"),
                                 ("src/main/java/com/acme/orders/JobRuns.java", "acme.tickets"),
                                 ("src/main/java/com/acme/orders/JobRuns.java", "acme.sweep")])

    def test_install_warns_that_an_existing_meter_stops_exporting(self):
        root = self.project(STANDARD, {"src/main/java/com/acme/orders/Jobs.java":
                                       'class Jobs { Jobs(MeterRegistry r) { r.counter("acme.job.run"); } }\n'})
        result = self.run_script(root, "--observability")
        note = next(line for line in result.stdout.splitlines() if "acme.job.run" in line)
        self.assertIn("management.metrics.enable.[acme.job.run]: true", note)
        self.assertIn("alarm or panel", note)

    def test_install_warns_that_declared_framework_meters_stop_exporting(self):
        build = STANDARD.replace("</dependencies>", """  <dependency>
      <groupId>org.springframework.boot</groupId>
      <artifactId>spring-boot-starter-restclient</artifactId>
    </dependency>
    <dependency>
      <groupId>io.github.resilience4j</groupId>
      <artifactId>resilience4j-spring-boot3</artifactId>
    </dependency>
  </dependencies>""")
        notes = [line for line in self.run_script(self.project(build), "--observability").stdout.splitlines()
                 if line.startswith("note") and "the build publishes meters" in line]

        self.assertEqual(2, len(notes), notes)
        self.assertIn("management.metrics.enable.[http.client.requests]: true", notes[0])
        self.assertIn("management.metrics.enable.[resilience4j]: true", notes[1])

    def test_install_names_no_framework_meters_for_a_plain_web_build(self):
        notes = [line for line in self.run_script(self.project(STANDARD)).stdout.splitlines()
                 if "the build publishes meters" in line]

        self.assertEqual([], notes)

    def test_log_leak_check_joins_existing_junit_setup(self):
        services = "src/test/resources/META-INF/services/org.junit.jupiter.api.extension.Extension"
        properties = "src/test/resources/junit-platform.properties"
        root = self.project(STANDARD, {services: "com.acme.Other", properties: "junit.jupiter.testclass.order.default=x"})
        self.run_script(root)
        self.run_script(root)
        self.assertEqual((root / services).read_text(encoding="utf-8"), "com.acme.Other\ncom.acme.orders.LogLeakCheck\n")
        self.assertEqual((root / properties).read_text(encoding="utf-8"), "junit.jupiter.testclass.order.default=x\n"
                         "junit.jupiter.extensions.autodetection.enabled=true\n")

    def test_autodetection_turned_off_is_reported(self):
        properties = "src/test/resources/junit-platform.properties"
        root = self.project(STANDARD, {properties: "junit.jupiter.extensions.autodetection.enabled=false\n"})
        self.assertIn("LogLeakCheck doesn't run", self.run_script(root).stdout)

    JPA_AND_WEB = add_after(STANDARD, "<dependencies>\n", "".join(
        f"    <dependency>\n      <groupId>org.springframework.boot</groupId>\n      <artifactId>{name}</artifactId>\n"
        "    </dependency>\n" for name in ("spring-boot-starter-data-jpa", "spring-boot-starter-test")))
    FACTORIES = "src/test/resources/META-INF/spring.factories"
    FRESH = "src/test/java/com/acme/orders/FreshEntitiesPerRequest.java"
    FACTORY_KEYS = ("org.springframework.test.context.ContextCustomizerFactory",
                    "org.springframework.test.context.TestExecutionListener")

    def test_rolled_back_web_tests_get_fresh_entities_per_request(self):
        """In an eval a delete answered 500 to every real request and passed its @Transactional MockMvc test."""
        root = self.project(self.JPA_AND_WEB)
        self.run_script(root)
        self.assertIn("package com.acme.orders;", (root / self.FRESH).read_text(encoding="utf-8"))
        registered = "".join(f"{key}=com.acme.orders.FreshEntitiesPerRequest\n" for key in self.FACTORY_KEYS)
        self.assertEqual((root / self.FACTORIES).read_text(encoding="utf-8"), registered)
        self.assertIn("| `FreshEntitiesPerRequest`", project_skill(root))
        self.run_script(root)
        self.assertEqual((root / self.FACTORIES).read_text(encoding="utf-8"), registered, "a rerun changes nothing")

    def test_fresh_entities_join_the_teams_own_spring_factories(self):
        customizers, listeners = self.FACTORY_KEYS
        ours = "com.acme.orders.FreshEntitiesPerRequest"
        for before, after in (
                (f"{customizers} = \\\n    com.acme.Own\n", f"{customizers} = \\\n    {ours},com.acme.Own\n{listeners}={ours}\n"),
                (f"{listeners}=com.acme.A,com.acme.B", f"{listeners}={ours},com.acme.A,com.acme.B\n{customizers}={ours}\n"),
                # Properties files allow a space for the separator, and the last of two assignments wins.
                (f"{listeners} com.acme.Own\n", f"{listeners} {ours},com.acme.Own\n{customizers}={ours}\n"),
                (f"{listeners}=com.acme.Old\n{listeners}=com.acme.Own\n",
                 f"{listeners}=com.acme.Old\n{listeners}={ours},com.acme.Own\n{customizers}={ours}\n"),
                # One of the two entries went missing.
                (f"{customizers}={ours}\n", f"{customizers}={ours}\n{listeners}={ours}\n")):
            with self.subTest(before):
                root = self.project(self.JPA_AND_WEB, {self.FACTORIES: before})
                self.run_script(root)
                self.assertEqual((root / self.FACTORIES).read_text(encoding="utf-8"), after)
                # Spring fails every test on a registered class that is missing, so deleting it takes the entries out.
                (root / self.FRESH).unlink()
                self.run_script(root)
                left = (root / self.FACTORIES).read_text(encoding="utf-8") if (root / self.FACTORIES).exists() else ""
                self.assertEqual(left.strip(), "" if before.endswith(f"{ours}\n") else before.strip())
                self.assertNotIn("| `FreshEntitiesPerRequest`", project_skill(root))
                self.run_script(root, "--areas", "tests")
                self.assertTrue((root / self.FRESH).exists(), "naming its area brings it back")
                self.assertEqual((root / self.FACTORIES).read_text(encoding="utf-8").count(ours), 2)

    def test_agents_md_names_the_settings_that_change_springs_defaults(self):
        # Three of four agents in an eval deleted rows in an @EventListener as if it ran in the publisher's transaction.
        # One bean, in a class nothing they edited points to, had moved every listener to another thread.
        java = "src/main/java/com/acme/orders"
        heading = "## Where this app differs from Spring's defaults"
        root = self.project(STANDARD)
        self.run_script(root)
        self.assertNotIn(heading, (root / "AGENTS.md").read_text(encoding="utf-8"), "nothing to say, no section")
        files = {
            "Events.java": """package com.acme.orders;
class Events {
    @Bean(name = "applicationEventMulticaster")
    ApplicationEventMulticaster events() {
        var events = new SimpleApplicationEventMulticaster();
        events.setTaskExecutor(executor());
        return events;
    }
}
""",
            "Shop.java": '@Entity\n@SQLRestriction("deleted = false")\n@SQLDelete(sql = "update shop set deleted = true where id = ?")\n'
                         "public class Shop {}\n",
            "Account.java": "@Entity\nclass Account {\n    @TenantId\n    String tenant;\n}\n",
            "Security.java": "class Security {\n    void rules() {\n        auth.requestMatchers(\"/v1/**\").authenticated()\n"
                             "            .anyRequest().permitAll();\n    }\n}\n",
            "Old.java": "// @Bean SimpleApplicationEventMulticaster applicationEventMulticaster\nclass Old {}\n",
        }
        for name, text in files.items():
            (root / java / name).write_text(text, encoding="utf-8")
        self.run_script(root)
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertEqual(agents.count(heading), 1)
        self.assertLess(agents.index(heading), agents.index("## Tests"))
        for fact in (f"`{java}/Events.java:3`", "`Shop` (`deleted = false`)", "`Account`", f"`{java}/Security.java:4`"):
            self.assertIn(fact, agents)
        self.run_script(root)
        self.assertEqual((root / "AGENTS.md").read_text(encoding="utf-8"), agents, "a rerun changes nothing")
        for name in files:
            (root / java / name).unlink()
        self.run_script(root)
        self.assertNotIn(heading, (root / "AGENTS.md").read_text(encoding="utf-8"), "a setting that is gone leaves with its fact")

    def test_an_app_that_delivers_events_itself_is_not_called_asynchronous(self):
        # One public codebase delivers its entity events after the commit, another keeps a synchronous bus beside its own.
        root = self.project(STANDARD, {"src/main/kotlin/com/acme/orders/Events.kt": """package com.acme.orders
@Bean(name = ["applicationEventMulticaster"])
fun events(executor: TaskExecutor): ApplicationEventMulticaster = AfterCommit(executor)
class AfterCommit(executor: TaskExecutor) : SimpleApplicationEventMulticaster() {
  init { taskExecutor = executor }
  override fun multicastEvent(event: ApplicationEvent, type: ResolvableType?) { dispatch(event) }
}
"""})
        self.run_script(root)
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("decides itself how an event reaches its listeners (`src/main/kotlin/com/acme/orders/Events.kt:2`)", agents)
        self.assertNotIn("runs on another thread", agents)

    def test_a_setting_that_keeps_springs_default_is_not_a_difference(self):
        java = "src/main/java/com/acme/orders"
        heading = "## Where this app differs from Spring's defaults"
        for name, text in {
            "a multicaster that stays on the thread": "@Bean ApplicationEventMulticaster applicationEventMulticaster() {\n"
                                                      "    return new SimpleApplicationEventMulticaster();\n}\n",
            "an event bus of its own": "EventBus bus() {\n    var bus = new SimpleApplicationEventMulticaster();\n"
                                       "    bus.setTaskExecutor(executor);\n    return new EventBus(bus);\n}\n",
            "one open filter chain of two": "auth.anyRequest().permitAll();\nauth.anyRequest().authenticated();\n",
            "an executor on another bus": "@Bean\nApplicationEventMulticaster applicationEventMulticaster() {\n"
                                          "    return new SimpleApplicationEventMulticaster();\n}\n\n@Bean\n"
                                          "ApplicationEventMulticaster domainBus() {\n    var bus = new SimpleApplicationEventMulticaster();\n"
                                          "    bus.setTaskExecutor(pool());\n    return bus;\n}\n",
            "an executor that stays on the thread": "@Bean\nApplicationEventMulticaster applicationEventMulticaster() {\n"
                                                    "    var bus = new SimpleApplicationEventMulticaster();\n"
                                                    "    bus.setTaskExecutor(new SyncTaskExecutor());\n    return bus;\n}\n",
            # Two of 51 public codebases open one path this way; the harness called both open by default.
            "an open chain for one path": 'SecurityFilterChain open(HttpSecurity http) {\n    return http.securityMatcher("/public/**")\n'
                                          "        .authorizeHttpRequests(auth -> auth.anyRequest().permitAll()).build();\n}\n",
            "an open chain beside one that names no default": "SecurityFilterChain open(HttpSecurity http) {\n"
                                                              "    auth.anyRequest().permitAll();\n}\n"
                                                              "SecurityFilterChain rest(HttpSecurity http) {\n"
                                                              '    auth.requestMatchers("/admin/**").authenticated();\n}\n',
            "a restriction on an association": '@Entity\nclass Shop {\n    @OneToMany\n    @SQLRestriction("visible = true")\n'
                                               "    List<Child> children;\n}\n\n@Entity\nclass Invoice {}\n",
            "an example in a text block": 'class Help {\n    String text = """\n        @Entity\n        @SoftDelete\n'
                                          '        class Shop {}\n        """;\n}\n',
        }.items():
            with self.subTest(name):
                root = self.project(STANDARD)
                (root / java).mkdir(parents=True, exist_ok=True)
                (root / java / "Setting.java").write_text(text, encoding="utf-8")
                self.run_script(root)
                self.assertNotIn(heading, (root / "AGENTS.md").read_text(encoding="utf-8"))

    def test_a_multicaster_class_from_elsewhere_is_not_called_asynchronous(self):
        root = self.project(STANDARD, {"src/main/java/com/acme/orders/Events.java":
                                       "@Bean\nSimpleApplicationEventMulticaster applicationEventMulticaster(Executor pool) {\n"
                                       "    SimpleApplicationEventMulticaster events = new TenantEvents();\n"
                                       "    events.setTaskExecutor(pool);\n    return events;\n}\n"})
        self.run_script(root)
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("decides itself how an event reaches its listeners", agents)
        self.assertNotIn("runs on another thread", agents)

    def test_kotlin_settings_are_read_as_kotlin(self):
        kotlin = "src/main/kotlin/com/acme/orders"
        for name, text, fact in (
            ("a name from a constant, and an executor in a subclass",
             'const val EVENTS = "applicationEventMulticaster"\n\n@Bean(name = [EVENTS])\nfun bus() = Bus()\n\n'
             "class Bus : SimpleApplicationEventMulticaster() {\n  init { setTaskExecutor(pool()) }\n}\n", "runs on another thread"),
            ("an expression on the next line",
             '@Bean("applicationEventMulticaster")\nfun bus(): ApplicationEventMulticaster =\n'
             "  SimpleApplicationEventMulticaster().apply {\n    setTaskExecutor(pool)\n  }\n", "runs on another thread"),
            ("a tenant in the constructor", "@Entity\nclass Account(@field:TenantId val tenant: String)\n", "`Account` to the current tenant"),
            ("a tenant on the class after a shared entity", "@Entity\nclass CatalogItem(@Id val id: Long)\n\n@MappedSuperclass\n"
             "abstract class Owned(@field:TenantId val tenant: String)\n", None),
            ("a tenant right after an entity without a body", "@Entity\nclass CatalogItem(@Id val id: Long)\n@MappedSuperclass\n"
             "abstract class Owned {\n  @TenantId\n  lateinit var tenant: String\n}\n", None),
            ("a tenant in the body, after the supertypes", "@Entity\nclass Order(\n  @Id val id: Long,\n) : Base(),\n  Priced {\n"
             "  @TenantId\n  lateinit var tenant: String\n}\n", "`Order` to the current tenant"),
            ("a restriction on an association", '@Entity\nclass Shop {\n  @OneToMany\n  @SQLRestriction("visible = true")\n'
             "  val children: List<Child> = listOf()\n}\n\n@Entity\nclass Invoice\n", None),
            ("a comment in a comment", "/* /* old */\n@Entity\n@SoftDelete\nclass Shop\n*/\nclass Other\n", None),
        ):
            with self.subTest(name):
                root = self.project(STANDARD, {f"{kotlin}/Setting.kt": text})
                self.run_script(root)
                agents = (root / "AGENTS.md").read_text(encoding="utf-8")
                if fact:
                    self.assertIn(fact, agents)
                else:
                    self.assertNotIn("## Where this app differs", agents)

    def test_only_a_delete_that_updates_keeps_the_row(self):
        for sql, kept in (("update shop set deleted = true where id = ?", True), ("DELETE FROM shop WHERE id = ?", False)):
            root = self.project(STANDARD, {"src/main/java/com/acme/orders/Shop.java":
                                           f'@Entity\n@SQLRestriction("deleted = false")\n@SQLDelete(sql = "{sql}")\nclass Shop {{}}\n'})
            self.run_script(root)
            self.assertEqual("keeps the row" in (root / "AGENTS.md").read_text(encoding="utf-8"), kept, sql)

    def test_a_rerun_keeps_what_the_team_wrote_beside_the_differences(self):
        root = self.project(STANDARD, {"src/main/java/com/acme/orders/Shop.java": "@Entity\n@SoftDelete\nclass Shop {}\n"})
        self.run_script(root)
        agents = root / "AGENTS.md"
        written = agents.read_text(encoding="utf-8")
        for name, end in (("a space after the marker", "<!-- differences:end --> "), ("the end marker deleted", "")):
            with self.subTest(name):
                agents.write_text(written.replace("<!-- differences:end -->", f"{end}\n\nAsk Sam before changing Shop."), encoding="utf-8")
                for _ in range(3):
                    self.run_script(root)
                self.assertIn("Ask Sam before changing Shop.", agents.read_text(encoding="utf-8"))

    def test_finding_the_differences_takes_time_in_proportion_to_the_source(self):
        beans = "".join(f"@Bean fun service{i}() = Service({i})\n" for i in range(20_000))
        root = self.project(STANDARD, {"src/main/kotlin/com/acme/orders/Beans.kt":
                                       beans + '@Bean("applicationEventMulticaster") fun events() = SimpleApplicationEventMulticaster()\n'})
        started = time.monotonic()
        self.run_script(root, "--dry-run")
        self.assertLess(time.monotonic() - started, 20, "4,000 such beans took 7 seconds, and four times as many 16 times as long")

    def test_a_teams_own_agents_md_gets_the_differences_too(self):
        root = self.project(STANDARD)
        (root / "AGENTS.md").write_text("# Ours\n\n## Tests\n\nRun them.\n", encoding="utf-8")
        (root / "src/main/java/com/acme/orders/Shop.java").write_text(
            '@Entity\n@SQLRestriction("deleted = false")\nclass Shop {}\n', encoding="utf-8")
        for _ in range(2):
            self.run_script(root)
            agents = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertEqual(agents.count("## Where this app differs"), 1)
            self.assertGreater(agents.index("## Where this app differs"), agents.index("<!-- harness:begin -->"))

    def test_fresh_entities_need_jpa_spring_mvc_and_the_tests_area(self):
        """The class compiles against JPA and Spring MVC."""
        for name, text, flags in (("no JPA", STANDARD, ()),
                                  ("no Spring MVC", self.JPA_AND_WEB.replace("starter-webmvc", "starter-webflux"), ()),
                                  ("JPA only managed", add_after(STANDARD, "</dependencies>\n", "  <dependencyManagement>"
                                   "<dependencies><dependency><artifactId>spring-boot-starter-data-jpa</artifactId>"
                                   "</dependency></dependencies></dependencyManagement>\n"), ()),
                                  ("JPA commented out", add_after(STANDARD, "<dependencies>\n", "<!-- <dependency><artifactId>"
                                   "spring-boot-starter-data-jpa</artifactId></dependency> -->\n"), ()),
                                  ("another area", self.JPA_AND_WEB, ("--areas", "design"))):
            with self.subTest(name):
                if "webmvc</artifactId>" in text and "starter-test<" not in text:
                    text = add_after(text, "<dependencies>\n", "    <dependency>\n      <artifactId>spring-boot-starter-test"
                                     "</artifactId>\n    </dependency>\n")
                root = self.project(text)
                self.run_script(root, *flags)
                self.assertFalse((root / self.FRESH).exists() or (root / self.FACTORIES).exists())
                self.assertNotIn("FreshEntitiesPerRequest", project_skill(root))

    PARALLEL = ("junit.jupiter.execution.parallel.enabled=true\n"
                "junit.jupiter.execution.parallel.mode.default=same_thread\n"
                "junit.jupiter.execution.parallel.mode.classes.default=concurrent\n")

    def test_parallel_tests_write_the_junit_settings_and_a_rerun_keeps_them(self):
        properties = "src/test/resources/junit-platform.properties"
        root = self.project(STANDARD)
        self.run_script(root)
        self.assertNotIn("parallel", (root / properties).read_text(encoding="utf-8"), "off by default")
        self.run_script(root, "--parallel-tests")
        written = (root / properties).read_text(encoding="utf-8")
        self.assertEqual("junit.jupiter.extensions.autodetection.enabled=true\n" + self.PARALLEL, written)
        self.run_script(root)
        self.assertEqual(written, (root / properties).read_text(encoding="utf-8"), "a bare rerun keeps the choice")
        self.run_script(root, "--no-parallel-tests")
        self.assertIn("junit.jupiter.execution.parallel.enabled=false\n", (root / properties).read_text(encoding="utf-8"))

    def test_parallel_tests_are_described_only_when_on(self):
        on, off = self.project(STANDARD), self.project(STANDARD)
        self.run_script(on, "--parallel-tests")
        self.run_script(off)
        self.assertIn("springTestsHoldTheContextLock", project_skill(on, "test-conventions"))
        self.assertNotIn("springTestsHoldTheContextLock", project_skill(off, "test-conventions"))
        self.assertNotIn(":begin", project_skill(on, "test-conventions"))

    def test_turning_parallel_tests_on_or_off_later_updates_the_test_conventions(self):
        root = self.project(STANDARD)
        for flag, described in (("--parallel-tests", True), ("--no-parallel-tests", False)):
            self.run_script(root)
            self.run_script(root, flag)
            self.assertEqual(described, "springTestsHoldTheContextLock" in project_skill(root, "test-conventions"))

    def test_parallel_tests_need_the_tests_area(self):
        root = self.project(STANDARD)
        result = self.run_script(root, "--parallel-tests", "--areas", "design,correctness")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("--parallel-tests needs the tests area", result.stdout + result.stderr)
        self.assertFalse((root / ".claude/harness.lock").exists(), "nothing is applied")

    def test_parallel_tests_replace_the_teams_own_parallel_values(self):
        properties = "src/test/resources/junit-platform.properties"
        root = self.project(STANDARD, {properties: "junit.jupiter.execution.parallel.mode.default=concurrent\n"})
        self.run_script(root, "--parallel-tests")
        written = (root / properties).read_text(encoding="utf-8")
        self.assertIn("junit.jupiter.execution.parallel.mode.default=same_thread\n", written)
        self.assertNotIn("mode.default=concurrent", written)

    def test_parallel_tests_never_write_the_pause_mode(self):
        root = self.project(STANDARD)
        self.run_script(root, "--parallel-tests")
        resources = "".join(path.read_text(encoding="utf-8") for path in (root / "src/test/resources").rglob("*")
                            if path.is_file())
        self.assertNotIn("spring.test.context.cache.pause", resources)
        self.assertNotIn("executor-service", resources)

    def test_parallel_tests_keep_extension_autodetection(self):
        properties = "src/test/resources/junit-platform.properties"
        root = self.project(STANDARD, {properties: "junit.jupiter.extensions.autodetection.enabled=true\n"})
        self.run_script(root, "--parallel-tests")
        self.assertIn("junit.jupiter.extensions.autodetection.enabled=true",
                      (root / properties).read_text(encoding="utf-8"))

    def test_parallel_tests_stop_when_the_build_file_sets_parallel_keys(self):
        surefire = add_after(STANDARD, "<plugins>\n", """      <plugin>
        <artifactId>maven-surefire-plugin</artifactId>
        <configuration>
          <properties>
            <configurationParameters>junit.jupiter.execution.parallel.enabled=true</configurationParameters>
          </properties>
        </configuration>
      </plugin>
""")
        root = self.project(surefire)
        result = self.run_script(root, "--parallel-tests")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("junit.jupiter.execution.parallel.enabled", result.stdout + result.stderr)
        self.assertFalse((root / ".claude/harness.lock").exists(), "nothing is applied")
        self.assertEqual(0, self.run_script(root).returncode, "without --parallel-tests the setting is the team's")

    def test_messaging_and_reactive_defaults_follow_the_starters(self):
        dependency = "<dependency><artifactId>{}</artifactId></dependency></dependencies>"
        root = self.project(STANDARD.replace("</dependencies>", dependency.format("spring-boot-starter-kafka"), 1))
        self.run_script(root, "--observability")
        defaults = (root / "src/main/resources/application-observability-defaults.yml").read_text(encoding="utf-8")
        self.assertIn("kafka:", defaults)
        self.assertNotIn("rabbitmq:", defaults)
        self.assertNotIn("reactor:", defaults)
        self.assertIn("spring:\n  kafka:\n", defaults)

    def test_no_observability_adds_none_of_it(self):
        root = self.project(STANDARD)
        self.run_script(root, "--no-observability")
        pom_text = (root / "pom.xml").read_text(encoding="utf-8")
        self.assertNotIn("opentelemetry", pom_text)
        self.assertNotIn("datasource-micrometer", pom_text)
        self.assertFalse((root / "compose.observability.yml").exists())

    def test_a_teams_own_observability_doc_adds_none_of_the_pack(self):
        for flags in ((), ("--no-observability",)):
            with self.subTest(flags=flags):
                root = self.project(STANDARD)
                (root / "docs").mkdir()
                (root / "docs/observability.md").write_text("# How we watch production\n\nDashboards live in Grafana.\n", encoding="utf-8")
                self.assertEqual(self.run_script(root, *flags).returncode, 0)
                self.assertNotIn("opentelemetry", (root / "pom.xml").read_text(encoding="utf-8"))
                self.assertNotIn("observability/check_request.py", (root / "AGENTS.md").read_text(encoding="utf-8"))
                self.assertEqual("# How we watch production\n\nDashboards live in Grafana.\n", (root / "docs/observability.md").read_text(encoding="utf-8"))

    def test_no_observability_describes_only_what_is_installed(self):
        root = self.project(STANDARD)
        self.run_script(root, "--no-observability")
        guides = (root / "AGENTS.md").read_text(encoding="utf-8") + (root / "REVIEW.md").read_text(encoding="utf-8")
        for missing in ("HandledFailureFilter", "docs/observability.md", "panel", ":begin"):
            self.assertNotIn(missing, guides)
        self.assertIn("LogLeakCheck", guides)

    def test_the_pack_is_described_when_installed(self):
        root = self.project(STANDARD)
        self.run_script(root, "--observability")
        guides = (root / "AGENTS.md").read_text(encoding="utf-8") + (root / "REVIEW.md").read_text(encoding="utf-8")
        for present in ("LogLeakCheck", "HandledFailureFilter", "docs/observability.md"):
            self.assertIn(present, guides)
        self.assertNotIn(":begin", guides)
        self.assertNotIn(":begin", (root / "docs/observability.md").read_text(encoding="utf-8"))

    def test_a_project_without_the_filter_is_not_told_about_it(self):
        root = self.project(STANDARD.replace("spring-boot-starter-webmvc", "spring-boot-starter"))
        self.run_script(root, "--observability")
        guides = "".join((root / name).read_text(encoding="utf-8")
                         for name in ("AGENTS.md", "REVIEW.md", "docs/observability.md"))
        self.assertNotIn("HandledFailureFilter", guides)
        self.assertIn("LogLeakCheck", guides)

    def test_a_rerun_opting_out_keeps_describing_an_installed_pack(self):
        root = self.project(STANDARD)
        self.run_script(root, "--observability")
        (root / "REVIEW.md").unlink()
        self.run_script(root, "--no-observability")
        self.assertIn("HandledFailureFilter", (root / "REVIEW.md").read_text(encoding="utf-8"))

    def test_adding_the_pack_later_flags_the_agents_file(self):
        root = self.project(STANDARD)
        self.run_script(root, "--no-observability")
        self.assertIn("AGENTS.md doesn't mention the observability pack",
                      self.run_script(root, "--observability").stdout)

    def test_a_bare_rerun_keeps_the_last_installs_opt_outs_until_a_flag_adds_them(self):
        root = self.project(STANDARD)
        self.run_script(root, "--no-modules", "--no-observability")
        installed = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
        pom = (root / "pom.xml").read_text(encoding="utf-8")
        for _ in range(2):
            result = self.run_script(root)
            self.assertIn("kept --no-modules from the last install; pass --modules to add them", result.stdout)
            self.assertEqual(sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()), installed)
            self.assertEqual((root / "pom.xml").read_text(encoding="utf-8"), pom)

        self.run_script(root, "--modules", "--observability")
        self.assertTrue((root / "src/test/java/com/acme/orders/ModuleBoundariesTests.java").exists())
        self.assertTrue((root / "docs/observability.md").exists())
        self.assertNotIn("kept --no", self.run_script(root).stdout)

    def test_a_rerun_without_areas_does_not_add_the_areas_left_out(self):
        root = self.project(STANDARD)
        self.run_script(root, "--areas", "correctness")
        self.run_script(root)
        self.assertFalse((root / "src/test/java/com/acme/orders/ModuleBoundariesTests.java").exists())
        self.assertFalse((root / "docs/observability.md").exists())

    def test_a_lock_from_before_the_saved_options_infers_them(self):
        root = self.project(STANDARD)
        self.run_script(root, "--no-modules", "--no-observability")
        lock = root / ".claude/harness.lock"
        saved = json.loads(lock.read_text(encoding="utf-8"))
        del saved["options"]
        lock.write_text(json.dumps(saved), encoding="utf-8")
        result = self.run_script(root)
        self.assertIn("kept --no-modules from the last install", result.stdout)
        self.assertFalse((root / "docs/observability.md").exists())
        # The pack an older install added, as its lock records its doc, stays.
        root = self.project(STANDARD)
        self.run_script(root, "--observability")
        saved = json.loads((root / ".claude/harness.lock").read_text(encoding="utf-8"))
        del saved["options"]
        (root / ".claude/harness.lock").write_text(json.dumps(saved), encoding="utf-8")
        self.assertEqual(self.run_script(root).returncode, 0)
        self.assertIn("<artifactId>spring-boot-starter-opentelemetry</artifactId>",
                      (root / "pom.xml").read_text(encoding="utf-8"))
        self.assertIn("observability/check_request.py", (root / "AGENTS.md").read_text(encoding="utf-8"))

    def test_jdbc_query_time_has_a_histogram(self):
        root = self.project(STANDARD)
        self.run_script(root, "--observability")
        self.assertIn("jdbc.query: true", (root / "src/main/resources/application-observability-defaults.yml")
                      .read_text(encoding="utf-8"))

    def test_sql_tracing_comes_only_with_a_database(self):
        root = self.project(STANDARD)
        self.run_script(root, "--observability")
        self.assertNotIn("datasource-micrometer", (root / "pom.xml").read_text(encoding="utf-8"))
        with_jdbc = STANDARD.replace("<dependencies>", """<dependencies>
    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-jdbc</artifactId></dependency>""", 1)
        root = self.project(with_jdbc)
        self.run_script(root, "--observability")
        pom_text = (root / "pom.xml").read_text(encoding="utf-8")
        self.assertEqual(pom_text.count("<artifactId>datasource-micrometer-spring-boot</artifactId>"), 1)
        self.assertIn("<datasource-micrometer.version>", pom_text)

    def test_existing_config_imports_the_defaults_and_loses_unsafe_endpoints(self):
        root = self.project(STANDARD, {"src/main/resources/application.properties":
                                       "spring.application.name=orders\n"
                                       "management.endpoints.web.exposure.include=configprops,env,health,info\n"})
        self.run_script(root, "--observability")
        config = (root / "src/main/resources/application.properties").read_text(encoding="utf-8")
        self.assertIn("spring.config.import=optional:classpath:application-observability-defaults.yml", config)
        self.assertIn("management.endpoints.web.exposure.include=health,info\n", config)

    def test_exposure_on_a_separate_management_port_is_left_to_the_gate(self):
        exposure = "management.endpoints.web.exposure.include=health,loggers\n"
        root = self.project(STANDARD, {"src/main/resources/application.properties":
                                       "spring.application.name=orders\nmanagement.server.port=9090\n" + exposure})
        self.run_script(root)
        self.assertIn(exposure, (root / "src/main/resources/application.properties").read_text(encoding="utf-8"))

    def test_an_existing_import_is_joined_not_replaced(self):
        root = self.project(STANDARD, {"src/main/resources/application.properties":
                                       "spring.application.name=orders\n"
                                       "spring.config.import=optional:file:.env.properties\n"})
        self.run_script(root, "--observability")
        self.run_script(root)
        config = (root / "src/main/resources/application.properties").read_text(encoding="utf-8")
        self.assertIn("spring.config.import=optional:file:.env.properties,"
                      "optional:classpath:application-observability-defaults.yml\n", config)
        self.assertEqual(config.count("spring.config.import"), 1)

    def test_an_existing_yaml_import_is_joined_not_replaced(self):
        root = self.project(STANDARD, {"src/main/resources/application.yml":
                                       "spring:\n  config:\n    import: optional:file:.env[.properties]\n"
                                       "  application:\n    name: orders\n"})
        self.run_script(root, "--observability")
        config = (root / "src/main/resources/application.yml").read_text(encoding="utf-8")
        self.assertIn("    import: optional:file:.env[.properties],"
                      "optional:classpath:application-observability-defaults.yml\n", config)

    def test_yaml_import_forms_stay_valid_or_are_left_for_a_person(self):
        location = "optional:classpath:application-observability-defaults.yml"
        spec = importlib.util.spec_from_file_location("apply_harness", SCRIPT)
        harness = importlib.util.module_from_spec(spec)
        sys.modules["apply_harness"] = harness
        spec.loader.exec_module(harness)
        nested = "spring:\n  config:\n    import: {}\n"
        for existing, joined in (('"a.yml"', f'"a.yml,{location}"'),
                                 ("'a.yml' # note", f"'a.yml,{location}' # note"),
                                 ("[a.yml, b.yml]", f"[a.yml, b.yml, {location}]"),
                                 ("a.yml # note", f"a.yml,{location} # note")):
            self.assertEqual(harness.import_observability_defaults(nested.format(existing), True), nested.format(joined))
        self.assertEqual(harness.import_observability_defaults("spring.config.import: a.yml\n", True),
                         f"spring.config.import: a.yml,{location}\n")
        for unsafe in ("spring:\n  config:\n    import:\n      - a.yml\n", nested.format("[a[1].yml]"),
                       nested.format("a.yml") + "---\n" + nested.format("b.yml"),
                       "spring:\n    application:\n        name: orders\n", "spring: # main\n  application:\n    name: a\n"):
            self.assertIsNone(harness.import_observability_defaults(unsafe, True), unsafe)
        unrelated = "app:\n  import: catalog.csv\n"
        self.assertIn("app:\n  import: catalog.csv\n", harness.import_observability_defaults(unrelated, True))
        self.assertIn(f"spring:\n  config:\n    import: {location}\n", harness.import_observability_defaults(unrelated, True))
        self.assertIsNone(harness.import_observability_defaults("spring.config.import[0]=a.yml\n", False))
        self.assertIsNone(harness.import_observability_defaults("spring.config.import=a.yml,\\\n  b.yml\n", False))

    def test_a_list_import_stays_valid_yaml_after_a_second_run(self):
        root = self.project(STANDARD, {"src/main/resources/application.yml":
                                       "spring:\n  application:\n    name: orders\n  config:\n    import: [a.yml]\n"})
        self.run_script(root, "--observability")
        self.run_script(root)
        config = (root / "src/main/resources/application.yml").read_text(encoding="utf-8")
        self.assertEqual(config.count("application-observability-defaults.yml"), 1)
        self.assertIn("import: [a.yml, optional:classpath:", config)

    def test_yaml_config_gets_the_import_under_spring(self):
        root = self.project(STANDARD, {"src/main/resources/application.yml": "spring:\n  application:\n    name: orders\n"})
        self.run_script(root, "--observability")
        config = (root / "src/main/resources/application.yml").read_text(encoding="utf-8")
        self.assertIn("spring:\n  config:\n    import: optional:classpath:application-observability-defaults.yml\n"
                      "  application:\n", config)

    def test_a_first_install_checks_modules_only_where_the_project_declares_them(self):
        def dependency(name: str) -> str:
            return (f"<dependency><groupId>org.springframework.modulith</groupId><artifactId>spring-modulith-{name}"
                    "</artifactId></dependency>")

        def using(xml: str) -> str:
            return STANDARD.replace("<dependencies>\n", "<dependencies>\n    " + xml + "\n", 1)
        java, kotlin, test = "src/main/java/com/acme/orders/", "src/main/kotlin/com/acme/orders/", "src/test/java/com/acme/orders/"
        for name, build, sources, declared in (
                ("nothing", STANDARD, {}, False),
                ("the event log", using(dependency("events-api") + dependency("starter-jpa")), {java + "service/On.java":
                 "class On {\n    @ApplicationModuleListener\n    void on(String event) {}\n}\n"}, False),
                ("comments and texts", using(f"<!-- {dependency('starter-core')} -->"), {java + "service/On.java":
                 "/*\n   @ApplicationModule\n*/\nclass On { String text = \"@NamedInterface\"; } // @Modulith\n"}, False),
                ("managed only", STANDARD.replace("<dependencies>\n", "<dependencyManagement><dependencies>"
                 f"{dependency('starter-core')}</dependencies></dependencyManagement>\n  <dependencies>\n", 1), {}, False),
                ("a dependency", using(dependency("starter-core")), {}, True),
                ("a package", STANDARD, {java + "billing/package-info.java":
                 "@org.springframework.modulith.ApplicationModule\npackage com.acme.orders.billing;\n"}, True),
                ("a test", STANDARD, {test + "ModularityTests.java":
                 "class ModularityTests {\n    void verify() {\n        ApplicationModules\n            .of(OrdersApplication.class).verify();\n    }\n}\n"}, True),
                ("Kotlin", STANDARD, {kotlin + "billing/Billing.kt": "@ApplicationModule\nclass Billing\n"}, True)):
            with self.subTest(name):
                root = self.project(build, sources)
                first = self.run_script(root)
                self.assertEqual(0, first.returncode, first.stderr)
                gate = root / "src/test/java/com/acme/orders/ModuleBoundariesTests.java"
                self.assertEqual(declared, gate.exists())
                self.assertIn(f"HAS_MODULES = {str(declared).lower()};", gate.with_name("HarnessSupport.java").read_text(encoding="utf-8"))
                self.assertEqual(not declared, "module boundaries aren't checked: nothing in the project declares modules" in first.stdout)
                self.run_script(root)
                self.assertEqual(declared, gate.exists(), "a rerun keeps the choice and doesn't read back what the harness added")
                self.assertIn(f"HAS_MODULES = {str(declared).lower()};", gate.with_name("HarnessSupport.java").read_text(encoding="utf-8"))

    def test_the_rules_know_of_modules_the_install_does_not_check(self):
        root = self.project(STANDARD, {"src/main/java/com/acme/orders/billing/package-info.java":
                                       "@org.springframework.modulith.ApplicationModule\npackage com.acme.orders.billing;\n"})
        support = root / "src/test/java/com/acme/orders/HarnessSupport.java"
        for flags, has in ((("--areas", "tests"), "true"), ((), "true"), (("--no-modules",), "false"), ((), "false"), (("--modules",), "true")):
            with self.subTest(flags):
                done = self.run_script(root, *flags)
                self.assertEqual(0, done.returncode, done.stderr)
                self.assertIn(f"HAS_MODULES = {has};", support.read_text(encoding="utf-8"))

    def test_named_modules_reach_the_test_and_stay_on_a_rerun(self):
        java = "src/main/java/com/acme/orders/"
        root = self.project(STANDARD, {java + f"{name}/A.java": "class A {}\n" for name in (
            "modules/billing/internal", "modules/shipping", "common", "web")} | {java + "modules/empty/notes.txt": ""})
        gate = root / "src/test/java/com/acme/orders/ModuleBoundariesTests.java"
        unknown = self.run_script(root, "--modules", "modules.billing,modules.nowhere,modules.empty")
        self.assertEqual(1, unknown.returncode)
        self.assertIn("no package modules.nowhere, modules.empty with classes", unknown.stderr)
        self.assertIn("It has common, modules, web.", unknown.stderr)
        self.assertFalse(gate.exists())
        self.assertEqual(2, self.run_script(root, "--modules", "orders;drop").returncode)

        named = self.run_script(root, "--modules", "web,modules.billing")
        self.assertEqual(0, named.returncode, named.stderr)
        self.assertIn("not checked as modules: common, modules, modules.shipping", named.stdout)
        text = gate.read_text(encoding="utf-8")
        self.assertIn('> MODULES = List.of("web", "modules.billing");', text)
        self.assertIn('NOT_MODULES = List.of("common", "modules", "modules.shipping");', text)
        self.assertIn('MODULES = List.of("web", "modules.billing");', gate.with_name("HarnessSupport.java").read_text(encoding="utf-8"))
        self.assertIn("The modules, under `com.acme.orders`, are `web`, `modules.billing`", (root / "AGENTS.md").read_text(encoding="utf-8"))

        (root / java / "modules/returns").mkdir()
        (root / java / "modules/returns/A.java").write_text("class A {}\n", encoding="utf-8")
        gate.write_text(text.replace('List.of("web", "modules.billing")', 'List\n            .of(\n            "web",\n            "modules.billing")'), encoding="utf-8")
        again = self.run_script(root)
        self.assertEqual(0, again.returncode, again.stderr)
        self.assertIn("ModuleBoundariesTests.java (up to date)", again.stdout, "as a formatter leaves it")
        self.assertNotIn("modules.returns", gate.read_text(encoding="utf-8"), "a new package beside a module is checked as one")
        (root / "src/test/resources/modulith_store").write_text("cycle|a,b\n", encoding="utf-8")
        self.assertNotIn("other modules than before", self.run_script(root).stdout)
        self.assertIn("other modules than before", self.run_script(root, "--modules", "modules.billing,modules.returns").stdout)
        self.assertIn('MODULES = List.of("modules.billing", "modules.returns");', gate.with_name("HarnessSupport.java").read_text(encoding="utf-8"))
        self.assertIn('> MODULES = List.of("modules.billing", "modules.returns");', gate.read_text(encoding="utf-8"))
        skill = (root / ".claude/skills/add-module/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("com.acme.orders.modules.<module>.internal", skill)
        readable = gate.read_text(encoding="utf-8")
        gate.write_text(readable.replace('List.of("modules.billing"', 'Arrays.asList("modules.billing"'), encoding="utf-8")
        unreadable = self.run_script(root)
        self.assertEqual(1, unreadable.returncode)
        self.assertIn("can't read which packages", unreadable.stderr)
        gate.write_text(readable, encoding="utf-8")
        self.run_script(root, "--modules")
        self.assertIn("> MODULES = List.of();", gate.read_text(encoding="utf-8"))

    def test_an_install_that_checked_undeclared_modules_keeps_checking_them(self):
        root = self.project(STANDARD)
        self.run_script(root, "--modules")
        lock, gate = root / ".claude/harness.lock", root / "src/test/java/com/acme/orders/ModuleBoundariesTests.java"
        saved = json.loads(lock.read_text(encoding="utf-8"))
        del saved["options"]
        lock.write_text(json.dumps(saved), encoding="utf-8")
        self.run_script(root)
        self.assertTrue(gate.exists(), "a lock from before it kept the options")
        lock.unlink()
        self.run_script(root)
        self.assertTrue(gate.exists(), "a lock that git ignores")

    def test_no_modules_leaves_out_modulith_for_layered_projects(self):
        root = self.project(STANDARD)
        self.assertEqual(self.run_script(root, "--no-modules").returncode, 0)
        self.assertNotIn("modulith", (root / "pom.xml").read_text(encoding="utf-8"))
        self.assertFalse((root / "src/test/java/com/acme/orders/ModuleBoundariesTests.java").exists())
        self.assertFalse((root / ".claude/skills/add-module").exists())
        agents = (root / "AGENTS.md").read_text(encoding="utf-8") + project_skill(root)
        self.assertNotIn("ModuleBoundariesTests", agents)
        self.assertNotIn("## Modules", agents)
        self.assertNotIn("modules:", agents)

    def test_areas_install_only_the_rules_of_the_parts_named(self):
        root = self.project(STANDARD)
        self.assertEqual(self.run_script(root, "--areas", "design,determinism").returncode, 0)
        tests = root / "src/test/java/com/acme/orders"
        code_rules = (tests / "CodeRulesTests.java").read_text(encoding="utf-8")
        self.assertIn("void timeComesFromAClock()", code_rules)
        self.assertNotIn("void testsWaitForWhatTheyNeed()", code_rules)
        self.assertNotIn("void exceptionHandlersLiveInControllerAdvice()", code_rules)
        self.assertIn("void parameterListsStayShort()", (tests / "DesignRulesTests.java").read_text(encoding="utf-8"))
        body = re.sub(r'"(?:[^"\\\n]|\\.)*"|//[^\n]*|/\*[\s\S]*?\*/', " ",
                      re.sub(r"^import .*\n", "", code_rules, flags=re.M))
        unused = [name for name in re.findall(r"^import (?:static )?[\w.]+\.(\w+);", code_rules, re.M)
                  if not re.search(rf"\b{name}\b", body)]
        self.assertEqual([], unused, "Spotless's check rejects unused imports")
        self.assertLess(len(re.findall(r"^import ", code_rules, re.M)),
                        len(re.findall(r"^import ", (SKILL / "assets/tests/CodeRulesTests.java").read_text(encoding="utf-8"),
                                       re.M)))
        self.assertFalse((tests / "ModuleBoundariesTests.java").exists())
        self.assertFalse((root / "compose.observability.yml").exists())
        self.assertNotIn("NullAway", (root / "pom.xml").read_text(encoding="utf-8"))
        self.run_script(root, "--no-modules", "--no-observability")
        self.assertEqual(code_rules, (tests / "CodeRulesTests.java").read_text(encoding="utf-8"),
                         "a rerun without --areas keeps the rule areas installed")
        self.run_script(root, "--areas", "design,determinism,tests")
        self.assertIn("void testsWaitForWhatTheyNeed()", (tests / "CodeRulesTests.java").read_text(encoding="utf-8"))

    def test_a_rerun_with_areas_adds_to_the_parts_installed(self):
        root = self.project(STANDARD)
        self.run_script(root, "--areas", "correctness")
        code_rules = root / "src/test/java/com/acme/orders/CodeRulesTests.java"
        result = self.run_script(root, "--areas", "tests")
        self.assertIn("kept the installed correctness rules beside --areas; pass --replace-areas", result.stdout)
        self.assertIn("void exceptionHandlersLiveInControllerAdvice()", code_rules.read_text(encoding="utf-8"))
        self.assertIn("void testsWaitForWhatTheyNeed()", code_rules.read_text(encoding="utf-8"))
        self.run_script(root, "--areas", "tests", "--replace-areas")
        self.assertNotIn("void exceptionHandlersLiveInControllerAdvice()", code_rules.read_text(encoding="utf-8"))
        self.assertIn("void testsWaitForWhatTheyNeed()", code_rules.read_text(encoding="utf-8"))

    def test_removing_the_harness_keeps_the_teams_edits(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        sample = Path(__file__).resolve().parents[1] / "harness-sample/project"
        shutil.copytree(sample, root, dirs_exist_ok=True)

        def git(*args, status=0):
            result = subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t",
                                     "-c", "core.editor=true", "-c", "core.autocrlf=false", *args],
                                    cwd=root, capture_output=True, text=True)
            self.assertEqual(status, result.returncode, result.stdout + result.stderr)
            return result.stdout.strip()

        def commit(name):
            git("add", "-A")
            git("commit", "-qm", name)
            git("tag", name)

        git("init", "-q")
        commit("original")
        result = self.run_script(root, "--areas", "correctness", "--guardrails", "--nullaway", "marked")
        self.assertEqual(0, result.returncode, result.stderr)
        commit("INSTALL")
        result = self.run_script(root, "--areas", "tests")
        self.assertEqual(0, result.returncode, result.stderr)
        commit("RERUN")

        build = root / "pom.xml"
        agents = root / "AGENTS.md"
        note = "Use the shop glossary for product names.\n"
        build.write_text(build.read_text(encoding="utf-8").replace("0.0.1-SNAPSHOT", "0.0.2-SNAPSHOT"),
                         encoding="utf-8", newline="\n")
        agents.write_text(agents.read_text(encoding="utf-8") + note, encoding="utf-8", newline="\n")
        commit("team")

        options = (SKILL / "references/apply-options.md").read_text(encoding="utf-8")
        removal = options.partition("## Removing the harness\n")[2].partition("\n## ")[0]
        commands = re.findall(r"^git revert --no-edit \w+$", removal, re.M)
        self.assertEqual(["git revert --no-edit RERUN", "git revert --no-edit INSTALL"], commands)
        git(*commands[0].split()[1:])
        git(*commands[1].split()[1:], status=1)
        self.assertEqual("UD AGENTS.md", git("status", "--short", "--", "AGENTS.md"))
        self.assertTrue(agents.read_text(encoding="utf-8").endswith(note))
        agents.write_text(note, encoding="utf-8", newline="\n")
        self.assertIn("git add AGENTS.md", removal)
        git("add", "AGENTS.md")
        self.assertIn("git revert --continue", removal)
        git("revert", "--continue")

        self.assertEqual("", git("status", "--short"))
        self.assertEqual("AGENTS.md\npom.xml", git("diff", "--name-only", "original", "HEAD"))
        self.assertEqual(note, agents.read_text(encoding="utf-8"))
        original = (sample / "pom.xml").read_text(encoding="utf-8")
        self.assertEqual(original.replace("0.0.1-SNAPSHOT", "0.0.2-SNAPSHOT"), build.read_text(encoding="utf-8"))

    def test_a_rerun_with_areas_keeps_modules_and_null_safety_it_doesnt_name(self):
        root = self.project(STANDARD)
        self.run_script(root, *FULL)
        pom = root / "pom.xml"
        self.assertNotIn("NullAway:OnlyNullMarked=true", pom.read_text(encoding="utf-8"))
        self.run_script(root, "--areas", "tests")
        self.assertTrue((root / "src/test/java/com/acme/orders/ModuleBoundariesTests.java").exists())
        self.assertNotIn("NullAway:OnlyNullMarked=true", pom.read_text(encoding="utf-8"))
        self.run_script(root, "--areas", "tests", "--replace-areas")
        self.assertFalse((root / "src/test/java/com/acme/orders/ModuleBoundariesTests.java").exists())
        self.assertIn("NullAway:OnlyNullMarked=true", pom.read_text(encoding="utf-8"))

    def test_replace_areas_needs_areas(self):
        result = self.run_script(self.project(STANDARD), "--replace-areas")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("--replace-areas needs --areas", result.stderr)

    def test_areas_without_tests_leave_out_the_test_writing_rules(self):
        root = self.project(STANDARD)
        self.run_script(root, "--areas", "design,correctness")
        code_rules = root / "src/test/java/com/acme/orders/CodeRulesTests.java"
        for rule in ("testsLeaveTheContextClean", "springTestsTakeContainersFromTheContext"):
            self.assertNotIn(f"void {rule}()", code_rules.read_text(encoding="utf-8"))
        self.run_script(root, "--areas", "design,correctness,determinism,tests")
        for rule in ("testsLeaveTheContextClean", "springTestsTakeContainersFromTheContext"):
            self.assertIn(f"void {rule}()", code_rules.read_text(encoding="utf-8"))

    def installed_files(self, root: Path) -> set[str]:
        return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}

    def test_a_pull_request_collapses_the_harness_tests_and_shows_what_the_team_writes(self):
        folder = "src/test/java/com/acme/orders/"
        root = self.project(STANDARD, {".gitattributes": "*.png binary\n"})
        self.assertIn("patched  .gitattributes", self.run_script(root).stdout)
        attributes = root / ".gitattributes"

        def collapsed() -> list[str]:
            return [line.split(" ")[0].removeprefix(folder) for line in attributes.read_text(encoding="utf-8").splitlines()
                    if line.endswith(" linguist-generated")]
        self.assertTrue(attributes.read_text(encoding="utf-8").startswith("*.png binary\n"))
        self.assertEqual({"BuildSetupTests.java", "CodeRulesTests.java", "ConfigurationKeysTests.java", "DesignRulesTests.java",
                          "HarnessSupport.java", "LogLeakCheck.java", "RuleChoices.java", "UnusedCodeTests.java",
                          "BuildSetupSupport.java", "CodeRulesSupport.java", "ConfigurationKeysSupport.java",
                          "DesignRulesSupport.java", "UnusedCodeSupport.java"}, set(collapsed()))
        self.assertNotIn("harness-rules.properties", attributes.read_text(encoding="utf-8"))
        # A file the team edits is its own from then on: the next run shows it again.
        rules = root / folder / "CodeRulesTests.java"
        rules.write_text(rules.read_text(encoding="utf-8").replace("void timeComesFromAClock", "void ours"), encoding="utf-8")
        self.run_script(root)
        self.assertNotIn("CodeRulesTests.java", collapsed())
        self.assertIn("RuleChoices.java", collapsed())

    def test_a_rerun_leaves_the_collapsed_files_as_they_are(self):
        repo = Path(tempfile.mkdtemp())
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        backend = repo / "my backend"
        shutil.copytree(self.project(STANDARD), backend)
        self.run_script(backend, "--guardrails")
        first = (repo / ".gitattributes").read_text(encoding="utf-8")
        self.assertIn('"my backend/src/test/java/com/acme/orders/RuleChoices.java" linguist-generated\n', first)
        self.assertIn("*.sh text eol=lf\n", first)
        self.run_script(backend, "--guardrails")
        self.assertEqual(first, (repo / ".gitattributes").read_text(encoding="utf-8"))

    def test_marks_the_team_wrote_stay_and_two_projects_leave_each_others_lines_in_place(self):
        repo = Path(tempfile.mkdtemp())
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        tests = "one/src/test/java/com/acme/orders/"
        team = f"{tests}generated/Example.java linguist-generated\n{tests}fixtures/*.java linguist-generated\n"
        attributes = repo / ".gitattributes"
        attributes.write_text(team, encoding="utf-8")
        for name in ("one", "two"):
            shutil.copytree(self.project(STANDARD), repo / name)
            self.run_script(repo / name)
        first = attributes.read_text(encoding="utf-8")
        self.assertTrue(first.startswith(team), first)
        for name in ("one", "two"):
            self.run_script(repo / name)
            self.assertEqual(first, attributes.read_text(encoding="utf-8"), name)

    def test_a_first_install_adds_rules_and_no_agent_or_null_checks(self):
        root = self.project(STANDARD)
        before = self.installed_files(root)
        result = self.run_script(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        added = self.installed_files(root) - before
        self.assertIn("src/test/java/com/acme/orders/CodeRulesTests.java", added)
        self.assertIn("src/test/java/com/acme/orders/LogLeakCheck.java", added)
        for unasked in (".claude/settings.json", ".claude/hooks/guard.sh", ".claude/hooks/verify-on-stop.sh",
                        ".codex/hooks.json", ".github/workflows/harness-integrity.yml", ".mvn/jvm.config",
                        ".github/harness/check-protected.sh", ".github/harness/check-file-size.sh"):
            self.assertNotIn(unasked, added)
        self.assertNotIn("NullAway", (root / "pom.xml").read_text(encoding="utf-8"))
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        for absent in ("NullAway", "File size", "Stop hook", "a hook runs", "harness blocks edits", "guardrails:"):
            self.assertNotIn(absent, agents)
        self.assertIn("--guardrails", result.stdout)
        self.assertIn("--nullaway", result.stdout)
        files = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
        self.run_script(root)
        self.assertEqual(files, {path: path.read_bytes() for path in root.rglob("*") if path.is_file()})

    def test_guardrails_come_when_asked_stay_on_a_rerun_and_go_when_refused(self):
        root = self.project(STANDARD, {".claude/settings.json": json.dumps(
            {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "notify.sh"}]}]}})})
        self.run_script(root)
        self.assertNotIn("guard.sh", (root / ".claude/settings.json").read_text(encoding="utf-8"))
        self.run_script(root, "--guardrails")
        parts = [".claude/hooks/guard.sh", ".claude/hooks/verify-on-stop.sh", ".codex/hooks.json",
                 ".github/workflows/harness-integrity.yml", ".github/harness/check-file-size.sh"]
        self.run_script(root)
        self.assertEqual([part for part in parts if not (root / part).exists()], [])
        result = self.run_script(root, "--no-guardrails")
        self.assertEqual([part for part in parts if part != ".codex/hooks.json" and (root / part).exists()], [], result.stdout)
        for settings in (".claude/settings.json", ".codex/hooks.json"):
            self.assertNotIn(".claude/hooks/", (root / settings).read_text(encoding="utf-8"), settings)
        self.assertIn("notify.sh", (root / ".claude/settings.json").read_text(encoding="utf-8"))
        self.run_script(root)
        self.assertFalse((root / ".claude/hooks/guard.sh").exists())

    def test_a_rerun_never_brings_back_what_the_team_deleted(self):
        root = self.project(STANDARD)
        self.run_script(root, "--guardrails")
        gone = [root / name for name in (".github/workflows/harness-integrity.yml", ".claude/skills/add-rule/SKILL.md",
                                         "src/test/java/com/acme/orders/DesignRulesTests.java")]
        for path in gone:
            path.unlink()
        result = self.run_script(root)
        self.assertEqual([path.name for path in gone if path.exists()], [])
        self.assertIn("harness-integrity.yml", result.stdout)
        self.assertIn("deleted since", result.stdout)
        self.run_script(root, "--guardrails")
        self.assertTrue(gone[0].exists(), "asking for a part again brings it back")

    def test_a_partial_install_holds_and_describes_only_its_rules(self):
        root = self.project(STANDARD)
        self.run_script(root, "--areas", "correctness,determinism")
        tests = root / "src/test/java/com/acme/orders"
        unused = (tests / "UnusedCodeTests.java").read_text(encoding="utf-8")
        self.assertIn("settingsAreRead", unused)
        for left_out in ("productionMethodsAreNotThereOnlyForTests", "HarnessSupport.all()", "ENTRY_POINTS"):
            self.assertNotIn(left_out, unused)
        agents = project_skill(root)
        for absent in ("called only from tests", "@DirtiesContext", "more than 7 parameters", "JVM per test class", "-area:"):
            self.assertNotIn(absent, agents)
        for present in ("calls its own `@Transactional`", "code starts its own threads", "a setting nothing reads"):
            self.assertIn(present, agents)
        self.assertNotRegex(agents, r"; \|")
        code_rules = "".join((tests / name).read_text(encoding="utf-8") for name in ("CodeRulesTests.java", "CodeRulesSupport.java"))
        self.assertNotIn("DirtiesContext", code_rules, "a helper only a rule left out uses")
        self.assertIn("notCallRemoteClientsInsideATransaction", code_rules)
        self.assertNotIn("HarnessSupport.all()", code_rules, "reads the test classes for one rule")
        for unused in ("assumeFalse", "productionAndTests", "class Tests"):
            self.assertNotIn(unused, code_rules, "no rule left reads the test classes")
        self.run_script(root, "--areas", "design,tests")
        self.assertIn("productionMethodsAreNotThereOnlyForTests", (tests / "UnusedCodeTests.java").read_text(encoding="utf-8"))
        self.assertIn("called only from tests", project_skill(root))
        self.assertIn("HarnessSupport.all()", (tests / "CodeRulesSupport.java").read_text(encoding="utf-8"))

    def test_asking_for_a_part_leaves_another_part_deleted(self):
        root = self.project(STANDARD)
        self.run_script(root)
        tests = root / "src/test/java/com/acme/orders"
        for name in ("DesignRulesTests.java", "HarnessSupport.java"):
            (tests / name).unlink()
        self.run_script(root, "--areas", "tests")
        self.assertFalse((tests / "DesignRulesTests.java").exists())
        self.assertTrue((tests / "HarnessSupport.java").exists(), "the other rule tests don't compile without it")
        self.run_script(root, "--areas", "design")
        self.assertTrue((tests / "DesignRulesTests.java").exists())

    def test_a_rule_test_and_its_support_class_change_together(self):
        # Each calls the other: one from a newer harness beside the other from an older one doesn't compile.
        tests = "src/test/java/com/acme/orders/"
        note = "\n// the team's note\n"

        root = self.project(STANDARD)
        self.run_script(root, "--areas", "determinism")
        with (root / tests / "CodeRulesSupport.java").open("a", encoding="utf-8") as support:
            support.write(note)
        out = self.run_script(root, "--areas", "determinism,tests").stdout
        self.assertNotIn("notDirtyTheContext", (root / tests / "CodeRulesTests.java").read_text(encoding="utf-8"),
                         "a rule whose check the edited support class lacks")
        self.assertRegex(out, r"kept +src/test/java/com/acme/orders/CodeRulesTests\.java \(.*CodeRulesSupport\.java")

        root = self.project(STANDARD)  # installed before the split, and the team edited its rule test
        self.run_script(root)
        with (root / tests / "CodeRulesTests.java").open("a", encoding="utf-8") as rules:
            rules.write(note)
        (root / tests / "CodeRulesSupport.java").unlink()
        lock = json.loads((root / ".claude/harness.lock").read_text(encoding="utf-8"))
        del lock[tests + "CodeRulesSupport.java"]
        (root / ".claude/harness.lock").write_text(json.dumps(lock), encoding="utf-8")
        self.run_script(root)
        self.assertFalse((root / tests / "CodeRulesSupport.java").exists(), "imports what the older rule test keeps private")

        root = self.project(STANDARD)
        self.run_script(root)
        (root / tests / "CodeRulesTests.java").unlink()
        out = self.run_script(root).stdout
        self.assertFalse((root / tests / "CodeRulesSupport.java").exists(), "imports the deleted rule test")
        self.assertIn("removed  src/test/java/com/acme/orders/CodeRulesSupport.java", out)

        root = self.project(STANDARD)
        self.run_script(root, "--modules")
        with (root / tests / "ModuleBoundariesTests.java").open("a", encoding="utf-8") as rules:
            rules.write(note)
        self.run_script(root, "--no-modules")
        self.assertTrue((root / tests / "ModuleBoundariesSupport.java").exists(), "the edited rule test calls it")

    def test_a_deleted_file_takes_its_registration_with_it(self):
        root = self.project(STANDARD)
        self.run_script(root, "--guardrails")
        extension = root / "src/test/resources/META-INF/services/org.junit.jupiter.api.extension.Extension"
        for path in (root / "src/test/java/com/acme/orders/LogLeakCheck.java", extension,
                     root / ".claude/hooks/verify-on-stop.sh"):
            path.unlink()
        self.run_script(root)
        self.assertFalse(extension.exists())
        for settings in (".claude/settings.json", ".codex/hooks.json"):
            text = (root / settings).read_text(encoding="utf-8")
            self.assertNotIn("verify-on-stop.sh", text)
            self.assertIn("guard.sh", text)

    def test_a_leak_check_deleted_alone_is_unregistered_and_other_extensions_stay(self):
        extension = "src/test/resources/META-INF/services/org.junit.jupiter.api.extension.Extension"
        root = self.project(STANDARD, {extension: "com.acme.Own\n"})
        self.run_script(root)
        (root / "src/test/java/com/acme/orders/LogLeakCheck.java").unlink()
        self.run_script(root, "--parallel-tests")
        self.assertEqual((root / extension).read_text(encoding="utf-8"), "com.acme.Own\n")
        self.assertIn("parallel.enabled=true",
                      (root / "src/test/resources/junit-platform.properties").read_text(encoding="utf-8"))

    def test_only_the_harnesss_hooks_are_unregistered(self):
        settings = json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "bash .claude/hooks/guard.sh"}]}]}})
        root = self.project(STANDARD, {".claude/hooks/guard.sh": "echo ours\n", ".claude/settings.json": settings})
        self.run_script(root, "--no-guardrails")
        self.assertEqual((root / ".claude/settings.json").read_text(encoding="utf-8"), settings)
        root = self.project(STANDARD)
        self.run_script(root, "--guardrails")
        for hook in ("guard.sh", "verify-on-stop.sh"):
            (root / ".claude/hooks" / hook).unlink()
        self.run_script(root)
        self.assertNotIn(".claude/hooks/", (root / ".claude/settings.json").read_text(encoding="utf-8"))
        self.assertTrue((root / ".github/workflows/harness-integrity.yml").exists())

    def test_a_modules_only_install_stays_that_way_and_asking_again_restores_its_test(self):
        driver = """    <dependency>
      <groupId>org.postgresql</groupId>
      <artifactId>postgresql</artifactId>
    </dependency>
"""
        root = self.project(add_after(STANDARD, "<dependencies>\n", driver))
        self.run_script(root, "--areas", "modules")
        files = self.installed_files(root)
        self.run_script(root)
        self.assertEqual(files, self.installed_files(root))
        self.assertNotIn("| `CodeRulesTests`", (root / "AGENTS.md").read_text(encoding="utf-8"))
        gate = root / "src/test/java/com/acme/orders/ModuleBoundariesTests.java"
        gate.unlink()
        self.run_script(root)
        self.assertFalse(gate.exists())
        self.run_script(root, "--modules")
        self.assertTrue(gate.exists())

    def test_null_checks_added_later_keep_the_classpath_processors(self):
        lombok = """    <dependency>
      <groupId>org.projectlombok</groupId>
      <artifactId>lombok</artifactId>
      <optional>true</optional>
    </dependency>
"""
        root = self.project(add_after(STANDARD, "<dependencies>\n", lombok))
        self.run_script(root)
        self.run_script(root, "--nullaway", "all")
        paths = ET.parse(root / "pom.xml").getroot().findall(".//m:annotationProcessorPaths/m:path/m:artifactId", NS)
        self.assertEqual([path.text for path in paths], ["lombok", "error_prone_core", "nullaway"])

    def test_no_guardrails_cleans_up_after_hooks_deleted_by_hand(self):
        root = self.project(STANDARD, {".codex/hooks.json": "{}"})
        self.run_script(root, "--no-guardrails")
        self.assertEqual((root / ".codex/hooks.json").read_text(encoding="utf-8"), "{}")
        self.run_script(root, "--guardrails")
        for hook in ("guard.sh", "verify-on-stop.sh"):
            (root / ".claude/hooks" / hook).unlink()
        self.run_script(root, "--no-guardrails")
        self.assertFalse((root / ".github/workflows/harness-integrity.yml").exists())
        self.assertNotIn("guard.sh", (root / ".claude/settings.json").read_text(encoding="utf-8"))

    def test_a_hook_named_like_the_harnesss_is_the_teams(self):
        own = {"type": "command", "command": "bash .claude/hooks/guard.sh.local"}
        settings = {"hooks": {"Stop": [{"hooks": [own]}]}}
        root = self.project(STANDARD, {".claude/settings.json": json.dumps(settings)})
        self.run_script(root, "--guardrails")
        self.assertIn("guard.sh.local", (root / ".claude/settings.json").read_text(encoding="utf-8"))

    def test_null_checks_can_be_added_to_a_project_with_its_own_compiler_plugin_later(self):
        root = self.project(add_after(STANDARD, "<artifactId>spring-boot-maven-plugin</artifactId>\n    </plugin>\n",
                                      MAPSTRUCT_COMPILER))
        self.run_script(root)
        self.assertNotIn("NullAway", (root / "pom.xml").read_text(encoding="utf-8"))
        result = self.run_script(root, "--nullaway", "all")
        self.assertEqual(result.returncode, 0, result.stderr)
        pom = (root / "pom.xml").read_text(encoding="utf-8")
        ET.fromstring(pom)
        self.assertIn("-XepOpt:NullAway:AnnotatedPackages=", pom)
        self.run_script(root, "--nullaway", "marked")
        self.assertIn("OnlyNullMarked=true", (root / "pom.xml").read_text(encoding="utf-8"))
        marked = (root / "pom.xml").read_text(encoding="utf-8")
        self.run_script(root)
        self.assertEqual(marked, (root / "pom.xml").read_text(encoding="utf-8"), "a plain rerun keeps the mode")

    def test_the_lock_doesnt_take_null_checks_nobody_asked_for_as_impossible(self):
        root = self.project(STANDARD)
        self.run_script(root)
        self.assertTrue(json.loads((root / ".claude/harness.lock").read_text(encoding="utf-8"))["options"]["nullaway"])

    def test_flyway_added_later_brings_the_migration_rule_once(self):
        root = self.project(STANDARD)
        self.run_script(root)
        agents, pom = root / "AGENTS.md", root / "pom.xml"
        self.assertNotIn("Never edit a migration", agents.read_text(encoding="utf-8"))
        pom.write_text(add_after(pom.read_text(encoding="utf-8"), "<dependencies>\n", """    <dependency>
      <groupId>org.flywaydb</groupId>
      <artifactId>flyway-core</artifactId>
    </dependency>
"""), encoding="utf-8")
        for _ in range(2):
            self.run_script(root)
            self.assertEqual(1, agents.read_text(encoding="utf-8").count("\n- Never edit a migration that is on the main branch"))

    def test_a_long_agents_file_from_an_older_release_is_kept_and_the_note_says_how_to_shorten_it(self):
        root = self.project(STANDARD)
        self.run_script(root)
        agents = root / "AGENTS.md"
        old = agents.read_text(encoding="utf-8").replace(
            "## Tests\n", "| Gate | Fails when | Fix |\n| --- | --- | --- |\n| `CodeRulesTests` | ours | ours |\n\n## Tests\n")
        agents.write_text(old, encoding="utf-8", newline="\n")
        result = self.run_script(root)
        self.assertEqual(old, agents.read_text(encoding="utf-8"))
        note = next(line for line in result.stdout.splitlines() if "still explains every gate" in line)
        self.assertIn("harness-gates, test-conventions, finish-change", note)

    def test_a_rerun_of_a_long_agents_file_keeps_the_teams_row_and_corrects_what_became_wrong(self):
        root = self.project(STANDARD)
        self.run_script(root, "--nullaway", "marked")
        agents = root / "AGENTS.md"
        marked = next(line for line in project_skill(root).splitlines() if line.startswith("| NullAway, at compile |"))
        ours = "| `DesignRulesTests` | ours | ours |"
        text = re.sub(r"^Null checks: .*\n\n", "", agents.read_text(encoding="utf-8"), flags=re.M)
        agents.write_text(text.replace("## Tests\n", f"| Gate | Fails when | Fix |\n| --- | --- | --- |\n{marked}\n{ours}\n\n## Tests\n")
                          .replace("## Skills\n", "## Skills\n\n- Writing a migration: `db-migration`\n"),
                          encoding="utf-8", newline="\n")
        pom = root / "pom.xml"
        pom.write_text(add_after(pom.read_text(encoding="utf-8"), "<dependencies>\n", FLYWAY), encoding="utf-8")
        self.run_script(root, "--nullaway", "all", "--areas", "correctness", "--replace-areas")
        updated = agents.read_text(encoding="utf-8")
        self.assertIn(ours, updated)
        self.assertIn("| NullAway, at compile | Code under `com.acme.orders` can pass", updated)
        self.assertNotIn("`db-migration`", updated)
        self.assertEqual(1, updated.count("\n- Never edit a migration"))

    def test_a_teams_own_agents_file_gets_the_migration_rule_when_flyway_comes_later(self):
        root = self.project(STANDARD, {"AGENTS.md": "# Orders\n\n## Modules\n\nOurs.\n\n## How to work here\n\nOurs too.\n"})
        self.run_script(root)
        pom = root / "pom.xml"
        pom.write_text(add_after(pom.read_text(encoding="utf-8"), "<dependencies>\n", FLYWAY), encoding="utf-8")
        for _ in range(2):
            result = self.run_script(root)
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertRegex(agents, r"\n- Never edit a migration .*\n<!-- harness:end -->\n$")
        self.assertEqual(1, agents.count("Never edit a migration"))
        self.assertNotIn("remove its Modules section", result.stdout, "that section is the team's")

    def test_an_agents_file_from_2_11_gets_the_line_on_null_checks_when_nullaway_comes_later(self):
        root = self.project(STANDARD)
        self.run_script(root)
        agents = root / "AGENTS.md"
        logging = "Log ERROR when someone must act, and DEBUG for the rest. Log internal ids, never"
        agents.write_text(agents.read_text(encoding="utf-8").replace("Log internal ids, never", logging), encoding="utf-8", newline="\n")
        self.run_script(root, "--nullaway", "all")
        self.assertRegex(agents.read_text(encoding="utf-8"), r"\nNull checks: Code under .*\n\nLog ERROR when someone")

    def test_the_line_on_null_checks_goes_when_the_team_takes_nullaway_out(self):
        root = self.project(STANDARD)
        pom = root / "pom.xml"
        self.run_script(root)
        without = pom.read_text(encoding="utf-8")
        self.run_script(root, "--nullaway", "marked")
        agents = root / "AGENTS.md"
        self.assertIn("Null checks: ", agents.read_text(encoding="utf-8"))
        row = next(line for line in project_skill(root).splitlines() if line.startswith("| NullAway, at compile |"))
        agents.write_text(agents.read_text(encoding="utf-8").replace("## Tests\n", f"{row}\n\n## Tests\n"), encoding="utf-8")
        pom.write_text(without, encoding="utf-8")
        self.run_script(root)
        self.assertNotIn("Null checks: ", agents.read_text(encoding="utf-8"))
        self.assertNotIn("NullAway, at compile", agents.read_text(encoding="utf-8"))

    def test_the_agents_file_stays_short(self):
        """Every session reads all of it. What only some tasks need goes in a project skill."""
        root = self.project(add_after(STANDARD, "<dependencies>\n", """    <dependency>
      <groupId>org.flywaydb</groupId>
      <artifactId>flyway-core</artifactId>
    </dependency>
"""))
        self.run_script(root, "--modules", "--observability", "--parallel-tests", *FULL)
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(agents.split()), 950)
        for skill in (root / ".claude/skills").iterdir():
            self.assertIn(f"`{skill.name}`", agents, "nothing tells the agent when to load it")

    def test_the_gates_skill_has_no_row_for_a_rule_test_left_out(self):
        for areas, absent in (("correctness", "DesignRulesTests"), ("design", "CodeRulesTests")):
            with self.subTest(areas):
                root = self.project(STANDARD)
                self.run_script(root, "--areas", areas)
                self.assertNotIn(f"| `{absent}`", project_skill(root))

    def test_an_existing_agents_file_gets_the_gates_and_test_guidance_but_no_working_habits(self):
        root = self.project(STANDARD, {"AGENTS.md": "# Orders\n\nOur own process.\n"})
        self.run_script(root)
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("Our own process.", agents)
        self.assertIn("## Done means verify passes", agents)
        self.assertIn("load `test-conventions`", agents)
        for habit in ("## How to work here", "search the repository", "Never commit on `main`"):
            self.assertNotIn(habit, agents)

    def test_generic_skills_stay_in_the_plugin(self):
        root = self.project(add_after(STANDARD, "<dependencies>\n", """    <dependency>
      <groupId>org.flywaydb</groupId>
      <artifactId>flyway-core</artifactId>
    </dependency>
"""))
        self.run_script(root, "--modules")
        self.assertEqual({path.name for path in (root / ".claude/skills").iterdir()},
                         {"add-module", "add-rule", "finish-change", "harness-gates", "test-conventions"})
        self.assertIn("Never edit a migration that is on the main branch", (root / "AGENTS.md").read_text(encoding="utf-8"))
        for skill in ("fix-audit", "move-code"):
            text = (SKILL.parent / skill / "SKILL.md").read_text(encoding="utf-8")
            self.assertNotIn("{{", text)
        old = root / ".claude/skills/move-code/SKILL.md"
        edited = root / ".agents/skills/fix-audit/SKILL.md"
        lock = json.loads((root / ".claude/harness.lock").read_text(encoding="utf-8"))
        for path in (old, edited):
            path.parent.mkdir(parents=True)
            path.write_text("from an older harness\n", encoding="utf-8", newline="\n")
            lock[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        edited.write_text("the team's changes\n", encoding="utf-8", newline="\n")
        (root / ".claude/harness.lock").write_text(json.dumps(lock), encoding="utf-8")
        self.run_script(root)
        self.assertFalse(old.exists())
        self.assertTrue(edited.exists())

    def test_the_harness_java_files_name_types_by_their_imports(self):
        # A formatter step such as Spotless's shortenFullyQualifiedTypes turns java.io.PrintWriter into an import, which
        # changes the code: a rerun takes the file for the team's edit and stops updating it. An app built in an eval
        # lost updates to two rule files that way. A name an import already takes stays qualified: no formatter can
        # shorten it.
        for source in sorted((SKILL / "assets/tests").glob("*.java")) + sorted((SKILL / "assets/observability").glob("*.java")):
            text = source.read_text(encoding="utf-8")
            code = re.sub(r'"""[\s\S]*?"""|"(?:[^"\\\n]|\\.)*"|//[^\n]*|/\*[\s\S]*?\*/', " ",
                          re.sub(r"^\s*(?:import|package) .*\n", "", text, flags=re.M))
            imported = {name.rsplit(".", 1)[-1]: name for name in re.findall(r"^\s*import ([\w.]+);", text, re.M)}
            # A package of two or more parts, then the outermost type: java.util.Map.Entry names java.util.Map.
            qualified = [name for name in re.findall(r"(?<![\w.{])(?:[a-z]\w*\.){2,}[A-Z]\w*", code)
                         if imported.get(name.rsplit(".", 1)[-1], name) == name]
            self.assertEqual([], qualified, source.name)

    def test_the_harness_java_files_import_only_what_they_use(self):
        # Spotless drops an unused import, and a rerun then counts the file as edited by the team and stops updating it.
        # A local variable named like a static method doesn't use it: the method is used where it is called.
        for source in sorted((SKILL / "assets").rglob("*.java")):
            text = source.read_text(encoding="utf-8")
            body = re.sub(r'"""[\s\S]*?"""|"(?:[^"\\\n]|\\.)*"|//[^\n]*|/\*[\s\S]*?\*/', " ",
                          re.sub(r"^import .*\n", "", text, flags=re.M))
            uncalled = [name for name in re.findall(r"^import static [\w.]+\.([a-z]\w*);", text, re.M)
                        if not re.search(rf"(?<![.\w]){name}\s*\(", body)]
            self.assertEqual([], uncalled, f"{source.name} imports static methods it never calls")

    def test_a_rule_test_holds_its_rules_and_its_support_class_how_they_check(self):
        # In an eval, builders opened the rule tests to learn the rules before anything failed, and the code behind the
        # rules was most of what they read. A helper or a nested type in a rule test brings that back.
        assets = SKILL / "assets/tests"
        for test in sorted(assets.glob("*Tests.java")):
            code = re.sub(r'"""[\s\S]*?"""|"(?:[^"\\\n]|\\.)*"|//[^\n]*|/\*[\s\S]*?\*/', '""', test.read_text(encoding="utf-8"))
            methods = re.findall(r"^    (?:@\w+(?:\([^)]*\))?\s+)*[\w<>\[\], ?.]+\s(\w+)\([^;{]*\)[^;{]*\{", code, re.M)
            rules = re.findall(r"@(?:Test|ParameterizedTest)\b[\s\S]*?\bvoid\s+(\w+)\(", code)
            with self.subTest(test.name):
                self.assertEqual(sorted(rules), sorted(methods), "a method that isn't a rule belongs in the support class")
                self.assertEqual([], re.findall(r"^    (?:\w+\s+)*(?:class|record|enum|interface)\s+(\w+)", code, re.M))
                self.assertTrue((assets / test.name.replace("Tests.java", "Support.java")).is_file())

    def test_every_rule_test_shares_one_import_of_the_classes_and_one_copy_of_the_record_helpers(self):
        root = self.project(STANDARD)
        self.run_script(root)
        tests = root / "src/test/java/com/acme/orders"
        rules = {path.name: path.read_text(encoding="utf-8") for path in tests.glob("*Tests.java")}
        support = (tests / "HarnessSupport.java").read_text(encoding="utf-8")
        self.assertNotIn("{{", support)
        for helper in ("new ClassFileImporter()", "class StoredAs implements ViolationStore", "Properties recordedRules()", "handwritten() {"):
            self.assertIn(helper, support)
            self.assertEqual([name for name, text in rules.items() if helper in text], [], helper)

    def test_the_shared_support_file_is_protected_like_the_rules_that_use_it(self):
        for script in (".claude/hooks/guard.sh", ".github/harness/check-protected.sh"):
            text = (SKILL / "assets/project" / script).read_text(encoding="utf-8")
            self.assertRegex(text, r"rule_tests='[^']*\bHarnessSupport\b", script)

    def test_areas_without_tests_leave_out_the_shared_test_guidance(self):
        root = self.project(STANDARD)
        self.run_script(root, "--areas", "design,correctness")
        conventions = project_skill(root, "test-conventions")
        self.assertNotIn("Tests that start Spring", conventions)
        self.assertNotIn("shared-tests:", conventions)
        with_tests = self.project(STANDARD)
        self.run_script(with_tests, "--areas", "design,correctness,tests")
        self.assertIn("Tests that start Spring", project_skill(with_tests, "test-conventions"))
        self.assertNotIn("shared-tests:", project_skill(with_tests, "test-conventions"))

    BUILD_SETUP_RULES = {"bootDependenciesAreNotTestOnly", "flywayMigrationsRun",
                         "schemaComesFromMigrations", "scheduledJobsDontShareOneThread",
                         "completedEventPublicationsAreRemoved", "teamChoicesAreReadable"}
    BUILD_SETUP_TEST_RULES = {"testsRunOnTheProductionDatabase", "testsRunTheMigrations",
                              "parallelSettingsLiveInOneFile", "testsRunInTheBuild"}

    @staticmethod
    def harness_module():
        spec = importlib.util.spec_from_file_location("apply_harness", SCRIPT)
        harness = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(harness)
        return harness

    def build_setup_rules(self, root: Path) -> set[str]:
        text = (root / "src/test/java/com/acme/orders/BuildSetupTests.java").read_text(encoding="utf-8")
        return set(re.findall(r"@Test\s+void (\w+)\(\)", text))

    def test_an_edited_rule_test_from_before_the_teams_choices_is_named(self):
        root = self.project(STANDARD)
        self.run_script(root)
        rules = root / "src/test/java/com/acme/orders/CodeRulesTests.java"
        text = rules.read_text(encoding="utf-8")
        rules.write_text(text.replace("class CodeRulesTests {", "class CodeRulesTests {\n    int ours;"), encoding="utf-8")
        self.assertNotIn("harness-rules.properties", self.run_script(root).stdout)
        rules.write_text(re.sub(r'chosen\("[^"]+", ', "frozenIfRecorded(", text), encoding="utf-8")
        kept = [line for line in self.run_script(root).stdout.splitlines() if "harness-rules.properties" in line]
        self.assertEqual(["CodeRulesTests.java"], [name for line in kept for name in re.findall(r"\w+\.java(?= \()", line)])

        # As 2.8.0 wrote it: only this rule didn't ask RuleChoices.
        setup = rules.with_name("BuildSetupTests.java")
        setup.write_text(setup.read_text(encoding="utf-8").replace(
            'RuleChoices.unrecorded("BuildSetupTests.parallelSettingsLiveInOneFile", problems)', "problems"), encoding="utf-8")
        self.assertIn("until then harness-rules.properties doesn't reach BuildSetupTests.parallelSettingsLiveInOneFile",
                      self.run_script(root).stdout)
        choices = rules.with_name("RuleChoices.java")
        choices.write_text(choices.read_text(encoding="utf-8").replace("ArchRule chosen(", "ArchRule ours("), encoding="utf-8")
        self.assertIn("the rule tests don't compile until then", self.run_script(root).stdout)

    def test_areas_without_tests_leave_out_the_build_setup_test_rules(self):
        root = self.project(STANDARD)
        self.run_script(root, "--areas", "design,correctness")
        self.assertEqual(self.BUILD_SETUP_RULES, self.build_setup_rules(root))
        self.run_script(root, "--areas", "design,tests")
        self.assertEqual(self.BUILD_SETUP_RULES | self.BUILD_SETUP_TEST_RULES, self.build_setup_rules(root))

    def test_build_setup_keeps_its_other_rules_with_any_areas(self):
        harness = self.harness_module()
        for areas, test_rules in (("design", set()), ("tests", self.BUILD_SETUP_TEST_RULES),
                                  (",".join(harness.AREAS), self.BUILD_SETUP_TEST_RULES)):
            with self.subTest(areas=areas):
                root = self.project(STANDARD)
                self.run_script(root, "--areas", areas)
                self.assertEqual(self.BUILD_SETUP_RULES | test_rules, self.build_setup_rules(root), "fresh apply")
                inferred = harness.installed_rule_areas(root / "src/test/java/com/acme/orders")
                self.assertEqual(set(areas.split(",")) - {"modules", "null-safety"}, inferred - {"modules", "null-safety"})
                files = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
                self.run_script(root)
                self.assertEqual(files, {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}, "reapply")

    def test_an_upgrade_adds_the_build_setup_test_rules_only_with_the_tests_area(self):
        for areas, test_rules in (("design", set()), ("design,tests", self.BUILD_SETUP_TEST_RULES)):
            with self.subTest(areas=areas):
                root = self.project(STANDARD)
                self.run_script(root, "--areas", areas)
                installed = root / "src/test/java/com/acme/orders/BuildSetupTests.java"
                older = installed.read_text(encoding="utf-8")
                for rule in self.BUILD_SETUP_TEST_RULES:
                    older = re.sub(rf"\n    @Test\n    void {rule}\(\)(?: throws [\w, ]+)? {{\n.*?\n    }}\n", "", older, flags=re.S)
                installed.write_text(older, encoding="utf-8", newline="\n")
                lock = json.loads((root / ".claude/harness.lock").read_text(encoding="utf-8"))
                lock["src/test/java/com/acme/orders/BuildSetupTests.java"] = hashlib.sha256(older.encode()).hexdigest()
                (root / ".claude/harness.lock").write_text(json.dumps(lock), encoding="utf-8")
                self.run_script(root)
                self.assertEqual(self.BUILD_SETUP_RULES | test_rules, self.build_setup_rules(root))

    POSTGRES = add_after(STANDARD, "<dependencies>\n", textwrap.dedent("""\
        <dependency>
          <groupId>org.springframework.boot</groupId>
          <artifactId>spring-boot-starter-data-jpa</artifactId>
        </dependency>
        <dependency>
          <groupId>org.postgresql</groupId>
          <artifactId>postgresql</artifactId>
          <scope>runtime</scope>
        </dependency>
    """).replace("\n", "\n    ").rstrip(" "))
    SEEDED = ("IntegrationTest.java", "PersistenceTest.java", "TestcontainersConfiguration.java")

    def seeded(self, root: Path) -> dict[str, str]:
        folder = root / "src/test/java/com/acme/orders"
        return {name: (folder / name).read_text(encoding="utf-8") for name in self.SEEDED if (folder / name).exists()}

    def test_a_postgres_project_gets_the_shared_test_configuration_once(self):
        root = self.project(self.POSTGRES)
        self.assertEqual(0, self.run_script(root).returncode)
        seeded = self.seeded(root)
        self.assertEqual(set(self.SEEDED), set(seeded))
        self.assertIn("@Import(TestcontainersConfiguration.class)", seeded["IntegrationTest.java"])
        self.assertIn("RANDOM_PORT", seeded["IntegrationTest.java"])
        self.assertIn("@ResourceLock(\"spring-context\")", seeded["IntegrationTest.java"])
        self.assertNotIn("ActiveProfiles", seeded["IntegrationTest.java"])
        self.assertIn("@DataJpaTest", seeded["PersistenceTest.java"])
        self.assertIn("org.testcontainers.postgresql.PostgreSQLContainer", seeded["TestcontainersConfiguration.java"])
        pom_text = (root / "pom.xml").read_text(encoding="utf-8")
        for artifact in ("testcontainers-postgresql", "spring-boot-testcontainers", "testcontainers-junit-jupiter",
                         "spring-boot-starter-data-jpa-test", "spring-boot-resttestclient"):
            self.assertRegex(pom_text, rf"<artifactId>{artifact}</artifactId>\s*<scope>test</scope>")
        files = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
        self.run_script(root)
        self.assertEqual(files, {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}, "second apply")
        edited = root / "src/test/java/com/acme/orders/IntegrationTest.java"
        edited.write_text(edited.read_text(encoding="utf-8") + "// team edit\n", encoding="utf-8")
        self.run_script(root)
        self.assertTrue(edited.read_text(encoding="utf-8").endswith("// team edit\n"))

    def test_a_test_profile_file_adds_the_profile(self):
        root = self.project(self.POSTGRES, {"src/test/resources/application-test.yml": "a: b\n"})
        self.run_script(root)
        self.assertIn("@ActiveProfiles(\"test\")", self.seeded(root)["IntegrationTest.java"])

    def test_the_compose_image_is_the_container_image(self):
        root = self.project(self.POSTGRES, {"compose.yaml": "services:\n  db:\n    image: postgres:16.4\n"})
        self.run_script(root)
        self.assertIn('parse("postgres:16.4")', self.seeded(root)["TestcontainersConfiguration.java"])

    def test_a_compose_image_built_on_postgres_stands_in_for_it(self):
        root = self.project(self.POSTGRES, {"compose.yaml": "services:\n  db:\n    image: pgvector/pgvector:pg17\n"})
        self.run_script(root)
        self.assertIn('parse("pgvector/pgvector:pg17").asCompatibleSubstituteFor("postgres")',
                      self.seeded(root)["TestcontainersConfiguration.java"])

    MIGRATIONS = {
        "src/main/resources/db/migration/V1__orders.sql":
            "CREATE TABLE orders (id bigint primary key);\ncreate table IF NOT EXISTS order_items (id bigint);\n",
        "src/main/resources/db/migration/V2__countries.sql":
            "CREATE TABLE countries (code char(2));\nINSERT INTO countries VALUES ('NL');\n"
            "CREATE TABLE event_publication (id uuid);\n"}

    def test_a_postgres_project_with_migrations_gets_a_guarded_reset(self):
        root = self.project(self.POSTGRES, self.MIGRATIONS)
        output = self.run_script(root).stdout
        reset = (root / "src/test/resources/sql/reset.sql").read_text(encoding="utf-8")
        self.assertLess(reset.index("current_database() <> 'test'"), reset.index("TRUNCATE"))
        self.assertIn("TRUNCATE TABLE orders, order_items RESTART IDENTITY CASCADE;", reset)
        for kept in ("countries", "event_publication", "flyway_schema_history"):
            self.assertNotIn(kept, reset.split("TRUNCATE", 1)[1])
        self.assertIn("countries", output)
        integration = self.seeded(root)["IntegrationTest.java"]
        self.assertIn('@Sql(scripts = "/sql/reset.sql", executionPhase = BEFORE_TEST_CLASS', integration)
        self.assertIn('@Sql(scripts = "/sql/reset.sql", executionPhase = AFTER_TEST_METHOD', integration)
        self.assertIn("transactionMode = ISOLATED", integration)

    def test_the_reset_follows_drops_renames_and_skips_comments(self):
        root = self.project(self.POSTGRES, {
            "src/main/resources/db/migration/V1__orders.sql":
                "CREATE TABLE orders (id bigint);\nCREATE TABLE legacy_orders (id bigint);\n"
                "-- create table never_made\n/* CREATE TABLE nor_this (id int); */\n",
            "src/main/resources/db/migration/V2__tidy.sql":
                "DROP TABLE IF EXISTS legacy_orders;\nALTER TABLE orders RENAME TO purchases;\n",
            "src/main/resources/db/migration/V10__later.sql": "CREATE TABLE refunds (id bigint);\n"})
        self.run_script(root)
        reset = (root / "src/test/resources/sql/reset.sql").read_text(encoding="utf-8")
        self.assertIn("TRUNCATE TABLE purchases, refunds RESTART IDENTITY CASCADE;", reset)

    def test_a_team_reset_script_is_kept(self):
        root = self.project(self.POSTGRES, {**self.MIGRATIONS, "src/test/resources/sql/reset.sql": "DELETE FROM orders;\n"})
        self.run_script(root)
        self.assertEqual("DELETE FROM orders;\n", (root / "src/test/resources/sql/reset.sql").read_text(encoding="utf-8"))
        self.assertIn("@Sql(", self.seeded(root)["IntegrationTest.java"])

    def test_a_project_without_migrations_gets_no_reset(self):
        root = self.project(self.POSTGRES)
        output = self.run_script(root).stdout
        self.assertFalse((root / "src/test/resources/sql/reset.sql").exists())
        integration = self.seeded(root)["IntegrationTest.java"]
        for gone in ("@Sql", "jdbc.Sql", "reset.sql", "WHOLE_SCRIPT"):
            self.assertNotIn(gone, integration)
        self.assertIn("public @interface IntegrationTest {\n}", integration)
        self.assertIn("reset", output)

    def test_a_mysql_project_gets_no_reset(self):
        root = self.project(add_after(STANDARD, "<dependencies>\n", "    <dependency><groupId>com.mysql</groupId>"
                                      "<artifactId>mysql-connector-j</artifactId></dependency>\n"), self.MIGRATIONS)
        self.run_script(root)
        self.assertFalse((root / "src/test/resources/sql/reset.sql").exists())
        self.assertNotIn("@Sql", self.seeded(root)["IntegrationTest.java"])

    def test_a_mysql_jdbc_project_gets_a_jdbc_slice_and_a_mysql_container(self):
        root = self.project(add_after(STANDARD, "<dependencies>\n", "    <dependency><groupId>org.springframework.boot"
                                      "</groupId><artifactId>spring-boot-starter-jdbc</artifactId></dependency>\n"
                                      "    <dependency><groupId>com.mysql</groupId><artifactId>mysql-connector-j"
                                      "</artifactId><scope>runtime</scope></dependency>\n"))
        self.run_script(root)
        seeded = self.seeded(root)
        self.assertIn("@JdbcTest", seeded["PersistenceTest.java"])
        self.assertIn("org.testcontainers.mysql.MySQLContainer", seeded["TestcontainersConfiguration.java"])
        self.assertIn('parse("mysql:8.4")', seeded["TestcontainersConfiguration.java"])
        self.assertIn("<artifactId>spring-boot-starter-jdbc-test</artifactId>", (root / "pom.xml").read_text(encoding="utf-8"))

    def test_a_declared_test_module_is_not_added_twice(self):
        root = self.project(add_after(self.POSTGRES, "<dependencies>\n", "    <dependency><groupId>org.springframework.boot"
                                      "</groupId><artifactId>spring-boot-starter-data-jpa-test</artifactId><scope>test"
                                      "</scope></dependency>\n"))
        self.run_script(root)
        self.assertEqual(1, (root / "pom.xml").read_text(encoding="utf-8").count("spring-boot-starter-data-jpa-test"))

    def test_a_project_with_its_own_shared_place_gets_none(self):
        for name, source in (
                ("src/test/java/com/acme/support/AppTest.java", "@Retention(RUNTIME)\n@SpringBootTest\npublic @interface AppTest {}\n"),
                ("src/test/java/com/acme/support/Base.java", "@SpringBootTest\npublic abstract class Base {}\n"),
                ("src/test/java/com/acme/support/Db.java", "@DataJpaTest\npublic @interface Db {}\n"),
                ("src/test/java/com/acme/support/TestcontainersConfiguration.java", "class TestcontainersConfiguration {}\n"),
                ("src/test/java/com/acme/support/Containers.java",
                 "class Containers {\n  @Bean @ServiceConnection PostgreSQLContainer db() { return null; }\n}\n"),
                ("src/test/java/com/acme/orders/IntegrationTest.java", "class IntegrationTest {}\n")):
            with self.subTest(name):
                root = self.project(self.POSTGRES, {name: source})
                result = self.run_script(root)
                self.assertEqual(set(), set(self.seeded(root)) - {Path(name).name})
                self.assertIn(Path(name).stem, result.stdout)
                self.assertEqual("@DataJpaTest" not in source,
                                 "persistence-test-annotation.java is a shared one" in result.stdout)

    def test_a_component_scan_of_the_projects_own_skips_the_seeded_containers(self):
        root = self.project(self.POSTGRES)
        self.run_script(root)
        self.assertNotRegex(self.seeded(root)["TestcontainersConfiguration.java"],
                            r"(?m)^@(?:Test)?(?:Configuration|Component)\b",
                            "a plain @ComponentScan picks it up, and tests on H2 move to the container")

    INITIALIZR_TESTS = {
        "src/test/java/com/acme/orders/OrdersApplicationTests.java":
            "package com.acme.orders;\n\nimport org.junit.jupiter.api.Test;\n"
            "import org.springframework.boot.test.context.SpringBootTest;\n"
            "import org.springframework.context.annotation.Import;\n\n"
            "@Import(TestcontainersConfiguration.class)\n@SpringBootTest\nclass OrdersApplicationTests {\n\n"
            "\t@Test\n\tvoid contextLoads() {\n\t}\n\n}\n",
        "src/test/java/com/acme/orders/TestcontainersConfiguration.java":
            "package com.acme.orders;\n\n@TestConfiguration(proxyBeanMethods = false)\nclass TestcontainersConfiguration {\n\n"
            "\t@Bean\n\t@ServiceConnection\n\tPostgreSQLContainer postgresContainer() {\n"
            "\t\treturn new PostgreSQLContainer(DockerImageName.parse(\"postgres:latest\"));\n\t}\n\n}\n"}

    def test_initializrs_application_test_moves_to_the_seeded_annotation(self):
        root = self.project(self.POSTGRES, self.INITIALIZR_TESTS)
        output = self.run_script(root).stdout
        seeded = self.seeded(root)
        self.assertEqual(set(self.SEEDED), set(seeded))
        containers = self.INITIALIZR_TESTS["src/test/java/com/acme/orders/TestcontainersConfiguration.java"]
        self.assertEqual(containers.replace("postgres:latest", "postgres:18-alpine"),
                         seeded["TestcontainersConfiguration.java"])
        test = (root / "src/test/java/com/acme/orders/OrdersApplicationTests.java").read_text(encoding="utf-8")
        self.assertIn("\n@IntegrationTest\nclass OrdersApplicationTests {", test)
        for gone in ("@Import", "SpringBootTest", "annotation.Import"):
            self.assertNotIn(gone, test)
        self.assertRegex(output, r"patched +src/test/java/com/acme/orders/OrdersApplicationTests\.java")
        files = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
        self.run_script(root)
        self.assertEqual(files, {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}, "second apply")

    def test_initializrs_container_takes_the_compose_image_unless_that_floats_too(self):
        name = "src/test/java/com/acme/orders/TestcontainersConfiguration.java"
        chosen = {**self.INITIALIZR_TESTS, name: self.INITIALIZR_TESTS[name].replace("postgres:latest", "postgres:16")}
        for case, files, compose, expected in (
                ("pinned", self.INITIALIZR_TESTS, "postgres:17-alpine", 'parse("postgres:17-alpine")'),
                ("floating", self.INITIALIZR_TESTS, "postgres:latest", 'parse("postgres:18-alpine")'),
                ("substitute", self.INITIALIZR_TESTS, "pgvector/pgvector:pg18",
                 'parse("pgvector/pgvector:pg18").asCompatibleSubstituteFor("postgres")'),
                ("the team's choice", chosen, "postgres:17-alpine", 'parse("postgres:16")')):
            with self.subTest(case):
                root = self.project(self.POSTGRES, {**files, "compose.yaml": f"services:\n  db:\n    image: '{compose}'\n"})
                output = self.run_script(root).stdout
                self.assertIn(expected, self.seeded(root)["TestcontainersConfiguration.java"])
                self.assertEqual(files is not chosen, name in output)

    def test_an_edited_application_test_or_a_team_annotation_is_left_alone(self):
        name = "src/test/java/com/acme/orders/OrdersApplicationTests.java"
        edited = self.INITIALIZR_TESTS[name].replace("contextLoads() {\n", "contextLoads() {\n\t\tcheck();\n")
        team = {"src/test/java/com/acme/support/AppTest.java": "@SpringBootTest\npublic @interface AppTest {}\n"}
        for case, files in (("edited", {**self.INITIALIZR_TESTS, name: edited}),
                            ("team annotation", {**self.INITIALIZR_TESTS, **team})):
            with self.subTest(case):
                root = self.project(self.POSTGRES, files)
                self.run_script(root)
                self.assertEqual({"TestcontainersConfiguration.java"}, set(self.seeded(root)))
                self.assertEqual(files[name], (root / name).read_text(encoding="utf-8"))

    def test_annotations_named_in_strings_and_comments_are_not_a_shared_place(self):
        root = self.project(self.POSTGRES, {"src/test/java/com/acme/orders/Notes.java":
                                            "// @SpringBootTest abstract class\nclass Notes {\n  String s = \"@Bean "
                                            "@ServiceConnection @interface\";\n}\n"})
        self.run_script(root)
        self.assertEqual(set(self.SEEDED), set(self.seeded(root)))

    def test_no_server_driver_seeds_nothing(self):
        root = self.project(STANDARD)
        self.run_script(root)
        self.assertEqual({}, self.seeded(root))
        self.assertNotIn("testcontainers", (root / "pom.xml").read_text(encoding="utf-8"))

    def test_areas_without_tests_seed_nothing(self):
        root = self.project(self.POSTGRES)
        self.run_script(root, "--areas", "design,correctness")
        self.assertEqual({}, self.seeded(root))

    def test_boot3_seeds_nothing(self):
        root = self.project(self.POSTGRES.replace("<version>4.1.1</version>", "<version>3.5.0</version>"))
        self.run_script(root, "--boot3")
        self.assertEqual({}, self.seeded(root))

    def test_boot3_leaves_out_what_needs_boot_4(self):
        root = self.project(STANDARD.replace("<version>4.1.1</version>", "<version>3.5.0</version>"))
        self.assertEqual(self.run_script(root, "--boot3", "--modules").returncode, 0)
        tests = root / "src/test/java/com/acme/orders"
        self.assertNotIn("void jsonUsesJackson3()", (tests / "CodeRulesTests.java").read_text(encoding="utf-8"))
        self.assertIn("void timeComesFromAClock()", (tests / "CodeRulesTests.java").read_text(encoding="utf-8"))
        build_setup = (tests / "BuildSetupTests.java").read_text(encoding="utf-8")
        self.assertNotIn("void nullnessUsesJSpecify()", (tests / "CodeRulesTests.java").read_text(encoding="utf-8"))
        self.assertNotIn("jspecify", (root / "pom.xml").read_text(encoding="utf-8"))
        self.assertNotIn("void flywayMigrationsRun()", build_setup)
        self.assertIn("void schemaComesFromMigrations()", build_setup)
        patched = (root / "pom.xml").read_text(encoding="utf-8")
        self.assertIn("<spring-modulith.version>1.4.14</spring-modulith.version>", patched)
        self.assertNotIn("opentelemetry", patched)
        self.assertFalse((root / "compose.observability.yml").exists())

    def test_a_boot3_build_gets_boot3_mode_without_the_flag(self):
        root = self.project(STANDARD.replace("<version>4.1.1</version>", "<version>3.5.6</version>"))
        self.assertEqual(self.run_script(root, "--boot3", "--modules").returncode, 0)
        # A plain rerun, as an agent adding one check would run it, keeps Boot 3's versions and rules.
        result = self.run_script(root, "--observability")
        self.assertEqual(result.returncode, 0)
        self.assertIn("Spring Boot 3.5.6: Spring Modulith 1.4, no observability pack", result.stdout)
        patched = (root / "pom.xml").read_text(encoding="utf-8")
        self.assertIn("<spring-modulith.version>1.4.14</spring-modulith.version>", patched)
        self.assertNotIn("opentelemetry", patched)
        tests = root / "src/test/java/com/acme/orders"
        self.assertNotIn("void jsonUsesJackson3()", (tests / "CodeRulesTests.java").read_text(encoding="utf-8"))
        self.assertNotIn("void flywayMigrationsRun()", (tests / "BuildSetupTests.java").read_text(encoding="utf-8"))
        self.assertEqual(self.run_script(root).returncode, 0)
        self.assertEqual(patched, (root / "pom.xml").read_text(encoding="utf-8"))
        # A version the build stops showing keeps the mode the last install established.
        (root / "pom.xml").write_text(patched.replace("<version>3.5.6</version>", "<version>${boot.version}</version>"),
                                      encoding="utf-8")
        result = self.run_script(root)
        self.assertIn("no Spring Boot version in the build, so as the last install", result.stdout)
        self.assertIn("<spring-modulith.version>1.4.14</spring-modulith.version>",
                      (root / "pom.xml").read_text(encoding="utf-8"))
        # On a first install, an unreadable version is Boot 4, and the note says how to ask for Boot 3.
        unread = self.project(STANDARD.replace("<version>4.1.1</version>", "<version>${boot.version}</version>"))
        self.assertIn("no Spring Boot version in the build: installed for Boot 4", self.run_script(unread).stdout)

    def test_boot_version_comes_only_from_spring_boots_own_declarations(self):
        spec = importlib.util.spec_from_file_location("apply_harness", SCRIPT)
        harness = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(harness)
        boot = ("<groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId>"
                "<version>{}</version>")
        bom = ("<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-dependencies</artifactId>"
               "<version>{}</version><type>pom</type><scope>import</scope></dependency>")
        company = "<parent><groupId>org.example</groupId><artifactId>company-parent</artifactId><version>1.2.0</version></parent>"
        for pom_text, expected in (
                (f"<parent>{boot.format('3.5.6')}</parent>", "3.5.6"),
                (company + bom.format("4.1.1"), "4.1.1"),
                ("<properties><spring-boot.version>3.5.6</spring-boot.version></properties>"
                 + bom.format("${spring-boot.version}"), "3.5.6"),
                (f"<!-- <parent>{boot.format('3.5.0')}</parent> --><parent>{boot.format('4.1.1')}</parent>", "4.1.1"),
                (company, ""),
                (f"<parent>{boot.format('${boot.version}')}</parent>", "")):
            self.assertEqual(expected, harness.boot_version_of(pom_text, False), pom_text)
        catalog = 'plugins {{ alias(libs.plugins.spring.boot) }}\n[versions]\nother = "1.0"\n{}\n'
        for build, expected in (
                ('plugins { id("org.springframework.boot") version "3.5.6" }', "3.5.6"),
                ("plugins { id 'org.springframework.boot' version '3.5.6' }", "3.5.6"),
                (catalog.format('boot = "3.5.6"\nsb = { id = "org.springframework.boot", version.ref = "boot" }'), "3.5.6"),
                (catalog.format('sb = { id = "org.springframework.boot", version = "4.1.1" }'), "4.1.1"),
                (catalog.format('spring-cloud = "2025.0.0"'), "")):
            self.assertEqual(expected, harness.boot_version_of(build, True), build)

    def test_a_company_parent_doesnt_make_boot_4_look_like_boot_3(self):
        company = STANDARD.replace(
            "<groupId>org.springframework.boot</groupId>\n    <artifactId>spring-boot-starter-parent</artifactId>",
            "<groupId>org.example</groupId>\n    <artifactId>company-parent</artifactId>").replace(
            "<version>4.1.1</version>", "<version>1.2.0</version>").replace(
            "<dependencies>\n", "<dependencyManagement><dependencies><dependency><groupId>org.springframework.boot"
            "</groupId><artifactId>spring-boot-dependencies</artifactId><version>4.1.1</version><type>pom</type>"
            "<scope>import</scope></dependency></dependencies></dependencyManagement>\n<dependencies>\n", 1)
        self.assertIn("company-parent", company)
        root = self.project(company)
        result = self.run_script(root, "--modules")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Spring Modulith 1.4", result.stdout)
        self.assertIn("<spring-modulith.version>2.1.3</spring-modulith.version>",
                      (root / "pom.xml").read_text(encoding="utf-8"))
        self.assertIn("void jsonUsesJackson3()",
                      (root / "src/test/java/com/acme/orders/CodeRulesTests.java").read_text(encoding="utf-8"))

    def test_boot_2_isnt_taken_for_boot_3(self):
        root = self.project(STANDARD.replace("<version>4.1.1</version>", "<version>2.7.18</version>"))
        result = self.run_script(root)
        self.assertIn("Spring Boot 2.7.18 isn't supported", result.stdout)
        self.assertNotIn("1.4.14", (root / "pom.xml").read_text(encoding="utf-8"))

    def test_a_spring_modulith_the_boundary_test_cannot_compile_with_stops_the_install(self):
        bom = """<project>
  <parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>3.3.1</version></parent>
  <properties><modulith.version>1.3.5</modulith.version></properties>
  <dependencyManagement><dependencies><dependency>
    <groupId>org.springframework.modulith</groupId><artifactId>spring-modulith-bom</artifactId>
    <version>{}</version><type>pom</type><scope>import</scope>
  </dependency></dependencies></dependencyManagement>
</project>
"""
        for version, used in (("1.2.1", "1.2.1"), ("${modulith.version}", "1.3.5")):
            with self.subTest(version):
                root = self.project(bom.format(version))
                before = (root / "pom.xml").read_text(encoding="utf-8")
                result = self.run_script(root, "--modules")
                self.assertEqual(1, result.returncode, result.stdout)
                self.assertIn(f"Spring Modulith {used}", result.stderr)
                self.assertEqual(before, (root / "pom.xml").read_text(encoding="utf-8"), "nothing was changed")
        self.assertEqual(0, self.run_script(root, "--no-modules").returncode)
        self.assertEqual(0, self.run_script(self.project(bom.format("1.4.2")), "--modules").returncode)
        raised = bom.replace("modulith.version>", "spring-modulith.version>").format("${spring-modulith.version}")
        self.assertEqual(0, self.run_script(self.project(raised)).returncode, "the harness raises this property itself")
        gradle = self.project(STANDARD, {
            "build.gradle": 'plugins { id "org.springframework.boot" version "3.3.1" }\n'
                            'dependencies { implementation platform("org.springframework.modulith:spring-modulith-bom:1.2.1") }\n',
            "settings.gradle": "", "gradlew": ""})
        (gradle / "pom.xml").unlink()
        self.assertEqual(0, self.run_script(gradle).returncode, "the harness's newer test platform wins")

    def test_unmanaged_versions_follow_the_boot_line(self):
        root = self.project(STANDARD)
        self.run_script(root, "--modules", "--observability")
        pom_text = (root / "pom.xml").read_text(encoding="utf-8")
        self.assertIn("<spring-modulith.version>2.1.3</spring-modulith.version>", pom_text)
        self.assertIn("<opentelemetry-logback-appender.version>2.28.1-alpha</opentelemetry-logback-appender.version>",
                      pom_text)
        (root / "pom.xml").write_text((root / "pom.xml").read_text(encoding="utf-8")
                                      .replace("<version>4.1.1</version>", "<version>4.2.0</version>"), encoding="utf-8")
        result = self.run_script(root)
        self.assertIn("<spring-modulith.version>2.2.0</spring-modulith.version>", (root / "pom.xml").read_text(encoding="utf-8"))
        self.assertIn("spring-modulith.version 2.1.3 -> 2.2.0", result.stdout, "upgrading Boot raises Modulith on a rerun")
        self.assertIn("opentelemetry-logback-appender.version 2.28.1-alpha -> 2.34.0-alpha", result.stdout)

    def test_an_unknown_area_is_refused(self):
        result = self.run_script(self.project(STANDARD), "--areas", "design,speed")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown areas speed", result.stderr)

    def test_nullaway_all_checks_the_whole_base_package(self):
        root = self.project(STANDARD)
        self.assertEqual(self.run_script(root, "--nullaway", "all").returncode, 0)
        text = (root / "pom.xml").read_text(encoding="utf-8")
        self.assertIn("-XepOpt:NullAway:AnnotatedPackages=${harness.base-package}", text)
        self.assertNotIn("OnlyNullMarked", text)
        self.assertIn("| NullAway, at compile | Code under `com.acme.orders` can pass",
                      project_skill(root))

    def test_the_compiler_reports_every_nullaway_error(self):
        root = self.project(STANDARD)
        self.assertEqual(self.run_script(root, *FULL).returncode, 0)
        self.assertRegex((root / "pom.xml").read_text(encoding="utf-8"), r"<arg>-Xmaxerrs</arg>\s*<arg>100000</arg>")

    def test_nullaway_marked_checks_only_null_marked_packages_and_reports_coverage(self):
        root = self.project(STANDARD, {
            "src/main/java/com/acme/orders/billing/package-info.java":
                "@NullMarked\npackage com.acme.orders.billing;\n\nimport org.jspecify.annotations.NullMarked;\n",
            "src/main/java/com/acme/orders/billing/Invoice.java": "package com.acme.orders.billing;\nclass Invoice {}\n",
        })
        result = self.run_script(root, "--nullaway", "marked")
        self.assertEqual(result.returncode, 0, result.stderr)
        text = (root / "pom.xml").read_text(encoding="utf-8")
        # NullAway takes exactly one of AnnotatedPackages and OnlyNullMarked.
        self.assertIn("-XepOpt:NullAway:OnlyNullMarked=true", text)
        self.assertNotIn("AnnotatedPackages", text)
        self.assertIn("1 of 2 under com.acme.orders are marked", result.stdout)
        self.assertIn("pass --nullaway all to check every class", result.stdout)
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("Null checks: Code in a `@NullMarked` package", agents)
        self.assertIn("| NullAway, at compile | Code in a `@NullMarked` package", project_skill(root))
        self.assertNotIn("{{", agents)

    def test_a_project_on_nullability_maven_plugin_gets_marked_mode(self):
        root = self.project(add_after(STANDARD, "</plugin>\n", """      <plugin>
        <groupId>am.ik.maven</groupId>
        <artifactId>nullability-maven-plugin</artifactId>
        <extensions>true</extensions>
      </plugin>
"""))
        self.assertEqual(self.run_script(root, "--areas", "null-safety").returncode, 0)
        text = (root / "pom.xml").read_text(encoding="utf-8")
        self.assertIn("-XepOpt:NullAway:OnlyNullMarked=true", text)
        self.assertNotIn("AnnotatedPackages", text)

    def test_nullaway_marked_with_no_marked_package_says_nothing_is_checked(self):
        root = self.project(STANDARD)
        result = self.run_script(root, "--nullaway", "marked")
        self.assertIn("0 of 1 under com.acme.orders are marked; nothing is checked until one is", result.stdout)

    def test_rerun_keeps_the_nullaway_mode_unless_the_flag_changes_it(self):
        root = self.project(STANDARD)
        self.run_script(root, "--nullaway", "marked")
        self.run_script(root)
        self.assertIn("OnlyNullMarked=true", (root / "pom.xml").read_text(encoding="utf-8"))
        self.assertEqual(self.run_script(root, "--nullaway", "all").returncode, 0)
        text = (root / "pom.xml").read_text(encoding="utf-8")
        self.assertIn("AnnotatedPackages=${harness.base-package}", text)
        self.assertNotIn("OnlyNullMarked", text)
        self.assertEqual(text.count("-Xplugin:ErrorProne"), 1)
        self.assertIn("| NullAway, at compile | Code under `com.acme.orders` can pass",
                      project_skill(root))
        self.assertIn("Null checks: Code under `com.acme.orders` is checked", (root / "AGENTS.md").read_text(encoding="utf-8"))

    def test_nullaway_switch_leaves_a_team_nullaway_option_outside_the_harness_alone(self):
        team = ("<pluginManagement><plugins><plugin><artifactId>maven-compiler-plugin</artifactId><configuration>"
                "<compilerArgs><arg>-XepOpt:NullAway:AnnotatedPackages=com.acme.shared</arg></compilerArgs>"
                "</configuration></plugin></plugins></pluginManagement>\n")
        root = self.project(add_after(STANDARD, "<build>\n", team))
        self.assertEqual(self.run_script(root, "--nullaway", "marked").returncode, 0)
        text = (root / "pom.xml").read_text(encoding="utf-8")
        self.assertIn("AnnotatedPackages=com.acme.shared", text)
        self.assertEqual(text.count("OnlyNullMarked=true"), 1)
        self.run_script(root)
        self.assertEqual((root / "pom.xml").read_text(encoding="utf-8").count("OnlyNullMarked=true"), 1)

    def test_module_markers_are_removed_when_modules_are_kept(self):
        root = self.project(STANDARD)
        self.run_script(root, "--modules")
        agents = (root / "AGENTS.md").read_text(encoding="utf-8") + project_skill(root)
        self.assertIn("ModuleBoundariesTests", agents)
        self.assertNotIn("modules:", agents)

    def test_rerun_fills_in_an_agents_file_copied_from_the_template_by_hand(self):
        root = self.project(STANDARD)
        self.run_script(root, "--no-modules", "--nullaway", "all")
        (root / "AGENTS.md").write_text((SKILL / "assets/project/AGENTS.md").read_text(encoding="utf-8"), encoding="utf-8")

        result = self.run_script(root, "--no-modules")
        self.assertIn("patched  AGENTS.md", result.stdout)
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("Code under `com.acme.orders`", agents)
        self.assertNotIn("{{", agents)
        self.assertNotIn("ModuleBoundariesTests", agents)
        self.assertNotIn("modules:", agents)

    def test_rules_test_gets_archunit_unless_taikai_or_archunit_is_declared(self):
        root = self.project(STANDARD)
        self.run_script(root)
        self.assertTrue((root / "src/test/java/com/acme/orders/CodeRulesTests.java").exists())
        artifacts = [a.text for a in self.model(root).findall("m:dependencies/m:dependency/m:artifactId", NS)]
        self.assertIn("archunit", artifacts)

        with_taikai = add_after(STANDARD, "</dependency>\n", """    <dependency>
      <groupId>com.enofex</groupId>
      <artifactId>taikai</artifactId>
      <scope>test</scope>
    </dependency>
""")
        root = self.project(with_taikai)
        self.run_script(root)
        self.assertNotIn("<artifactId>archunit</artifactId>", (root / "pom.xml").read_text(encoding="utf-8"))

    def test_archunit_is_left_to_spring_modulith_when_the_application_runs_it(self):
        # spring-modulith-core needs ArchUnit at runtime. A direct test-scoped ArchUnit wins Maven's mediation and
        # leaves it out of the packaged jar, which then fails to start: NoClassDefFoundError SliceAssignment.
        with_modulith = add_after(STANDARD, "</dependency>\n", """    <dependency>
      <groupId>org.springframework.modulith</groupId>
      <artifactId>spring-modulith-starter-core</artifactId>
    </dependency>
""")
        root = self.project(with_modulith)
        self.run_script(root)
        self.assertTrue((root / "src/test/java/com/acme/orders/CodeRulesTests.java").exists())
        self.assertNotIn("<artifactId>archunit</artifactId>", (root / "pom.xml").read_text(encoding="utf-8"))

        # A project an earlier release patched loses the harness's ArchUnit on the rerun.
        root = self.project(STANDARD)
        self.run_script(root)
        pom_path = root / "pom.xml"
        pom_path.write_text(add_after(pom_path.read_text(encoding="utf-8"), "</dependency>\n", """    <dependency>
      <groupId>org.springframework.modulith</groupId>
      <artifactId>spring-modulith-starter-jpa</artifactId>
    </dependency>
"""), encoding="utf-8")
        self.assertEqual(self.run_script(root).returncode, 0)
        rerun = pom_path.read_text(encoding="utf-8")
        self.assertNotIn("<artifactId>archunit</artifactId>", rerun)
        self.assertNotIn("rules-dependencies", rerun)

        # The Spring Modulith artifacts that bring no ArchUnit leave the harness's declaration in place, and so does one
        # that excludes it (the cached POMs of 2.0 to 2.2 say which bring it).
        for artifact, extra in (("spring-modulith-api", ""), ("spring-modulith-events-jdbc", ""),
                                ("spring-modulith-moments", ""),
                                ("spring-modulith-starter-core", "<exclusions><exclusion><groupId>com.tngtech.archunit"
                                 "</groupId><artifactId>archunit</artifactId></exclusion></exclusions>")):
            with self.subTest(artifact=artifact, excluded=bool(extra)):
                root = self.project(add_after(STANDARD, "</dependency>\n", f"""    <dependency>
      <groupId>org.springframework.modulith</groupId>
      <artifactId>{artifact}</artifactId>{extra}
    </dependency>
"""))
                self.run_script(root, "--no-modules")
                self.assertIn("<!-- harness:begin rules-dependencies -->", (root / "pom.xml").read_text(encoding="utf-8"))
        for artifact in ("spring-modulith-runtime", "spring-modulith-actuator", "spring-modulith-observability-core"):
            with self.subTest(artifact=artifact):
                root = self.project(add_after(STANDARD, "</dependency>\n", f"""    <dependency>
      <groupId>org.springframework.modulith</groupId>
      <artifactId>{artifact}</artifactId>
    </dependency>
"""))
                self.run_script(root)
                self.assertNotIn("<artifactId>archunit</artifactId>", (root / "pom.xml").read_text(encoding="utf-8"))

        # Spring Modulith only in tests puts ArchUnit on no runtime classpath: the harness still declares it.
        root = self.project(add_after(STANDARD, "</dependency>\n", """    <dependency>
      <groupId>org.springframework.modulith</groupId>
      <artifactId>spring-modulith-starter-test</artifactId>
      <scope>test</scope>
    </dependency>
"""))
        self.run_script(root)
        self.assertIn("<artifactId>archunit</artifactId>", (root / "pom.xml").read_text(encoding="utf-8"))

    def test_rerun_on_an_older_harness_adds_only_the_new_pieces(self):
        root = self.project(STANDARD)
        self.run_script(root, *FULL)
        pom_path = root / "pom.xml"
        harnessed = pom_path.read_text(encoding="utf-8")
        start = harnessed.index("    <!-- harness:begin rules-dependencies -->")
        end = harnessed.index("<!-- harness:end rules-dependencies -->\n") + len("<!-- harness:end rules-dependencies -->\n")
        pom_path.write_text(harnessed[:start] + harnessed[end:], encoding="utf-8")
        code_rules = "src/test/java/com/acme/orders/CodeRulesTests.java"
        (root / code_rules).unlink()
        lock = json.loads((root / ".claude/harness.lock").read_text(encoding="utf-8"))
        del lock[code_rules]
        (root / ".claude/harness.lock").write_text(json.dumps(lock), encoding="utf-8")

        self.assertEqual(self.run_script(root).returncode, 0)
        self.assertEqual(pom_path.read_text(encoding="utf-8"), harnessed)
        self.assertTrue((root / "src/test/java/com/acme/orders/CodeRulesTests.java").exists())

    def test_a_rerun_raises_the_versions_the_harness_pinned_and_keeps_newer_ones(self):
        root = self.project(STANDARD)
        self.run_script(root, *FULL)
        pom_path = root / "pom.xml"
        shipped = pom_path.read_text(encoding="utf-8")
        error_prone = re.search(r"<error-prone.version>([^<]+)<", shipped).group(1)
        archunit = re.search(r"<artifactId>archunit</artifactId>\s*<version>([^<]+)<", shipped).group(1)
        older = re.sub(r"(<artifactId>archunit</artifactId>\s*<version>)[^<]+", r"\g<1>1.0.0", shipped)
        older = (older.replace(f"<error-prone.version>{error_prone}<", "<error-prone.version>2.1.0<")
                 .replace("<nullaway.version>", "<nullaway.version>99.")
                 .replace("<!-- harness:begin properties -->",
                          "<team.version>0.1</team.version>\n    <!-- harness:begin properties -->"))
        pom_path.write_text(older, encoding="utf-8")

        result = self.run_script(root)
        self.assertIn(f"raised error-prone.version 2.1.0 -> {error_prone}, archunit 1.0.0 -> {archunit}; run ./mvnw verify",
                      result.stdout)
        raised = pom_path.read_text(encoding="utf-8")
        self.assertEqual(raised, older.replace("<error-prone.version>2.1.0<", f"<error-prone.version>{error_prone}<")
                         .replace("<version>1.0.0<", f"<version>{archunit}<"))
        self.assertIn("<team.version>0.1</team.version>", raised)
        self.assertNotIn("raised", self.run_script(root).stdout)

    def test_hooks_are_added_and_ci_workflow_only_when_no_workflow_runs_mvnw(self):
        root = self.project(STANDARD)
        self.run_script(root, *FULL)
        workflow = (root / ".github/workflows/verify.yml").read_text(encoding="utf-8")
        self.assertIn('java-version: "25"', workflow)
        self.assertIn("./mvnw -B verify", workflow)

        settings = (root / ".claude/settings.json").read_text(encoding="utf-8")
        codex = (root / ".codex/hooks.json").read_text(encoding="utf-8")
        for hook in ("guard.sh", "verify-on-stop.sh"):
            self.assertTrue((root / ".claude/hooks" / hook).exists())
            self.assertIn(f".claude/hooks/{hook}", settings)
            self.assertIn(f'$(git rev-parse --show-toplevel)/.claude/hooks/{hook}', codex)
        self.assertEqual(json.loads(codex)["hooks"]["PreToolUse"][0]["matcher"], "Bash|apply_patch")
        self.assertIn("*.sh text eol=lf\n", (root / ".gitattributes").read_text(encoding="utf-8"))

        root = self.project(STANDARD, {".github/workflows/ci.yml": "on: [push, pull_request]\nsteps:\n  - run: ./mvnw -ntp verify\n"})
        result = self.run_script(root)
        self.assertIn("kept     .github/workflows/ci.yml", result.stdout)
        self.assertNotIn("Error Prone needs", result.stdout)
        self.assertFalse((root / ".github/workflows/verify.yml").exists())

    def test_ci_builds_on_a_jdk_error_prone_runs_on_when_sources_target_an_older_release(self):
        java17 = STANDARD.replace("<java.version>25</java.version>", "<java.version>17</java.version>")
        root = self.project(java17)
        self.run_script(root, "--nullaway", "all")
        self.assertIn('java-version: "25"', (root / ".github/workflows/verify.yml").read_text(encoding="utf-8"))
        self.assertIn("on Java 17, built on JDK 25", (root / "AGENTS.md").read_text(encoding="utf-8"))

        matrix = "on: pull_request\nstrategy:\n  matrix:\n    java: [ '17' ]\nsteps:\n  - uses: actions/setup-java@v4\n" \
                 "    with:\n      java-version: ${{matrix.java}}\n  - run: ./mvnw -B verify\n"
        root = self.project(java17, {".github/workflows/maven-build.yml": matrix})
        result = self.run_script(root, "--nullaway", "all")
        self.assertIn("but on JDK 17; Error Prone needs 21.0.8 or later, so set java-version to 25", result.stdout)

        root = self.project(java17, {".github/workflows/ci.yml": "on: pull_request\njava-version: '21.0.8'\nrun: ./mvnw verify\n"})
        self.assertNotIn("Error Prone needs", self.run_script(root, "--nullaway", "all").stdout)

    def test_a_java_17_build_gets_the_harness_without_nullaway_until_asked(self):
        java17 = STANDARD.replace("<java.version>25</java.version>", "<java.version>17</java.version>")
        root = self.project(java17)
        result = self.run_script(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("left NullAway out: the build targets Java 17", result.stdout)
        self.assertTrue(result.stdout.rstrip().endswith("then ./mvnw verify."), result.stdout)
        pom = (root / "pom.xml").read_text(encoding="utf-8")
        for absent in ("ErrorProne", "NullAway", "error-prone.version", "nullaway.version", "maven-compiler-plugin"):
            self.assertNotIn(absent, pom)
        self.assertIn("spotless-maven-plugin", pom)
        self.assertFalse((root / ".mvn/jvm.config").exists())
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("on Java 17, built on JDK 17. Base package", agents)
        self.assertNotIn("NullAway", agents)
        self.assertNotIn("NullAway", (root / "REVIEW.md").read_text(encoding="utf-8"))
        self.assertIn('java-version: "17"', (root / ".github/workflows/verify.yml").read_text(encoding="utf-8"))
        self.assertTrue((root / "src/test/java/com/acme/orders/CodeRulesTests.java").exists())
        self.assertNotIn("patched", self.run_script(root).stdout)
        # Asked for, NullAway goes in, and a plain rerun keeps it.
        self.run_script(root, "--nullaway", "all")
        self.assertIn("-Xep:NullAway:ERROR", (root / "pom.xml").read_text(encoding="utf-8"))
        self.assertNotIn("left NullAway out", self.run_script(root).stdout)
        self.assertIn("-Xep:NullAway:ERROR", (root / "pom.xml").read_text(encoding="utf-8"))
        root = self.project(java17)
        self.run_script(root, "--areas", "null-safety,tests")
        self.assertIn("-Xep:NullAway:ERROR", (root / "pom.xml").read_text(encoding="utf-8"))
        # The command the assessment's Set up tab builds there leaves null-safety unticked.
        root = self.project(java17)
        self.run_script(root, "--areas", "modules,design,correctness,tests,determinism")
        self.assertNotIn("NullAway", (root / "pom.xml").read_text(encoding="utf-8"))

    def test_nullaway_added_later_brings_its_agents_md_row_and_jdk(self):
        root = self.project(STANDARD.replace("<java.version>25</java.version>", "<java.version>17</java.version>"))
        self.run_script(root)
        self.run_script(root, "--nullaway", "all")
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("on Java 17, built on JDK 25 (Error Prone needs 21.0.8 or later). Base package", agents)
        self.assertEqual(1, agents.count("Null checks: Code under `com.acme.orders` is checked"))
        self.assertIn("| --- | --- | --- |\n| NullAway, at compile |", project_skill(root))
        self.assertIn('java-version: "25"', (root / ".github/workflows/verify.yml").read_text(encoding="utf-8"))
        self.assertNotIn("AGENTS.md", self.run_script(root).stdout.split("kept")[0])

    def test_another_developers_newer_jdk_keeps_the_teams_choice(self):
        root = self.project(STANDARD.replace("  <java.version>25</java.version>\n", ""))

        def run(version: str, *args: str) -> str:
            home = fake_jdk(version)
            self.addCleanup(shutil.rmtree, home, ignore_errors=True)
            return subprocess.run([sys.executable, str(SCRIPT), str(root), *args], capture_output=True, text=True,
                                  encoding="utf-8", env={**os.environ, "JAVA_HOME": home}).stdout

        def pom() -> str:
            return (root / "pom.xml").read_text(encoding="utf-8")

        self.assertIn("left NullAway out: the build runs on JDK 17.0.12", run("17.0.12"))
        self.assertIn("left NullAway out: the last install left it out", run("25.0.1"))
        self.assertNotIn("NullAway", pom())
        run("25.0.1", "--areas", "modules,design,correctness,tests,determinism")
        self.assertNotIn("NullAway", pom())
        self.assertIn('java-version: "17"', (root / ".github/workflows/verify.yml").read_text(encoding="utf-8"))
        # Asking decides it, whoever reruns it.
        run("25.0.1", "--nullaway", "all")
        self.assertIn("-Xep:NullAway:ERROR", pom())
        self.assertNotIn("left NullAway out", run("17.0.12"))
        self.assertIn("-Xep:NullAway:ERROR", pom())

    def test_the_jdk_a_repository_asks_its_jdk_manager_for_is_read(self):
        spec = importlib.util.spec_from_file_location("apply_harness", SCRIPT)
        harness = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(harness)
        for name, text, version in ((".sdkmanrc", "# team JDK\njava=17.0.12-tem\n", (17, 0, 12)),
                                    ("mise.toml", '[tools]\nnode = "22"\njava = "temurin-21"\n', (21,)),
                                    (".mise.toml", '[tools]\njava = { version = "21.0.5" }\n', (21, 0, 5)),
                                    (".tool-versions", "nodejs 22.1.0\njava temurin-21.0.8+9\n", (21, 0, 8)),
                                    (".java-version", "temurin64-17.0.9\n", (17, 0, 9)),
                                    (".sdkmanrc", "java=8.0.392-tem\n", (8, 0, 392))):
            root = Path(tempfile.mkdtemp())
            self.addCleanup(shutil.rmtree, root, ignore_errors=True)
            (root / name).write_text(text, encoding="utf-8")
            self.assertEqual(version, harness.committed_jdk(root)[2], name)
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        (root / ".tool-versions").write_text("java lts\n", encoding="utf-8")
        self.assertIsNone(harness.committed_jdk(root))

    def test_a_jdk_managers_file_decides_over_this_machines_jdk(self):
        inherited = STANDARD.replace("  <java.version>25</java.version>\n", "")
        for name, text, version, left_out in ((".sdkmanrc", "java=17.0.12-tem\n", "25.0.1", True),
                                              ("mise.toml", '[tools]\njava = "temurin-21"\n', "17.0.12", False),
                                              (".tool-versions", "java temurin-21.0.5\n", "25.0.1", True)):
            root = self.project(inherited, {name: text})
            home = fake_jdk(version)
            self.addCleanup(shutil.rmtree, home, ignore_errors=True)
            result = subprocess.run([sys.executable, str(SCRIPT), str(root)], capture_output=True, text=True,
                                    encoding="utf-8", env={**os.environ, "JAVA_HOME": home})
            self.assertEqual(left_out, f"left NullAway out: {name} asks for JDK" in result.stdout, result.stdout)

    def test_a_java_target_comes_from_the_compiler_release_or_else_the_machines_jdk(self):
        release17 = STANDARD.replace("<java.version>25</java.version>",
                                     "<maven.compiler.release>17</maven.compiler.release>")
        self.assertIn("left NullAway out: the build targets Java 17", self.run_script(self.project(release17)).stdout)
        inherited = STANDARD.replace("  <java.version>25</java.version>\n", "")
        self.assertNotIn("java.version", inherited)
        for version, left_out in (("17.0.12", True), ("21.0.5", True), ("21.0.8", False), ("25.0.1", False)):
            root = self.project(inherited)
            result = subprocess.run([sys.executable, str(SCRIPT), str(root)], capture_output=True, text=True,
                                    encoding="utf-8", env={**os.environ, "JAVA_HOME": (home := fake_jdk(version))})
            shutil.rmtree(home)
            self.assertEqual(left_out, f"left NullAway out: the build runs on JDK {version}," in result.stdout,
                             result.stdout)
            self.assertIn("Spring Boot 4.1.1 on Java 17, built on JDK", (root / "AGENTS.md").read_text(encoding="utf-8"))

    def test_archunit_freeze_store_is_configured_without_dropping_existing_properties(self):
        root = self.project(STANDARD)
        self.run_script(root)
        properties = (root / "src/test/resources/archunit.properties").read_text(encoding="utf-8")
        self.assertIn("freeze.store.default.path=src/test/resources/archunit_store", properties)
        self.assertIn("freeze.store.default.allowStoreCreation=false", properties)

        root = self.project(STANDARD, {"src/test/resources/archunit.properties":
                                       "archRule.failOnEmptyShould=false\nfreeze.store.default.allowStoreCreation=false\n"})
        self.run_script(root)
        properties = (root / "src/test/resources/archunit.properties").read_text(encoding="utf-8")
        self.assertEqual(properties, "archRule.failOnEmptyShould=false\nfreeze.store.default.allowStoreCreation=false\n"
                                     "freeze.store.default.path=src/test/resources/archunit_store\n")

    def test_store_creation_left_on_is_reported_not_changed(self):
        allowed = ("freeze.store.default.path=src/test/resources/archunit_store\n"
                   "freeze.store.default.allowStoreCreation=true\n")
        root = self.project(STANDARD, {"src/test/resources/archunit.properties": allowed})
        result = self.run_script(root)
        self.assertIn("allowStoreCreation=true records every new rule's violations as accepted", result.stdout)
        self.assertEqual((root / "src/test/resources/archunit.properties").read_text(encoding="utf-8"), allowed)

    def test_rerun_updates_harness_files_nobody_edited_and_keeps_edited_ones(self):
        root = self.project(STANDARD)
        self.run_script(root, *FULL)
        hook = root / ".claude/hooks/verify-on-stop.sh"
        rules = root / "src/test/java/com/acme/orders/CodeRulesTests.java"
        current_hook = hook.read_text(encoding="utf-8")

        lock = json.loads((root / ".claude/harness.lock").read_text(encoding="utf-8"))
        old_hook = "#!/usr/bin/env bash\n# an earlier version\n"
        hook.write_text(old_hook, encoding="utf-8", newline="\n")
        lock[".claude/hooks/verify-on-stop.sh"] = hashlib.sha256(old_hook.encode()).hexdigest()
        (root / ".claude/harness.lock").write_text(json.dumps(lock), encoding="utf-8")
        rules.write_text(rules.read_text(encoding="utf-8") + "// team rule\n", encoding="utf-8")

        result = self.run_script(root)
        self.assertIn("updated  .claude/hooks/verify-on-stop.sh", result.stdout)
        self.assertEqual(hook.read_text(encoding="utf-8"), current_hook)
        self.assertIn("kept     src/test/java/com/acme/orders/CodeRulesTests.java (edited", result.stdout)
        self.assertTrue(rules.read_text(encoding="utf-8").endswith("// team rule\n"))

    @staticmethod
    def formatted(text: str) -> str:
        """What a formatter does to a file: other indentation, and the imports in another order."""
        lines = text.splitlines()
        imports = [line for line in lines if line.startswith("import ")]
        rest = [line.replace("    ", "  ") for line in lines if not line.startswith("import ")]
        return "\n".join(rest[:2] + list(reversed(imports)) + rest[2:]) + "\n"

    def test_unused_code_tests_run_in_verify_but_not_at_the_end_of_a_turn(self):
        root = self.project(STANDARD)
        self.run_script(root, *FULL)
        self.assertTrue((root / "src/test/java/com/acme/orders/UnusedCodeTests.java").exists())
        hook = (root / ".claude/hooks/verify-on-stop.sh").read_text(encoding="utf-8")
        self.assertIn("FAST_TESTS=", hook)
        self.assertNotIn("UnusedCodeTests", hook)

    def test_design_rules_are_added_and_run_at_the_end_of_a_turn(self):
        root = self.project(STANDARD)
        self.run_script(root, *FULL)
        design = (root / "src/test/java/com/acme/orders/DesignRulesTests.java").read_text(encoding="utf-8")
        self.assertIn('BASE_PACKAGE = "com.acme.orders"', design)
        hook = (root / ".claude/hooks/verify-on-stop.sh").read_text(encoding="utf-8")
        self.assertRegex(hook, r"FAST_TESTS=\"[^\"]*DesignRulesTests")
        self.assertRegex(hook, r"FAST_TESTS=\"[^\"]*\*ArchRuleTests")

    def test_running_the_formatter_on_a_harness_test_is_not_an_edit(self):
        root = self.project(STANDARD)
        self.run_script(root, *FULL)
        rules = root / "src/test/java/com/acme/orders/CodeRulesTests.java"
        formatted = self.formatted(rules.read_text(encoding="utf-8"))
        wrapped = formatted.replace("upgrade. Each failure", "upgrade.\n * Each failure").replace(
            "controllersDontUseRepositories by this text.", "controllersDontUseRepositories\n  // by this text.")
        self.assertNotEqual(formatted, wrapped)
        rules.write_text(wrapped, encoding="utf-8", newline="\n")

        result = self.run_script(root)
        self.assertIn("kept     src/test/java/com/acme/orders/CodeRulesTests.java (up to date)", result.stdout)

    def test_rewrapping_keeps_the_words_and_the_code_in_the_fingerprint(self):
        fingerprint = self.harness_module().fingerprint
        original = ('// one two\n/** <p>three four */\nString s = "a // b * c";\n'
                    'String t = """\n// five\n * six\n""";\nint n = a * b;\n')
        expected = fingerprint("Test.java", original)
        for before, after in (("one two", "one\n// two"), ("three four", "three\n * four"),
                              ("<p>three", "<p>\n * three")):
            with self.subTest(wrap=before):
                self.assertEqual(expected, fingerprint("Test.java", original.replace(before, after)))
        for before, after in (("two", "too"), ("four", "five"), ("a // b", "a b"), ("b * c", "b *c"),
                              ("// five", "five"), (" * six", " six"), ("a * b", "a + b"),
                              ("// one two", "// one\ntwo")):
            with self.subTest(edit=before):
                self.assertNotEqual(expected, fingerprint("Test.java", original.replace(before, after)))

    def test_a_lock_from_before_comment_rewrapping_allows_updates_and_removals(self):
        root = self.project(STANDARD)
        self.run_script(root)
        lock_file = root / ".claude/harness.lock"
        lock = json.loads(lock_file.read_text(encoding="utf-8"))
        for name in ("CodeRulesTests", "ModuleBoundariesTests"):
            key = f"src/test/java/com/acme/orders/{name}.java"
            older = f"// earlier\n// rules\nclass {name} {{}}\n"
            (root / key).write_text(older, encoding="utf-8", newline="\n")
            lock[key] = hashlib.sha256(f"//earlier//rulesclass{name}{{}}".encode()).hexdigest()
        lock_file.write_text(json.dumps(lock), encoding="utf-8", newline="\n")

        result = self.run_script(root, "--no-modules")
        self.assertIn("updated  src/test/java/com/acme/orders/CodeRulesTests.java", result.stdout)
        self.assertIn("removed  src/test/java/com/acme/orders/ModuleBoundariesTests.java", result.stdout)

    def test_a_formatted_harness_test_from_an_older_release_is_updated(self):
        root = self.project(STANDARD)
        self.run_script(root)
        rules = root / "src/test/java/com/acme/orders/CodeRulesTests.java"
        current = rules.read_text(encoding="utf-8")
        older = current.replace("class CodeRulesTests {", "class CodeRulesTests {\n    // an earlier rule set\n", 1)
        rules.write_text(self.formatted(older), encoding="utf-8")
        spec = importlib.util.spec_from_file_location("apply_harness", SCRIPT)
        harness = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(harness)
        lock_file = root / ".claude/harness.lock"
        lock = json.loads(lock_file.read_text(encoding="utf-8"))
        key = "src/test/java/com/acme/orders/CodeRulesTests.java"
        lock[key] = harness.fingerprint(key, older)
        lock_file.write_text(json.dumps(lock), encoding="utf-8")

        result = self.run_script(root)
        self.assertIn("updated  src/test/java/com/acme/orders/CodeRulesTests.java", result.stdout)
        self.assertEqual(rules.read_text(encoding="utf-8"), current)

    def test_a_projects_own_boundary_test_gets_the_harness_one_beside_it(self):
        root = self.project(STANDARD, {"src/test/java/com/acme/orders/ModularityTests.java":
                                       "class ModularityTests { Object m = ApplicationModules.of(Object.class); }\n"})
        result = self.run_script(root)
        self.assertIn("added    src/test/java/com/acme/orders/ModuleBoundariesTests.java", result.stdout)
        note = next(line for line in result.stdout.splitlines() if "ModularityTests.java" in line)
        self.assertIn("unused allowedDependencies", note)
        self.assertIn("verify()", note)
        agents = project_skill(root)
        self.assertIn("| `ModuleBoundariesTests` |", agents)
        self.assertNotIn("| `ModularityTests` |", agents)

    def test_a_rerun_keeps_updating_the_harness_boundary_test(self):
        root = self.project(STANDARD)
        self.run_script(root, "--modules")
        result = self.run_script(root)
        self.assertIn("kept     src/test/java/com/acme/orders/ModuleBoundariesTests.java (up to date)", result.stdout)

    def test_switching_to_no_modules_removes_the_module_files_nobody_edited(self):
        root = self.project(STANDARD)
        self.run_script(root, "--modules")
        boundaries = root / "src/test/java/com/acme/orders/ModuleBoundariesTests.java"
        (root / ".agents/skills/add-module/SKILL.md").write_text("team notes\n", encoding="utf-8")

        result = self.run_script(root, "--no-modules")
        self.assertIn("removed  src/test/java/com/acme/orders/ModuleBoundariesTests.java", result.stdout)
        self.assertFalse(boundaries.exists())
        self.assertFalse((root / ".claude/skills/add-module").exists())
        self.assertIn("kept     .agents/skills/add-module/SKILL.md (edited", result.stdout)
        self.assertIn("AGENTS.md", [line.split()[1] for line in result.stdout.splitlines() if line.startswith("kept")])
        self.assertIn("remove its Modules section", result.stdout.split("kept     AGENTS.md", 1)[1].splitlines()[0])
        self.assertNotIn("ModuleBoundariesTests", project_skill(root))
        lock = json.loads((root / ".claude/harness.lock").read_text(encoding="utf-8"))
        self.assertNotIn("src/test/java/com/acme/orders/ModuleBoundariesTests.java", lock)
        self.assertNotIn(".claude/skills/add-module/SKILL.md", lock)

    def test_switching_to_no_modules_removes_an_unedited_module_test_from_before_the_lock(self):
        root = self.project(STANDARD)
        self.run_script(root)
        (root / ".claude/harness.lock").unlink()
        self.run_script(root, "--no-modules")
        self.assertFalse((root / "src/test/java/com/acme/orders/ModuleBoundariesTests.java").exists())

    def test_a_harness_file_from_before_the_lock_is_kept_with_instructions(self):
        root = self.project(STANDARD, {".claude/hooks/guard.sh": "#!/usr/bin/env bash\n# older harness\n"})
        result = self.run_script(root, *FULL)
        self.assertIn("kept     .claude/hooks/guard.sh", result.stdout)
        self.assertIn("delete it and rerun", result.stdout)
        self.assertEqual((root / ".claude/hooks/guard.sh").read_text(encoding="utf-8"),
                         "#!/usr/bin/env bash\n# older harness\n")

    def test_existing_workflow_is_never_overwritten(self):
        maven_ci = "on: [pull_request]\nsteps:\n  - run: mvn -B verify\n"
        root = self.project(STANDARD, {".github/workflows/verify.yml": maven_ci})
        self.run_script(root)
        self.assertEqual((root / ".github/workflows/verify.yml").read_text(encoding="utf-8"), maven_ci)
        self.assertFalse((root / ".github/workflows/harness-verify.yml").exists())

        other_ci = "steps:\n  - run: npm test\n"
        root = self.project(STANDARD, {".github/workflows/verify.yml": other_ci})
        self.run_script(root)
        self.assertEqual((root / ".github/workflows/verify.yml").read_text(encoding="utf-8"), other_ci)
        self.assertIn("./mvnw -B verify", (root / ".github/workflows/harness-verify.yml").read_text(encoding="utf-8"))

    def test_only_a_workflow_running_the_gates_on_every_change_counts_as_ci(self):
        release = "on: workflow_dispatch\njobs:\n  release:\n    steps:\n      - run: ./mvnw -B verify\n"
        skipping = "on: [pull_request]\njobs:\n  build:\n    steps:\n      - run: ./mvnw -B -DskipTests verify\n"
        packaging = "on: [pull_request]\njobs:\n  build:\n    steps:\n      - run: ./mvnw -B package\n"
        after_merge = "on:\n  push:\n    branches: [main]\njobs:\n  build:\n    steps:\n      - run: ./mvnw -B verify\n"
        commented = ("on: pull_request\njobs:\n  build:\n    steps:\n      - run: ./mvnw package -DskipTests\n"
                     "      # run: ./mvnw verify\n")
        target = "on: pull_request_target\njobs:\n  build:\n    steps:\n      - run: ./mvnw -B verify\n"
        for workflow in (release, skipping, packaging, after_merge, commented, target):
            root = self.project(STANDARD, {".github/workflows/release.yml": workflow})
            result = self.run_script(root)
            self.assertEqual((root / ".github/workflows/release.yml").read_text(encoding="utf-8"), workflow)
            self.assertIn("./mvnw -B verify", (root / ".github/workflows/verify.yml").read_text(encoding="utf-8"))
            self.assertIn("release.yml runs Maven but not the gates on every pull request", result.stdout)

        root = self.project(STANDARD, {".github/workflows/ci.yml": "on:\n  push:\n    branches: [main]\n"
                                       "  pull_request:\njobs:\n  build:\n    steps:\n      - run: |\n"
                                       "          ./mvnw -B verify\n"})
        self.run_script(root)
        self.assertFalse((root / ".github/workflows/verify.yml").exists())

    # What a team's pom has bound after the test phase, or may have where this can't see it.
    LATER_CHECKS = {
        "a phase after test": plugin("exec-maven-plugin", "<execution><phase>verify</phase><goals><goal>exec</goal></goals></execution>"),
        "package": plugin("maven-antrun-plugin", "<execution><phase>package</phase><goals><goal>run</goal></goals></execution>"),
        "integration tests": plugin("maven-failsafe-plugin", "<execution><goals><goal>integration-test</goal><goal>verify</goal></goals></execution>"),
        "executions the Boot parent gives": plugin("maven-failsafe-plugin"),
        "a goal whose own phase is later": plugin("spotbugs-maven-plugin", "<execution><goals><goal>check</goal></goals></execution>"),
        "a phase in a property": plugin("exec-maven-plugin", "<execution><phase>${lint.phase}</phase><goals><goal>exec</goal></goals></execution>"),
        "a lifecycle of its own": plugin("some-maven-plugin").replace("</artifactId>", "</artifactId><extensions>true</extensions>"),
    }

    def job_added(self, pom_text: str, run: str, formatter: str = "--no-formatter") -> bool:
        return self.job_added_beside(pom_text, "on: [push, pull_request]\njobs:\n  build:\n    steps:\n"
                                     f"      - name: Test\n        run: |\n          {run}\n", formatter)

    def job_added_beside(self, pom_text: str, ci: str, formatter: str = "--no-formatter") -> bool:
        root = self.project(pom_text, {".github/workflows/ci.yml": ci})
        printed = self.run_script(root, formatter).stdout
        added = (root / ".github/workflows/verify.yml").exists()
        self.assertEqual(not added, "kept     .github/workflows/ci.yml" in printed, printed)
        return added

    def test_a_workflow_that_runs_the_tests_counts_when_the_build_checks_nothing_after_them(self):
        early = plugin("git-commit-id-plugin", "<execution><goals><goal>revision</goal></goals></execution>")
        never = plugin("exec-maven-plugin", "<execution><phase>none</phase><goals><goal>java</goal></goals></execution>")
        quiet = with_plugins(STANDARD, early + never)
        for run in ("./mvnw clean test", "./mvnw clean test \\\n            --batch-mode", "mvn -B test"):
            self.assertFalse(self.job_added(quiet, run), run)

    def test_the_job_stays_when_the_workflow_runs_less_than_every_test(self):
        for run in ("./mvnw test -Dtest=OrderTests", "./mvnw test \\\n            -Pe2e", "./mvnw test -DskipTests",
                    "./mvnw test -pl orders", "./mvnw test -Dgroups=fast", "./mvnw test || true", "./mvnw test-compile",
                    "./mvnw compile -Dphase=test", './mvnw test "-Dtest=OrderTests"', "./mvnw test --define test=OrderTests",
                    "./mvnw test -D test=OrderTests", "cd payments && ./mvnw test", "echo ./mvnw test", "./mvnw test -fn",
                    "./mvnw --batch-mode \\\n            -Pe2e test-compile exec:java@install-browsers",
                    "./mvnw install:install-file -Dfile=lib.jar"):
            self.assertTrue(self.job_added(STANDARD, run), run)

    def test_the_job_stays_when_a_pull_request_may_not_run_the_step_or_may_pass_without_it(self):
        ci = """\
            name: CI
            on:
              push:
              pull_request:
            jobs:
              lint:
                if: github.event_name == 'push'
                steps:
                  - run: npm test
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v5
                    if: always()
                  - name: Test
                    run: ./mvnw -B test
                  - if: github.event_name == 'push'
                    run: ./publish.sh
            """
        ci = textwrap.dedent(ci)
        self.assertFalse(self.job_added_beside(STANDARD, ci))
        step, job = "        run: ./mvnw -B test\n", "    runs-on: ubuntu-latest\n"
        for name, text in {
                "a job for pushes": ci.replace(job, job + "    if: github.event_name == 'push'\n"),
                "a step for pushes": ci.replace(step, step + "        if: github.event_name == 'push'\n"),
                "a step that may fail": ci.replace(step, "        continue-on-error: true\n" + step),
                "a job that may fail": ci.replace(job, "    continue-on-error: ${{ matrix.new }}\n" + job),
                "another folder": ci.replace(step, step + "        working-directory: payments\n"),
                "another folder in the same block": ci.replace(
                    step, "        run: |\n          cd payments\n          ./mvnw -B test\n"),
                "tests left out in the same block": ci.replace(
                    step, "        run: |\n          ./mvnw -B test\n          exit 0\n"),
                "flags in an environment variable": ci.replace(
                    job, "    env:\n      MAVEN_ARGS: -DskipTests\n" + job),
                "flags for every JVM": ci.replace(
                    job, "    env: {JAVA_TOOL_OPTIONS: -DskipTests}\n" + job),
                "a job another one can hold back": ci.replace(job, "    needs: lint\n" + job),
                "only a step's name": ci.replace("name: Test", "name: ./mvnw test").replace(step, "        run: echo\n"),
        }.items():
            with self.subTest(name):
                self.assertNotEqual(ci, text)
                self.assertTrue(self.job_added_beside(STANDARD, text))

    def test_the_job_stays_when_the_build_checks_something_after_the_tests_or_might(self):
        for name, later in self.LATER_CHECKS.items():
            with self.subTest(name):
                self.assertTrue(self.job_added(with_plugins(STANDARD, later), "./mvnw test"))
                self.assertFalse(self.job_added(with_plugins(STANDARD, later), "./mvnw verify"))
        check = self.LATER_CHECKS["a phase after test"]
        profile = f"<profiles><profile><id>ci</id><build><plugins>{check}</plugins></build></profile></profiles>"
        managed = f"<build><pluginManagement><plugins>{check}</plugins></pluginManagement>"
        for name, text in {
                "a profile": STANDARD.replace("</project>", profile + "</project>"),
                "plugin management": STANDARD.replace("<build>", managed),
                "a namespace in single quotes": with_plugins(STANDARD, check).replace(
                    'xmlns="http://maven.apache.org/POM/4.0.0"', "xmlns='http://maven.apache.org/POM/4.0.0'"),
                "another parent": STANDARD.replace("spring-boot-starter-parent", "acme-parent"),
                "modules": STANDARD.replace("</project>", "<modules><module>orders</module></modules></project>"),
        }.items():
            with self.subTest(name):
                self.assertNotEqual(STANDARD, text)
                self.assertTrue(self.job_added(text, "./mvnw test"))

    def test_the_formatter_the_harness_adds_is_a_check_after_the_tests(self):
        self.assertTrue(self.job_added(STANDARD, "./mvnw test", "--formatter"))

    def test_a_root_workflow_building_a_sibling_service_does_not_count(self):
        ci = "on: [pull_request]\njobs:\n  build:\n    steps:\n      - run: cd payments && ./mvnw -B verify\n"
        root, backend = self.monorepo({".github/workflows/ci.yml": ci})
        self.run_script(backend)
        self.assertTrue((root / ".github/workflows/verify.yml").exists())

    def test_the_integrity_check_is_added_even_when_ci_already_runs_maven(self):
        root = self.project(STANDARD, {".github/workflows/verify.yml": "on: pull_request\nsteps:\n  - run: mvn -B verify\n"})
        self.run_script(root, *FULL)
        workflow = (root / ".github/workflows/harness-integrity.yml").read_text(encoding="utf-8")
        self.assertIn("harness-rule-change", workflow)
        self.assertIn("${{ github.event.pull_request.base.sha }}", workflow)
        self.assertTrue((root / ".github/harness/check-protected.sh").exists())
        self.assertIn("up to date", self.run_script(root).stdout)

    def test_existing_settings_keep_their_entries_and_get_the_hooks(self):
        own = {
            "permissions": {"allow": ["Bash(gh pr view *)"], "deny": ["Read(./secrets/**)"]},
            "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "notify-send done"}]}]},
            "model": "opus",
        }
        root = self.project(STANDARD, {".claude/settings.json": json.dumps(own, indent=2)})
        self.assertEqual(self.run_script(root, *FULL).returncode, 0)
        settings = json.loads((root / ".claude/settings.json").read_text(encoding="utf-8"))
        self.assertEqual(settings["model"], "opus")
        self.assertIn("Bash(gh pr view *)", settings["permissions"]["allow"])
        self.assertIn("Bash(./mvnw *)", settings["permissions"]["allow"])
        self.assertIn("Read(./secrets/**)", settings["permissions"]["deny"])
        self.assertIn("Read(./.env)", settings["permissions"]["deny"])
        stop_commands = [hook["command"] for group in settings["hooks"]["Stop"] for hook in group["hooks"]]
        self.assertIn("notify-send done", stop_commands)
        self.assertTrue(any("verify-on-stop.sh" in command for command in stop_commands))
        self.assertTrue(any("guard.sh" in hook["command"]
                            for group in settings["hooks"]["PreToolUse"] for hook in group["hooks"]))
        self.assertTrue(settings["enabledPlugins"]["springboot-architecture@springboot-skills-marketplace"])

        merged = (root / ".claude/settings.json").read_text(encoding="utf-8")
        self.assertIn("kept     .claude/settings.json", self.run_script(root).stdout)
        self.assertEqual((root / ".claude/settings.json").read_text(encoding="utf-8"), merged)

    def test_an_existing_codex_hooks_file_keeps_its_hooks_and_gets_the_harness_ones(self):
        own = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "python3 notify.py"}]}]}}
        root = self.project(STANDARD, {".codex/hooks.json": json.dumps(own, indent=2)})
        self.assertIn("patched  .codex/hooks.json", self.run_script(root, *FULL).stdout)
        hooks = json.loads((root / ".codex/hooks.json").read_text(encoding="utf-8"))["hooks"]
        stop = [hook["command"] for group in hooks["Stop"] for hook in group["hooks"]]
        self.assertIn("python3 notify.py", stop)
        self.assertTrue(any(command.endswith('verify-on-stop.sh"') for command in stop), stop)
        self.assertIn("PreToolUse", hooks)
        self.assertIn("kept     .codex/hooks.json", self.run_script(root).stdout)

    def test_a_rerun_replaces_the_harness_hooks_and_keeps_the_teams(self):
        old = "bash \"$CLAUDE_PROJECT_DIR/.claude/hooks/"
        team = {"type": "command", "command": "notify-send done"}
        settings = {"hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": old + 'guard.sh"'},
                                                        {"type": "command", "command": "audit.sh"}]}],
            "SessionStart": [{"matcher": "startup", "hooks": [
                {"type": "command", "command": old + 'verify-on-stop.sh" --session-start', "timeout": 30}]}],
            "Stop": [{"hooks": [team]},
                     {"hooks": [{"type": "command", "command": old + 'verify-on-stop.sh"', "timeout": 120}]}],
        }}
        codex = {"hooks": {"Stop": [{"hooks": [
            {"type": "command", "command": "bash \"$(git rev-parse --show-toplevel)/.claude/hooks/verify-on-stop.sh\"",
             "timeout": 60}]}]}}
        root = self.project(STANDARD, {".claude/settings.json": json.dumps(settings),
                                       ".codex/hooks.json": json.dumps(codex)})
        result = self.run_script(root, *FULL)
        self.assertIn("patched  .claude/settings.json", result.stdout)
        template = json.loads((SKILL / "assets/project/.claude/settings.json").read_text(encoding="utf-8"))["hooks"]
        hooks = json.loads((root / ".claude/settings.json").read_text(encoding="utf-8"))["hooks"]
        self.assertEqual(hooks["Stop"], [{"hooks": [team]}] + template["Stop"])
        self.assertEqual(hooks["SessionStart"], template["SessionStart"])
        self.assertEqual(hooks["PreToolUse"],
                         template["PreToolUse"] + [{"matcher": "Bash", "hooks": [{"type": "command", "command": "audit.sh"}]}])
        codex_template = json.loads((SKILL / "assets/project/.codex/hooks.json").read_text(encoding="utf-8"))["hooks"]
        self.assertEqual(json.loads((root / ".codex/hooks.json").read_text(encoding="utf-8"))["hooks"], codex_template)

        result = self.run_script(root)
        self.assertIn("kept     .claude/settings.json", result.stdout)
        self.assertIn("kept     .codex/hooks.json", result.stdout)

    def test_a_team_script_in_the_hooks_folder_is_not_the_harnesss(self):
        team = {"type": "command", "command": 'bash "$CLAUDE_PROJECT_DIR/.claude/hooks/notify-team.sh"'}
        root = self.project(STANDARD, {".claude/settings.json": json.dumps({"hooks": {"Stop": [{"hooks": [team]}]}})})
        for _ in range(2):
            self.run_script(root, *FULL)
            hooks = json.loads((root / ".claude/settings.json").read_text(encoding="utf-8"))["hooks"]
            self.assertIn({"hooks": [team]}, hooks["Stop"])

    def test_the_install_leaves_auto_update_to_the_team(self):
        marketplace = {"source": {"source": "github", "repo": "a-pavithraa/springboot-skills-marketplace"}}
        for chosen in (None, True, False):
            entry = marketplace if chosen is None else {**marketplace, "autoUpdate": chosen}
            root = self.project(STANDARD, {".claude/settings.json": json.dumps(
                {"extraKnownMarketplaces": {"springboot-skills-marketplace": entry}})})
            self.run_script(root, *FULL)
            settings = json.loads((root / ".claude/settings.json").read_text(encoding="utf-8"))
            self.assertEqual(settings["extraKnownMarketplaces"]["springboot-skills-marketplace"], entry)
        fresh = self.project(STANDARD)
        self.run_script(fresh, *FULL)
        self.assertNotIn("autoUpdate", (fresh / ".claude/settings.json").read_text(encoding="utf-8"))

    def test_managed_dependencies_are_not_mistaken_for_declared_ones(self):
        managed_only = pom("""
  <dependencyManagement>
    <dependencies>
      <dependency>
        <groupId>com.tngtech.archunit</groupId>
        <artifactId>archunit</artifactId>
        <version>1.5.1</version>
      </dependency>
      <dependency>
        <groupId>org.jspecify</groupId>
        <artifactId>jspecify</artifactId>
        <version>1.0.1</version>
      </dependency>
    </dependencies>
  </dependencyManagement>
  <dependencies>
    <dependency>
      <groupId>org.springframework.boot</groupId>
      <artifactId>spring-boot-starter-webmvc</artifactId>
    </dependency>
  </dependencies>
""")
        root = self.project(managed_only)
        self.assertEqual(self.run_script(root, "--no-modules").returncode, 0)
        direct = [a.text for a in self.model(root).findall("m:dependencies/m:dependency/m:artifactId", NS)]
        self.assertIn("archunit", direct)
        self.assertIn("jspecify", direct)

    def monorepo(self, extra: dict[str, str] | None = None) -> tuple[Path, Path]:
        backend = self.project(STANDARD)
        root = Path(tempfile.mkdtemp())
        backend.rename(root / "backend")
        (root / "frontend").mkdir()
        (root / "frontend" / "package.json").write_text("{}\n", encoding="utf-8")
        for relative, text in (extra or {}).items():
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_text(text, encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        return root, root / "backend"

    def test_project_in_a_subfolder_gets_ci_settings_and_hooks_at_the_repository_root(self):
        root, backend = self.monorepo()
        self.assertEqual(self.run_script(backend, *FULL).returncode, 0)

        workflow = (root / ".github/workflows/verify.yml").read_text(encoding="utf-8")
        self.assertIn("working-directory: backend", workflow)
        self.assertFalse((backend / ".github").exists())

        settings = json.loads((root / ".claude/settings.json").read_text(encoding="utf-8"))
        stop = [hook["command"] for group in settings["hooks"]["Stop"] for hook in group["hooks"]]
        self.assertTrue(any(command.endswith('verify-on-stop.sh" "backend"') for command in stop), stop)
        start = [hook["command"] for group in settings["hooks"]["SessionStart"] for hook in group["hooks"]]
        self.assertTrue(any(command.endswith('verify-on-stop.sh" --session-start "backend"') for command in start), start)
        codex = json.loads((root / ".codex/hooks.json").read_text(encoding="utf-8"))
        stop = [hook["command"] for group in codex["hooks"]["Stop"] for hook in group["hooks"]]
        self.assertTrue(any(command.endswith('verify-on-stop.sh" "backend"') for command in stop), stop)
        self.assertFalse((backend / ".codex").exists())
        for hook in ("guard.sh", "verify-on-stop.sh"):
            self.assertTrue((root / ".claude/hooks" / hook).exists())
        self.assertFalse((backend / ".claude/settings.json").exists())
        self.assertIn("*.sh text eol=lf", (root / ".gitattributes").read_text(encoding="utf-8"))
        self.assertIn("# Review guide", (root / "REVIEW.md").read_text(encoding="utf-8"))
        self.assertFalse((backend / "REVIEW.md").exists())

        self.assertIn("## Done means verify passes", (backend / "AGENTS.md").read_text(encoding="utf-8"))
        self.assertIn("backend/AGENTS.md", (root / "AGENTS.md").read_text(encoding="utf-8"))

        before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file() and ".git" not in path.parts}
        self.run_script(backend)
        after = {path: path.read_bytes() for path in root.rglob("*") if path.is_file() and ".git" not in path.parts}
        self.assertEqual(after, before)

    def test_subfolder_project_keeps_a_root_workflow_that_builds_it(self):
        ci = "on:\n  pull_request:\njobs:\n  build:\n    steps:\n      - run: cd backend && ./mvnw -B verify\n"
        root, backend = self.monorepo({".github/workflows/ci.yml": ci, "AGENTS.md": "# Repo\n"})
        result = self.run_script(backend, *FULL)
        self.assertIn("../.github/workflows/ci.yml", result.stdout)
        self.assertEqual(sorted(p.name for p in (root / ".github/workflows").iterdir()),
                         ["ci.yml", "harness-integrity.yml"])
        self.assertEqual((root / "AGENTS.md").read_text(encoding="utf-8"),
                         "# Repo\n\nThe rules and build gates for `backend/` are in `backend/AGENTS.md`. Read it "
                         "before you change anything there.\n")

    def test_dry_run_writes_nothing(self):
        root = self.project(STANDARD)
        result = self.run_script(root, "--dry-run")
        self.assertIn("added", result.stdout)
        self.assertFalse((root / "AGENTS.md").exists())
        self.assertEqual((root / "pom.xml").read_text(encoding="utf-8"), STANDARD)


GROOVY_BUILD = textwrap.dedent("""
    plugins {
        id 'java'
        id 'org.springframework.boot' version '4.1.1'
        id 'io.spring.dependency-management' version '1.1.7'
    }

    java { toolchain { languageVersion = JavaLanguageVersion.of(25) } }

    dependencies {
        implementation 'org.springframework.boot:spring-boot-starter-webmvc'
        testImplementation 'org.springframework.boot:spring-boot-starter-test'
    }
    """).lstrip()

KOTLIN_BUILD = textwrap.dedent("""
    plugins {
        java
        id("org.springframework.boot") version "4.1.1"
    }

    java { toolchain { languageVersion = JavaLanguageVersion.of(21) } }

    dependencies {
        implementation(libs.spring.boot.starter.data.jpa)
        testImplementation(libs.archunit)
    }
    """).lstrip()


class MavenModulesTests(unittest.TestCase):
    """A parent pom over two applications and a library, which name themselves before their parent, as Maven allows."""

    PARENT = """<project>
  <modelVersion>4.0.0</modelVersion>
  <parent>
    <groupId>org.springframework.boot</groupId>
    <artifactId>spring-boot-starter-parent</artifactId>
    <version>{boot}</version>
  </parent>
  <groupId>com.acme</groupId>
  <artifactId>mall</artifactId>
  <version>1</version>
  <packaging>pom</packaging>
  <modules>
    <module>portal</module>
    <module>admin</module>
    <module>common</module>
  </modules>
  <properties>
    <java.version>17</java.version>
    <skipTests>true</skipTests>
  </properties>
</project>
"""
    CHILD = """<project>
  <modelVersion>4.0.0</modelVersion>
  <artifactId>{name}</artifactId>
  <parent>
    <groupId>com.acme</groupId>
    <artifactId>mall</artifactId>
    <version>1</version>
  </parent>
  <dependencies>
    <dependency>
      <groupId>com.acme</groupId>
      <artifactId>common</artifactId>
      <version>1</version>
    </dependency>
  </dependencies>
</project>
"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.write("pom.xml", self.PARENT.format(boot="4.0.1"))
        for name in ("portal", "admin", "common"):
            self.write(f"{name}/pom.xml", self.CHILD.format(name=name))
            self.write(f"{name}/src/main/java/com/acme/{name}/App.java", f"package com.acme.{name};\n\n"
                       + ("" if name == "common" else "@SpringBootApplication\n") + "class App {}\n")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)

    def write(self, path: str, text: str):
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(text, encoding="utf-8")

    def install(self, module: str, *options: str) -> str:
        done = subprocess.run([sys.executable, str(SCRIPT), str(self.root / module), *options], capture_output=True,
                              text=True, encoding="utf-8")
        return done.stdout + done.stderr

    def read(self, path: str) -> str:
        return (self.root / path).read_text(encoding="utf-8")

    def test_a_module_takes_its_versions_from_its_parents_and_its_name_from_itself(self):
        printed = self.install("portal")
        self.assertNotIn("no Spring Boot version", printed)
        self.assertIn("# portal\n", self.read("portal/AGENTS.md"))
        self.assertIn('java-version: "17"', self.read(".github/workflows/verify.yml"))
        self.write("pom.xml", self.PARENT.format(boot="3.5.14"))
        self.assertIn("Spring Boot 3.5.14: Spring Modulith 1.4", self.install("admin"))

    def test_only_the_parent_maven_would_use_counts(self):
        harness = ApplyHarnessTests.harness_module()
        for relative, version in (("", "4.0.1"), ("<relativePath>../pom.xml</relativePath>", "4.0.1"),
                                  ("<relativePath>..</relativePath>", "4.0.1"), ("<relativePath/>", ""),
                                  ("<relativePath></relativePath>", ""), ("<relativePath>../common</relativePath>", "")):
            with self.subTest(relative):
                self.write("portal/pom.xml", self.CHILD.format(name="portal").replace("  </parent>", f"{relative}</parent>"))
                project = self.root / "portal"
                self.assertEqual(version, harness.maven_boot_version(project))
        child = self.CHILD.format(name="portal")
        for other in (child.replace("<version>1<", "<version>2<", 1), child.replace("<groupId>com.acme<", "<groupId>com.other<", 1)):
            self.write("portal/pom.xml", other)
            self.assertEqual("", harness.maven_boot_version(self.root / "portal"), "Maven takes that parent from the repository")
        self.write("pom.xml", self.PARENT.format(boot="1").replace("org.springframework.boot", "com.acme").replace(
            "spring-boot-starter-parent", "mall"))
        self.write("portal/pom.xml", child)
        self.assertEqual(2, len(harness.with_parents(self.root / "portal")), "a pom that names itself as parent ends the search")

    def test_the_nearest_setting_is_the_one_in_force(self):
        harness = ApplyHarnessTests.harness_module()
        boot = ("<dependencyManagement><dependencies><dependency><groupId>org.springframework.boot</groupId>"
                "<artifactId>spring-boot-dependencies</artifactId><version>9.9.9</version></dependency></dependencies>"
                "</dependencyManagement>")
        self.write("portal/pom.xml", self.CHILD.format(name="portal").replace("  <dependencies>",
                   "  <properties><maven.compiler.release>21</maven.compiler.release></properties>\n"
                   f"  <profiles><profile><id>next</id>{boot}</profile></profiles>\n  <dependencies>", 1))
        self.assertEqual("21", harness.maven_java_target(self.root / "portal"))
        self.assertEqual("4.0.1", harness.maven_boot_version(self.root / "portal"), "a profile isn't always active")
        (self.root / "pom.xml").write_bytes(self.PARENT.format(boot="4.0.1").replace(
            "<project>", "<?xml version='1.0' encoding='ISO-8859-1'?>\n<project><!-- caf\u00e9 -->", 1).encode("latin-1"))
        self.assertEqual("4.0.1", harness.maven_boot_version(self.root / "portal"))

    def test_a_pom_that_does_not_parse_is_still_read(self):
        self.write("portal/pom.xml", self.PARENT.format(boot="4.0.1") + "<stray/>")
        harness = ApplyHarnessTests.harness_module()
        self.assertEqual(("4.0.1", "17"), (harness.maven_boot_version(self.root / "portal"),
                                           harness.maven_java_target(self.root / "portal")))

    def test_the_modules_it_needs_built_first_are_named(self):
        self.assertIn("portal needs common, a module beside it", self.install("portal"))
        self.write("admin/pom.xml", self.CHILD.format(name="admin").replace("<artifactId>common<", "<artifactId>commons-io<"))
        self.assertNotIn("beside it", self.install("admin"))
        vendor = self.CHILD.format(name="admin").replace("com.acme</groupId>\n      <artifactId>common", "org.vendor</groupId>\n      <artifactId>common")
        self.write("admin/pom.xml", vendor)
        self.assertNotIn("beside it", self.install("admin"))
        self.write("admin/pom.xml", vendor.replace("org.vendor", "${project.groupId}"))
        self.assertIn("admin needs common", self.install("admin"))

    def test_a_parent_that_skips_the_tests_is_named(self):
        self.assertIn("skipTests=true, so no rule would run", self.install("portal"))
        self.write("admin/pom.xml", self.CHILD.format(name="admin").replace(
            "  <dependencies>", "  <properties>\n    <skipTests>false</skipTests>\n  </properties>\n  <dependencies>", 1))
        self.assertNotIn("so no rule would run", self.install("admin"))
        self.write("pom.xml", self.PARENT.format(boot="4.0.1").replace("<skipTests>true</skipTests>", "").replace(
            "</project>", "<build><plugins><plugin><artifactId>maven-surefire-plugin</artifactId><configuration>"
            "<skipTests>true</skipTests></configuration></plugin></plugins></build></project>"))
        self.assertNotIn("so no rule would run", self.install("portal"), "a property wouldn't change a plugin's setting")

    def test_the_pom_over_the_modules_names_the_ones_to_use(self):
        for command in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "start"]):
            subprocess.run(["git", *command], cwd=self.root, check=True)
        assess = subprocess.run([sys.executable, str(SCRIPT.with_name("assess.py")), str(self.root), "--no-build"],
                                capture_output=True, text=True, encoding="utf-8", cwd=self.root)
        self.assertEqual(1, assess.returncode)
        for printed in (assess.stderr, self.install(".")):
            self.assertIn("ERROR: this pom only groups modules. Run it on one that has an application: admin, portal. "
                          "common has none", printed)
        self.assertIn("no @SpringBootApplication or @Modulith class", self.install("common"))
        for name in ("admin", "portal"):
            shutil.rmtree(self.root / name / "src")
        self.assertIn("None of them has an application: admin, common, portal.", self.install("."))

    def test_a_second_module_leaves_the_firsts_ci_job_alone(self):
        self.install("portal")
        workflow = self.read(".github/workflows/verify.yml")
        self.assertIn("working-directory: portal", workflow)
        self.assertIn("verify.yml builds portal, so CI doesn't run admin's rules", self.install("admin", "--modules"))
        self.assertEqual(workflow, self.read(".github/workflows/verify.yml"))
        self.assertNotIn("CI doesn't run", self.install("portal"))
        self.assertEqual(workflow, self.read(".github/workflows/verify.yml"))
        self.assertIn(".github/workflows/verify.yml", json.loads(self.read(".claude/harness.lock")))
        self.assertTrue((self.root / "admin/src/test/java/com/acme/admin/ModuleBoundariesTests.java").exists(),
                        "its first install, not a rerun of portal's")

    def test_the_ci_job_stays_its_modules_whatever_the_lock_and_the_folder_look_like(self):
        spaced = self.root / "customer portal"
        shutil.copytree(self.root / "portal", spaced)
        self.install("customer portal")
        lock = json.loads(self.read(".claude/harness.lock"))
        self.write(".claude/harness.lock", json.dumps({key: value for key, value in lock.items() if not key.startswith("options")}))
        workflow = self.read(".github/workflows/verify.yml")
        self.install("admin")
        self.assertEqual(workflow, self.read(".github/workflows/verify.yml"))
        shutil.rmtree(spaced)
        self.install("admin")
        self.assertIn("working-directory: admin", self.read(".github/workflows/verify.yml"), "the module it built is gone")


class ApplyHarnessGradleTests(unittest.TestCase):

    def project(self, build: str, name: str = "build.gradle", extra: dict[str, str] | None = None) -> Path:
        root = Path(tempfile.mkdtemp())
        files = {name: build, "settings.gradle": "rootProject.name = 'orders'\n",
                 "src/main/java/com/acme/orders/OrdersApplication.java":
                     "package com.acme.orders;\n\n@SpringBootApplication\nclass OrdersApplication {}\n"}
        for relative, text in {**files, **(extra or {})}.items():
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_text(text, encoding="utf-8")
        return root

    def run_script(self, root: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(SCRIPT), str(root), *args], capture_output=True, text=True,
                              encoding="utf-8")

    def read(self, root: Path, relative: str) -> str:
        return (root / relative).read_text(encoding="utf-8")

    def test_gradle_gets_the_container_dependencies_in_its_build_file(self):
        groovy = GROOVY_BUILD.replace("testImplementation 'org.springframework.boot:spring-boot-starter-test'",
                                      "testImplementation 'org.springframework.boot:spring-boot-starter-test'\n"
                                      "    implementation 'org.springframework.boot:spring-boot-starter-data-jpa'\n"
                                      "    runtimeOnly 'org.postgresql:postgresql'")
        kotlin = KOTLIN_BUILD.replace("testImplementation(libs.archunit)",
                                      "testImplementation(libs.archunit)\n    runtimeOnly(\"org.postgresql:postgresql\")")
        for build, name in ((groovy, "build.gradle"), (kotlin, "build.gradle.kts")):
            with self.subTest(name):
                root = self.project(build, name)
                self.assertEqual(0, self.run_script(root).returncode)
                text = self.read(root, name)
                self.assertEqual(1, text.count('testImplementation("org.testcontainers:testcontainers-postgresql")'))
                self.assertIn('testImplementation("org.springframework.boot:spring-boot-testcontainers")', text)
                self.assertTrue((root / "src/test/java/com/acme/orders/TestcontainersConfiguration.java").exists())
                self.run_script(root)
                self.assertEqual(text, self.read(root, name), "a rerun adds nothing")

    def test_unmanaged_versions_follow_the_boot_line(self):
        root = self.project(GROOVY_BUILD)
        self.assertEqual(self.run_script(root, "--modules", "--observability").returncode, 0)
        self.assertIn("spring-modulith-bom:2.1.3", self.read(root, "gradle/harness.gradle"))
        self.assertIn("opentelemetry-logback-appender-1.0:2.28.1-alpha", self.read(root, "gradle/harness.gradle"))
        root = self.project(GROOVY_BUILD.replace("'4.1.1'", "'4.2.0'"))
        self.assertEqual(self.run_script(root, "--modules", "--observability").returncode, 0)
        self.assertIn("spring-modulith-bom:2.2.0", self.read(root, "gradle/harness.gradle"))
        self.assertIn("opentelemetry-logback-appender-1.0:2.34.0-alpha", self.read(root, "gradle/harness.gradle"))

    def test_writes_the_gate_script_and_applies_it_from_a_groovy_build(self):
        root = self.project(GROOVY_BUILD)
        result = self.run_script(root, *FULL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.read(root, "build.gradle").endswith('\napply from: "gradle/harness.gradle"\n'))
        script = self.read(root, "gradle/harness.gradle")
        self.assertIn('option("NullAway:AnnotatedPackages", "com.acme.orders")', script)
        self.assertIn("spotless-plugin-gradle", script)
        self.assertNotIn("own Spotless", script)
        self.assertIn("spring-modulith-starter-test", script)
        self.assertIn('systemProperty "harness.buildFile", "build.gradle"', script)
        self.assertNotIn("{{", script)
        self.assertNotIn(":begin", script)
        self.assertFalse((root / ".mvn").exists())
        self.assertFalse((root / "pom.xml").exists())
        self.assertIn("Next: ./gradlew spotlessApply, then ./gradlew build", result.stdout)
        self.assertIn("no Gradle wrapper here", result.stdout)

    def test_kotlin_build_gets_the_kotlin_apply_line_and_reads_the_version_catalog(self):
        catalog = ('[libraries]\nspring-boot-starter-data-jpa = { module = '
                   '"org.springframework.boot:spring-boot-starter-data-jpa" }\n'
                   'archunit = { module = "com.tngtech.archunit:archunit-junit5", version = "1.5.1" }\n')
        root = self.project(KOTLIN_BUILD, "build.gradle.kts", {"gradle/libs.versions.toml": catalog})
        self.assertEqual(self.run_script(root, "--observability").returncode, 0)
        self.assertTrue(self.read(root, "build.gradle.kts").endswith('\napply(from = "gradle/harness.gradle")\n'))
        script = self.read(root, "gradle/harness.gradle")
        self.assertNotIn("com.tngtech.archunit:archunit:", script)
        self.assertIn("datasource-micrometer-spring-boot", script)
        self.assertIn("Spring Boot 4.1.1 on Java 21", self.read(root, "AGENTS.md"))

    def test_a_boot3_version_catalog_keeps_boot3_mode_on_a_plain_rerun(self):
        build = KOTLIN_BUILD.replace('id("org.springframework.boot") version "4.1.1"', "alias(libs.plugins.spring.boot)")
        catalog = ('[versions]\nspring-boot = "3.5.6"\n\n[libraries]\nspring-boot-starter-data-jpa = { module = '
                   '"org.springframework.boot:spring-boot-starter-data-jpa" }\n'
                   'archunit = { module = "com.tngtech.archunit:archunit-junit5", version = "1.5.1" }\n\n[plugins]\n'
                   'spring-boot = { id = "org.springframework.boot", version.ref = "spring-boot" }\n')
        root = self.project(build, "build.gradle.kts", {"gradle/libs.versions.toml": catalog})
        self.assertEqual(self.run_script(root, "--boot3", "--modules").returncode, 0)
        script = self.read(root, "gradle/harness.gradle")
        result = self.run_script(root)
        self.assertIn("Spring Boot 3.5.6: Spring Modulith 1.4", result.stdout)
        self.assertEqual(script, self.read(root, "gradle/harness.gradle"))
        self.assertIn("spring-modulith-bom:1.4.14", script)
        self.assertNotIn("void jsonUsesJackson3()", self.read(root, "src/test/java/com/acme/orders/CodeRulesTests.java"))

    def test_templates_name_the_gradle_commands(self):
        root = self.project(GROOVY_BUILD)
        self.run_script(root, "--observability", *FULL)
        agents = self.read(root, "AGENTS.md")
        self.assertIn("Run `./gradlew build` (`gradlew.bat build` on Windows)", agents)
        self.assertIn("Run `./gradlew spotlessApply`", project_skill(root))
        self.assertNotIn("mvnw", agents)
        workflow = self.read(root, ".github/workflows/verify.yml")
        self.assertIn("cache: gradle", workflow)
        self.assertIn("- run: ./gradlew build", workflow)
        allowed = json.loads(self.read(root, ".claude/settings.json"))["permissions"]["allow"]
        self.assertEqual(allowed, ["Bash(./gradlew *)", "Bash(./gradlew.bat *)"])
        self.assertIn("./gradlew bootRun", self.read(root, "docs/observability.md"))
        self.assertIn("`build.gradle`", self.read(root, "REVIEW.md"))

    def test_a_rerun_changes_nothing(self):
        root = self.project(GROOVY_BUILD)
        self.run_script(root, *FULL)
        second = self.run_script(root)
        self.assertEqual(second.returncode, 0)
        self.assertNotRegex(second.stdout, r"(?m)^(added|patched|updated) ")
        self.assertEqual(self.read(root, "build.gradle").count("gradle/harness.gradle"), 1)

    def test_a_rerun_updates_the_script_nobody_edited_and_keeps_an_edited_one(self):
        root = self.project(GROOVY_BUILD)
        self.run_script(root)
        script = root / "gradle/harness.gradle"
        script.write_text(script.read_text(encoding="utf-8").replace("1.0.1", "1.0.0"), encoding="utf-8")
        self.assertIn("kept     gradle/harness.gradle (edited since", self.run_script(root).stdout)

        lock = json.loads(self.read(root, ".claude/harness.lock"))
        edited = script.read_text(encoding="utf-8").replace("\r\n", "\n")
        lock["gradle/harness.gradle"] = hashlib.sha256(edited.encode("utf-8")).hexdigest()
        (root / ".claude/harness.lock").write_text(json.dumps(lock), encoding="utf-8")
        self.assertIn("updated  gradle/harness.gradle", self.run_script(root).stdout)
        self.assertIn("jspecify:1.0.1", script.read_text(encoding="utf-8"))

    def test_the_compiler_reports_every_nullaway_error(self):
        root = self.project(GROOVY_BUILD)
        self.assertEqual(self.run_script(root, *FULL).returncode, 0)
        self.assertIn('"-Xmaxerrs", "100000"', self.read(root, "gradle/harness.gradle"))

    def test_error_prones_warnings_are_off_where_a_warning_fails_the_build(self):
        root = self.project(GROOVY_BUILD)
        self.assertEqual(self.run_script(root, *FULL).returncode, 0)
        script = self.read(root, "gradle/harness.gradle")
        self.assertIn('disableAllWarnings = providers.provider { options.compilerArgs.contains("-Werror") }', script)
        self.assertLess(script.index("disableAllWarnings"), script.index("options.errorprone {"),
                        "baseline.py's own setting goes inside the block and has to win")

    def test_marked_mode_is_kept_on_a_rerun_without_the_flag(self):
        root = self.project(GROOVY_BUILD)
        self.run_script(root, "--nullaway", "marked")
        self.run_script(root)
        script = self.read(root, "gradle/harness.gradle")
        self.assertIn('option("NullAway:OnlyNullMarked", "true")', script)
        self.assertNotIn("AnnotatedPackages", script)

    def test_a_team_that_adopts_some_parts_gets_no_new_formatter_unless_it_asks(self):
        root = self.project(GROOVY_BUILD)
        result = self.run_script(root, "--areas", "correctness")
        script = self.read(root, "gradle/harness.gradle")
        self.assertNotIn("SpotlessPlugin", script)
        self.assertNotIn("spotless {", script)
        self.assertIn("adds no formatter", script)
        self.assertNotIn("Code isn't formatted", project_skill(root))
        self.assertIn("Next: ./gradlew build", result.stdout)

        self.run_script(root)
        self.assertNotIn("SpotlessPlugin", self.read(root, "gradle/harness.gradle"))
        self.assertIn("Next: ./gradlew spotlessApply", self.run_script(root, "--formatter").stdout)
        self.assertNotIn("adds no formatter", self.read(root, "gradle/harness.gradle"))
        self.run_script(root)
        self.assertIn("SpotlessPlugin", self.read(root, "gradle/harness.gradle"))

    def test_spring_java_format_keeps_spotless_out(self):
        build = GROOVY_BUILD.replace("plugins {\n", "plugins {\n    id 'io.spring.javaformat' version '0.0.47'\n")
        root = self.project(build)
        result = self.run_script(root)
        self.assertNotIn("spotless", self.read(root, "gradle/harness.gradle").lower())
        self.assertIn("Run `./gradlew format`", project_skill(root))
        self.assertIn("Next: ./gradlew format", result.stdout)

    def test_parallel_tests_stop_when_a_gradle_task_sets_parallel_keys(self):
        build = GROOVY_BUILD + "\ntest {\n    systemProperty 'junit.jupiter.execution.parallel.enabled', 'true'\n}\n"
        root = self.project(build)
        result = self.run_script(root, "--parallel-tests")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("junit.jupiter.execution.parallel.enabled", result.stdout + result.stderr)

    def test_no_modules_and_no_observability_leave_their_dependencies_out(self):
        root = self.project(GROOVY_BUILD)
        self.run_script(root, "--no-modules", "--no-observability")
        script = self.read(root, "gradle/harness.gradle")
        self.assertNotIn("spring-modulith", script)
        self.assertNotIn("opentelemetry", script)

    def test_a_teams_own_observability_doc_adds_none_of_the_pack(self):
        # Only a doc the harness wrote, as its lock shows, means the pack is installed.
        for flags in ((), ("--no-observability",)):
            with self.subTest(flags=flags):
                root = self.project(GROOVY_BUILD, extra={"docs/observability.md": "# How we watch production\n\nDashboards live in Grafana.\n"})
                self.assertEqual(self.run_script(root, *flags).returncode, 0)
                self.assertNotIn("opentelemetry", self.read(root, "gradle/harness.gradle"))
                self.assertNotIn("observability/check_request.py", self.read(root, "AGENTS.md"))
                self.assertEqual("# How we watch production\n\nDashboards live in Grafana.\n", self.read(root, "docs/observability.md"))

    def test_logback_appender_follows_the_boot_plugin_version(self):
        root = self.project(GROOVY_BUILD.replace("version '4.1.1'", "version '4.2.0'"))
        self.run_script(root, "--observability")
        self.assertIn("opentelemetry-logback-appender-1.0:2.34.0-alpha", self.read(root, "gradle/harness.gradle"))

    def test_a_rerun_without_observability_keeps_the_installed_packs_dependencies(self):
        root = self.project(GROOVY_BUILD)
        self.run_script(root, "--observability")
        self.assertEqual(self.run_script(root, "--no-observability").returncode, 0)
        self.assertIn("opentelemetry-logback-appender", self.read(root, "gradle/harness.gradle"))

    def test_catalog_entries_the_build_does_not_use_count_as_absent(self):
        catalog = ('[plugins]\nspotless = { id = "com.diffplug.spotless", version = "8.11.0" }\n'
                   'errorprone = { id = "net.ltgt.errorprone", version = "5.2.0" }\n'
                   '[libraries]\narchunit = { module = "com.tngtech.archunit:archunit", version = "1.5.1" }\n')
        root = self.project(GROOVY_BUILD, extra={"gradle/libs.versions.toml": catalog})
        result = self.run_script(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        script = self.read(root, "gradle/harness.gradle")
        self.assertIn("SpotlessPlugin", script)
        self.assertIn("com.tngtech.archunit:archunit:", script)

    def test_catalog_aliases_the_build_applies_count_as_declared(self):
        catalog = ('[plugins]\nspring-javaformat = { id = "io.spring.javaformat", version = "0.0.47" }\n'
                   '[libraries]\narch-unit = { module = "com.tngtech.archunit:archunit", version = "1.5.1" }\n'
                   '[bundles]\nrules = ["arch-unit"]\n')
        build = (GROOVY_BUILD.replace("plugins {\n", "plugins {\n    alias(libs.plugins.spring.javaformat)\n")
                 .replace("dependencies {\n", "dependencies {\n    testImplementation libs.bundles.rules\n"))
        root = self.project(build, extra={"gradle/libs.versions.toml": catalog})
        result = self.run_script(root)
        script = self.read(root, "gradle/harness.gradle")
        self.assertNotIn("spotless", script.lower())
        self.assertNotIn("com.tngtech.archunit:archunit:", script)
        self.assertIn("Next: ./gradlew format", result.stdout)

    def test_a_java_17_toolchain_gets_the_script_without_error_prone(self):
        root = self.project(GROOVY_BUILD.replace("JavaLanguageVersion.of(25)", "JavaLanguageVersion.of(17)"))
        result = self.run_script(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("left NullAway out: the build targets Java 17", result.stdout)
        script = self.read(root, "gradle/harness.gradle")
        self.assertNotIn("errorprone", script.lower())
        self.assertNotIn("NullAway", script)
        self.assertIn("org.jspecify:jspecify", script)
        self.assertIn("spotless", script)
        self.assertNotIn("patched", self.run_script(root).stdout)

    def test_stops_on_a_multi_project_build(self):
        root = self.project(GROOVY_BUILD, extra={"settings.gradle": "rootProject.name = 'orders'\ninclude 'api'\n"})
        result = self.run_script(root)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("single-project Gradle builds", result.stderr)
        self.assertFalse((root / "gradle/harness.gradle").exists())

    def test_a_multi_project_build_without_an_application_class_gets_the_multi_project_error(self):
        root = self.project(GROOVY_BUILD, extra={"settings.gradle": "rootProject.name = 'orders'\ninclude 'api'\n"})
        (root / "src/main/java/com/acme/orders/OrdersApplication.java").unlink()
        result = self.run_script(root, "--base-package", "com.acme.orders")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("single-project Gradle builds", result.stderr)

    def test_without_an_application_class_base_package_needs_no_modules(self):
        root = self.project(GROOVY_BUILD)
        (root / "src/main/java/com/acme/orders/OrdersApplication.java").unlink()
        unnamed = self.run_script(root)
        self.assertNotEqual(unnamed.returncode, 0)
        self.assertIn("pass --base-package, with --no-modules if", unnamed.stderr)
        with_modules = self.run_script(root, "--base-package", "com.acme.orders", "--modules")
        self.assertNotEqual(with_modules.returncode, 0)
        self.assertIn("rerun with --no-modules", with_modules.stderr)
        self.assertFalse((root / "gradle/harness.gradle").exists())
        result = self.run_script(root, "--base-package", "com.acme.orders", "--guardrails", "--nullaway", "all")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((root / "src/test/java/com/acme/orders/ModuleBoundariesTests.java").exists())
        self.assertIn("com.acme.orders", self.read(root, "gradle/harness.gradle"))

    def test_a_build_applying_its_own_error_prone_keeps_it_and_gets_the_rest(self):
        build = GROOVY_BUILD.replace("plugins {\n", "plugins {\n    id 'net.ltgt.errorprone' version '5.2.0'\n")
        root = self.project(build)
        result = self.run_script(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("kept the build's own Error Prone", result.stdout)
        self.assertNotIn("ErrorPronePlugin", self.read(root, "gradle/harness.gradle"))
        self.assertTrue((root / "src/test/java/com/acme/orders/CodeRulesTests.java").exists())
        result = self.run_script(root, "--nullaway", "all")
        self.assertNotEqual(result.returncode, 0, "asked for the harness's NullAway beside the team's")
        self.assertIn("already applies Error Prone", result.stderr)

    def test_an_error_prone_plugin_the_build_does_not_apply_is_not_its_own(self):
        build = GROOVY_BUILD.replace("plugins {\n", "plugins {\n    id 'net.ltgt.errorprone' version '5.2.0' apply false\n")
        root = self.project(build)
        result = self.run_script(root, "--nullaway", "all")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ErrorPronePlugin", self.read(root, "gradle/harness.gradle"))

    def test_a_build_that_gains_its_own_error_prone_beside_the_harnesss_is_refused_on_a_rerun(self):
        root = self.project(GROOVY_BUILD)
        self.assertEqual(self.run_script(root, "--nullaway", "all").returncode, 0)
        script = self.read(root, "gradle/harness.gradle")
        build = (root / "build.gradle").read_text(encoding="utf-8").replace(
            "plugins {\n", "plugins {\n    id 'net.ltgt.errorprone' version '5.2.0'\n")
        (root / "build.gradle").write_text(build, encoding="utf-8")
        result = self.run_script(root)
        self.assertNotEqual(result.returncode, 0, "JSpecify and NullAway would leave the harness's script")
        self.assertIn("the last install put the harness's Error Prone", result.stderr)
        self.assertEqual(self.read(root, "gradle/harness.gradle"), script)

    def test_a_commented_out_plugin_does_not_stop_it(self):
        build = GROOVY_BUILD.replace("plugins {\n", "plugins {\n    // id 'net.ltgt.errorprone' version '5.2.0'\n")
        self.assertEqual(self.run_script(self.project(build)).returncode, 0)

    def test_keeps_the_builds_own_spotless_and_only_narrows_it_for_the_hook(self):
        build = GROOVY_BUILD.replace("plugins {\n", "plugins {\n    id 'com.diffplug.spotless' version '8.11.0'\n")
        root = self.project(build)
        self.assertEqual(self.run_script(root).returncode, 0)
        script = self.read(root, "gradle/harness.gradle")
        self.assertNotIn("SpotlessPlugin", script)
        self.assertNotIn("palantirJavaFormat", script)
        self.assertIn("target(harnessFiles.split", script)
        self.assertIn("Run `./gradlew spotlessApply`", project_skill(root))

    def test_stops_when_both_build_files_exist(self):
        root = self.project(GROOVY_BUILD, extra={"pom.xml": STANDARD})
        before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
        result = self.run_script(root)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(before, {path: path.read_bytes() for path in root.rglob("*") if path.is_file()})
        self.assertIn("both pom.xml and build.gradle", result.stderr)
        self.assertIn("src/test/java", result.stderr)
        self.assertIn("ArchUnit", result.stderr)
        self.assertIn("assess.py", result.stderr)
        self.assertNotIn("Remove", result.stderr)

    def test_keeps_a_workflow_that_already_runs_gradle(self):
        ci = "on: [pull_request]\njobs:\n  build:\n    steps:\n      - run: ./gradlew build\n"
        root = self.project(GROOVY_BUILD, extra={".github/workflows/ci.yml": ci})
        result = self.run_script(root)
        self.assertIn("kept     .github/workflows/ci.yml (already runs Gradle in CI)", result.stdout)
        self.assertFalse((root / ".github/workflows/verify.yml").exists())


if __name__ == "__main__":
    unittest.main()
