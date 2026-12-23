"""Regression tests for springboot-migration/scripts/scan_migration_issues.py.

Run from the repository root:
    python3 -m unittest discover -s tests/scripts -v
"""

import contextlib
import importlib.util
import io
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPT = (Path(__file__).resolve().parents[2] / "plugins/springboot-architecture/skills"
          / "springboot-migration/scripts/scan_migration_issues.py")
spec = importlib.util.spec_from_file_location("scan_migration_issues", SCRIPT)
scanner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scanner)

BOOT4_PARENT = """
<parent>
  <groupId>org.springframework.boot</groupId>
  <artifactId>spring-boot-starter-parent</artifactId>
  <version>4.2.1</version>
</parent>
"""
MODULITH_DEP = """
<dependency>
  <groupId>org.springframework.modulith</groupId>
  <artifactId>spring-modulith-starter-jdbc</artifactId>
</dependency>
"""


def pom(dependencies: str, namespace: str = "") -> str:
    return f"<project{namespace}>{BOOT4_PARENT}<dependencies>{dependencies}</dependencies></project>\n"


class ScannerTestCase(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, relative: str, content: str):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(content), encoding="utf-8")

    def issues(self):
        with contextlib.redirect_stdout(io.StringIO()):
            result = scanner.MigrationScanner(str(self.root)).scan()
        return [issue.issue for issue in result.issues]

    def assertIssue(self, text):
        self.assertTrue(any(text in i for i in self.issues()), f"expected issue containing {text!r}")

    def assertNoIssue(self, text):
        found = [i for i in self.issues() if text in i]
        self.assertEqual(found, [], f"unexpected issue(s) containing {text!r}")


class MavenDependencyBoundaries(ScannerTestCase):

    def test_neighbouring_dependency_group_is_not_borrowed(self):
        self.write("pom.xml", pom("""
            <dependency>
            <groupId>org.example</groupId>
            <artifactId>utilities</artifactId>
            </dependency><dependency>
            <groupId>org.testcontainers</groupId>
            <artifactId>testcontainers-postgresql</artifactId>
            </dependency>"""))
        self.assertNoIssue("Old Testcontainers artifact")

    def test_old_testcontainers_artifact_is_reported_with_its_line(self):
        self.write("pom.xml", pom("""
            <dependency>
              <groupId>org.testcontainers</groupId>
              <artifactId>postgresql</artifactId>
            </dependency>"""))
        with contextlib.redirect_stdout(io.StringIO()):
            result = scanner.MigrationScanner(str(self.root)).scan()
        found = [i for i in result.issues if i.issue == "Old Testcontainers artifact: postgresql"]
        self.assertEqual(len(found), 1)
        line = (self.root / "pom.xml").read_text().splitlines()[found[0].line_number - 1]
        self.assertIn("<artifactId>postgresql</artifactId>", line)

    def test_exclusion_coordinates_are_ignored(self):
        self.write("pom.xml", pom("""
            <dependency>
              <groupId>com.example</groupId>
              <artifactId>client</artifactId>
              <exclusions>
                <exclusion>
                  <groupId>org.testcontainers</groupId>
                  <artifactId>junit-jupiter</artifactId>
                </exclusion>
              </exclusions>
            </dependency>"""))
        self.assertNoIssue("Old Testcontainers artifact")

    def test_namespace_prefixed_elements_are_parsed(self):
        self.write("pom.xml", f"""<pom:project xmlns:pom="http://maven.apache.org/POM/4.0.0">
            <pom:dependencies><pom:dependency>
              <pom:groupId>org.springframework.boot</pom:groupId>
              <pom:artifactId>spring-boot-starter-web</pom:artifactId>
            </pom:dependency></pom:dependencies></pom:project>""")
        self.assertIssue("Old starter: spring-boot-starter-web")

    def test_third_party_artifact_with_starter_name_is_ignored(self):
        self.write("pom.xml", pom("""
            <dependency>
              <groupId>com.thirdparty</groupId>
              <artifactId>spring-boot-starter-web</artifactId>
            </dependency>"""))
        self.assertNoIssue("Old starter")

    def test_commented_out_dependency_is_ignored(self):
        self.write("pom.xml", pom("""
            <!--
            <dependency>
              <groupId>org.springframework.retry</groupId>
              <artifactId>spring-retry</artifactId>
            </dependency>
            -->"""))
        self.assertNoIssue("spring-retry")


class ModulithSchemaDetection(ScannerTestCase):

    def setUp(self):
        super().setUp()
        self.write("pom.xml", pom(MODULITH_DEP))
        self.write("src/main/resources/db/migration/V1__init.sql", "SELECT 1;\n")

    def test_unrelated_yaml_jdbc_schema_is_ignored(self):
        self.write("src/main/resources/application.yml", """
            custom:
              jdbc:
                schema: unrelated
            """)
        self.assertNoIssue("schema")

    def test_nested_yaml_schema_is_detected(self):
        self.write("src/main/resources/application.yml", """
            spring:
              modulith:
                events:
                  jdbc:
                    schema-initialization:
                      enabled: false
                    schema: evts   # dedicated schema
            """)
        self.assertIssue("'evts' schema")

    def test_dotted_yaml_key_is_detected(self):
        self.write("src/main/resources/application.yaml", """
            spring.modulith.events:
              jdbc.schema: "evts"
            """)
        self.assertIssue("'evts' schema")

    def test_schema_initialization_property_is_not_a_schema(self):
        self.write("src/main/resources/application.properties",
                   "spring.modulith.events.jdbc.schema-initialization.enabled=true\n")
        self.assertNoIssue("schema")

    def test_commented_create_schema_does_not_count(self):
        self.write("src/main/resources/application.properties", "spring.modulith.events.jdbc.schema=events\n")
        self.write("src/main/resources/db/migration/V2__schema.sql", """
            -- CREATE SCHEMA events;
            /* CREATE SCHEMA IF NOT EXISTS events; */
            SELECT '-- not a comment';
            """)
        self.assertIssue("'events' schema")

    def test_real_create_schema_after_string_with_dashes_counts(self):
        self.write("src/main/resources/application.properties", "spring.modulith.events.jdbc.schema=events\n")
        self.write("src/main/resources/db/migration/V2__schema.sql", """
            SELECT 'it''s -- fine';
            CREATE SCHEMA IF NOT EXISTS events;
            """)
        self.assertNoIssue("'events' schema")


class HelperFunctions(unittest.TestCase):

    def test_strip_sql_comments_keeps_quoted_text(self):
        sql = "SELECT '/* keep */ -- keep' AS x; -- drop\n/* drop */ SELECT 1;"
        self.assertEqual(scanner._strip_sql_comments(sql), "SELECT '/* keep */ -- keep' AS x; \n  SELECT 1;")

    def test_yaml_values_resets_paths_between_documents(self):
        values = scanner._yaml_values("a:\n  b: 1\n---\nb: 2\n")
        self.assertEqual(values, {"a.b": "1", "b": "2"})


class ProjectScope(ScannerTestCase):

    REST_CLIENT_USE = """
        class RateClient {
            private final RestClient client = RestClient.create();
        }
        """

    def test_project_level_skill_install_is_not_scanned(self):
        self.write("pom.xml", pom(""))
        self.write(".claude/skills/creating-springboot-projects/assets/http-client.java",
                   "class Example { WebClient client; }\n")
        self.write("target/generated-sources/Gen.java", "class Gen { WebClient client; }\n")
        self.assertNoIssue("WebClient used")

    def test_missing_restclient_starter_is_critical(self):
        self.write("pom.xml", pom(""))
        self.write("src/main/java/demo/RateClient.java", self.REST_CLIENT_USE)
        with contextlib.redirect_stdout(io.StringIO()):
            result = scanner.MigrationScanner(str(self.root)).scan()
        found = [(i.severity, i.file_path, i.line_number)
                 for i in result.issues if "spring-boot-starter-restclient" in i.issue]
        self.assertEqual(found, [("CRITICAL", str(Path("src/main/java/demo/RateClient.java")), 3)])

    def test_clients_named_in_tests_or_strings_need_no_starter(self):
        self.write("pom.xml", pom(""))
        self.write("src/test/java/demo/CodeRulesTests.java", self.REST_CLIENT_USE)
        self.write("src/main/java/demo/Rules.java", """
            class Rules {
                // A WebClient built here has no timeout
                String reason = "build it from WebClient.Builder or RestClient.Builder";
            }
            """)
        self.assertNoIssue("RestClient used")
        self.assertNoIssue("WebClient used")

    def test_client_names_in_string_literals_are_not_usage(self):
        self.write("pom.xml", pom(""))
        self.write("src/test/java/demo/CodeRulesTests.java", """
            class CodeRulesTests {
                String why = "use RestClient.Builder or WebClient.Builder";
                boolean client = owner.equals("org.springframework.web.client.RestClient");
            }
            """)
        self.assertNoIssue("RestClient used")
        self.assertNoIssue("WebClient used")


class Jackson2Imports(ScannerTestCase):

    def test_databind_import_is_critical(self):
        self.write("pom.xml", pom(""))
        self.write("src/main/java/demo/Audit.java", """
            import com.fasterxml.jackson.databind.ObjectMapper;

            class Audit { ObjectMapper json = new ObjectMapper(); }
            """)
        with contextlib.redirect_stdout(io.StringIO()):
            result = scanner.MigrationScanner(str(self.root)).scan()
        severities = [i.severity for i in result.issues if "com.fasterxml.jackson.databind" in i.issue]
        self.assertEqual(severities, ["CRITICAL"])

    def test_core_import_is_reported(self):
        self.write("pom.xml", pom(""))
        self.write("src/main/java/demo/Audit.java",
                   "import com.fasterxml.jackson.core.JsonProcessingException;\nclass Audit {}\n")
        self.assertIssue("com.fasterxml.jackson.core")

    def test_annotation_import_is_not_reported(self):
        self.write("pom.xml", pom(""))
        self.write("src/main/java/demo/View.java",
                   "import com.fasterxml.jackson.annotation.JsonProperty;\nrecord View(@JsonProperty(\"n\") String n) {}\n")
        self.assertNoIssue("com.fasterxml.jackson")


class BootLine(ScannerTestCase):

    def test_older_boot4_line_is_reported(self):
        self.write("pom.xml", pom("").replace("4.2.1", "4.0.0"))
        self.assertIssue("not on the current 4.2.x line")

    def test_current_line_is_not_reported(self):
        self.write("pom.xml", pom(""))
        self.assertNoIssue("not on the current")


class AmqpStarter(ScannerTestCase):
    STARTER = """<dependency>
        <groupId>org.springframework.boot</groupId>
        <artifactId>spring-boot-starter-amqp</artifactId>
        </dependency>"""

    def severities(self):
        with contextlib.redirect_stdout(io.StringIO()):
            result = scanner.MigrationScanner(str(self.root)).scan()
        return [issue.severity for issue in result.issues if "AMQP 1.0 from Boot 4.2" in issue.issue]

    def listener(self):
        self.write("src/main/java/demo/Orders.java",
                   "import org.springframework.amqp.rabbit.annotation.RabbitListener;\nclass Orders {}\n")

    def test_rabbit_app_on_the_renamed_starter_is_critical(self):
        self.write("pom.xml", pom(self.STARTER))
        self.listener()
        self.assertEqual(self.severities(), ["CRITICAL"])

    def test_gradle_test_starter_is_reported_too(self):
        self.write("build.gradle", "plugins { id 'org.springframework.boot' version '4.2.1' }\n"
                                   "dependencies {\n"
                                   "  implementation 'org.springframework.boot:spring-boot-starter-amqp'\n"
                                   "  testImplementation 'org.springframework.boot:spring-boot-starter-amqp-test'\n}\n")
        self.listener()
        self.assertEqual(self.severities(), ["CRITICAL", "CRITICAL"])

    def test_app_before_4_2_is_only_warned(self):
        for version in ("3.5.7", "4.1.4"):
            with self.subTest(version):
                self.write("pom.xml", pom(self.STARTER).replace("4.2.1", version))
                self.listener()
                self.assertEqual(self.severities(), ["WARNING"])

    def test_amqp_1_0_app_and_migrated_app_are_not_reported(self):
        self.write("pom.xml", pom(self.STARTER))
        self.assertEqual(self.severities(), [])
        self.write("pom.xml", pom(self.STARTER.replace("-amqp", "-rabbitmq")))
        self.listener()
        self.assertEqual(self.severities(), [])


class CheckMode(ScannerTestCase):

    def run_check(self):
        return subprocess.run([sys.executable, str(SCRIPT), str(self.root), "--check"],
                              capture_output=True, encoding="utf-8")

    def test_check_fails_on_critical_issue(self):
        self.write("pom.xml", pom(""))
        self.write("src/main/java/demo/RateClient.java", ProjectScope.REST_CLIENT_USE)
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("CHECK FAILED", result.stdout)

    def test_the_report_puts_mechanical_renames_before_what_needs_a_test(self):
        self.write("pom.xml", pom(""))
        self.write("src/main/java/demo/Audit.java", """
            import com.fasterxml.jackson.databind.ObjectMapper;

            class Audit { ObjectMapper json = new ObjectMapper(); }
            """)
        self.write("src/main/java/demo/RateClient.java", ProjectScope.REST_CLIENT_USE)
        out = self.run_check().stdout
        mechanical, behaviour = out.index("## MECHANICAL RENAMES"), out.index("## NEEDS A TEST")
        self.assertLess(mechanical, out.index("spring-boot-starter-restclient not found"))
        self.assertLess(mechanical, behaviour)
        self.assertGreater(out.index("Jackson 2"), behaviour)
        self.assertIn("First to fix: ", out)
        self.assertIn("spring-boot-starter-restclient not found", out.split("First to fix: ", 1)[1].splitlines()[0])
        self.assertIn("--check", out.split("Recheck: ", 1)[1].splitlines()[0])

    def test_an_empty_folder_is_an_incomplete_check(self):
        result = self.run_check()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("CHECK INCOMPLETE: no pom.xml, build.gradle or build.gradle.kts here", result.stdout)

    def test_a_broken_included_gradle_project_fails_the_check_in_both_dsls(self):
        old = "org.testcontainers:postgresql:1.20.0"
        for settings, root_build, app_build in (
                ("settings.gradle", "plugins { id 'org.springframework.boot' version '4.2.1' apply false }\n",
                 f"dependencies {{ testImplementation '{old}' }}\n"),
                ("settings.gradle.kts", 'plugins { id("org.springframework.boot") version "4.2.1" apply false }\n',
                 f'dependencies {{ testImplementation("{old}") }}\n')):
            with self.subTest(settings):
                for stale in ("settings.gradle", "settings.gradle.kts", "build.gradle", "build.gradle.kts",
                              "app/build.gradle", "app/build.gradle.kts"):
                    (self.root / stale).unlink(missing_ok=True)
                kts = settings.endswith(".kts")
                self.write(settings, 'include(":app")\n' if kts else "include 'app'\n")
                self.write("build.gradle.kts" if kts else "build.gradle", root_build)
                self.write("app/build.gradle.kts" if kts else "app/build.gradle", app_build)
                result = self.run_check()
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("app/build.gradle", result.stdout.split("Builds scanned:", 1)[1].splitlines()[0])

    def test_a_computed_gradle_include_is_an_incomplete_check(self):
        self.write("settings.gradle", "file('modules').eachDir { include it.name }\n")
        self.write("build.gradle", "plugins { id 'org.springframework.boot' version '4.2.1' }\n")
        result = self.run_check()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("an include with a computed project name", result.stdout)

    def test_one_computed_name_among_literal_ones_is_an_incomplete_check(self):
        self.write("settings.gradle.kts", 'val service = "app"\ninclude("lib", service)\n')
        self.write("build.gradle.kts", 'plugins { id("org.springframework.boot") version "4.2.1" }\n')
        self.write("lib/build.gradle.kts", "")
        self.write("app/build.gradle.kts", 'dependencies { testImplementation("org.testcontainers:postgresql:1.20.0") }\n')
        result = self.run_check()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("an include with a computed project name", result.stdout)

    def test_a_nested_build_the_settings_do_not_include_is_not_scanned(self):
        self.write("settings.gradle", "rootProject.name = 'shop'\n")
        self.write("build.gradle", "plugins { id 'org.springframework.boot' version '4.2.1' }\n")
        self.write("examples/demo/build.gradle", "dependencies { testImplementation 'org.testcontainers:postgresql:1.20.0' }\n")
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("Builds scanned: build.gradle\n", result.stdout)

    def test_check_passes_without_critical_issues(self):
        self.write("pom.xml", pom("""
            <dependency>
              <groupId>org.springframework.boot</groupId>
              <artifactId>spring-boot-starter-restclient</artifactId>
            </dependency>
            """))
        self.write("src/main/java/demo/RateClient.java", ProjectScope.REST_CLIENT_USE)
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stdout)


if __name__ == "__main__":
    unittest.main()
