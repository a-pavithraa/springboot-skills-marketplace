"""Regression tests for spring-boot-team-harness/scripts/baseline.py.

Run from the repository root:
    python3 -m unittest discover -s tests/scripts -v
"""

import contextlib
import importlib.util
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import temp_folders  # removes the folders mkdtemp makes, at exit

SCRIPT = Path(__file__).resolve().parents[2] / (
    "plugins/springboot-architecture/skills/spring-boot-team-harness/scripts/baseline.py")
spec = importlib.util.spec_from_file_location("baseline", SCRIPT)
baseline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(baseline)


DRY_RUN = "-Djunit.platform.execution.dryRun.enabled=true"


class NullAwayOnlyTests(unittest.TestCase):
    """Error Prone's other checks are switched off for the block and the build file is put back byte for byte."""

    def project(self) -> Path:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return Path(folder.name)

    def test_maven_disables_the_other_checks_then_restores_the_pom(self):
        project = self.project()
        pom = b"<arg>-Xplugin:ErrorProne -Xep:NullAway:ERROR</arg>\r\n"
        (project / "pom.xml").write_bytes(pom)
        with self.assertRaises(RuntimeError), baseline.nullaway_only(project):
            self.assertIn("-Xplugin:ErrorProne -XepDisableAllChecks -Xep:NullAway:ERROR",
                          (project / "pom.xml").read_text())
            raise RuntimeError
        self.assertEqual(pom, (project / "pom.xml").read_bytes())

    def test_the_first_compile_keeps_the_checks_that_fail_the_build(self):
        project = self.project()
        (project / "pom.xml").write_text("<arg>-Xplugin:ErrorProne -Xep:NullAway:ERROR</arg>")
        with baseline.nullaway_only(project, errors_too=True):
            self.assertIn("-Xplugin:ErrorProne -XepDisableAllWarnings -Xep", (project / "pom.xml").read_text())
        (project / "pom.xml").unlink()
        (project / "build.gradle").write_text("")
        (project / "gradle").mkdir()
        (project / "gradle/harness.gradle").write_text("options.errorprone {\n}\n")
        with baseline.nullaway_only(project, errors_too=True):
            self.assertIn("disableAllWarnings = true\n", (project / "gradle/harness.gradle").read_text())

    def test_gradle_disables_the_other_checks_inside_the_harness_block(self):
        project = self.project()
        (project / "build.gradle").write_text("plugins { id 'java' }\n")
        (project / "gradle").mkdir()
        script = 'options.errorprone {\n    check("NullAway", ERROR)\n}\noptions.errorprone.enabled = false\n'
        (project / "gradle/harness.gradle").write_text(script)
        with baseline.nullaway_only(project):
            self.assertIn("options.errorprone {\n        disableAllChecks = true\n",
                          (project / "gradle/harness.gradle").read_text())
        self.assertEqual(script, (project / "gradle/harness.gradle").read_text())

    def test_a_build_file_it_does_not_recognise_is_left_alone(self):
        project = self.project()
        (project / "pom.xml").write_text("<project/>\n")
        with baseline.nullaway_only(project):
            self.assertEqual("<project/>\n", (project / "pom.xml").read_text())


class NullChecksTests(unittest.TestCase):

    def test_a_gradle_builds_own_nullaway_is_what_the_record_compares(self):
        # With none, every run takes null errors for an adoption and marks them, a new one too.
        root = Path(tempfile.mkdtemp())
        (root / "build.gradle").write_text(
            "plugins { id 'net.ltgt.errorprone' version '5.2.0' }\n"
            "tasks.withType(JavaCompile).configureEach {\n"
            "    options.errorprone { check('NullAway', CheckSeverity.ERROR); option('NullAway:OnlyNullMarked', 'true') }\n"
            "}\n", encoding="utf-8")
        self.assertNotEqual("", baseline.null_checks(root))


class FailingFilesTests(unittest.TestCase):

    def test_reads_nullaway_errors_with_windows_and_posix_paths(self):
        output = textwrap.dedent("""\
            [ERROR] COMPILATION ERROR :
            [ERROR] /D:/pills/app/src/main/java/com/acme/Users.java:[22,44] [NullAway] passing @Nullable parameter
            [ERROR] /D:/pills/app/src/main/java/com/acme/Users.java:[32,9] [NullAway] returning @Nullable expression
            [ERROR] /home/ci/app/src/main/java/com/acme/Orders.java:[7,5] [NullAway] dereferenced expression
            [ERROR] /home/ci/app/src/main/java/com/acme/Other.java:[3,1] cannot find symbol
            """)
        self.assertEqual(baseline.failing_files(output),
                         {Path("D:/pills/app/src/main/java/com/acme/Users.java"),
                          Path("/home/ci/app/src/main/java/com/acme/Orders.java")})
        self.assertEqual(baseline.first_errors(output)[Path("D:/pills/app/src/main/java/com/acme/Users.java")],
                         "22: passing @Nullable parameter")


class MarkTests(unittest.TestCase):

    def test_annotates_the_top_level_type_after_its_other_annotations(self):
        source = textwrap.dedent("""\
            package com.acme;

            import org.springframework.stereotype.Service;

            /** Users. */
            @Service
            public class Users {
                static class Nested {}
            }
            """)
        marked = baseline.mark(source)
        self.assertIn("@Service\n@org.jspecify.annotations.NullUnmarked\npublic class Users {", marked)
        self.assertEqual(marked.count("NullUnmarked"), 1)

    def test_handles_records_and_modifiers(self):
        marked = baseline.mark("package a;\n\npublic sealed interface Shape permits Circle {}\n")
        self.assertIn("@org.jspecify.annotations.NullUnmarked\npublic sealed interface Shape", marked)
        marked = baseline.mark("package a;\n\nrecord Point(int x) {}\n")
        self.assertIn("@org.jspecify.annotations.NullUnmarked\nrecord Point", marked)

    def test_keeps_windows_line_endings(self):
        marked = baseline.mark("package a;\r\n\r\nclass A {}\r\n")
        self.assertEqual(marked, "package a;\r\n\r\n@org.jspecify.annotations.NullUnmarked\r\nclass A {}\r\n")

    def test_leaves_a_class_that_is_already_marked(self):
        self.assertIsNone(baseline.mark("package a;\n\n@NullUnmarked\nclass A {}\n"))
        self.assertIsNone(baseline.mark("package a;\n\n@org.jspecify.annotations.NullUnmarked\nclass A {}\n"))

    def test_a_marked_method_does_not_count_as_a_marked_class(self):
        marked = baseline.mark("package a;\n\nclass A {\n    @NullUnmarked\n    void f() {}\n}\n")
        self.assertIn("@org.jspecify.annotations.NullUnmarked\nclass A {", marked)


SOURCE = textwrap.dedent("""\
    package a;

    /** Users { not a block } */
    @Service
    public class Users {
        private String name = "a{b";
        static { init(); }

        @SuppressWarnings({"unchecked"})
        public Users(String n) {
            this.n = n;
        }

        @GetMapping("/x")
        public <T> List<T> find(@RequestParam(required = false) String q) throws IOException {
            if (q == null) {
                list.forEach(v -> {
                    v.length();
                });
            }
            Runnable r = new Runnable() {
                @Override
                public void run() {
                    q.length();
                }
            };
            return null;
        }

        record Point(int x) {
            Point {
                check(x);
            }
        }

        enum Kind {
            A(1) { int f() { return 1; } },
            B(2);
            Kind(int v) {}
        }
    }
    """)


class MarkErrorsTests(unittest.TestCase):

    def members(self) -> dict[str, tuple[int, int]]:
        return {member.name: (member.first_line, member.last_line)
                for member in baseline.members(baseline.java_code(SOURCE))}

    def test_finds_methods_and_constructors_but_not_statements_lambdas_initializers_or_enum_constants(self):
        self.assertEqual({"Users": (10, 12), "find": (14, 28), "run": (22, 25), "Point": (31, 33), "Kind": (39, 39)},
                         self.members())

    def test_marks_the_innermost_method_of_each_error_and_leaves_the_rest_of_the_class_checked(self):
        # Line 18 is inside a lambda in find, line 24 inside an anonymous class's run, line 11 in the constructor.
        marks = baseline.mark_errors(SOURCE, [18, 24, 11, 27])
        self.assertEqual(["Users", "find", "run"], marks.names)
        self.assertIn('@SuppressWarnings({"unchecked"})\n    @org.jspecify.annotations.NullUnmarked\n    public Users(',
                      marks.source)
        self.assertIn("    @org.jspecify.annotations.NullUnmarked\n    @GetMapping", marks.source)
        self.assertIn("        @org.jspecify.annotations.NullUnmarked\n            @Override", marks.source)
        self.assertEqual(3, marks.source.count("NullUnmarked"))
        self.assertEqual([10, 14, 22], marks.inserted)
        self.assertNotIn("NullUnmarked\npublic class", marks.source)

    def test_marks_a_compact_constructor(self):
        self.assertEqual(["Point"], baseline.mark_errors(SOURCE, [32]).names)

    def test_an_error_outside_a_method_marks_the_class(self):
        marks = baseline.mark_errors(SOURCE, [18, 6])
        self.assertEqual(["class"], marks.names)
        self.assertIn("@Service\n@org.jspecify.annotations.NullUnmarked\npublic class Users {", marks.source)
        self.assertEqual(1, marks.source.count("NullUnmarked"))
        self.assertEqual([5], marks.inserted)

    def test_an_error_left_in_a_marked_method_marks_the_class_and_then_nothing_is_left(self):
        once = baseline.mark_errors(SOURCE, [18]).source
        twice = baseline.mark_errors(once, [19])
        self.assertEqual(["class"], twice.names)
        self.assertIsNone(baseline.mark_errors(twice.source, [19]))

    def test_keeps_windows_line_endings(self):
        source = "package a;\r\n\r\nclass A {\r\n    void f() {\r\n        g();\r\n    }\r\n}\r\n"
        self.assertEqual("package a;\r\n\r\nclass A {\r\n    @org.jspecify.annotations.NullUnmarked\r\n"
                         "    void f() {\r\n        g();\r\n    }\r\n}\r\n", baseline.mark_errors(source, [5]).source)

    def test_a_method_sharing_its_line_gets_the_mark_before_it_on_that_line(self):
        marks = baseline.mark_errors("package a;\n\nclass A {\n    int x; void f() {\n        g();\n    }\n}\n", [5])
        self.assertIn("int x; @org.jspecify.annotations.NullUnmarked void f() {", marks.source)
        self.assertEqual([], marks.inserted)


def write_report(project: Path, name: str, rules: list[str], folder: str = "target/surefire-reports", call: str = ""):
    cases = "".join(f'<testcase classname="com.acme.{name}" name="{rule.removeprefix("~")}{call}">'
                    f'{"<skipped/>" if rule.startswith("~") else ""}</testcase>' for rule in rules)
    report = project / folder / f"TEST-com.acme.{name}.xml"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(f"<testsuite>{cases}</testsuite>", encoding="utf-8")


class RulesThatRanTests(unittest.TestCase):

    def setUp(self):
        self.project = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.project, True)
        tests = self.project / "src/test/java/com/acme"
        tests.mkdir(parents=True)
        (tests / "CodeRulesTests.java").write_text(
            "class CodeRulesTests {\n    @Test\n    void one() {}\n\n    @Test\n    @Disabled(\"later\")\n    void two() {}\n\n"
            "    // @Test void old() {}\n    void helper() {}\n}\n", encoding="utf-8")
        (tests / "DesignRulesTests.java").write_text("class DesignRulesTests { @Test public void three() {} }\n")

    def checked(self, before=None) -> tuple[set[str], str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ran = baseline.checked(self.project, ["CodeRulesTests", "DesignRulesTests", "UnusedCodeTests"], before or {}, "")
        return ran, out.getvalue()

    def test_the_rules_come_from_the_reports_of_either_build_tool(self):
        for folder, call in (("target/surefire-reports", ""), ("build/test-results/test", "()"), ("out/reports", "")):
            with self.subTest(folder=folder):
                write_report(self.project, "CodeRulesTests", ["one", "~two"], folder, call)
                write_report(self.project, "DesignRulesTests", ["three"], folder, call)
                ran, printed = self.checked()
                self.assertEqual({"CodeRulesTests.one", "DesignRulesTests.three"}, ran)
                self.assertEqual("Not checked (skipped in the test run): CodeRulesTests.two\n", printed)
                shutil.rmtree(self.project / folder)

    def test_a_test_run_keeps_what_the_build_tool_says_about_it(self):
        # Under -q neither tool says which test provider it chose or that it skipped the tests, so a run of no test
        # left an empty log.
        done = subprocess.CompletedProcess([], 0, "", "")
        for build_file in ("pom.xml", "build.gradle"):
            (self.project / build_file).write_text("")
            with self.subTest(build_file=build_file), mock.patch.object(baseline.subprocess, "run", return_value=done) as run:
                for step, quiet in (("rules", False), ("modules", False), ("compile", True)):
                    baseline.build(self.project, *baseline.steps(self.project)[step])
                    self.assertEqual(quiet, "-q" in run.call_args.args[0], step)
            (self.project / build_file).unlink()
        message = baseline.failure(self.project, "CodeRulesTests didn't run",
                                   "[INFO] Using auto detected provider org.apache.maven.surefire.junit4.JUnit4Provider\n")
        self.assertIn("junit-platform-runner", message)

    def test_a_class_that_did_not_run_stops_and_is_named(self):
        write_report(self.project, "CodeRulesTests", ["one", "two"])
        with self.assertRaisesRegex(SystemExit, r"1 of 3 rules didn't run \(DesignRulesTests\.three\), so nothing shows what"):
            self.checked()

    def test_a_report_from_before_the_run_proves_nothing(self):
        write_report(self.project, "CodeRulesTests", ["one", "two"])
        write_report(self.project, "DesignRulesTests", ["three"])
        before = baseline.test_reports(self.project)
        with self.assertRaisesRegex(SystemExit, "CodeRulesTests and DesignRulesTests didn't run, so nothing shows what they"):
            self.checked(before)
        os.utime(self.project / "target/surefire-reports/TEST-com.acme.DesignRulesTests.xml", ns=(1, 1))
        with self.assertRaisesRegex(SystemExit, r"2 of 3 rules didn't run \(CodeRulesTests\.one, CodeRulesTests\.two\)"):
            self.checked(before)

    def test_a_broken_report_and_another_modules_prove_nothing(self):
        write_report(self.project, "CodeRulesTests", ["one", "two"])
        (self.project / "other").mkdir()
        (self.project / "other/pom.xml").write_text("<project/>")
        write_report(self.project, "DesignRulesTests", ["three"], "other/target/surefire-reports")
        broken = self.project / "target/surefire-reports/TEST-com.acme.DesignRulesTests.xml"
        broken.write_text('<testsuite><testcase classname="com.acme.DesignRulesTests" name="three"/>')
        with self.assertRaisesRegex(SystemExit, "1 of 3 rules didn't run"):
            self.checked()

    def test_a_rule_counts_however_its_method_is_declared(self):
        tests = self.project / "src/test/java/com/acme"
        (tests / "UnusedCodeTests.java").write_text(
            "class UnusedCodeTests {\n    @org.junit.jupiter.api.Test\n    final void a() {}\n    @Test protected void b() {}\n"
            "    @Test @Tag(\"x (y)\") void c(@TempDir Path dir) {}\n    @TestFactory void no() {}\n}\n", encoding="utf-8")
        self.assertEqual({f"UnusedCodeTests.{rule}" for rule in "abc"}, baseline.declared_rules(self.project, ["UnusedCodeTests"]))
        write_report(self.project, "UnusedCodeTests", ["a", "b", "c"], call="(Path)")
        self.assertEqual({f"UnusedCodeTests.{rule}" for rule in "abc"}, baseline.rules_run(self.project, {})[0])

    def test_a_report_that_disappears_is_no_report(self):
        write_report(self.project, "CodeRulesTests", ["one"])
        stat = Path.stat

        def gone(path, **options):
            if path.name.startswith("TEST-"):
                raise FileNotFoundError(path)
            return stat(path, **options)
        with mock.patch.object(Path, "stat", gone):
            self.assertEqual({}, baseline.test_reports(self.project))


class AdoptionTests(unittest.TestCase):
    """main() on a project whose build is a stand-in that behaves like the rule tests: a rule fails while it finds
    something its record doesn't hold, and a recording run writes a record, also an empty one, for a rule without."""

    A, B, ADDED = "CodeRulesTests.a", "DesignRulesTests.b", "CodeRulesTests.added"
    H2, KEYS = "BuildSetupTests.testsRunOnTheProductionDatabase", "ConfigurationKeysTests.keys"
    SCHEMA, LOCK = "BuildSetupTests.schemaComesFromMigrations", "CodeRulesTests.springTestsHoldTheContextLock"
    MODULES = baseline.BOUNDARY_RULE

    def setUp(self):
        self.project = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.project, True)
        (self.project / "pom.xml").write_text("<project></project>\n")
        self.rules = [self.A, self.B, self.H2, self.KEYS, self.SCHEMA, self.LOCK, self.MODULES]
        self.found: dict[str, list[str]] = {}
        self.calls: list[tuple[str, ...]] = []
        self.compile = [(0, "")]
        self.stops_at = ""
        self.left_out: set[str] = set()
        self.own_build = (0, "")

    def record(self, rule: str) -> Path:
        return (self.project / baseline.MODULITH_STORE if rule == self.MODULES
                else self.project / baseline.HARNESS_STORE / f"{rule}.txt" if rule.split(".")[0] + ".java" in baseline.BUILD_TESTS
                else self.project / baseline.ARCHUNIT_STORE / rule)

    def build(self, _: Path, *args: str) -> tuple[int, str]:
        self.calls.append(args)
        if args[0] != "test":
            return self.compile.pop(0) if len(self.compile) > 1 else self.compile[0]
        if DRY_RUN in args:
            for name in {rule.split(".")[0] for rule in self.rules} - self.left_out if self.own_build[0] == 0 else ():
                write_report(self.project, name, ["~" + rule.split(".")[1] for rule in self.rules if rule.startswith(name + ".")])
            return self.own_build
        names = next(arg for arg in args if arg.startswith("-Dtest=")).removeprefix("-Dtest=").split(",")
        recording = {"-Dharness.store.record=true", "-Dmodulith.store.record=true"} & set(args)
        levels, output = baseline.choices(self.project), ""
        for name in names:
            rules = [rule for rule in self.rules if rule.startswith(name + ".")]
            for rule in rules:
                record, violations = self.record(rule), self.found.get(rule, [])
                if recording and not record.exists() and rule != self.LOCK and levels.get(rule, "new-only") == "new-only":
                    record.parent.mkdir(parents=True, exist_ok=True)
                    record.write_text("".join(line + "\n" for line in violations))
                    if record.parent.name == "archunit_store":
                        with (record.parent / "stored.rules").open("a", encoding="utf-8", newline="") as index:
                            index.write(f"classes\\ should\\ behave,\\ because\\ {rule}\\ says\\:\\ so={rule}\n")
                held = record.read_text().splitlines() if record.exists() and levels.get(rule) != "error" else []
                new = [line for line in violations if line not in held] if levels.get(rule) != "warn" else []
                if new:
                    output += f"[ERROR]   {rule}:12 violated\n" + "".join(f"Class <{line}> is wrong\n" for line in new)
            if name == self.stops_at:
                return 1, "java.lang.OutOfMemoryError: Java heap space"
            if rules:
                write_report(self.project, name, [rule.split(".")[1] for rule in rules])
        return (1 if output else 0), output

    def baseline(self, *options: str) -> tuple[bool, str]:
        tests = self.project / "src/test/java/com/acme"
        tests.mkdir(parents=True, exist_ok=True)
        for name in {rule.split(".")[0] for rule in self.rules}:
            methods = "".join(f"    @Test\n    void {rule.split('.')[1]}() {{\n        rule.because(\"{rule} says: so\");\n    }}\n"
                              for rule in self.rules if rule.startswith(name + "."))
            (tests / f"{name}.java").write_text(f"class {name} {{ RuleChoices choices;\n{methods}}}\n")
        self.calls.clear()
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.object(baseline, "build", self.build), \
                mock.patch.object(sys, "argv", ["baseline.py", str(self.project), *options]), contextlib.redirect_stdout(out):
            try:
                baseline.main()
                stopped = ""
            except SystemExit as stop:
                stopped = str(stop.code)
        out.flush()
        return not stopped, out.buffer.getvalue().decode("utf-8").replace("\r\n", "\n") + stopped

    def test_a_build_that_leaves_the_rules_out_stops_and_keeps_the_records(self):
        self.found = {self.A: ["Old"]}
        self.left_out = {"CodeRulesTests", "BuildSetupTests"}
        passed, printed = self.baseline()
        self.assertFalse(passed)
        self.assertIn("./mvnw verify doesn't run BuildSetupTests, CodeRulesTests", printed)
        self.assertIn("<include>**/CodeRulesTests.java</include>", printed)
        self.assertNotIn("Next: ", printed)
        self.assertEqual("Old\n", self.record(self.A).read_text())
        self.left_out = set()
        self.assertTrue(self.baseline()[0])

    def test_error_prones_errors_dont_hide_that_the_build_leaves_the_rules_out(self):
        bug = f"[ERROR] {self.project / 'src/main/java/A.java'}:[11,9] [BoxedPrimitiveEquality] Comparison using reference equality\n"
        self.compile = [(1, bug), (0, "")]
        self.left_out = {"CodeRulesTests"}
        passed, printed = self.baseline()
        self.assertIn("Not recorded (fix these before the build compiles): Error Prone", printed)
        self.assertFalse(passed)
        self.assertIn("./mvnw verify doesn't run CodeRulesTests", printed)

    def test_a_build_that_fails_with_the_harness_in_it_stops(self):
        self.own_build = (1, "error: warnings found and -Werror specified")
        passed, printed = self.baseline()
        self.assertFalse(passed)
        self.assertIn("the project's own build fails with the harness in it", printed)
        self.assertIn("-XepDisableAllWarnings", printed)

    def test_the_assessment_leaves_that_check_out(self):
        self.left_out = {"CodeRulesTests"}
        self.assertTrue(self.baseline("--keep-partial")[0])
        self.assertFalse(any(DRY_RUN in call for call in self.calls))

    def kept(self) -> dict[str, bytes]:
        """What the team commits: the records and the choices."""
        resources = self.project / "src/test/resources"
        return {path.relative_to(resources).as_posix(): path.read_bytes() for path in resources.rglob("*") if path.is_file()}

    def chosen(self) -> str:
        choices = self.project / baseline.RULE_CHOICES
        return "".join(line + "\n" for line in choices.read_text(encoding="utf-8").splitlines()
                       if not line.startswith("#")) if choices.exists() else ""

    def test_rules_record_one_at_a_time_and_still_see_whether_the_tests_run_in_parallel(self):
        self.assertTrue(self.baseline()[0])
        rules = next(call for call in self.calls if any("CodeRulesTests" in arg for arg in call))
        self.assertIn("-Djunit.jupiter.execution.parallel.mode.classes.default=same_thread", rules, "the records share an index")
        self.assertIn("-Djunit.jupiter.execution.parallel.mode.default=same_thread", rules)
        self.assertFalse(any("parallel.enabled" in arg for arg in rules), "the lock rules read it")

    def test_a_rerun_takes_no_new_violation_and_changes_nothing(self):
        self.found = {self.A: ["Old"], self.MODULES: ["cycle|a,b"]}
        self.assertTrue(self.baseline()[0])
        before = self.kept()
        self.rules.append(self.ADDED)
        for rule in (self.A, self.B, self.KEYS, self.MODULES):
            with self.subTest(rule=rule):
                self.found = {self.A: ["Old"], self.MODULES: ["cycle|a,b"], self.ADDED: ["Field"]}
                self.found[rule] = [*self.found.get(rule, []), "New"]
                done, printed = self.baseline()
                self.assertFalse(done)
                self.assertIn(rule, printed)
                self.assertEqual(before, self.kept(), "the rule an update added isn't recorded either")

    def test_an_update_records_the_rule_it_adds(self):
        self.found = {self.A: ["Old"]}
        self.baseline()
        self.rules.append(self.ADDED)
        self.found[self.ADDED] = ["Field"]
        done, printed = self.baseline()
        self.assertTrue(done, printed)
        self.assertEqual("Field\n", self.record(self.ADDED).read_text())

    def test_the_trade_offs_a_first_adoption_finds_are_put_to_the_team(self):
        self.found = {self.H2: ["pom.xml|h2|test-database"], self.SCHEMA: ["src/test/resources/a.yml|ddl|schema-from-hibernate"]}
        tests = self.project / "src/test/java/com/acme"
        tests.mkdir(parents=True)
        (tests / "LogLeakCheck.java").write_text("class LogLeakCheck { RuleChoices c; }\n")
        choices = self.project / baseline.RULE_CHOICES
        choices.parent.mkdir(parents=True)
        choices.write_text(f"{self.H2}=error we moved to Postgres", encoding="utf-8")
        done, printed = self.baseline()
        self.assertTrue(done, printed)
        self.assertEqual(f"{self.H2}=error we moved to Postgres\n{self.SCHEMA}=warn\nLogLeakCheck.email-address=warn\n",
                         self.chosen(), "the team's own line stays")
        self.assertIn("To decide with the team", printed)
        self.assertIn(f"  {self.SCHEMA}\n  LogLeakCheck.email-address\n", printed)
        self.assertIn("Log leaks aren't checked yet", printed)
        kept = self.kept()
        done, printed = self.baseline()
        self.assertTrue(done)
        self.assertEqual(kept, self.kept(), "a second run writes no question")
        self.assertIn(f"  {self.SCHEMA}\n  LogLeakCheck.email-address\n", printed, "nobody answered these yet")
        choices.write_text(choices.read_text(encoding="utf-8").replace("=warn", "=warn we accept it"), encoding="utf-8")
        self.assertNotIn("To decide with the team", self.baseline()[1])

    def test_a_choices_file_saved_in_another_encoding_gets_its_lines_added(self):
        self.found = {self.H2: ["pom.xml|h2|test-database"]}
        choices = self.project / baseline.RULE_CHOICES
        choices.parent.mkdir(parents=True)
        line = "CodeRulesTests.a=warn caf\u00e9 rules".encode("cp1252")
        choices.write_bytes(line + b"\r\n")
        done, printed = self.baseline()
        self.assertTrue(done, printed)
        self.assertEqual(line + f"\r\n{self.H2}=warn\r\n".encode(), choices.read_bytes())

    def test_an_installation_from_before_the_questions_keeps_its_levels(self):
        self.found = {self.H2: ["pom.xml|h2|test-database"]}
        self.record(self.H2).parent.mkdir(parents=True)
        self.record(self.H2).write_text("pom.xml|h2|test-database\n")
        done, printed = self.baseline()
        self.assertTrue(done, printed)
        self.assertEqual("", self.chosen())
        self.assertIn(f"warn: {self.H2}\n", printed)

    def test_a_schema_hibernate_changes_in_production_is_no_trade_off(self):
        self.found = {self.SCHEMA: ["src/main/resources/a.yml|ddl|schema-from-hibernate"]}
        self.assertTrue(self.baseline()[0])
        self.assertEqual("", self.chosen())

    def test_a_first_adoption_that_stops_halfway_keeps_nothing_and_starts_over(self):
        self.found = {self.A: ["Old"], self.H2: ["pom.xml|h2|test-database"]}
        for self.stops_at in ("BuildSetupTests", "ModuleBoundariesTests"):
            with self.subTest(self.stops_at):
                self.assertFalse(self.baseline()[0])
                self.assertEqual({}, self.kept())
        self.stops_at = "ModuleBoundariesTests"
        self.baseline("--keep-partial")
        self.assertEqual("Old\n", self.record(self.A).read_text(), "the assessment reports what a failed run found")
        shutil.rmtree(self.project / "src/test/resources")
        self.stops_at = ""
        self.found[self.A].append("Since")
        done, printed = self.baseline()
        self.assertTrue(done, printed)
        self.assertEqual("Old\nSince\n", self.record(self.A).read_text())
        self.assertEqual(f"{self.H2}=warn\n", self.chosen())

    def test_adopt_accepts_what_is_there_today_on_purpose(self):
        self.found = {self.A: ["Old"], self.MODULES: ["cycle|a,b"]}
        self.baseline()
        self.found = {self.A: ["Old", "New"], self.MODULES: ["cycle|a,c"]}
        before = self.kept()
        self.stops_at = "ModuleBoundariesTests"
        self.assertFalse(self.baseline("--adopt")[0])
        self.assertEqual(before, self.kept())
        self.stops_at = ""
        done, printed = self.baseline("--adopt")
        self.assertTrue(done, printed)
        self.assertEqual("Old\nNew\n", self.record(self.A).read_text())
        self.assertEqual("cycle|a,c\n", self.record(self.MODULES).read_text())

    def test_the_teams_own_archunit_record_is_neither_an_adoption_nor_forgotten(self):
        own = {"stored.rules": b"#\nservices\\ should\\ be\\ small,\\ because\\ we\\ say\\ so=0f\n", "0f": b"Class <Big> is big\n"}
        store = self.project / baseline.ARCHUNIT_STORE
        store.mkdir(parents=True)
        for name, content in own.items():
            (store / name).write_bytes(content)
        self.found = {self.A: ["Old"], self.H2: ["pom.xml|h2|test-database"]}
        self.stops_at = "ModuleBoundariesTests"
        self.assertFalse(self.baseline()[0])
        self.assertEqual({f"archunit_store/{name}": content for name, content in own.items()}, self.kept())
        self.stops_at = ""
        self.assertTrue(self.baseline()[0])
        self.assertEqual(f"{self.H2}=warn\n", self.chosen())
        self.found[self.A].append("New")
        done, printed = self.baseline("--adopt")
        self.assertTrue(done, printed)
        self.assertEqual("Old\nNew\n", self.record(self.A).read_text())
        self.assertEqual(own["0f"], (store / "0f").read_bytes())
        index = (store / "stored.rules").read_bytes()
        self.assertTrue(index.startswith(own["stored.rules"]))
        self.assertEqual(1, index.count(b"=CodeRulesTests.a\n"))

    def test_every_reason_of_a_rule_names_it(self):
        sources = [SCRIPT.parents[1] / "assets/tests" / name for name in baseline.RULE_TESTS]
        written = sum(len(re.findall(r'\.because\(\s*"', source.read_text(encoding="utf-8"))) for source in sources)
        names = baseline.rule_names(sources)
        self.assertEqual(written, len(names))
        self.assertEqual(2, sum(rule == "controllersDontStartTransactions" for _, rule, _ in names))
        # A project's formatter indents its copy its own way: Google Java Format by two, Spring Java Format with tabs.
        for step in ("  ", "\t"):
            with self.subTest(step=step):
                copies = []
                for source in sources:
                    copies.append(self.project / source.name)
                    copies[-1].write_text(re.sub(r"(?m)^(?: {4})+", lambda indent: step * (len(indent[0]) // 4),
                                                 source.read_text(encoding="utf-8")), encoding="utf-8")
                self.assertEqual(names, baseline.rule_names(copies))

    def test_a_rerun_marks_no_new_code_null_unmarked(self):
        pom = "<project><nullaway.version>0.14.3</nullaway.version><arg>-XepOpt:NullAway:AnnotatedPackages=com.acme</arg></project>\n"
        (self.project / "pom.xml").write_text(pom)
        source = self.project / "src/main/java/com/acme/Shop.java"
        source.parent.mkdir(parents=True)
        source.write_text("package com.acme;\n\nclass Shop {\n    String f() {\n        return null;\n    }\n\n"
                          "    String g() {\n        return null;\n    }\n}\n")
        error = f"[ERROR] {source}:[%d,9] [NullAway] returning @Nullable expression\n"
        self.compile = [(1, error % 5), (0, "")]
        done, printed = self.baseline()
        self.assertTrue(done, printed)
        marked = source.read_text()
        self.assertEqual(1, marked.count("NullUnmarked"))
        (self.project / "pom.xml").write_text(pom.replace("</nullaway.version>", "</nullaway.version>\n\n  "))
        self.compile = [(1, error % 10), (0, "")]
        done, printed = self.baseline()
        self.assertFalse(done, "moving the build file's lines changes nothing NullAway checks")
        self.assertIn("NullAway rejects code that is new since", printed)
        self.assertIn("Shop.java:10: returning @Nullable expression", printed)
        self.assertEqual(marked, source.read_text())
        for later in (pom.replace("0.14.3", "0.15.0"), pom.replace("com.acme<", "com<")):
            (self.project / "pom.xml").write_text(later)  # it finds more in the same code, so that is taken once
            source.write_text(marked)
            self.compile = [(1, error % 10), (0, "")]
            self.assertTrue(self.baseline()[0])
            self.assertEqual(2, source.read_text().count("NullUnmarked"))


class MainTests(unittest.TestCase):

    def run_main(self, spotless_code: int, reports: dict[str, list[str]] | None = None) -> tuple[list[tuple[str, ...]], str]:
        """main()'s builds and output. A build that runs a test class of reports writes its report, "~" before a rule
        that was skipped."""
        calls: list[tuple[str, ...]] = []

        def maven(project, *args):
            calls.append(args)
            for name, rules in (reports or {}).items():
                if DRY_RUN in args or any(name in arg for arg in args):
                    write_report(project, name, rules)
            if args[0] == "spotless:apply":
                return spotless_code, "[ERROR] spotless: bad formatter config"
            return 0, ""

        project = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, project, True)
        (project / "pom.xml").write_text("<project><artifactId>spotless-maven-plugin</artifactId></project>\n")
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")  # main() calls reconfigure, which StringIO lacks
        with mock.patch.object(baseline, "build", maven), \
                mock.patch.object(sys, "argv", ["baseline.py", str(project)]), contextlib.redirect_stdout(out):
            try:
                baseline.main()
            finally:
                out.flush()
        return calls, out.buffer.getvalue().decode("utf-8")

    def marking_run(self, *compiles: str, extra: tuple[str, ...] = ()) -> tuple[Path, str]:
        """baseline.py on a project with one class, its compiles printing the given outputs in turn."""
        project = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, project, True)
        path = project / "src/main/java/a/A.java"
        path.parent.mkdir(parents=True)
        path.write_text("package a;\n\nclass A {\n    String s = null;\n\n    String f() {\n        return null;\n"
                        "    }\n\n    int g() {\n        return 1;\n    }\n}\n", encoding="utf-8")
        os.utime(path, (1, 1))
        rounds = [output.format(path=path) for output in compiles]

        def maven(_, *args):
            if args[0] == "compile":
                output = rounds.pop(0)
                return (1 if output else 0), output
            return 0, ""

        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.object(baseline, "build", maven), mock.patch.object(baseline.Path, "resolve", lambda _: project), \
                mock.patch.object(sys, "argv", ["baseline.py", ".", *extra]), contextlib.redirect_stdout(out):
            baseline.main()
        out.flush()
        return path, out.buffer.getvalue().decode("utf-8")

    def test_error_prones_other_errors_are_listed_to_fix_and_dont_stop_the_adoption(self):
        bug = "[ERROR] {path}:[11,9] [BoxedPrimitiveEquality] Comparison using reference equality\n"
        listed = ("Not recorded (fix these before the build compiles): Error Prone\n"
                  "src/main/java/a/A.java:11: error: [BoxedPrimitiveEquality] Comparison using reference equality\n")
        for compiles in ((bug * 2, ""), (bug + "[ERROR] {path}:[7,16] [NullAway] returning @Nullable expression\n", "")):
            started = time.time()
            path, printed = self.marking_run(*compiles)
            self.assertIn(listed, printed.replace("\r\n", "\n"))
            self.assertGreater(path.stat().st_mtime, started - 1, "Maven would reuse the classes, and the errors stay hidden")
            self.assertEqual(1, printed.count("error: ["))
            self.assertIn("Next: ", printed)
        self.assertNotIn("Error Prone", self.marking_run("")[1])

    def test_marks_only_the_failing_method(self):
        path, printed = self.marking_run("[ERROR] {path}:[7,16] [NullAway] returning @Nullable expression\n", "")
        source = path.read_text(encoding="utf-8")
        self.assertIn("    @org.jspecify.annotations.NullUnmarked\n    String f() {", source)
        self.assertEqual(1, source.count("NullUnmarked"))
        self.assertIn("NullAway: marked @NullUnmarked in 1 files: 0 whole classes, 1 methods or constructors\n"
                      "  src/main/java/a/A.java: f\n", printed.replace("\r\n", "\n"))
        self.assertIn("NullAway: first error per file\n  src/main/java/a/A.java:7: returning @Nullable expression",
                      printed.replace("\r\n", "\n"))

    def test_an_error_outside_a_method_marks_the_class_on_the_next_round(self):
        path, printed = self.marking_run("[ERROR] {path}:[7,16] [NullAway] returning @Nullable expression\n",
                                         "[ERROR] {path}:[4,16] [NullAway] assigning @Nullable expression\n", "")
        self.assertIn("@org.jspecify.annotations.NullUnmarked\nclass A {", path.read_text(encoding="utf-8"))
        self.assertIn("in 1 files: 1 whole classes, 0 methods or constructors\n  src/main/java/a/A.java (class)\n",
                      printed.replace("\r\n", "\n"))

    def test_a_dry_run_names_the_methods_it_would_mark_and_changes_nothing(self):
        path, printed = self.marking_run("[ERROR] {path}:[7,16] [NullAway] returning @Nullable expression\n",
                                         extra=("--dry-run",))
        self.assertNotIn("NullUnmarked", path.read_text(encoding="utf-8"))
        self.assertIn("would mark @NullUnmarked in 1 files: 0 whole classes, 1 methods or constructors\n"
                      "  src/main/java/a/A.java: f\n", printed.replace("\r\n", "\n"))

    def rules_failing_with(self, output: str) -> tuple[int, str]:
        """baseline.py's exit code and output when its rule-test run fails with the given output."""
        def maven(_, *args):
            return (1, output) if any("CodeRulesTests" in arg for arg in args) else (0, "")

        project = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, project, True)
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.object(baseline, "build", maven), mock.patch.object(sys, "argv", ["baseline.py", project]), \
                mock.patch.object(baseline, "NEVER_RECORDED", frozenset({"springTestsHoldTheContextLock"})), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            try:
                baseline.main()
                code = 0
            except SystemExit as stopped:
                code = 1 if stopped.code else 0
        out.flush()
        return code, out.buffer.getvalue().decode("utf-8")

    def test_the_lock_rules_and_the_setting_they_read_are_never_recorded(self):
        self.assertEqual(baseline.NEVER_RECORDED, {"springTestsHoldTheContextLock", "testsThatChangeGlobalStateHoldItsLock",
                                                   "parallelSettingsLiveInOneFile"})

    def test_records_the_build_rules_and_names_each_that_found_something(self):
        project = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, project, ignore_errors=True)
        tests = project / "src/test/java/com/acme"
        store = project / baseline.HARNESS_STORE
        for folder in (tests, store):
            folder.mkdir(parents=True)
        (tests / "BuildSetupTests.java").write_text("class BuildSetupTests { RuleChoices choices; @Test void a() {} }\n")
        # The team edited this one before the record existed, so the installer left it: it can only fail.
        (tests / "ConfigurationKeysTests.java").write_text("class ConfigurationKeysTests { @Test void old() {} }\n")
        (store / "BuildSetupTests.testsRunOnTheProductionDatabase.txt").write_text("pom.xml|h2|test-database\n")
        (store / "BuildSetupTests.testsRunTheMigrations.txt").write_text("")
        index = project / baseline.ARCHUNIT_STORE / "stored.rules"
        index.parent.mkdir()
        index.write_bytes(b"#\r\n#Mon Dec 28 10:00:00 UTC 2026\r\nclasses\\ should\\ log=1f\r\n")
        warnings = project / "target/harness-warnings"
        warnings.mkdir(parents=True)
        (warnings / "CodeRulesTests.reaches.txt").write_text("CodeRulesTests.reaches: 2 to decide on. Fix them\n  one\n  two\n")
        (warnings / "CodeRulesTests.accepted.txt").write_text("CodeRulesTests.accepted: 1 accepted: a reason\n")
        with mock.patch.object(baseline.Path, "resolve", lambda self: project):
            calls, printed = self.run_main(0, reports={"BuildSetupTests": ["a"]})
        rules = next(call for call in calls if any("CodeRulesTests" in arg for arg in call))
        self.assertIn("-Dtest=CodeRulesTests,DesignRulesTests,UnusedCodeTests,BuildSetupTests", rules)
        self.assertIn("-Dharness.store.record=true", rules)
        self.assertIn("Build and configuration: 1 problems are recorded in src/test/resources/harness_store\n"
                      "  BuildSetupTests.testsRunOnTheProductionDatabase: 1\n", printed.replace("\r\n", "\n"))
        self.assertNotIn("testsRunTheMigrations", printed)
        self.assertIn("Only reported: CodeRulesTests.reaches: 2 to decide on, listed in "
                      "target/harness-warnings/CodeRulesTests.reaches.txt\n", printed.replace("\r\n", "\n"))
        self.assertNotIn("accepted", printed)
        self.assertEqual("BuildSetupTests.a\n", (project / "target" / baseline.RULES_RAN).read_text())
        self.assertNotIn(b"\r", index.read_bytes(), "on Windows ArchUnit writes CRLF, which an .editorconfig check refuses")
        # The records and the reports of the run before are still there, and prove nothing.
        with mock.patch.object(baseline.Path, "resolve", lambda self: project), \
                self.assertRaisesRegex(SystemExit, "BuildSetupTests didn't run, so nothing shows what they would find"):
            self.run_main(0)
        self.assertFalse((project / "target" / baseline.RULES_RAN).exists())
        (project / "build.gradle").write_text("")
        self.assertIn("*.BuildSetupTests", baseline.steps(project)["rules"])

    def test_a_run_that_stops_leaves_no_list_of_checked_rules(self):
        project = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, project, True)
        listed = project / "target" / baseline.RULES_RAN
        for failing in ("compile", "spotless:apply"):
            listed.parent.mkdir(exist_ok=True)
            listed.write_text("CodeRulesTests.one\n")
            (project / "pom.xml").write_text("<project><artifactId>spotless-maven-plugin</artifactId></project>\n")
            with self.subTest(failing), mock.patch.object(sys, "argv", ["baseline.py", str(project)]), \
                    mock.patch.object(baseline, "build", lambda _, *args: (int(args[0] == failing), "")), \
                    contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")), self.assertRaises(SystemExit):
                baseline.main()
            self.assertFalse(listed.exists())

    def test_a_failure_only_in_never_recorded_rules_records_the_rest(self):
        for output in ("[ERROR]   CodeRulesTests.springTestsHoldTheContextLock:812 Architecture Violation [Priority: "
                       "MEDIUM] - Rule 'classes that are Spring tests should hold the lock' was violated (1 times):",
                       "CodeRulesTests > springTestsHoldTheContextLock() FAILED"):
            code, printed = self.rules_failing_with(output)
            self.assertEqual(0, code, printed)
            self.assertIn("Not recorded (fix these): CodeRulesTests.springTestsHoldTheContextLock", printed)
            self.assertIn("ArchUnit: recorded today's violations", printed)

    def test_each_never_recorded_violation_is_printed_once_for_the_assessment(self):
        violation = "Class <com.acme.shop.orders.UnlockedTests> holds no spring-context lock in (UnlockedTests.java:0)"
        output = ("[ERROR] CodeRulesTests.springTestsHoldTheContextLock -- Time elapsed: 0.1 s <<< FAILURE!\n"
                  "java.lang.AssertionError: Architecture Violation [Priority: MEDIUM] - Rule 'x' was violated "
                  f"(1 times):\n{violation}\n\tat com.tngtech.archunit.lang.ArchRule$Assertions.assertNoViolation\n"
                  "[ERROR] Failures: \n"
                  "[ERROR]   CodeRulesTests.springTestsHoldTheContextLock:812 Architecture Violation [Priority: MEDIUM] - "
                  f"Rule 'x' was violated (1 times):\n{violation}\n")
        code, printed = self.rules_failing_with(output)
        self.assertEqual(0, code)
        shown = violation.removesuffix(" in (UnlockedTests.java:0)")
        self.assertEqual(1, printed.replace("\r\n", "\n").count(f"  CodeRulesTests.springTestsHoldTheContextLock: {shown}\n"))

    def test_a_failure_in_a_recorded_rule_still_stops(self):
        code, _ = self.rules_failing_with(
            "[ERROR]   CodeRulesTests.springTestsHoldTheContextLock:812 Architecture Violation\n"
            "[ERROR]   CodeRulesTests.timeComesFromAClock:420 Architecture Violation")
        self.assertEqual(1, code)
        code, _ = self.rules_failing_with("[ERROR] COMPILATION ERROR")
        self.assertEqual(1, code)

    def test_a_rule_the_team_set_to_error_is_left_to_fix_and_the_rest_is_recorded(self):
        project = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, project, ignore_errors=True)
        write = lambda text: (project / baseline.RULE_CHOICES).write_text(text, encoding="utf-8")
        (project / baseline.RULE_CHOICES).parent.mkdir(parents=True)
        failed = "[ERROR]   CodeRulesTests.timeComesFromAClock:420 Architecture Violation"
        with mock.patch.object(baseline.Path, "resolve", lambda self: project):
            write("CodeRulesTests.timeComesFromAClock=error we use Clock\r\n")
            code, printed = self.rules_failing_with(failed)
            self.assertEqual(0, code, printed)
            self.assertIn("Not recorded (fix these): CodeRulesTests.timeComesFromAClock", printed)
            write("\ufeffCodeRulesTests.timeComesFromAClock=error\n")
            self.assertEqual(0, self.rules_failing_with(failed)[0], "a byte order mark, as PowerShell writes")
            write("# CodeRulesTests.timeComesFromAClock=error\nCodeRulesTests.timeComesFromAClock=new-only\n")
            self.assertEqual(1, self.rules_failing_with(failed)[0])

            boundary = project / "src/test/java/com/acme/ModuleBoundariesTests.java"
            boundary.parent.mkdir(parents=True)
            boundary.write_text("class ModuleBoundariesTests {}\n")
            write("ModuleBoundariesTests.modulesRespectTheirBoundaries=warn\n")
            calls, printed = self.run_main(0)
        self.assertFalse(any("-Dtest=ModuleBoundariesTests" in call for call in calls), "at warn there is nothing to record")
        self.assertIn("ModuleBoundariesTests.modulesRespectTheirBoundaries is set to warn", printed)
        mistake = "[ERROR]   CodeRulesTests.a:1 IllegalState harness-rules.properties, line 3: write <rule>=<level> <reason>"
        self.assertIn("Fix the line of harness-rules.properties", baseline.failure(project, "the rule tests failed.", mistake))

    def test_a_clean_run_formats_and_prints_the_next_step(self):
        calls, printed = self.run_main(0)
        self.assertEqual(calls[-1], ("spotless:apply",))
        self.assertIn("Next: ./mvnw verify", printed)

    def test_records_module_violations_only_when_the_project_has_the_boundary_test(self):
        calls, printed = self.run_main(0)
        self.assertNotIn("-Dmodulith.store.record=true", [arg for call in calls for arg in call])
        self.assertIn("Module boundaries: not checked", printed)

        project = Path(tempfile.mkdtemp())
        test = project / "src/test/java/com/acme/ModuleBoundariesTests.java"
        test.parent.mkdir(parents=True)
        test.write_text("class ModuleBoundariesTests {}\n")
        (project / "src/test/resources").mkdir(parents=True)
        (project / baseline.MODULITH_STORE).write_text("cycle|a,b\ndependency|c|a\n")
        with mock.patch.object(baseline.Path, "resolve", lambda self: project):
            calls, printed = self.run_main(0)
            self.assertIn("recorded 2 module-boundary violations", printed)
            # A ModuleBoundariesTests from before a rerun added nothing rewrites the record whenever it is asked to.
            modules = ("test", "-Dtest=ModuleBoundariesTests", "-Dsurefire.failIfNoSpecifiedTests=false")
            self.assertIn((*modules, *baseline.SKIP_FORMAT_CHECK), calls)
            (project / baseline.MODULITH_STORE).unlink()
            calls, _ = self.run_main(0)
            self.assertIn((*modules, *baseline.SKIP_FORMAT_CHECK, "-Dmodulith.store.record=true"), calls)

    def test_recording_steps_skip_the_format_check_and_the_final_step_formats(self):
        project = Path(tempfile.mkdtemp())
        (project / "pom.xml").write_text("<project><artifactId>spotless-maven-plugin</artifactId></project>\n")
        with mock.patch.object(baseline.Path, "resolve", lambda self: project):
            calls, _ = self.run_main(0)
        *recording, formatting = calls
        for call in recording:
            self.assertIn("-Dspotless.check.skip=true", call)
        self.assertEqual(("spotless:apply",), formatting)

    def test_formats_with_spring_java_format_when_the_pom_uses_it(self):
        project = Path(tempfile.mkdtemp())
        (project / "pom.xml").write_text("<project><build><plugins><plugin>"
                                         "<artifactId>spring-javaformat-maven-plugin</artifactId>"
                                         "</plugin></plugins></build></project>\n")
        with mock.patch.object(baseline.Path, "resolve", lambda self: project):
            calls, _ = self.run_main(0)
        self.assertEqual(calls[-1], ("spring-javaformat:apply",))

    def test_formats_with_formatter_maven_plugin_when_the_pom_uses_it(self):
        project = Path(tempfile.mkdtemp())
        (project / "pom.xml").write_text("<project><build><plugins><plugin>"
                                         "<artifactId>formatter-maven-plugin</artifactId>"
                                         "</plugin></plugins></build></project>\n")
        with mock.patch.object(baseline.Path, "resolve", lambda self: project):
            calls, _ = self.run_main(0)
        self.assertEqual(calls[-1], ("formatter:format",))

    def test_a_formatting_failure_stops_with_the_formatter_output(self):
        log = Path(tempfile.mkdtemp()) / "build.log"
        self.addCleanup(shutil.rmtree, log.parent, True)
        with self.assertRaises(SystemExit) as stopped, mock.patch.dict(baseline.os.environ, HARNESS_BUILD_LOG=str(log)):
            self.run_main(1)
        self.assertIn("spotless:apply failed", str(stopped.exception))
        self.assertIn("bad formatter config", str(stopped.exception))
        self.assertIn("bad formatter config", log.read_text(encoding="utf-8"))

    def test_a_failure_saves_and_shows_no_secret(self):
        project = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, project, ignore_errors=True)
        output = "App env {SOME_API_KEY=FAKE-CANARY}\nException in seed(): FAKE-ENVIRONMENT-VALUE in postgres/Repo.java\n"
        plain_word = "postgres"
        with mock.patch.dict(os.environ, {"DEPLOY_TOKEN": "FAKE-ENVIRONMENT-VALUE", "DB_PASSWORD": plain_word}):
            os.environ.pop("HARNESS_BUILD_LOG", None)
            message = baseline.failure(project, "the rule tests failed.", output)
        for text in (message, (project / "target/harness-build.log").read_text(encoding="utf-8")):
            self.assertIn("SOME_API_KEY=***", text)
            self.assertNotIn("FAKE", text)
            # A password that is a plain word would blank it everywhere, in the paths and names a reader needs too.
            self.assertIn("in postgres/Repo.java", text)

    def test_masking_covers_the_ways_a_secret_is_written_and_keeps_what_a_reader_needs(self):
        for secret in ("password=hunter2", "db.password: hunter2", '{"apiKey": "hun ter2"}', "AWS_SECRET_ACCESS_KEY=hunter2",
                       "Authorization: Basic hunter2hunter2", "sent Bearer hunter2hunter2", "--token='hunter2'",
                       '{\\"clientSecret\\":\\"hunter2\\"}', "jdbc:postgresql://app:hunter2@db/x",
                       "eyJhunter2.eyJzdWIi.c2ln", "jwt.secret.value=hunter2",
                       "-----BEGIN PRIVATE KEY-----\nhunter2\n-----END PRIVATE KEY-----",
                       "PRIVATE_KEY=-----BEGIN PRIVATE KEY-----\nhunter2\n-----END PRIVATE KEY-----",
                       "PRIVATE_KEY=-----BEGIN RSA PRIVATE KEY-----\nhunter2"):
            with self.subTest(secret=secret):
                self.assertNotRegex(baseline.masked(secret), "ter2")
                self.assertEqual(baseline.masked(secret), baseline.masked(baseline.masked(secret)))
        for kept in ("[ERROR] /src/TokenService.java:[12,5] cannot find symbol", "/src/TokenService.java:12: error: x",
                     "token: null", "  symbol:   method getToken()", "https://repo.example.com/a:b", "PWD=/home/me",
                     "Missing token:\n[ERROR] BUILD FAILURE", "BadCredentialsException: Bad credentials",
                     "[ERROR]   CodeRulesTests.recordsKeepSecretsOutOfToString:812 Architecture Violation",
                     "[ERROR]   TokenServiceIT.rejectsABadToken:45 expected: <401>"):
            self.assertEqual(kept, baseline.masked(kept))
        self.assertEqual("password:*** connection failed", baseline.masked("password:1234 connection failed"))
        self.assertEqual("[ERROR] db.password:*** refused", baseline.masked("[ERROR] db.password:1234 refused"))
        # Without a limit on the name's length this takes minutes.
        baseline.masked("token" * 20000)

    def test_a_failure_names_the_known_causes_and_saves_the_whole_output(self):
        project = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, project, True)
        output = "[ERROR] Java heap space\n" + "x" * 5000
        message = baseline.failure(project, "the rule tests failed.", output)
        log = project / "target" / "harness-build.log"
        self.assertEqual(output, log.read_text(encoding="utf-8"))
        self.assertTrue(message.startswith("ERROR: the rule tests failed.\nA JVM ran out of heap."))
        self.assertIn(f"Full build output: {log}", message)
        self.assertNotIn("Lombok", message)
        self.assertTrue(message.endswith("\n" + "x" * 3000))
        lombok = "Fatal error compiling: java.lang.ExceptionInInitializerError: com.sun.tools.javac.code.TypeTag :: UNKNOWN"
        self.assertIn("Raise lombok.version", baseline.failure(project, "it doesn't compile.", lombok))

    @unittest.skipIf(os.name == "nt", "the stand-in for the wrapper is a shell script")
    def test_an_npm_failure_shows_what_npm_printed_and_how_to_skip_it(self):
        """-q hides what the frontend plugin logs from npm's standard output, where a linter puts its findings."""
        project = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, project, True)
        (project / "pom.xml").write_text("<project/>")
        wrapper = project / "mvnw"
        wrapper.write_text("#!/bin/sh\necho run >> runs\ncase \" $* \" in *' -q '*) ;; *) echo '[INFO] app.js: 3:1 unused' ;; esac\n"
                           "echo '[ERROR] Failed to execute goal com.github.eirslett:frontend-maven-plugin:2.0.2:npm'\nexit 1\n")
        wrapper.chmod(0o755)
        code, output = baseline.build(project, "test-compile")
        self.assertEqual(1, code)
        self.assertIn("app.js: 3:1 unused", output)
        message = baseline.failure(project, "it doesn't compile.", output)
        self.assertIn("-Dskip.npm=true -Dskip.installnodenpm=true", message)
        # Each goal has its own flags, and the plugin failing to download is no failure of theirs.
        goal = "[ERROR] Failed to execute goal com.github.eirslett:frontend-maven-plugin:2.0.2:{} (x) on project y: failed"
        for name, flags in (("yarn", "-Dskip.yarn=true -Dskip.installyarn=true"),
                            ("install-node-and-pnpm", "-Dskip.pnpm=true -Dskip.installnodepnpm=true"),
                            ("webpack", 'MAVEN_ARGS="-Dskip.webpack=true"')):
            with self.subTest(name):
                message = baseline.failure(project, "it doesn't compile.", goal.format(name))
                self.assertIn(flags, message)
                self.assertNotIn("skip.npm", message)
        missing = ("[ERROR] Plugin com.github.eirslett:frontend-maven-plugin:2.0.2 or one of its dependencies could not "
                   "be resolved: com.github.eirslett:frontend-maven-plugin:jar:2.0.2 was not found")
        self.assertNotIn("-Dskip.", baseline.failure(project, "it doesn't compile.", missing))
        # Any other failure is not run twice.
        (project / "runs").unlink()
        wrapper.write_text("#!/bin/sh\necho run >> runs\necho '[ERROR] COMPILATION ERROR'\nexit 1\n")
        baseline.build(project, "test-compile")
        self.assertEqual("run\n", (project / "runs").read_text())

    def gradle_project(self, build: str = "plugins { id 'java' }\n", script: str = "spotless {\n}\n") -> Path:
        project = Path(tempfile.mkdtemp())
        (project / "build.gradle").write_text(build)
        (project / "gradle").mkdir()
        (project / "gradle/harness.gradle").write_text(script)
        test = project / "src/test/java/com/acme/ModuleBoundariesTests.java"
        test.parent.mkdir(parents=True)
        test.write_text("class ModuleBoundariesTests {}\n")
        test.with_name("CodeRulesTests.java").write_text("class CodeRulesTests {}\n")
        return project

    def test_on_gradle_it_runs_the_harness_tasks_and_records_through_the_harness_property(self):
        with mock.patch.object(baseline.Path, "resolve", lambda self, project=self.gradle_project(): project):
            calls, printed = self.run_main(0)
        self.assertEqual(calls, [("compileJava",),
                                 ("test", "--rerun", "--tests", "*.CodeRulesTests", "--tests", "*.DesignRulesTests",
                                  "--tests", "*.UnusedCodeTests", "-Pharness.record=true"),
                                 ("test", "--rerun", "--tests", "*.ModuleBoundariesTests", "-Pharness.record=true"),
                                 ("spotlessApply",)])
        self.assertIn("Next: ./gradlew build", printed)

    def test_a_project_without_a_formatter_has_no_goal_to_format_it(self):
        self.assertEqual("", baseline.format_goal(self.gradle_project(script="// The harness adds no formatter here.\n")))
        maven = Path(tempfile.mkdtemp())
        (maven / "pom.xml").write_text("<project></project>\n")
        self.assertEqual("", baseline.format_goal(maven))
        (maven / "pom.xml").write_text("<project><build><pluginManagement><plugins><plugin>"
                                       "<artifactId>spotless-maven-plugin</artifactId>"
                                       "</plugin></plugins></pluginManagement></build></project>\n")
        self.assertEqual("", baseline.format_goal(maven), "a managed plugin doesn't run")

    def test_an_install_without_rule_tests_records_only_the_modules(self):
        project = self.gradle_project()
        (project / "src/test/java/com/acme/CodeRulesTests.java").unlink()
        with mock.patch.object(baseline.Path, "resolve", lambda self: project):
            calls, printed = self.run_main(0)
        self.assertEqual([("compileJava",),
                          ("test", "--rerun", "--tests", "*.ModuleBoundariesTests", "-Pharness.record=true"),
                          ("spotlessApply",)], calls)
        self.assertNotIn("ArchUnit: recorded", printed)

    def test_on_gradle_with_spring_java_format_it_formats_with_its_task(self):
        project = self.gradle_project("plugins { alias(libs.plugins.spring.javaformat) }\n",
                                      script="dependencies {}\n")
        with mock.patch.object(baseline.Path, "resolve", lambda self: project):
            calls, _ = self.run_main(0)
        self.assertEqual(calls[-1], ("format",))

    def test_reads_gradle_nullaway_errors(self):
        output = textwrap.dedent("""\
            /home/ci/app/src/main/java/com/acme/Orders.java:7: error: [NullAway] dereferenced expression
            D:\\app\\src\\main\\java\\com\\acme\\Users.java:22: error: [NullAway] passing @Nullable parameter
            /home/ci/app/src/main/java/com/acme/Other.java:3: error: cannot find symbol

            * What went wrong:
              /home/ci/app/src/main/java/com/acme/Orders.java:7: error: [NullAway] dereferenced expression
            """)
        self.assertEqual(baseline.failing_files(output),
                         {Path("/home/ci/app/src/main/java/com/acme/Orders.java"),
                          Path("D:\\app\\src\\main\\java\\com\\acme\\Users.java")})


if __name__ == "__main__":
    unittest.main()
