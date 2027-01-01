"""Regression tests for creating-springboot-projects/scripts/check_new_project.py.

Run from the repository root:
    python3 -m unittest discover -s tests/scripts -v
"""

import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[2] / "plugins/springboot-architecture/skills/creating-springboot-projects"
SCRIPT = SKILL / "scripts/check_new_project.py"


def pom(boot: str = "4.2.1", dependencies: str = "") -> str:
    return textwrap.dedent(f"""
        <project>
          <parent>
            <groupId>org.springframework.boot</groupId>
            <artifactId>spring-boot-starter-parent</artifactId>
            <version>{boot}</version>
          </parent>
          <dependencies>
            <dependency>
              <groupId>org.springframework.boot</groupId>
              <artifactId>spring-boot-starter-webmvc</artifactId>
            </dependency>
            <dependency>
              <groupId>com.tngtech.archunit</groupId>
              <artifactId>archunit</artifactId>
              <version>1.5.1</version>
              <scope>test</scope>
            </dependency>
            {dependencies}
          </dependencies>
        </project>
        """)


ARCH_TEST = """
    package com.acme.shop;
    import com.tngtech.archunit.core.importer.ClassFileImporter;
    class CodeRulesTests {}
    """


class CheckNewProjectTestCase(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.write("pom.xml", pom())
        self.write("src/test/java/com/acme/shop/CodeRulesTests.java", ARCH_TEST)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, relative: str, content: str):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(content), encoding="utf-8")

    def check(self):
        return subprocess.run([sys.executable, str(SCRIPT), str(self.root)], capture_output=True, text=True)

    def assertFails(self, text):
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(text, result.stdout)


class Checks(CheckNewProjectTestCase):

    def test_complete_project_passes(self):
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("CHECK PASSED", result.stdout)

    def test_previous_major_version_fails(self):
        self.write("pom.xml", pom(boot="3.5.7"))
        self.assertFails("not the previous major version")

    def test_older_boot4_line_is_a_warning(self):
        self.write("pom.xml", pom(boot="4.0.3"))
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("not on the current 4.2.x line", result.stdout)

    def test_missing_architecture_test_fails(self):
        (self.root / "src/test/java/com/acme/shop/CodeRulesTests.java").unlink()
        self.assertFails("No ArchUnit architecture test")

    def test_architecture_test_without_dependency_fails(self):
        self.write("pom.xml", pom().replace("com.tngtech.archunit", "org.example"))
        self.assertFails("no com.tngtech.archunit test dependency")

    def test_spring_modulith_in_the_application_brings_archunit(self):
        self.write("pom.xml", pom().replace("com.tngtech.archunit", "org.springframework.modulith").replace(
            "<artifactId>archunit</artifactId>\n      <version>1.5.1</version>\n      <scope>test</scope>",
            "<artifactId>spring-modulith-starter-core</artifactId>"))
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_test_scoped_archunit_beside_spring_modulith_fails(self):
        # Maven's nearest declaration wins: ArchUnit stays out of the jar and Spring Modulith fails at startup.
        self.write("pom.xml", pom(dependencies="""
            <dependency>
              <groupId>org.springframework.modulith</groupId>
              <artifactId>spring-modulith-starter-jpa</artifactId>
            </dependency>"""))
        self.assertFails("leaves ArchUnit out of the packaged jar")

    def test_only_a_direct_test_scoped_archunit_beside_spring_modulith_fails(self):
        # Maven mediates per artifact, and a transitive ArchUnit takes the widest scope, so these leave it in the jar.
        modulith = """
            <dependency>
              <groupId>org.springframework.modulith</groupId>
              <artifactId>spring-modulith-starter-jpa</artifactId>
            </dependency>"""
        junit5 = pom(dependencies=modulith).replace("<artifactId>archunit</artifactId>",
                                                   "<artifactId>archunit-junit5</artifactId>")
        in_a_profile = pom().replace("</dependencies>\n</project>", "</dependencies>\n  <profiles><profile><id>events</id>"
                                     "<dependencies>" + modulith + "</dependencies></profile></profiles>\n</project>")
        api_only = pom(dependencies=modulith.replace("spring-modulith-starter-jpa", "spring-modulith-api"))
        for name, text in (("archunit-junit5", junit5), ("Spring Modulith in a profile", in_a_profile),
                           ("spring-modulith-api", api_only)):
            with self.subTest(name):
                self.assertIn("<profile>" if "profile" in name else "<dependencies>", text)
                self.write("pom.xml", text)
                result = self.check()
                self.assertEqual(result.returncode, 0, result.stdout)
        # The harness adds test-scoped ArchUnit beside a starter that excludes it, and the checker takes its output.
        excluded = pom(dependencies=modulith.replace("</artifactId>", "</artifactId>\n              <exclusions><exclusion>"
                                                     "<groupId>com.tngtech.archunit</groupId><artifactId>archunit"
                                                     "</artifactId></exclusion></exclusions>", 1))
        self.assertIn("<exclusions>", excluded)
        self.write("pom.xml", excluded)
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        spaced = pom(dependencies=modulith).replace("<groupId>com.tngtech.archunit</groupId>",
                                                    "<groupId>\n  com.tngtech.archunit\n</groupId>")
        self.write("pom.xml", spaced)
        self.assertFails("leaves ArchUnit out of the packaged jar")

    def test_a_taikai_test_counts(self):
        self.write("pom.xml", pom().replace("com.tngtech.archunit", "com.enofex").replace(
            "<artifactId>archunit</artifactId>", "<artifactId>taikai</artifactId>"))
        (self.root / "src/test/java/com/acme/shop/CodeRulesTests.java").unlink()
        self.write("src/test/java/com/acme/shop/ArchUnitTests.java", """
            package com.acme.shop;
            import com.enofex.taikai.Taikai;
            class ArchUnitTests {}
            """)
        self.assertEqual(self.check().returncode, 0)

    def test_archunit_from_the_harness_gradle_script_counts_while_the_build_applies_it(self):
        (self.root / "pom.xml").unlink()
        self.write("gradle/harness.gradle", "dependencies { testImplementation 'com.tngtech.archunit:archunit:1.5.1' }\n")
        for name, build, apply in (("build.gradle", "plugins { id 'org.springframework.boot' version '4.2.1' }\n",
                                    'apply from: "gradle/harness.gradle"\n'),
                                   ("build.gradle.kts", 'plugins { id("org.springframework.boot") version "4.2.1" }\n',
                                    'apply(from = "gradle/harness.gradle")\n')):
            with self.subTest(name):
                for other in ("build.gradle", "build.gradle.kts"):
                    (self.root / other).unlink(missing_ok=True)
                self.write(name, build + apply)
                result = self.check()
                self.assertEqual(result.returncode, 0, result.stdout)
                self.write(name, build + "// " + apply)
                self.assertFails("no com.tngtech.archunit test dependency")

    def test_archunit_declared_in_the_version_catalog_counts(self):
        (self.root / "pom.xml").unlink()
        self.write("build.gradle", "plugins { id 'org.springframework.boot' version '4.2.1' }\n"
                                   "dependencies { testImplementation libs.archunit }\n")
        self.write("gradle/libs.versions.toml", '[libraries]\narchunit = "com.tngtech.archunit:archunit:1.5.1"\n')
        self.assertEqual(self.check().returncode, 0)

    def test_unresolved_placeholder_fails(self):
        self.write("src/main/java/com/acme/shop/Order.java", "package {{PACKAGE}};\nclass Order {}\n")
        self.assertFails("src/main/java/com/acme/shop/Order.java:1 {{PACKAGE}}")

    def test_go_template_syntax_is_not_a_placeholder(self):
        self.write("Taskfile.yml", "cmds:\n  - '{{if .X}}a{{else}}b{{end}}'\n")
        self.assertEqual(self.check().returncode, 0)

    def test_templates_in_a_project_skill_install_are_ignored(self):
        self.write(".claude/skills/creating-springboot-projects/assets/controller.java", "package {{PACKAGE}};\n")
        self.assertEqual(self.check().returncode, 0)

    def test_h2_is_a_warning(self):
        self.write("pom.xml", pom(dependencies="""
            <dependency><groupId>com.h2database</groupId><artifactId>h2</artifactId></dependency>"""))
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("H2 dependency found", result.stdout)

    def test_old_starter_name_fails_through_migration_scanner(self):
        self.write("pom.xml", pom().replace("spring-boot-starter-webmvc", "spring-boot-starter-web"))
        self.assertFails("Old starter: spring-boot-starter-web")

    def test_gradle_boot_version_is_read(self):
        (self.root / "pom.xml").unlink()
        self.write("build.gradle", """
            plugins { id 'org.springframework.boot' version '3.5.7' }
            dependencies { testImplementation 'com.tngtech.archunit:archunit:1.5.1' }
            """)
        self.assertFails("Spring Boot 3.5.7")

    def test_no_build_file_exits_2(self):
        (self.root / "pom.xml").unlink()
        self.assertEqual(self.check().returncode, 2)


class PlaceholderSet(unittest.TestCase):

    def test_checked_placeholders_match_the_templates(self):
        used = set()
        for path in (SKILL / "assets").iterdir():
            used.update(re.findall(r"\{\{([A-Za-z_]+)\}\}", path.read_text(encoding="utf-8")))
        checked = re.search(r"PLACEHOLDER_RE = re\.compile\(r\"\\\{\\\{\(([^)]*)\)", SCRIPT.read_text()).group(1)
        self.assertEqual(set(checked.split("|")), used)

    def test_the_harness_goes_in_before_the_code_and_its_hooks_after(self):
        """The modules were designed before add-module was there to read. The guard hook refuses a second edit to a
        module's package-info.java, so it waits until the modules have settled."""
        steps = re.split(r"^### Step \d+: ", (SKILL / "SKILL.md").read_text(encoding="utf-8"), flags=re.M)[1:]
        titles = [step.splitlines()[0] for step in steps]
        installs = [i for i, step in enumerate(steps) if re.search(r"apply_harness\.py\" /path", step)]
        self.assertEqual(len(installs), 2, titles)
        first, last = installs
        self.assertLess(first, titles.index("Apply the matching assets"))
        self.assertGreater(last, titles.index("Fill in architecture-specific pieces"))
        commands = [re.search(r"^python3 .*apply_harness\.py.*$", steps[i], re.M).group() for i in installs]
        self.assertEqual(["--guardrails" in command for command in commands], [False, True])
        guide = "../spring-boot-team-harness/assets/project-skills/add-module/SKILL.template.md"
        self.assertIn(guide, steps[titles.index("Fill in architecture-specific pieces")])
        self.assertTrue((SKILL / guide).is_file())

    def test_whoever_adds_the_event_registry_reads_that_it_keeps_completed_events(self):
        """The harness's BuildSetupTests warns about a new project without the setting."""
        for path in (SKILL / "SKILL.md", SKILL / "assets/pom-additions.xml"):
            self.assertIn("spring.modulith.events.completion-mode=delete", path.read_text(encoding="utf-8"), path.name)

    def test_the_templates_name_the_modulith_version_the_harness_installs(self):
        """2.1.0 stayed in both templates after Boot 4.2 and the harness had moved to 2.2."""
        properties = SKILL.parent / "spring-boot-team-harness/assets/pom/properties.xml"
        version = re.search(r"<spring-modulith.version>([^<]+)<", properties.read_text(encoding="utf-8")).group(1)
        for name in ("pom-additions.xml", "modularity-test.java"):
            text = (SKILL / "assets" / name).read_text(encoding="utf-8")
            named = re.findall(r"spring-modulith-bom</artifactId>\s*(?://\s*)?<version>([^<]+)<", text)
            self.assertEqual(named, [version], name)

    def test_whoever_adds_a_listener_reads_that_nothing_reruns_a_failed_event(self):
        """assess.py reports failed-events-never-retried, so what it asks for is said before the code is written."""
        skills = SKILL.parent
        for path in ("spring-boot-team-harness/assets/project-skills/add-module/SKILL.template.md",
                     "code-reviewer/references/architecture-patterns.md"):
            text = (skills / path).read_text(encoding="utf-8")
            for asked in ("FailedEventPublications", "spring.modulith.events.staleness", "one instance at a time"):
                self.assertIn(asked, text, path)
        self.assertIn('"Event publication in production"', (SKILL / "SKILL.md").read_text(encoding="utf-8").split("### Step 5")[1])


if __name__ == "__main__":
    unittest.main()
