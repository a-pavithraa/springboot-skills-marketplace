"""Regression tests for spring-boot-team-harness/scripts/assess.py.

Run from the repository root:
    python3 -m unittest discover -s tests/scripts -v
"""

import importlib.util
import json
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / (
    "plugins/springboot-architecture/skills/spring-boot-team-harness/scripts/assess.py")
spec = importlib.util.spec_from_file_location("assess", SCRIPT)
assess = importlib.util.module_from_spec(spec)
spec.loader.exec_module(assess)

BASE = "com.acme.shop"


def write(root: Path, files: dict[str, str]):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(textwrap.dedent(text), encoding="utf-8", newline="\n")


class ModuleTests(unittest.TestCase):

    def test_a_class_or_file_belongs_to_the_first_package_under_the_base(self):
        root = Path(tempfile.mkdtemp())
        self.assertEqual(assess.module_of_class("com.acme.shop.orders.internal.Ledger", BASE), "orders")
        self.assertEqual(assess.module_of_class("com.acme.shop.ShopApplication", BASE), "(root)")
        self.assertEqual(assess.module_of_class("com.acme.shopping.Cart", BASE), "(outside)")
        self.assertEqual(assess.module_of_path(root / "src/main/java/com/acme/shop/orders/a/B.java", root, BASE), "orders")
        self.assertEqual(assess.module_of_path(root / "src/test/java/com/acme/shop/catalog/T.java", root, BASE), "catalog")
        self.assertEqual(assess.module_of_path(root / "src/main/java/com/acme/shop/App.java", root, BASE), "(root)")
        self.assertIsNone(assess.module_of_path(root / "pom.xml", root, BASE))


class GateFindingTests(unittest.TestCase):

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        write(self.root, {
            "src/test/java/com/acme/shop/CodeRulesTests.java": """\
                class CodeRulesTests {
                    @Test
                    void testsWaitForWhatTheyNeed() {
                        frozenIfRecorded(methods()
                                .because("a test that sleeps guesses how long the work takes: too short and it fails "
                                        + "at random")
                                .allowEmptyShould(true))
                                .check(TESTS);
                    }
                }
                """,
            "src/test/resources/archunit_store/stored.rules":
                "methods that are test methods should not sleep, because a test that sleeps guesses how long the work"
                "\\ takes\\: too short=3f2a\n"
                "classes should be strange, because nobody\\=knows=9b1c\n",
            "src/test/resources/archunit_store/3f2a":
                "Method <com.acme.shop.orders.OrderTests.waits()> calls method <java.lang.Thread.sleep(long)>\n"
                "Method <com.acme.shop.catalog.CatalogTests.waits()> calls\\\n"
                "  method <java.lang.Thread.sleep(long)>\n",
            "src/test/resources/archunit_store/9b1c": "Class <com.acme.shop.Odd> is strange\n",
            "src/test/resources/modulith_store": "cycle|catalog,orders\ndependency|billing|orders\n"
                                                "internal|Module 'billing' depends on non-exposed type x\n"})
        self.output = ("NullAway: marked 1 classes @NullUnmarked\n  src/main/java/com/acme/shop/orders/Ledger.java\n"
                       "ArchUnit: recorded today's violations\n")
        self.findings = assess.gate_findings(self.root, BASE, self.output)

    def by_rule(self, rule: str) -> list[dict]:
        return [finding for finding in self.findings if finding["rule"] == rule]

    def test_archunit_violations_are_named_after_the_rule_method_and_placed_in_the_violating_module(self):
        sleeps = self.by_rule("CodeRulesTests.testsWaitForWhatTheyNeed")
        self.assertEqual([finding["module"] for finding in sleeps], ["orders", "catalog"])
        self.assertEqual({finding["area"] for finding in sleeps}, {"tests"})
        self.assertEqual(sleeps[1]["detail"], "Method <com.acme.shop.catalog.CatalogTests.waits()> calls")

    def test_a_rule_the_tests_dont_name_keeps_its_description(self):
        odd = [finding for finding in self.findings if finding["detail"].startswith("Class <com.acme.shop.Odd>")]
        self.assertEqual(odd[0]["rule"], "ArchUnit.classes should be strange")
        self.assertEqual(odd[0]["module"], "(root)")

    def test_module_boundary_and_nullaway_findings(self):
        modules = [(finding["rule"], finding["module"]) for finding in self.findings if finding["area"] == "modules"]
        self.assertEqual(modules, [("ModuleBoundariesTests.cycle", "catalog"),
                                   ("ModuleBoundariesTests.dependency", "billing"),
                                   ("ModuleBoundariesTests.internal", "billing")])
        self.assertEqual([(finding["module"], finding["area"]) for finding in self.by_rule("NullAway")],
                         [("orders", "null-safety")])

    def test_ids_are_stable_and_distinct(self):
        again = assess.gate_findings(self.root, BASE, self.output)
        self.assertEqual([finding["id"] for finding in again], [finding["id"] for finding in self.findings])
        self.assertEqual(len({finding["id"] for finding in self.findings}), len(self.findings))


class SignalTests(unittest.TestCase):

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def test_comment_signals_and_density(self):
        write(self.root, {"src/main/java/com/acme/shop/orders/Ledger.java": """\
            /* Licence header, not counted. */
            package com.acme.shop.orders;

            class Ledger {
                // do not remove: the bank reads this order
                // TODO tidy up
                // int legacy = 0;
                @SuppressWarnings("unchecked")
                String url = "http://example.com";
                // Sums the lines.
                int total() {
                    return 0;
                }
            }
            """})
        findings, density = assess.comment_signals(self.root, BASE)
        self.assertEqual([finding["rule"] for finding in findings],
                         ["constraint-comment", "workaround-comment", "commented-out-code", "suppression"])
        self.assertEqual(density["orders"]["comments"], 4)
        self.assertTrue(findings[0]["detail"].startswith("src/main/java/com/acme/shop/orders/Ledger.java:5: "))

    def test_each_distinct_test_configuration_is_a_context(self):
        write(self.root, {
            "src/test/java/com/acme/shop/ATests.java": "@SpringBootTest\nclass ATests {}\n",
            "src/test/java/com/acme/shop/BTests.java": "@SpringBootTest\nclass BTests {}\n",
            "src/test/java/com/acme/shop/CTests.java":
                "@SpringBootTest\n@DirtiesContext\nclass CTests {\n    @MockitoBean\n    private Orders orders;\n}\n",
            "src/test/java/com/acme/shop/DTests.java": "@WebMvcTest(X.class)\nclass DTests {}\n",
            "src/test/java/com/acme/shop/Plain.java": "class Plain {}\n"})
        self.assertEqual(assess.test_contexts(self.root),
                         {"spring_test_classes": 4, "distinct_contexts": 3, "dirties_context": 1})

    def test_churn_counts_commits_per_module(self):
        def commit(files: dict[str, str]):
            write(self.root, files)
            subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "c"],
                           cwd=self.root, check=True)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        commit({"src/main/java/com/acme/shop/orders/A.java": "a", "src/test/java/com/acme/shop/orders/ATests.java": "t"})
        commit({"src/main/java/com/acme/shop/orders/A.java": "b", "src/main/java/com/acme/shop/catalog/C.java": "c",
                "README.md": "r"})
        self.assertEqual(assess.churn(self.root, BASE, 90), {"orders": 2, "catalog": 1})


def finding(rule: str, module: str, number: int, kind: str = "gate") -> dict:
    return {"id": f"{rule}-{module}-{number}", "kind": kind, "area": "tests", "module": module, "rule": rule,
            "detail": f"{rule} {number}"}


def report_of(findings: list[dict], tests: dict[str, int], note: str = "") -> dict:
    return {"findings": findings, "work_items": assess.work_items(findings), "build_note": note,
            "modules": [{"module": module, "tests": count} for module, count in tests.items()]}


class WorkItemTests(unittest.TestCase):

    def test_findings_group_by_rule_and_module_with_an_action_each(self):
        items = assess.work_items([finding("CodeRulesTests.x", "orders", 1), finding("CodeRulesTests.x", "orders", 2),
                                   finding("CodeRulesTests.x", "catalog", 1),
                                   finding("constraint-comment", "orders", 1, "signal"),
                                   finding("workaround-comment", "orders", 1, "signal")])
        self.assertEqual([(item["rule"], item["module"], item["count"], item["action"]) for item in items],
                         [("CodeRulesTests.x", "orders", 2, "fix"), ("CodeRulesTests.x", "catalog", 1, "fix"),
                          ("constraint-comment", "orders", 1, "encode"), ("workaround-comment", "orders", 1, "prune")])
        self.assertEqual(items[0]["id"], assess.work_items([finding("CodeRulesTests.x", "orders", 9)])[0]["id"])
        self.assertTrue(items[0]["id"].startswith("W-"))

    def test_test_methods_are_counted_per_module(self):
        root = Path(tempfile.mkdtemp())
        write(root, {"src/test/java/com/acme/shop/orders/OrderTests.java":
                     "class OrderTests {\n    @Test\n    void a() {}\n    @ParameterizedTest\n    void b() {}\n}\n",
                     "src/test/java/com/acme/shop/catalog/CatalogTests.java":
                         "class CatalogTests {\n    @Test void a() {}\n}\n"})
        self.assertEqual(assess.test_counts(root, BASE), {"orders": 2, "catalog": 1})


class CheckTests(unittest.TestCase):

    def setUp(self):
        self.previous = report_of([finding("CodeRulesTests.x", "orders", 1), finding("CodeRulesTests.x", "orders", 2),
                                   finding("CodeRulesTests.y", "catalog", 1)], {"orders": 5, "catalog": 2})
        self.item = self.previous["work_items"][0]["id"]

    def test_a_fixed_item_passes_and_lists_new_findings_elsewhere(self):
        now = report_of([finding("CodeRulesTests.y", "catalog", 1), finding("CodeRulesTests.z", "billing", 1)],
                        {"orders": 5, "catalog": 2})
        passed, lines = assess.check(now, self.previous, [self.item])
        self.assertTrue(passed, lines)
        self.assertEqual(lines[0], f"ok   {self.item} CodeRulesTests.x in orders: 2 before, 0 now")
        self.assertTrue(lines[-1].startswith("note new elsewhere: CodeRulesTests.z in billing"))

    def test_an_item_with_findings_left_fails(self):
        now = report_of([finding("CodeRulesTests.x", "orders", 2)], {"orders": 5})
        self.assertFalse(assess.check(now, self.previous, [self.item])[0])

    def test_a_finding_moved_under_the_same_rule_or_into_the_module_fails(self):
        for moved in (finding("CodeRulesTests.x", "catalog", 7), finding("CodeRulesTests.w", "orders", 1)):
            with self.subTest(moved["id"]):
                now = report_of([moved], {"orders": 5, "catalog": 2})
                passed, lines = assess.check(now, self.previous, [self.item])
                self.assertFalse(passed)
                self.assertIn(f"FAIL new {moved['rule']} in {moved['module']}", "\n".join(lines))

    def test_deleting_tests_or_an_unfinished_build_fails(self):
        self.assertFalse(assess.check(report_of([], {"orders": 3}), self.previous, [self.item])[0])
        self.assertFalse(assess.check(report_of([], {"orders": 5}, note="baseline.py failed"),
                                      self.previous, [self.item])[0])

    def test_an_item_the_previous_report_lacks_fails(self):
        passed, lines = assess.check(report_of([], {}), self.previous, ["W-nothere"])
        self.assertFalse(passed)
        self.assertIn("unknown item W-nothere", lines[0])


class ReportTests(unittest.TestCase):

    def test_the_page_lists_modules_by_churn_and_findings_and_escapes_details(self):
        findings = [{"id": "a1", "kind": "gate", "area": "tests", "module": "orders", "rule": "CodeRulesTests.x",
                     "detail": "Method <a> calls <b>"},
                    {"id": "b2", "kind": "signal", "area": "comments", "module": "catalog", "rule": "todo",
                     "detail": "x"}]
        modules = assess.summarise(findings, {"orders": 5, "catalog": 1}, {"orders": {"lines": 10, "comments": 2}},
                                   {"orders": 3})
        self.assertEqual([row["module"] for row in modules], ["orders", "catalog"])
        self.assertEqual(modules[0]["comment_density"], 0.2)
        report = {"project": "shop", "commit": "abc", "base_package": BASE, "generated": "now", "days": 90,
                  "build_note": "", "test_contexts": {"spring_test_classes": 0, "distinct_contexts": 0,
                                                      "dirties_context": 0},
                  "modules": modules, "findings": findings, "work_items": assess.work_items(findings),
                  "report_path": "/tmp/r/report.json"}
        page = assess.render(report)
        self.assertIn("Method &lt;a&gt; calls &lt;b&gt;", page)
        self.assertIn('value="' + report["work_items"][0]["id"] + '"', page)
        self.assertIn('const report = "/tmp/r/report.json";', page)
        self.assertNotIn("http", page.split("<body>")[1].split("</svg>")[0].replace("http://www.w3", ""))
        json.dumps(report)

    def test_no_build_reports_signals_without_touching_the_project(self):
        root = Path(tempfile.mkdtemp())
        write(root, {"src/main/java/com/acme/shop/ShopApplication.java":
                     "package com.acme.shop;\n\n@SpringBootApplication\nclass ShopApplication {}\n",
                     "src/main/java/com/acme/shop/orders/A.java": "package com.acme.shop.orders;\n// TODO later\nclass A {}\n"})
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "c"],
                       cwd=root, check=True)
        out = root.parent / (root.name + "-out")
        result = subprocess.run([sys.executable, str(SCRIPT), str(root), "--no-build", "--out", str(out)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual([finding["rule"] for finding in report["findings"]], ["workaround-comment"])
        self.assertTrue((out / "report.html").is_file())
        status = subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True).stdout
        self.assertEqual(status, "")


if __name__ == "__main__":
    unittest.main()
