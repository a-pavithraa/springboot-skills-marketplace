"""Regression tests for spring-boot-team-harness/scripts/fix_nullaway.py.

Run from the repository root:
    python3 -m unittest tests.scripts.test_fix_nullaway -v
"""

import contextlib
import importlib.util
import io
import json
import re
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[2] / (
    "plugins/springboot-architecture/skills/spring-boot-team-harness/scripts/fix_nullaway.py")
spec = importlib.util.spec_from_file_location("fix_nullaway", SCRIPT)
fix = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fix)

RECORD = textwrap.dedent("""\
    package com.acme.audit;

    import java.util.List;

    public record Entry(
            String actor,
            String contactId,
            List<Long> ids,
            @JsonProperty("ticket") Long ticketId) {

        public Entry {
            ids = List.copyOf(ids);
        }

        static Entry of(String actor) {
            return new Entry(actor, null, List.of(), null);
        }
    }
    """)


def error_xml(kind: str, path: Path, offset: int, target: str = "") -> str:
    return (f"<error><message_type>{kind}</message_type><message>m</message><enc_class>c</enc_class>"
            f"<enc_member>e</enc_member><offset>{offset}</offset><path>{path}</path>{target}</error>\n")


def parameter(cls: str, method: str, param: str, index: int, path: Path) -> str:
    return (f"<nonnull_target><target_kind>PARAMETER</target_kind><target_class>{cls}</target_class>"
            f"<target_method>{method}</target_method><target_param>{param}</target_param>"
            f"<target_index>{index}</target_index><target_path>{path}</target_path></nonnull_target>")


class ReadErrorsTests(unittest.TestCase):

    def test_reads_targets_and_lines_and_errors_without_a_target(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "Entry.java"
            source.write_text(RECORD, encoding="utf-8")
            offset = RECORD.index("null")
            xml = ('<?xml version="1.0" encoding="UTF-8"?>\n'
                   + error_xml("PASS_NULLABLE", source, offset,
                               parameter("com.acme.audit.Entry", "Entry(String,String,List,Long)", "contactId", 1,
                                         source))
                   + error_xml("RETURN_NULLABLE", source, offset,
                               "<nonnull_target><target_kind>METHOD</target_kind><target_class>com.acme.Users"
                               "</target_class><target_method>find(String)</target_method><target_param>null"
                               "</target_param><target_index>null</target_index><target_path>null</target_path>"
                               "</nonnull_target>")
                   + error_xml("DEREFERENCE_NULLABLE", source, 0))
            passed, returned, dereferenced = fix.read_errors(xml)
            self.assertEqual(("PASS_NULLABLE", "contactId", source, 16),
                             (passed.kind, passed.target_param, passed.target_path, passed.line))
            self.assertEqual(("METHOD", None, None), (returned.target_kind, returned.target_param, returned.target_path))
            self.assertEqual((None, 1), (dereferenced.target_class, dereferenced.line))

    def test_javac_offsets_include_crlf_and_utf16_surrogate_pairs(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "Entry.java"
            prefix = "// 🙂\r\n" * 6
            source.write_bytes((prefix + "null\r\n// next\r\n").encode("utf-8"))
            offset = len(prefix.encode("utf-16-le")) // 2
            self.assertEqual(7, fix.read_errors(error_xml("PASS_NULLABLE", source, offset))[0].line)


class RecordComponentTests(unittest.TestCase):

    def error(self, source: str, cls: str, method: str, param: str) -> fix.Error:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "Source.java"
        path.write_text(source, encoding="utf-8")
        return fix.Error("PASS_NULLABLE", "m", path, 1, "PARAMETER", cls, method, param, path)

    def test_a_record_constructor_parameter_is_its_component(self):
        error = self.error(RECORD, "com.acme.audit.Entry", "Entry(String,String,List,Long)", "contactId")
        self.assertEqual((error.target_path, "Entry", "contactId"), fix.record_component(error))

    def test_a_nested_record_is_found_by_its_simple_name(self):
        source = "class Outer {\n    record Inner(String a) {}\n}\n"
        error = self.error(source, "com.acme.Outer$Inner", "Inner(String)", "a")
        self.assertEqual("Inner", fix.record_component(error)[1])

    def test_a_class_constructor_or_a_method_named_record_is_not_a_component(self):
        self.assertIsNone(fix.record_component(
            self.error("class Users {\n    Users(String a) {}\n}\n", "com.acme.Users", "Users(String)", "a")))
        self.assertIsNone(fix.record_component(
            self.error("class Audit {\n    void record(String a) {}\n}\n", "com.acme.Audit", "record(String)", "a")))

    def test_only_a_parameter_that_received_null_counts(self):
        error = self.error(RECORD, "com.acme.audit.Entry", "Entry(String,String,List,Long)", "contactId")
        self.assertIsNone(fix.record_component(fix.Error("RETURN_NULLABLE", "m", error.path, 1, "METHOD",
                                                         "com.acme.audit.Entry", "of(String)", None, error.path)))

    def test_an_overloaded_constructor_does_not_establish_the_component_contract(self):
        source = "record Entry(String value) { Entry(Integer value) { this(value.toString()); } }"
        self.assertIsNone(fix.record_component(self.error(source, "a.Entry", "Entry(Integer)", "value")))

    def test_a_comment_cannot_be_mistaken_for_a_record_declaration(self):
        source = "// record Entry(String value) {}\nclass Entry { Entry(String value) {} }\n"
        self.assertIsNone(fix.record_component(self.error(source, "a.Entry", "Entry(String)", "value")))


class AnnotateTests(unittest.TestCase):

    def test_puts_nullable_before_the_type_of_one_component(self):
        updated = fix.annotate(RECORD, "Entry", "contactId")
        self.assertIn("        @Nullable String contactId,\n", updated)
        self.assertIn("        String actor,\n", updated)
        self.assertEqual(RECORD.replace("String contactId", "@Nullable String contactId"), updated)

    def test_keeps_other_annotations_and_generic_types(self):
        self.assertIn('@JsonProperty("ticket") @Nullable Long ticketId', fix.annotate(RECORD, "Entry", "ticketId"))
        self.assertIn("@Nullable List<Long> ids", fix.annotate(RECORD, "Entry", "ids"))

    def test_a_generic_record_with_a_map_component(self):
        source = "record Page<T>(Map<String, List<T>> items, String next) {}\n"
        self.assertEqual("record Page<T>(Map<String, List<T>> items, @Nullable String next) {}\n",
                         fix.annotate(source, "Page", "next"))

    def test_leaves_a_component_already_nullable_or_whose_type_takes_it_elsewhere(self):
        self.assertIsNone(fix.annotate("record R(@Nullable String a) {}", "R", "a"))
        self.assertIsNone(fix.annotate("record R(@org.jspecify.annotations.Nullable String a) {}", "R", "a"))
        self.assertIsNone(fix.annotate("record R(java.util.List<Long> a) {}", "R", "a"))
        self.assertIsNone(fix.annotate("record R(String[] a) {}", "R", "a"))
        self.assertIsNone(fix.annotate("record R(String a) {}", "R", "b"))
        self.assertIsNone(fix.annotate("class R {}", "R", "a"))


class ImportTests(unittest.TestCase):

    def test_adds_the_import_after_the_last_one(self):
        self.assertIn("import java.util.List;\nimport org.jspecify.annotations.Nullable;\n",
                      fix.with_import(RECORD))

    def test_adds_it_after_the_package_when_there_is_no_import(self):
        self.assertEqual("package a;\n\nimport org.jspecify.annotations.Nullable;\nrecord R(String a) {}\n",
                         fix.with_import("package a;\nrecord R(String a) {}\n"))

    def test_keeps_crlf_line_ends(self):
        self.assertIn("import org.jspecify.annotations.Nullable;\r\n",
                      fix.with_import("package a;\r\n\r\nimport java.util.List;\r\n"))

    def test_an_existing_import_stays_and_another_nullable_refuses(self):
        source = "package a;\nimport org.jspecify.annotations.Nullable;\n"
        self.assertEqual(source, fix.with_import(source))
        self.assertIsNone(fix.with_import("package a;\nimport jakarta.annotation.Nullable;\n"))


class UnmarkTests(unittest.TestCase):

    def test_takes_off_the_mark_baseline_wrote_and_nothing_else(self):
        marked = fix.baseline.mark(RECORD)
        self.assertEqual(RECORD, fix.unmark(marked))
        self.assertIsNone(fix.unmark(RECORD))
        by_hand = RECORD.replace("public record", "@NullUnmarked\npublic record")
        self.assertIsNone(fix.unmark(by_hand))

    def test_keeps_crlf_line_ends(self):
        crlf = RECORD.replace("\n", "\r\n")
        self.assertEqual(crlf, fix.unmark(fix.baseline.mark(crlf)))

    def test_takes_off_method_marks_on_their_own_line_or_inline(self):
        source = "class A {\n    void f() {\n        g();\n    }\n    int x; void h() {\n        g();\n    }\n}\n"
        marked = fix.baseline.mark_errors(source, [3, 6]).source
        self.assertEqual(2, marked.count("NullUnmarked"))
        self.assertEqual(source, fix.unmark(marked))

    def test_leaves_a_mark_written_by_hand(self):
        by_hand = "class A {\n    @NullUnmarked\n    void f() {}\n    // @org.jspecify.annotations.NullUnmarked \n}\n"
        self.assertIsNone(fix.unmark(by_hand))


class SerializationTests(unittest.TestCase):

    def test_adds_the_options_next_to_jspecify_mode_on_maven_and_gradle(self):
        config = Path("/tmp/x/nullaway.xml")
        pom = fix.with_serialization("<arg>-Xplugin:ErrorProne -XepOpt:NullAway:JSpecifyMode=true</arg>", False,
                                     config)
        self.assertIn("JSpecifyMode=true -XepOpt:NullAway:SerializeFixMetadata=true "
                      "-XepOpt:NullAway:FixSerializationConfigPath=/tmp/x/nullaway.xml</arg>", pom)
        gradle = fix.with_serialization('        option("NullAway:JSpecifyMode", "true")\n', True, config)
        self.assertIn('option("NullAway:SerializeFixMetadata", "true")', gradle)
        self.assertIn('option("NullAway:FixSerializationConfigPath", "/tmp/x/nullaway.xml")', gradle)

    def test_refuses_a_build_without_the_harness(self):
        with self.assertRaises(SystemExit):
            fix.with_serialization("<project/>", False, Path("x"))


class RestTests(unittest.TestCase):

    def test_one_line_per_target_most_errors_first(self):
        project = Path(tempfile.gettempdir()).resolve()
        path = project / "A.java"
        errors = [fix.Error("PASS_NULLABLE", "m", path, line, "PARAMETER", "com.acme.Users", "find(String)", "name",
                            path) for line in (3, 4, 5, 6)]
        errors.append(fix.Error("RETURN_NULLABLE", "m", path, 9, "METHOD", "com.acme.Users", "load()", None, path))
        errors.append(fix.Error("DEREFERENCE_NULLABLE", "dereferenced expression 'x' is @Nullable", path, 12,
                                None, None, None, None, None))
        lines = fix.rest_by_target(errors, project)
        self.assertEqual(
            "  PASS_NULLABLE com.acme.Users.find(String) parameter name: 4 (A.java:3, A.java:4, A.java:5 and 1 more)",
            lines[0])
        self.assertIn("  RETURN_NULLABLE com.acme.Users.load() returns null: 1 (A.java:9)", lines)
        self.assertIn("  DEREFERENCE_NULLABLE dereferenced expression 'x' is @Nullable at A.java:12", lines)


class CallTests(unittest.TestCase):
    """The page shows the whole call NullAway points at: its error names the line where the call starts."""

    def test_follows_a_call_over_several_lines_until_its_parentheses_close(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "A.java"
            path.write_text('x();\nreturn new User(\n    id,\n    ")(", // (\n    null);\nnext();\n', encoding="utf-8")
            self.assertEqual(["return new User(", "    id,", '    ")(", // (', "    null);"], fix.call_at(path, 2))
            self.assertEqual(["x();"], fix.call_at(path, 1))


class MainTests(unittest.TestCase):
    """The whole run against a fake build: the first compile writes errors.xml where the pom points NullAway."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name).resolve()
        self.pom = ('<project><arg>-Xplugin:ErrorProne -XepOpt:NullAway:JSpecifyMode=true</arg>'
                    '<plugin><artifactId>spotless-maven-plugin</artifactId></plugin></project>\n')
        (self.project / "pom.xml").write_text(self.pom, encoding="utf-8")
        package = self.project / "src/main/java/com/acme/audit"
        package.mkdir(parents=True)
        self.record = package / "Entry.java"
        self.record.write_text(fix.baseline.mark(RECORD), encoding="utf-8")
        self.calls = []

    def fake_build(self, *, still_failing=(), other_error="", serialize_nothing=False, final_error="",
                   before_extra="", after_extra=""):
        def build(project, *args):
            self.calls.append(args)
            pom = (project / "pom.xml").read_text(encoding="utf-8")
            self.assertEqual("compile" in args, "-XepDisableAllChecks" in pom)
            config = re.search(r"FixSerializationConfigPath=(\S+?)</arg>", pom)
            if config:
                self.assertNotIn("@org.jspecify.annotations.NullUnmarked", self.record.read_text(encoding="utf-8"))
                out = Path(re.search(r"<path>(.*)</path>", Path(config.group(1)).read_text(encoding="utf-8"))[1])
                # NullAway won't start without it, so the script, not the build, has to make it.
                self.assertTrue(out.is_dir())
                if serialize_nothing:
                    return 1, "java.lang.RuntimeException: Could not serialize output version\n"
                source = self.record.read_text(encoding="utf-8")
                target = parameter("com.acme.audit.Entry", "Entry(String,String,List,Long)", "contactId", 1,
                                   self.record)
                ticket = parameter("com.acme.audit.Entry", "Entry(String,String,List,Long)", "ticketId", 3,
                                   self.record)
                (out / "errors.xml").write_text(
                    error_xml("PASS_NULLABLE", self.record, source.index("null"), target)
                    + error_xml("PASS_NULLABLE", self.record, source.rindex("null"), ticket), encoding="utf-8")
                return 1, (f"[ERROR] {self.record}:[16,37] [NullAway] passing @Nullable parameter 'null'\n"
                           f"[ERROR] {self.record}:[2,1] [NullAway] x\n" + before_extra)
            if len(self.calls) == 3:
                return (1 if final_error else 0), final_error
            output = other_error + after_extra + "".join(
                f"[ERROR] {path}:[1,1] [NullAway] x\n" for path in still_failing)
            return (1 if output else 0), output
        return build

    def run_main(self, *extra):
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.object(sys, "argv", ["fix_nullaway.py", str(self.project), *extra]), \
                contextlib.redirect_stdout(out):
            fix.main()
        out.flush()
        return out.buffer.getvalue().decode("utf-8")

    def test_applies_the_plan_then_formats_only_its_files_and_checks_the_compile(self):
        with mock.patch.object(fix.baseline, "build", side_effect=self.fake_build()):
            output = self.run_main("--apply")
        source = self.record.read_text(encoding="utf-8")
        self.assertIn("@Nullable String contactId", source)
        self.assertIn('@JsonProperty("ticket") @Nullable Long ticketId', source)
        self.assertIn("import org.jspecify.annotations.Nullable;", source)
        self.assertNotIn("NullUnmarked", source)
        self.assertEqual(self.pom, (self.project / "pom.xml").read_text(encoding="utf-8"))
        self.assertEqual(3, len(self.calls))
        self.assertEqual(("compile",), self.calls[1][:1])
        self.assertEqual("spotless:apply", self.calls[2][0])
        self.assertEqual(r"-DspotlessFiles=.*src[/\\]main[/\\]java[/\\]com[/\\]acme[/\\]audit[/\\]Entry\.java$",
                         self.calls[2][1])
        self.assertEqual(2, len(self.calls[2]))
        self.assertIn("Record components made @Nullable: 2, for 2 errors", output)
        self.assertIn("Classes NullAway now accepts: 1 of the 1 unmarked; 0 existing marks restored", output)
        self.assertIn("Next: ./mvnw verify, then commit.", output)

    def test_restores_an_existing_mark_and_formats_without_compiling_again(self):
        with mock.patch.object(fix.baseline, "build", side_effect=self.fake_build(still_failing=[self.record])):
            output = self.run_main("--apply")
        source = self.record.read_text(encoding="utf-8")
        self.assertIn("@org.jspecify.annotations.NullUnmarked", source)
        self.assertIn("@Nullable String contactId", source)
        self.assertEqual(3, len(self.calls))
        self.assertNotIn("compile", self.calls[2])
        self.assertIn("0 of the 1 unmarked; 1 existing marks restored", output)

    def test_rolls_back_instead_of_marking_a_newly_failing_reader(self):
        reader = self.record.with_name("Reader.java")
        reader.write_text("package com.acme.audit;\n\nclass Reader {}\n", encoding="utf-8")
        before = self.record.read_bytes()
        with mock.patch.object(fix.baseline, "build", side_effect=self.fake_build(still_failing=[reader, reader])), \
                self.assertRaises(SystemExit) as stopped:
            self.run_main("--apply")
        self.assertNotIn("NullUnmarked", reader.read_text(encoding="utf-8"))
        self.assertEqual(before, self.record.read_bytes())
        self.assertIn("src/main/java/com/acme/audit/Reader.java:1: x", str(stopped.exception.code))

    def test_plain_apply_rolls_back_for_a_new_diagnostic_in_an_existing_baseline_class(self):
        before = self.record.read_bytes()
        new_in_legacy = f"[ERROR] {self.record}:[18,4] [NullAway] nullable record value\n"
        build = self.fake_build(still_failing=[self.record], after_extra=new_in_legacy)
        with mock.patch.object(fix.baseline, "build", side_effect=build), self.assertRaises(SystemExit) as stopped:
            self.run_main("--apply")
        self.assertIn("Entry.java:18: nullable record value", str(stopped.exception.code))
        self.assertEqual(before, self.record.read_bytes())

    def test_mark_new_keeps_annotations_and_lists_diagnostics_under_their_classes(self):
        reader = self.project / "src/main/java/com/acme/billing/Reader.java"
        reader.parent.mkdir()
        reader.write_text("package com.acme.billing;\n\nclass Reader {}\n", encoding="utf-8")
        dereference = f"[ERROR] {reader}:[5,2] [NullAway] nullable reader value\n"
        new_in_legacy = f"[ERROR] {self.record}:[18,4] [NullAway] nullable record value\n"
        build = self.fake_build(still_failing=[self.record], after_extra=dereference * 2 + new_in_legacy)
        with mock.patch.object(fix.baseline, "build", side_effect=build):
            output = self.run_main("--apply", "--mark-new", "--only", "com.acme.audit")
        self.assertIn("@Nullable String contactId", self.record.read_text(encoding="utf-8"))
        self.assertIn("NullUnmarked", self.record.read_text(encoding="utf-8"))
        self.assertIn("NullUnmarked", reader.read_text(encoding="utf-8"))
        self.assertIn("1 existing marks restored", output)
        self.assertIn("Classes with new NullAway errors, all marked @NullUnmarked: 2, 1 of them passing before",
                      output)
        # One line lower than the compile reported: the mark sits above the type.
        self.assertIn("src/main/java/com/acme/billing/Reader.java:6: nullable reader value", output)
        self.assertEqual(1, output.count("nullable reader value"))
        self.assertIn("src/main/java/com/acme/audit/Entry.java:19: nullable record value", output)
        self.assertNotIn("Entry.java:1: x", output)
        self.assertEqual(3, len(self.calls))
        self.assertIn("Reader", self.calls[2][1])

    def reader_in_billing(self) -> Path:
        reader = self.project / "src/main/java/com/acme/billing/Reader.java"
        reader.parent.mkdir()
        reader.write_text("package com.acme.billing;\n\nclass Reader {\n    int read(Entry entry) {\n"
                          "        return entry.contactId().length();\n    }\n\n    int other() {\n        return 1;\n"
                          "    }\n}\n", encoding="utf-8")
        return reader

    def run_with_check_compile(self, reader: Path, check_output: str) -> str:
        """--apply --mark-new where the reader fails inside a method, and the compile after the marks prints
        check_output."""
        dereference = f"[ERROR] {reader}:[5,31] [NullAway] dereferenced expression entry.contactId() is @Nullable\n"
        fake = self.fake_build(after_extra=dereference)

        def build(project, *args):
            if len(self.calls) < 2:
                return fake(project, *args)
            self.calls.append(args)
            if "compile" in args:
                return (1 if check_output else 0), check_output
            return 0, ""

        with mock.patch.object(fix.baseline, "build", side_effect=build):
            return self.run_main("--apply", "--mark-new", "--only", "com.acme.audit")

    def test_mark_new_marks_the_reading_method_and_checks_that_the_mark_holds(self):
        reader = self.reader_in_billing()
        output = self.run_with_check_compile(reader, "")
        source = reader.read_text(encoding="utf-8")
        self.assertIn("    @org.jspecify.annotations.NullUnmarked\n    int read(Entry entry) {", source)
        self.assertEqual(1, source.count("NullUnmarked"))
        self.assertEqual(4, len(self.calls))
        self.assertEqual(("compile",), self.calls[2][:1])
        self.assertEqual("spotless:apply", self.calls[3][0])
        # One line lower than the compile reported: the mark sits above the method.
        self.assertIn("src/main/java/com/acme/billing/Reader.java:6: dereferenced expression", output)

    def test_mark_new_marks_the_class_when_a_method_mark_does_not_hold(self):
        reader = self.reader_in_billing()
        output = self.run_with_check_compile(reader, f"[ERROR] {reader}:[4,5] [NullAway] still failing\n")
        source = reader.read_text(encoding="utf-8")
        self.assertIn("@org.jspecify.annotations.NullUnmarked\nclass Reader {", source)
        self.assertIn("src/main/java/com/acme/billing/Reader.java:7: dereferenced expression", output)

    def test_mark_new_rolls_back_annotations_and_new_marks_if_formatting_fails(self):
        reader = self.record.with_name("Reader.java")
        reader.write_text("package com.acme.audit;\n\nclass Reader {}\n", encoding="utf-8")
        before = self.record.read_bytes(), reader.read_bytes()
        build = self.fake_build(still_failing=[reader], final_error="spotless failed")
        with mock.patch.object(fix.baseline, "build", side_effect=build), self.assertRaises(SystemExit) as stopped:
            self.run_main("--apply", "--mark-new")
        self.assertIn("ERROR: formatting failed", str(stopped.exception.code))
        self.assertEqual(before, (self.record.read_bytes(), reader.read_bytes()))

    def test_mark_new_does_not_suppress_a_class_that_already_failed_without_a_mark(self):
        reader = self.record.with_name("Reader.java")
        reader.write_text("package com.acme.audit;\n\nclass Reader {}\n", encoding="utf-8")
        before = self.record.read_bytes(), reader.read_bytes()
        prior = f"[ERROR] {reader}:[1,1] [NullAway] x\n"
        build = self.fake_build(still_failing=[reader], before_extra=prior)
        with mock.patch.object(fix.baseline, "build", side_effect=build), self.assertRaises(SystemExit) as stopped:
            self.run_main("--apply", "--mark-new")
        self.assertIn("Reader.java:1: x", str(stopped.exception.code))
        self.assertEqual(before, (self.record.read_bytes(), reader.read_bytes()))

    def test_mark_new_does_not_edit_source_outside_the_projects_main_java_tree(self):
        reader = self.project / "target" / "generated-sources" / "Reader.java"
        reader.parent.mkdir(parents=True)
        reader.write_text("package com.acme.audit;\n\nclass Reader {}\n", encoding="utf-8")
        before = self.record.read_bytes(), reader.read_bytes()
        with mock.patch.object(fix.baseline, "build", side_effect=self.fake_build(still_failing=[reader])), \
                self.assertRaises(SystemExit) as stopped:
            self.run_main("--apply", "--mark-new")
        self.assertIn("target/generated-sources/Reader.java:1: x", str(stopped.exception.code))
        self.assertEqual(before, (self.record.read_bytes(), reader.read_bytes()))

    def test_mark_new_requires_apply(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), mock.patch.object(fix.baseline, "build") as build, \
                self.assertRaises(SystemExit):
            self.run_main("--mark-new")
        self.assertIn("--mark-new requires --apply", stderr.getvalue())
        build.assert_not_called()

    def test_stops_when_the_change_breaks_the_build_some_other_way(self):
        broken = f"[ERROR] {self.record}:[3,8] cannot find symbol\n"
        before = self.record.read_bytes()
        with mock.patch.object(fix.baseline, "build", side_effect=self.fake_build(other_error=broken)), \
                self.assertRaises(SystemExit) as stopped:
            self.run_main("--apply")
        self.assertIn("cannot find symbol", str(stopped.exception.code))
        self.assertEqual(before, self.record.read_bytes())

    def test_a_formatting_failure_also_reverts_the_source(self):
        before = self.record.read_bytes()
        build = self.fake_build(final_error="formatter failed")
        with mock.patch.object(fix.baseline, "build", side_effect=build), self.assertRaises(SystemExit) as stopped:
            self.run_main("--apply")
        self.assertIn("formatter failed", str(stopped.exception.code))
        self.assertEqual(before, self.record.read_bytes())

    def test_a_failed_build_that_described_nothing_puts_the_marks_back(self):
        before = self.record.read_text(encoding="utf-8")
        with mock.patch.object(fix.baseline, "build", side_effect=self.fake_build(serialize_nothing=True)), \
                self.assertRaises(SystemExit) as stopped:
            self.run_main()
        self.assertIn("Could not serialize output version", str(stopped.exception.code))
        self.assertEqual(before, self.record.read_text(encoding="utf-8"))
        self.assertEqual(self.pom, (self.project / "pom.xml").read_text(encoding="utf-8"))
        self.assertEqual(1, len(self.calls))

    def test_a_dry_run_changes_nothing(self):
        before = self.record.read_text(encoding="utf-8")
        with mock.patch.object(fix.baseline, "build", side_effect=self.fake_build()):
            output = self.run_main("--dry-run")
        self.assertEqual(before, self.record.read_text(encoding="utf-8"))
        self.assertEqual(self.pom, (self.project / "pom.xml").read_text(encoding="utf-8"))
        self.assertEqual(1, len(self.calls))
        self.assertIn("Entry.contactId (1)", output)

    def test_json_preview_gives_each_proposal_its_call_sites_and_the_diff_against_the_unmarked_source(self):
        before = self.record.read_bytes()
        with mock.patch.object(fix.baseline, "build", side_effect=self.fake_build()):
            preview = json.loads(self.run_main("--json"))
        self.assertEqual(before, self.record.read_bytes())
        self.assertEqual(1, len(self.calls))
        self.assertEqual((2, 1, 2, 0), (preview["errors"], preview["classes"], preview["settled"], preview["left"]))
        entry = "src/main/java/com/acme/audit/Entry.java"
        contact = next(item for item in preview["components"] if item["name"] == "Entry.contactId")
        self.assertEqual({"file": entry, "errors": 1}, {key: contact[key] for key in ("file", "errors")})
        self.assertEqual([{"file": entry, "line": 16, "code": ["        return new Entry(actor, null, List.of(), null);"],
                           "argument": "null"}], contact["sites"])
        diff = preview["diffs"][entry]
        self.assertIn("+        @Nullable String contactId,", diff)
        self.assertIn("+import org.jspecify.annotations.Nullable;", diff)
        # Against the project as committed: the baseline mark is no part of the change.
        self.assertFalse(any("NullUnmarked" in line for line in diff))

    def test_json_is_a_preview_only(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.run_main("--json", "--apply")

    def test_defaults_to_a_preview_of_contract_changes(self):
        before = self.record.read_bytes()
        with mock.patch.object(fix.baseline, "build", side_effect=self.fake_build()):
            output = self.run_main()
        self.assertEqual(before, self.record.read_bytes())
        self.assertIn("Entry.contactId (1)", output)
        self.assertIn("--apply", output)

    def marked_bill(self) -> Path:
        bill = self.project / "src/main/java/com/acme/billing/Bill.java"
        bill.parent.mkdir(parents=True)
        bill.write_text(fix.baseline.mark("package com.acme.billing;\nclass Bill {}\n"), encoding="utf-8")
        return bill

    def test_a_clear_package_lists_the_nulls_it_passes_into_code_still_marked(self):
        bill = self.marked_bill()
        before = self.record.read_bytes(), bill.read_bytes()

        def build(project, *args):
            self.calls.append(args)
            if len(self.calls) == 1:
                return 0, ""
            self.assertNotIn("NullUnmarked", bill.read_text(encoding="utf-8"))
            return 1, (f"[ERROR] {self.record}:[16,37] [NullAway] passing @Nullable parameter 'null'\n"
                       f"[ERROR] {bill}:[2,1] [NullAway] inside the callee\n")

        with mock.patch.object(fix.baseline, "build", side_effect=build):
            output = self.run_main("--only", "com.acme.audit")
        self.assertEqual(2, len(self.calls))
        self.assertIn("passes into methods still marked @NullUnmarked", output)
        self.assertIn("src/main/java/com/acme/audit/Entry.java:16: passing @Nullable parameter 'null'", output)
        self.assertNotIn("inside the callee", output)
        self.assertEqual(before, (self.record.read_bytes(), bill.read_bytes()))

    def test_a_clear_project_needs_no_second_compile(self):
        self.marked_bill()

        def build(project, *args):
            self.calls.append(args)
            return 0, ""

        with mock.patch.object(fix.baseline, "build", side_effect=build):
            output = self.run_main()
        self.assertEqual(1, len(self.calls))
        self.assertIn("Nothing else. Run with --apply to take off the marks it no longer needs.", output)
        self.assertNotIn("after checking the proposed", output)

    def test_preview_restores_source_and_pom_when_the_build_raises(self):
        before = self.record.read_bytes()
        with mock.patch.object(fix.baseline, "build", side_effect=FileNotFoundError("no wrapper")), \
                self.assertRaises(FileNotFoundError):
            self.run_main("--dry-run")
        self.assertEqual(before, self.record.read_bytes())
        self.assertEqual(self.pom, (self.project / "pom.xml").read_text(encoding="utf-8"))

    def test_only_takes_the_marks_off_one_package(self):
        other = self.project / "src/main/java/com/acme/billing/Bill.java"
        other.parent.mkdir(parents=True)
        other.write_text(fix.baseline.mark("package com.acme.billing;\nclass Bill {}\n"), encoding="utf-8")
        with mock.patch.object(fix.baseline, "build", side_effect=self.fake_build()):
            self.run_main("--apply", "--only", "com.acme.audit")
        self.assertIn("NullUnmarked", other.read_text(encoding="utf-8"))
        self.assertNotIn("NullUnmarked", self.record.read_text(encoding="utf-8"))

    def test_a_record_target_outside_the_package_is_reported_without_editing_it(self):
        other = self.project / "src/main/java/com/acme/billing/Other.java"
        other.parent.mkdir(parents=True)
        other.write_text("package com.acme.billing;\nrecord Other(String name) {}\n", encoding="utf-8")
        error = fix.Error("PASS_NULLABLE", "m", self.record, 1, "PARAMETER", "com.acme.billing.Other",
                          "Other(String)", "name", other)
        changes, annotated, rest = fix.plan_annotations([error], {self.record})
        self.assertFalse(changes)
        self.assertFalse(annotated)
        self.assertEqual([error], rest)


if __name__ == "__main__":
    unittest.main()
