"""tests/harness-sample/materialize.py, which writes a template's types to files for the sample to compile: a broken
template has to reach the compiler broken, or exit non-zero, never be written out as valid Java."""
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import temp_folders  # removes the folders mkdtemp makes, at exit

REPO = Path(__file__).resolve().parents[2]
MATERIALIZE = REPO / "tests/harness-sample/materialize.py"

TEMPLATE = textwrap.dedent("""\
    package {{PACKAGE}}.rest;

    import java.util.List;

    /** The controller. */
    public class {{NAME}}Controller {
        List<String> names() { return List.of(); }
    }

    // ============================================================
    // DTOs
    // ============================================================

    // package {{PACKAGE}}.rest;
    //
    // import java.time.Instant;
    //
    // public record {{NAME}}Response(String code, Instant at) {}

    // Example, not a file:
    // public record Other(String x) {}
    """)


class Materialize(unittest.TestCase):
    def run_on(self, template: str) -> tuple[subprocess.CompletedProcess, Path]:
        root = Path(tempfile.mkdtemp())
        (root / "t.java").write_text(template, encoding="utf-8")
        result = subprocess.run([sys.executable, "-I", str(MATERIALIZE), str(root / "t.java"), str(root / "src"),
                                 "PACKAGE=com.acme", "NAME=Product"], capture_output=True, text=True)
        return result, root / "src/com/acme/rest"

    def test_each_type_and_each_commented_file_is_written_with_its_imports(self):
        result, folder = self.run_on(TEMPLATE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["ProductController.java", "ProductResponse.java"])
        controller = (folder / "ProductController.java").read_text()
        self.assertIn("import java.util.List;", controller)
        self.assertIn("/** The controller. */", controller)
        response = (folder / "ProductResponse.java").read_text()
        self.assertTrue(response.startswith("package com.acme.rest;\n\nimport java.time.Instant;\n"), response)
        self.assertNotIn("Other", response)

    def test_a_type_without_its_closing_brace_fails(self):
        broken = TEMPLATE.replace("List.of(); }\n}\n", "List.of(); }\n", 1)
        self.assertNotEqual(broken, TEMPLATE)
        result, _ = self.run_on(broken)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ProductController", result.stderr)

    def test_a_commented_package_line_is_written_as_the_template_has_it(self):
        result, folder = self.run_on(TEMPLATE.replace("// package {{PACKAGE}}.rest;\n",
                                                      "// package {{PACKAGE}}.rest; invalid\n"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("package com.acme.rest; invalid", (folder / "ProductResponse.java").read_text())

    def test_a_placeholder_without_a_value_fails(self):
        result, _ = self.run_on(TEMPLATE.replace("{{NAME}}Controller", "{{MODULE}}Controller"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("{{MODULE}}", result.stderr)


if __name__ == "__main__":
    unittest.main()
