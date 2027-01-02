"""Regression tests for spring-boot-team-harness/scripts/assess.py.

Run from the repository root:
    python3 -m unittest discover -s tests/scripts -v
"""

import importlib.util
import io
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
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import temp_folders  # removes the folders mkdtemp makes, at exit

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / (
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
            "src/test/resources/modulith_store": "cycle|catalog|orders\ndependency|billing|orders\n"
                                                "internal|Module 'billing' depends on non-exposed type x\n"})
        self.output = ("NullAway: marked @NullUnmarked in 1 files: 0 whole classes, 2 methods or constructors\n"
                       "  src/main/java/com/acme/shop/orders/Ledger.java: total, Ledger\n"
                       "ArchUnit: recorded today's violations\n")
        self.findings = assess.gate_findings(self.root, BASE, self.output)

    def by_rule(self, rule: str) -> list[dict]:
        return [finding for finding in self.findings if finding["rule"] == rule]

    def test_archunit_violations_are_named_after_the_rule_method_and_placed_in_the_violating_module(self):
        sleeps = self.by_rule("CodeRulesTests.testsWaitForWhatTheyNeed")
        self.assertEqual([finding["module"] for finding in sleeps], ["orders", "catalog"])
        self.assertEqual({finding["area"] for finding in sleeps}, {"tests"})
        self.assertEqual(sleeps[1]["detail"], "Method <com.acme.shop.catalog.CatalogTests.waits()> calls")

    def test_a_finding_keeps_its_id_when_formatting_moves_its_line(self):
        def ids(first: int, second: int) -> list[str]:
            write(self.root, {"src/test/resources/archunit_store/3f2a":
                              f"Method <com.acme.shop.orders.OrderTests.waits()> calls method "
                              f"<java.lang.Thread.sleep(long)> in (OrderTests.java:{first})\n"
                              f"Method <com.acme.shop.orders.OrderTests.waits()> calls method "
                              f"<java.lang.Thread.sleep(long)> in (OrderTests.java:{second})\n"})
            return [f["id"] for f in assess.gate_findings(self.root, BASE, "")
                    if f["rule"] == "CodeRulesTests.testsWaitForWhatTheyNeed"]

        # The report made before the harness's formatting commit names the same findings after it; two calls in one
        # method still get one id each.
        self.assertEqual(ids(12, 15), ids(14, 18))
        self.assertEqual(2, len(set(ids(12, 15))))

    def test_a_rule_the_tests_dont_name_keeps_its_description(self):
        odd = [finding for finding in self.findings if finding["detail"].startswith("Class <com.acme.shop.Odd>")]
        self.assertEqual(odd[0]["rule"], "ArchUnit.classes should be strange")
        self.assertEqual(odd[0]["module"], "(root)")

    def test_module_boundary_and_nullaway_findings(self):
        modules = [(finding["rule"], finding["module"]) for finding in self.findings if finding["area"] == "modules"]
        self.assertEqual(modules, [("ModuleBoundariesTests.cycle", "catalog"),
                                   ("ModuleBoundariesTests.dependency", "billing"),
                                   ("ModuleBoundariesTests.internal", "billing")])
        self.assertEqual("catalog -> orders", self.by_rule("ModuleBoundariesTests.cycle")[0]["detail"])
        self.assertEqual([(finding["module"], finding["area"]) for finding in self.by_rule("NullAway")],
                         [("orders", "null-safety")])
        self.assertEqual("src/main/java/com/acme/shop/orders/Ledger.java is rejected by NullAway today",
                         self.by_rule("NullAway")[0]["detail"])
        explained = assess.gate_findings(self.root, BASE, self.output + (
            "NullAway: first error per file\n  src/main/java/com/acme/shop/orders/Ledger.java:12: "
            "dereferenced expression total() is @Nullable\n"))
        self.assertEqual("src/main/java/com/acme/shop/orders/Ledger.java:12: NullAway: dereferenced expression "
                         "total() is @Nullable", [f for f in explained if f["rule"] == "NullAway"][0]["detail"])
        whole = assess.gate_findings(self.root, BASE, "NullAway: marked @NullUnmarked in 1 files: 1 whole classes, "
                                     "0 methods or constructors\n  src/main/java/com/acme/shop/orders/Ledger.java (class)\n")
        self.assertEqual(["src/main/java/com/acme/shop/orders/Ledger.java is rejected by NullAway today"],
                         [f["detail"] for f in whole if f["rule"] == "NullAway"])

    def test_a_modulith_violation_belongs_to_the_named_module(self):
        self.addCleanup(assess.NAMED_MODULES.clear)
        assess.NAMED_MODULES[:] = ["modules.agent", "modules.ai", "modules.billing", "modules.orders"]
        write(self.root, {"src/test/resources/modulith_store":
                          "internal|Module 'modules' depends on non-exposed type com.acme.shop.common.web.Page within "
                          "module 'common'! Method <com.acme.shop.modules.billing.Invoices.list()> calls method "
                          "<com.acme.shop.common.web.Page.of()>\n"
                          "internal|Module 'bootstrap' depends on non-exposed type x! Field <com.acme.shop.Seed.users> "
                          "has type <y>\ncycle|common,modules\n"
                          "internal|Module 'modules.agent' depends on non-exposed type com.acme.shop.common.Audit within "
                          "module 'common'! AgentService declares constructor AgentService(Audit)\n"
                          "leak|com.acme.shop.modules.ai.Assist.<init>(com.acme.shop.modules.client.Clients)\n"
                          "cycle|modules.billing,modules.orders\n"})
        modules = [finding["module"] for finding in assess.gate_findings(self.root, BASE, "")
                   if finding["area"] == "modules"]
        self.assertEqual(modules, ["modules", "bootstrap", "common", "modules.agent", "modules.ai", "modules.billing"])
        self.assertEqual(assess.first_class("Method <com.acme.shop.orders.Order$Line.total()>", BASE),
                         "com.acme.shop.orders.Order")

    MAVEN_BUILD_SETUP = (
        "[ERROR] Failures: \n"
        "[ERROR]   BuildSetupTests.flywayMigrationsRun:144 [pom.xml: src/main/resources/db/migration has migrations, "
        "but Boot 4 runs them only with spring-boot-starter-flyway; flyway-core alone never migrates. Add the starter] \n"
        "Expecting value to be true but was false\n"
        "[ERROR]   BuildSetupTests.testsRunOnTheProductionDatabase:540 \n"
        "Expecting empty but was: [\"pom.xml: the tests run on h2 while production runs postgresql with its "
        "migrations, so SQL differs\",\n"
        "    \"src/test/resources/application-test.properties: spring.flyway.enabled=false runs the tests with no "
        "migrations\"]\n"
        "[ERROR] Tests run: 10, Failures: 2, Errors: 0, Skipped: 0\n")

    def test_build_setup_failures_are_findings_one_per_problem(self):
        findings = assess.build_setup_findings(self.MAVEN_BUILD_SETUP, self.root, BASE)
        self.assertEqual([("BuildSetupTests.flywayMigrationsRun", "fix"),
                          ("BuildSetupTests.testsRunOnTheProductionDatabase", "fix"),
                          ("BuildSetupTests.testsRunOnTheProductionDatabase", "fix")],
                         [(finding["rule"], finding.get("action", "fix")) for finding in findings])
        self.assertEqual({"gate"}, {finding["kind"] for finding in findings})
        self.assertEqual("src/test/resources/application-test.properties: spring.flyway.enabled=false runs the "
                         "tests with no migrations", findings[2]["detail"])
        self.assertEqual("tests", findings[1]["area"])
        self.assertEqual([finding["id"] for finding in findings],
                         [finding["id"] for finding in assess.build_setup_findings(self.MAVEN_BUILD_SETUP, self.root, BASE)])

    def test_gradle_build_setup_failures_are_findings(self):
        log = ("BuildSetupTests > parallelSettingsLiveInOneFile() FAILED\n"
               "    java.lang.AssertionError: \n"
               "    Expecting empty but was: [\"build.gradle: test systemProperty junit.jupiter.execution.parallel.enabled wins over junit-platform.properties\"]\n"
               "        at com.acme.shop.BuildSetupTests.parallelSettingsLiveInOneFile(BuildSetupTests.java:501)\n")
        findings = assess.build_setup_findings(log, self.root, BASE)
        self.assertEqual(["build.gradle: test systemProperty junit.jupiter.execution.parallel.enabled wins over junit-platform.properties"],
                         [finding["detail"] for finding in findings])

    def test_configuration_key_failures_are_findings_too(self):
        log = ("[ERROR]   ConfigurationKeysTests.shippedConfigHasNoStandInDefaults:122 [A shipped config file defaults "
               "to a stand-in] \n"
               "Expecting empty but was: [\"application.yml: spring.datasource.password falls back to changeme when "
               "DB_PASSWORD is unset\"]\n"
               "ConfigurationKeysTests > everyBootKeyIsDefinedAndCurrent() FAILED\n"
               "    Expecting empty but was: [\"application.yml: server.prot is defined by no dependency\"]\n")
        findings = assess.build_setup_findings(log, self.root, BASE)
        self.assertEqual(["ConfigurationKeysTests.shippedConfigHasNoStandInDefaults",
                          "ConfigurationKeysTests.everyBootKeyIsDefinedAndCurrent"],
                         [finding["rule"] for finding in findings])
        self.assertEqual("application.yml: server.prot is defined by no dependency", findings[1]["detail"])
        self.assertTrue(assess.rule_catalog()["ConfigurationKeysTests.shippedConfigKeepsActuatorPrivate"]["why"])

    def test_a_passing_build_setup_run_has_no_findings(self):
        self.assertEqual([], assess.build_setup_findings("[INFO] Tests run: 10, Failures: 0\n", self.root, BASE))

    def test_a_never_recorded_rule_failure_is_a_finding_with_a_stable_id(self):
        output = ("ArchUnit: recorded today's violations in src/test/resources/archunit_store\n"
                  "Not recorded (fix these): CodeRulesTests.springTestsHoldTheContextLock\n"
                  "  CodeRulesTests.springTestsHoldTheContextLock: Class <com.acme.shop.orders.UnlockedTests> holds "
                  "no spring-context lock\n")
        findings = [finding for finding in assess.gate_findings(self.root, BASE, output)
                    if finding["rule"] == "CodeRulesTests.springTestsHoldTheContextLock"]
        self.assertEqual(["orders"], [finding["module"] for finding in findings])
        self.assertEqual("Class <com.acme.shop.orders.UnlockedTests> holds no spring-context lock", findings[0]["detail"])
        again = [finding for finding in assess.gate_findings(self.root, BASE, output)
                 if finding["rule"] == "CodeRulesTests.springTestsHoldTheContextLock"]
        self.assertEqual(findings[0]["id"], again[0]["id"])

    def test_a_build_setup_run_that_did_not_finish_is_incomplete_not_zero(self):
        self.assertIn("ConfigurationKeysTests didn't run", assess.build_setup_note("[ERROR] COMPILATION ERROR\n", 1, [], set()))
        self.assertEqual("", assess.build_setup_note(
            self.MAVEN_BUILD_SETUP, 1, assess.build_setup_findings(self.MAVEN_BUILD_SETUP, self.root, BASE), set()))
        self.assertIn("ConfigurationKeysTests.a didn't run", assess.build_setup_note(
            self.MAVEN_BUILD_SETUP, 1, assess.build_setup_findings(self.MAVEN_BUILD_SETUP, self.root, BASE),
            {"ConfigurationKeysTests.a"}), "one class failed as it should, the other never ran")
        self.assertIn("BuildSetupTests.b failed without saying", assess.build_setup_note(
            "a build whose log hides why a test failed\n", 1, [], set(), {"BuildSetupTests.b"}))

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

    def test_prose_is_not_code_and_a_temporary_password_is_not_a_workaround(self):
        write(self.root, {"src/main/java/com/acme/shop/orders/Ledger.java": """\
            package com.acme.shop.orders;

            class Ledger {
                // A user given a temporary password must change it first.
                // @PostLoad guard still enforces isolation for anything that is loaded.
                // for this agent (W-01); otherwise fall back to the proxy
                // mechanism changes. (its PK is IDENTITY, so Hibernate can't batch its inserts;
                // get customer input (plays the menu prompt on voice) -> per-digit branch
                // a temporary fix until the provider sends the field
                // orders.forEach(order -> ledger.add(order));
                // return total;
                @SuppressWarnings("unchecked")
                Object a;
                @SuppressWarnings("unchecked")
                Object b;
            }
            """})
        findings, _ = assess.comment_signals(self.root, BASE)
        self.assertEqual([(finding["rule"], finding["detail"].split(":")[1]) for finding in findings],
                         [("workaround-comment", "9"), ("commented-out-code", "10"), ("commented-out-code", "11"),
                          ("suppression", "12"), ("suppression", "14")])
        self.assertEqual(len({finding["id"] for finding in findings}), len(findings))

    def test_a_comment_that_names_code_that_is_gone_is_a_signal_and_decisions_are_counted(self):
        write(self.root, {"src/main/java/com/acme/shop/orders/Ledger.java": """            package com.acme.shop.orders;

            class Ledger {
                // save the order
                orderRepository.save(order);
                int orderTotal = 0; // the order total
                // ---- Totals ----
                int totals() { return 0; }
                /** Saves the order. */
                void saveOrder() {}
                // Getters
                int getTotal() { return total; }
                // See {@link OldLedger} and {@link Ledger#total}, {@link java.time.Clock}.
                // Keep the sum in cents because floats round.
                // sum the order lines, ideally in one query
                long sum;
            }
            """})
        findings, density = assess.comment_signals(self.root, BASE)
        self.assertEqual([(finding["rule"], finding["detail"].split(":")[1]) for finding in findings],
                         [("stale-comment", "13"), ("workaround-comment", "15")], "whether one repeats the code is for a reader")
        self.assertIn("(OldLedger is not in the code)", findings[0]["detail"])
        self.assertEqual(density["orders"]["decisions"], 1)

    LISTENER = {"src/main/java/com/acme/shop/orders/StockListener.java": """            package com.acme.shop.orders;

            class StockListener {
                @TransactionalEventListener
                void on(OrderPlaced event) {}

                void helper() {}
            }
            """}

    def background_findings(self) -> list[str]:
        return [finding["detail"].rsplit(": ", 1)[1] for finding in assess.async_signals(self.root, BASE)]

    def test_background_work_no_test_refers_to_is_a_signal(self):
        write(self.root, self.LISTENER)
        self.assertEqual(self.background_findings(), ["StockListener.on(OrderPlaced) runs @TransactionalEventListener"])
        write(self.root, {"src/test/java/com/acme/shop/orders/NamesItTests.java": """            package com.acme.shop.orders;

            import com.acme.shop.orders.StockListener;

            class NamesItTests {
                // StockListener is covered elsewhere
                String text = "StockListener";
            }
            """})
        self.assertEqual(len(self.background_findings()), 1, "a comment, a string or an import is not a reference")
        write(self.root, {"src/test/java/com/acme/shop/orders/UsesItTests.java": """            package com.acme.shop.orders;

            class UsesItTests {
                @Autowired
                StockListener listener;
            }
            """})
        self.assertEqual(self.background_findings(), [])

    def test_a_module_test_that_publishes_the_listeners_event_refers_to_it(self):
        write(self.root, self.LISTENER)
        scenario = """\
            class OrdersModuleTests {
                @Test
                void takesStock(Scenario scenario) {
                    scenario.publish(new OrderPlaced("pen")).andWaitForStateChange(() -> stock.of("pen"));
                }
            }
            """
        path = "src/test/java/com/acme/shop/{}/OrdersModuleTests.java"
        write(self.root, {path.format("billing"): scenario})
        self.assertEqual(1, len(self.background_findings()), "another module's test can prove another listener")
        write(self.root, {path.format("orders"): scenario.replace("Scenario scenario", "Publisher scenario")})
        self.assertEqual(1, len(self.background_findings()), "naming the event without waiting for its effect proves nothing")
        write(self.root, {path.format("orders"): scenario.replace("new OrderPlaced", "new Restocked")
                          + "class Other { OrderPlaced unrelated; }"})
        self.assertEqual(1, len(self.background_findings()), "the test publishes another event")
        write(self.root, {path.format("orders"): scenario})
        self.assertEqual([], self.background_findings())
        listener, text = next(iter(self.LISTENER.items()))
        write(self.root, {listener: text.replace("@TransactionalEventListener", "@Async\n                @EventListener")})
        self.assertEqual([], self.background_findings(), "either annotation can come first")
        write(self.root, {listener: text.replace("@TransactionalEventListener", "@KafkaListener")})
        self.assertEqual(1, len(self.background_findings()), "a Scenario doesn't publish to the broker")

    def test_a_modulith_application_is_an_application(self):
        for name in ("@Modulith", '@Modulith(systemName = "Shop")', "@org.springframework.modulith.Modulith", "@SpringBootApplication"):
            with self.subTest(name):
                root = Path(tempfile.mkdtemp())
                self.addCleanup(shutil.rmtree, root, ignore_errors=True)
                write(root, {"src/main/java/com/acme/shop/App.java": f"package com.acme.shop;\n\n{name}\nclass App {{}}\n"})
                self.assertEqual("com.acme.shop", assess.base_package(root))
                self.assertEqual(("com.acme.shop", "App"), assess.find_application(root))
        write(root, {"src/main/java/com/acme/shop/App.java": "package com.acme.shop;\n\n/**\n * Found by @Modulith.\n */\n"
                                                             "// see @SpringBootApplication\n@Modulithic\nclass App {}\n"})
        self.assertRaises(SystemExit, assess.base_package, root)

    def test_a_method_with_two_background_annotations_is_one_signal(self):
        write(self.root, {"src/main/java/com/acme/shop/orders/Republisher.java": """\
            class Republisher {
                @Async
                @EventListener(ApplicationStartedEvent.class)
                void republish() {}

                @Scheduled(cron = "0 0 * * * *")
                void hourly() {}
            }
            """})
        self.assertEqual(["Republisher.republish() runs @Async and @EventListener",
                          "Republisher.hourly() runs @Scheduled"], self.background_findings())

    def test_two_overloads_are_listed_apart(self):
        listener = """\
            class StockListener {
                @EventListener
                void on(OrderPlaced event) {}

                @KafkaListener
                void on(final @Payload(required = false) Map<String, List<Orders.Cancelled>> events,
                        @Header(KafkaHeaders.RECEIVED_KEY) String key) {}

                @Scheduled(cron = "0 0 * * * *")
                void sweep() {}
            }
            """
        write(self.root, {"src/main/java/com/acme/shop/orders/StockListener.java": listener})
        self.assertEqual(["StockListener.on(OrderPlaced) runs @EventListener",
                          "StockListener.on(Map, String) runs @KafkaListener",
                          "StockListener.sweep() runs @Scheduled"], self.background_findings())

    def runtime_findings(self, name: str, body: str) -> list[str]:
        write(self.root, {f"src/main/java/com/acme/shop/orders/{name}.java": body})
        return [finding["detail"].removeprefix("src/main/java/com/acme/shop/orders/")
                for finding in assess.transaction_signals(self.root, BASE)]

    MAILER = {"src/main/java/com/acme/shop/orders/OrderMail.java": """\
            interface OrderMail {
                void confirm(Order order);
                void preview(Order order);
            }
            """, "src/main/java/com/acme/shop/orders/OrderMailImpl.java": """\
            class OrderMailImpl implements OrderMail {
                @Async
                @Override
                public void confirm(Order order) {}

                @Override
                public void preview(Order order) {}
            }
            """}

    def orders(self, annotation: str, call: str, on_class: str = "") -> list[str]:
        return self.runtime_findings("Orders", f"""\
            {on_class}
            class Orders {{
                private final OrderMail mail;

                {annotation}
                public void place(Order order) {{
                    if (order.isNew()) {{ repository.save(order); }}
                    {call}
                }}

                public void other(Order order) {{}}
            }}
            """)

    def test_a_transaction_that_calls_an_async_method_is_a_signal(self):
        write(self.root, self.MAILER)
        expected = ["Orders.java:8: Orders calls @Async methods of OrderMail inside its transaction"]
        twice = "mail.confirm(order); mail.confirm(order);"
        self.assertEqual(expected, self.orders("@Transactional", twice))
        self.assertEqual(expected, self.orders('@Transactional(timeout = 5)', twice))
        self.assertEqual(expected, self.orders("", twice, on_class="@Service @Transactional"))
        found = assess.transaction_signals(self.root, BASE)
        self.assertEqual((found[0]["area"], assess.action_of(found[0])), ("correctness", "fix"))
        self.assertEqual([entry["id"] for entry in assess.causes(found)], assess.must_check({"findings": found}))

    def test_an_async_call_with_nothing_to_roll_back_or_after_the_commit_is_no_signal(self):
        write(self.root, self.MAILER)
        for annotation, call in (("", "mail.confirm(order);"), ("@Transactional", "mail.preview(order);"),
                                 ("@Transactional(readOnly = true)", "mail.confirm(order);"),
                                 ("@Transactional(propagation = Propagation.NOT_SUPPORTED)", "mail.confirm(order);"),
                                 ("@Transactional", "// mail.confirm(order);"),
                                 ("@Transactional", "audit.confirm(order);"),
                                 ("@Transactional", "register(new TransactionSynchronization() { public void afterCommit() "
                                                    "{ mail.confirm(order); } });")):
            with self.subTest(annotation=annotation, call=call):
                self.assertEqual([], self.orders(annotation, call))

    def listener(self, annotations: str, parameter: str = "OrderPlaced event"):
        write(self.root, {"src/main/java/com/acme/shop/orders/Statistics.java": f"""\
            class Statistics {{
                {annotations}
                void on({parameter}) {{}}
            }}
            """})

    def test_an_event_an_async_listener_handles_before_the_commit_is_a_signal(self):
        publish = "events.publishEvent(new OrderPlaced(order.id()));"
        expected = ["Statistics.java:2: Statistics handles OrderPlaced in an @Async @EventListener, before Orders commits"]
        for annotations, parameter in (("@Async @EventListener", "OrderPlaced event"),
                                       ("@EventListener\n@Async", "final @NonNull OrderPlaced event"),
                                       ("@Async @EventListener(OrderPlaced.class)", ""),
                                       ("@Async @EventListener(classes = {OrderPaid.class, OrderPlaced.class})", "Object event"),
                                       ('@Async @EventListener(condition = "#event.big()")', "Orders.OrderPlaced event")):
            with self.subTest(annotations=annotations, parameter=parameter):
                self.listener(annotations, parameter)
                self.assertEqual(expected, self.orders("@Transactional", publish))
        self.listener("@Async @EventListener")
        self.assertEqual(expected, self.orders("", publish, on_class="@Transactional"))
        self.assertEqual(expected, self.orders("@Transactional", "var event = OrderPlaced.of(order); events.publishEvent(event);"))
        self.assertEqual(expected, self.orders("@Transactional", "OrderPlaced placed = placed(order); events.publishEvent(placed);"))
        found = assess.transaction_signals(self.root, BASE)
        self.assertEqual((found[0]["area"], assess.action_of(found[0])), ("correctness", "fix"))
        self.assertEqual(expected, self.runtime_findings("Orders", """\
            class Orders {
                @Transactional
                void forward(OrderPlaced placed) { events.publishEvent(placed); }
            }
            """))

    def test_async_on_the_class_counts_for_each_of_its_methods(self):
        write(self.root, {"src/main/java/com/acme/shop/orders/OrderMail.java": """\
            @Service
            @Async
            class OrderMail {
                public void confirm(Order order) {}

                @EventListener
                public void on(OrderPlaced event) {}
            }
            """})
        self.assertEqual(["Orders.java:8: Orders calls @Async methods of OrderMail inside its transaction"],
                         self.orders("@Transactional", "mail.confirm(order);"))
        self.assertEqual(["OrderMail.java:6: OrderMail handles OrderPlaced in an @Async @EventListener, before Orders commits"],
                         self.orders("@Transactional", "events.publishEvent(new OrderPlaced(order.id()));"))

    def test_a_long_blank_line_does_not_stall_the_scan(self):
        started = time.perf_counter()
        self.assertEqual([], self.orders("@Transactional", " " * 1000 + "// far right"))
        self.assertLess(time.perf_counter() - started, 1)

    def test_a_listener_class_is_one_signal_however_many_events_it_handles(self):
        write(self.root, {"src/main/java/com/acme/shop/orders/Mails.java": """\
            class Mails {
                @Async
                @EventListener
                void on(OrderPlaced event) {}
            }
            """, "src/main/java/com/acme/shop/orders/Statistics.java": """\
            class Statistics {
                @Async @TransactionalEventListener
                void on(OrderPaid event) {}

                @Async @EventListener
                void on(OrderShipped event) {}

                @Async @EventListener
                void on(OrderPlaced event) {}
            }
            """})
        both = "events.publishEvent(new OrderPlaced(id)); events.publishEvent(new OrderShipped(id));"
        self.assertEqual(
            ["Mails.java:2: Mails handles OrderPlaced in an @Async @EventListener, before Orders commits",
             "Statistics.java:5: Statistics handles OrderShipped in an @Async @EventListener, before Orders commits"],
            self.orders("@Transactional", both))

    def test_an_event_handled_after_the_commit_or_on_the_same_thread_is_no_signal(self):
        publish = "events.publishEvent(new OrderPlaced(order.id()));"
        for annotations in ("@Async @TransactionalEventListener", "@ApplicationModuleListener", "@EventListener"):
            with self.subTest(annotations=annotations):
                self.listener(annotations)
                self.assertEqual([], self.orders("@Transactional", publish))
        self.listener("@Async @EventListener")
        for annotation, body in (("", publish), ("@Transactional(readOnly = true)", publish),
                                 ("@Transactional", "events.publishEvent(new OrderPaid(order.id()));"),
                                 ("@Transactional", "return new OrderPlaced(order.id());"),
                                 ("@Transactional", "OrderPlaced placed = last(order); "
                                                    "events.publishEvent(new OrderPaid(placed.id()));"),
                                 ("@Transactional", "// " + publish)):
            with self.subTest(annotation=annotation, body=body):
                self.assertEqual([], self.orders(annotation, body))

    REGISTRY = {"pom.xml": """\
        <project>
          <dependencies>
            <dependency>
              <artifactId>spring-modulith-starter-jdbc</artifactId>
            </dependency>
          </dependencies>
        </project>
        """}

    CLIENT = """\
        package com.acme.shop.orders;

        @HttpExchange("/stock")
        interface StockClient {
            @GetExchange("/{id}")
            %s find(@PathVariable Long id);

            @PostExchange
            void reserve(@RequestBody Reservation reservation);
        }
        """

    CLIENT_SETUP = "@Configuration\n@ImportHttpServices(types = StockClient.class)\nclass Clients {}\n"

    def call_findings(self, files: dict[str, str], setup: str = CLIENT_SETUP) -> list[str]:
        """What remote_call_signals says about these classes of the orders module alone, each by its name."""
        files = {**files, "Clients": setup}
        folder = self.root / "src/main/java/com/acme/shop/orders"
        shutil.rmtree(folder, ignore_errors=True)
        write(self.root, {f"{folder.relative_to(self.root).as_posix()}/{name}.java": body for name, body in files.items()})
        return [finding["detail"].removeprefix("src/main/java/com/acme/shop/orders/")
                for finding in assess.remote_call_signals(self.root, BASE)]

    def test_an_optional_client_method_with_no_404_handling_is_a_signal(self):
        found = self.call_findings({"StockClient": self.CLIENT % "Optional<Stock>"})
        self.assertEqual(["StockClient.java:5: StockClient.find returns Optional, but a 404 throws an exception: only a "
                          "2xx without a body gives an empty one"], found)
        by_method = (self.CLIENT % "java.util.Optional<Stock>").replace(
            '@GetExchange("/{id}")', '@HttpExchange(url = "/{id}", method = "GET")\n            @Nonnull')
        self.assertEqual(1, len(self.call_findings({"StockClient": by_method})))
        second = (self.CLIENT % "Optional<Stock>").replace("@PostExchange", '@GetExchange("/last")\n            Optional<Stock> '
                                                           "last();\n\n            @PostExchange")
        self.assertEqual(1, len(self.call_findings({"StockClient": second})), "one finding for each interface")

    def test_an_optional_client_method_is_no_signal_when_a_404_can_be_handled(self):
        for declared in ("Stock", "Optional<ResponseEntity<Stock>>", "List<Optional<Stock>>"):
            with self.subTest(declared=declared):
                self.assertEqual([], self.call_findings({"StockClient": self.CLIENT % declared}))
        posted = (self.CLIENT % "Optional<Stock>").replace("@GetExchange", "@PostExchange")
        self.assertEqual([], self.call_findings({"StockClient": posted}))
        for handled in ("groups.forEachClient((g, b) -> b.exchangeAdapterDecorator(NotFoundRestClientAdapterDecorator::new));",
                        "builder.defaultStatusHandler(HttpStatusCode::is4xxClientError, this::ours);",
                        "template.setErrorHandler(ours);",
                        "try { stock.find(1L); } catch (HttpClientErrorException.NotFound e) { return null; }"):
            with self.subTest(handled=handled):
                config = "class Config {\n    Object set() {\n        %s\n    }\n}\n"
                client = self.CLIENT % "Optional<Stock>"
                self.assertEqual([], self.call_findings({"StockClient": client, "Config": config % handled}))
                self.assertEqual(1, len(self.call_findings({"StockClient": client, "Config": config % ("// " + handled)})))

    def test_a_client_that_a_library_sets_up_may_handle_the_404(self):
        """Public modules get theirs from a shared library that registers the decorator, some with no trace of it."""
        client = {"StockClient": self.CLIENT % "Optional<Stock>"}
        given = "class Clients {\n    StockClient stock(HttpServiceProxyFactory factory) {\n        return factory.createClient(StockClient.class);\n    }\n}\n"
        for setup in ("class Clients {}\n", given):
            self.assertEqual([], self.call_findings(client, setup))
        for setup in (given.replace("factory.create", "HttpServiceProxyFactory.builderFor(adapter).build().create"),
                      "class Clients extends AbstractHttpServiceRegistrar {}\n"):
            self.assertEqual(1, len(self.call_findings(client, setup)))
        # One factory of its own, and a library's by the bean's name.
        both = given.replace("(HttpServiceProxyFactory factory", '(@Qualifier("%s") HttpServiceProxyFactory factory').replace(
            "class Clients {\n", "class Clients {\n    HttpServiceProxyFactory strict() {\n        return HttpServiceProxyFactory.builderFor(a).build();\n    }\n")
        self.assertEqual([], self.call_findings(client, both % "shared"))
        self.assertEqual(1, len(self.call_findings(client, both % "strict")))
        named = "class Codes {\n    Object of() { return getTransactionStatus(1); }\n}\n"
        self.assertEqual(1, len(self.call_findings({**client, "Codes": named})), "onStatus( is a call of its own")

    def retried(self, annotation: str, body: str = "return client.find(id);", more: str = "") -> list[str]:
        return self.call_findings({"StockClient": self.CLIENT % "Stock", "StockService": f"""\
            package com.acme.shop.orders;

            @Service
            class StockService {{
                private final StockClient client;
                private final RestClient http;
                private final StockRepository repository;

                {annotation}
                public Stock stock(Long id) {{
                    {body}
                }}
                {more}
            }}
            """})

    def test_a_retry_of_every_failure_around_an_http_call_is_a_signal(self):
        says = ["StockService.java:9: StockService.stock retries every failure of an HTTP call, also a 400, which can't pass"]
        for annotation in ("@Retryable", "@Retryable(maxRetries = 3, delay = 500)", "@Retryable(includes = RuntimeException.class)",
                           "@Retryable(retryFor = {RestClientException.class, IOException.class}, maxAttempts = 3)",
                           '@Retryable(delayString = "${stock.delay:(1s)}", timeout = Duration.ofSeconds(3).toMillis())',
                           "@Retryable(maxAttempts = 10)", "@Retryable(notRecoverable = {IOException.class, TimeoutException.class})",
                           "@Retryable(HttpClientErrorException.class)", "@org.springframework.retry.annotation.Retryable",
                           "@Retryable\n                @Transactional(readOnly = true)"):
            with self.subTest(annotation=annotation):
                self.assertEqual(says, self.retried(annotation))
        self.assertEqual(says, self.retried("@Retryable", 'return http.get().uri("/stock").retrieve().body(Stock.class);'))
        self.assertEqual(says, self.retried("@Retryable", "return load(id);", "private Stock load(Long id) { return client.find(id); }"))
        self.assertEqual(says, self.retried("@Retryable", "try { return client.find(id); } catch (IllegalStateException e) { return null; }"))

    def test_a_retry_on_the_client_or_on_a_whole_class_is_a_signal_too(self):
        client = (self.CLIENT % "Stock").replace("@GetExchange", "@Retryable(maxRetries = 2)\n            @GetExchange")
        self.assertEqual(["StockClient.java:5: StockClient.find retries every failure of an HTTP call, also a 400, which can't pass"],
                         self.call_findings({"StockClient": client}))
        whole = (self.CLIENT % "Stock").replace("@HttpExchange", "@Retryable\n        @HttpExchange")
        self.assertEqual(["StockClient.java:3: StockClient retries every failure of an HTTP call, also a 400, which can't pass"],
                         self.call_findings({"StockClient": whole}))

    def test_a_retry_that_chooses_its_failures_is_no_signal(self):
        for annotation in ("@Retryable(includes = DependencyUnavailableException.class)",
                           "@Retryable(includes = {ResourceAccessException.class, HttpServerErrorException.class})",
                           "@Retryable(retryFor = HttpClientErrorException.TooManyRequests.class)",
                           "@Retryable(excludes = HttpClientErrorException.class)",
                           "@Retryable(predicate = Transient.class)", '@Retryable(exceptionExpression = "#{shouldRetry(#root)}")',
                           "@Retryable(maxRetries = 0)", "@Retryable(maxAttempts = 1)",
                           "@Retryable(retryFor = IOException.class, notRecoverable = RuntimeException.class)",
                           "// @Retryable", "@RetryableTopic"):
            with self.subTest(annotation=annotation):
                self.assertEqual([], self.retried(annotation))
        for body in ("return repository.findById(id);", 'log.info("client.find(id)"); return null;',
                     "try { return client.find(id); } catch (HttpClientErrorException e) { return null; }",
                     "try { return client.find(id); } catch (IOException | RestClientException e) { return null; }",
                     "try { return client.find(id); } catch (RestClientException e) { if (gone(e)) { return null; } throw e; }",
                     "return http.get().retrieve().onStatus(HttpStatusCode::is4xxClientError, this::refused).body(Stock.class);",
                     "return http.get().exchange((request, response) -> read(response));"):
            with self.subTest(body=body):
                self.assertEqual([], self.retried("@Retryable", body))

    def test_a_catch_that_throws_again_may_still_be_retried(self):
        """A retry of everything repeats the project's own exception as well. So does one that names Spring's, when that
        is the cause: both retry policies look through the causes."""
        rethrown = "try { return client.find(id); } catch (RestClientException e) { count(); throw e; }"
        caused = "try { return client.find(id); } catch (RestClientException e) { throw new Refused(id, e); }"
        translated = "try { return client.find(id); } catch (RestClientException e) { throw new Refused(e.getMessage()); }"
        for annotation, body, count in (("@Retryable", rethrown, 1), ("@Retryable(includes = RestClientException.class)", rethrown, 1),
                                        ("@Retryable", translated, 1), ("@Retryable(includes = RuntimeException.class)", translated, 1),
                                        ("@Retryable(includes = RestClientException.class)", caused, 1),
                                        ("@Retryable(includes = RestClientException.class)", translated, 0)):
            with self.subTest(annotation=annotation, body=body):
                self.assertEqual(count, len(self.retried(annotation, body)))

    def test_a_catch_that_never_sees_a_4xx_is_no_handling(self):
        for caught in ("ResourceAccessException", "HttpServerErrorException", "WebClientRequestException", "HttpTimeoutException",
                       "HttpMessageNotReadableException", "HttpClientErrorException.NotFound"):
            with self.subTest(caught=caught):
                self.assertEqual(1, len(self.retried("@Retryable", f"try {{ return client.find(id); }} catch ({caught} e) {{ return null; }}")))

    def test_a_retry_names_the_exceptions_of_its_own_client(self):
        call = "return {}.get().retrieve().body(Stock.class);"
        for annotation, body, count in (("@Retryable(includes = WebClientResponseException.class)", call.format("http"), 0),
                                        ("@Retryable(includes = RestClientResponseException.class)", call.format("http"), 1),
                                        ("@Retryable(includes = WebClientResponseException.class)", call.format("web"), 1),
                                        ("@Retryable(includes = RestClientResponseException.class)", call.format("web"), 0),
                                        ("@Retryable(includes = FeignException.class)", "return client.find(id);", 0),
                                        ("@Retryable(includes = WebClientResponseException.class)", "return client.find(id);", 1)):
            with self.subTest(annotation=annotation, body=body):
                self.assertEqual(count, len(self.retried(annotation, body, "private final WebClient web;")))
        feign = (self.CLIENT % "Stock").replace('@HttpExchange("/stock")', '@FeignClient("stock")').replace("@GetExchange", "@GetMapping").replace("@PostExchange", "@PostMapping")
        for named, count in (("FeignException", 1), ("RestClientException", 0)):
            retried = feign.replace("@GetMapping", f"@Retryable(retryFor = {named}.class)\n            @GetMapping")
            self.assertEqual(count, len(self.call_findings({"StockClient": retried})), named)

    def test_a_signal_names_the_type_around_the_method(self):
        nested = (self.CLIENT % "Optional<Stock>").replace("@PostExchange", "record Item(int n) {}\n\n            @GetExchange\n            Optional<Item> first();\n\n            @PostExchange")
        found = self.call_findings({"StockClient": nested})
        self.assertEqual(["StockClient.java:5: StockClient.find"], [one.split(" returns")[0] for one in found])
        before = nested.replace('@GetExchange("/{id}")', 'record Stock(int n) {}\n\n            @GetExchange("/{id}")')
        self.assertEqual(["StockClient.java:7: StockClient.find"], [one.split(" returns")[0] for one in self.call_findings({"StockClient": before})])

    def test_long_runs_of_text_take_no_time(self):
        """A blanked string is a run of spaces, and a generated file can hold a very long word."""
        client = "class A {\n    RestClient http;\n\n    @Retryable%s\n    void call() { http.get(); %s }\n}\n"
        for arguments, body in (("", "try { } catch (A" + " " * 20000 + "; } "), ("(" + "x" * 30000, ""),
                                ("", 'log("""\n' + " " * 30000 + '""");'), ("", "throw f(" + "(a, " * 10000)):
            with self.subTest(body=body[:20], arguments=arguments[:5]):
                start = time.monotonic()
                self.call_findings({"A": client % (arguments, body)})
                self.assertLess(time.monotonic() - start, 1)

    def test_what_a_failed_call_signal_is(self):
        self.retried("@Retryable")
        found = assess.remote_call_signals(self.root, BASE)
        write(self.root, {"src/main/java/com/acme/shop/orders/StockClient.java": self.CLIENT % "Optional<Stock>"})
        found += [finding for finding in assess.remote_call_signals(self.root, BASE) if finding["rule"] != found[0]["rule"]]
        self.assertEqual(["retry-repeats-every-failure", "optional-client-method-throws-on-404"], [one["rule"] for one in found])
        for finding in found:
            self.assertEqual(("correctness", "orders", "fix"), (finding["area"], finding["module"], assess.action_of(finding)))
            self.assertIn(finding["rule"], assess.FIXED_RULES)
            self.assertEqual("correctness", assess.rule_catalog()[finding["rule"]]["area"])
        self.assertIn("@Retryable", found[0]["excerpt"])

    def test_the_new_project_templates_raise_no_failed_call_signal(self):
        templates = ROOT / "plugins/springboot-architecture/skills/creating-springboot-projects/assets"
        for template in ("http-service-client", "resilience-service", "exception-handler"):
            subprocess.run([sys.executable, str(ROOT / "tests/harness-sample/materialize.py"), str(templates / f"{template}.java"),
                            str(self.root / "src/main/java"), f"PACKAGE={BASE}", "MODULE=orders", "NAME=Stock", "name=stock"],
                           check=True, capture_output=True)
        self.assertIn("@Retryable", (self.root / "src/main/java/com/acme/shop/orders/service/StockService.java").read_text(encoding="utf-8"))
        self.assertEqual([], assess.remote_call_signals(self.root, BASE))

    def retry_findings(self) -> list[str]:
        return [finding["detail"] for finding in assess.event_retry_signals(self.root)]

    def resubmitter(self, uses: str, call: str = "resubmit(ResubmissionOptions.defaults())"):
        write(self.root, {"src/main/java/com/acme/shop/orders/Retry.java": f"""\
            package com.acme.shop.orders;

            class Retry {{
                void run({uses} publications) {{
                    publications.{call};
                }}
            }}
            """})

    def test_a_registry_whose_failed_events_nothing_resubmits_is_a_signal(self):
        write(self.root, self.LISTENER)
        self.assertEqual(self.retry_findings(), [], "without a database registry nothing is stored to retry")
        write(self.root, self.REGISTRY)
        found = assess.event_retry_signals(self.root)
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0]["detail"].startswith("pom.xml:4: spring-modulith-starter-jdbc: event publications are "
                                                      "stored, but nothing resubmits"), found[0]["detail"])
        self.assertEqual((found[0]["area"], found[0]["module"], assess.action_of(found[0])),
                         ("correctness", "(build)", "fix"))
        self.assertIn("spring-modulith-starter-jdbc", found[0]["excerpt"])
        self.assertIn(found[0]["rule"], assess.FIXED_RULES)

    def test_a_registry_without_listeners_is_not_a_signal(self):
        write(self.root, {**self.REGISTRY, "src/main/java/com/acme/shop/orders/Quiet.java": """\
            package com.acme.shop.orders;

            class Quiet {
                /*
                @TransactionalEventListener
                void on(OrderPlaced event) {}
                */
            }
            """})
        self.assertEqual(self.retry_findings(), [])

    def test_a_commented_out_registry_dependency_is_not_declared(self):
        write(self.root, {**self.LISTENER, "pom.xml": """\
            <project>
              <dependencies>
                <!--
                <dependency><artifactId>spring-modulith-starter-jpa</artifactId></dependency>
                -->
                <dependency>
                  <artifactId>spring-modulith-starter-jdbc</artifactId>
                </dependency>
              </dependencies>
            </project>
            """})
        self.assertEqual([detail.split(": ")[0] + ": " + detail.split(": ")[1] for detail in self.retry_findings()],
                         ["pom.xml:7: spring-modulith-starter-jdbc"])
        write(self.root, {"pom.xml": "<project><!-- spring-modulith-starter-jdbc --></project>\n"})
        self.assertEqual(self.retry_findings(), [])

    def test_resubmitting_incomplete_publications_or_republishing_on_restart_retries_them(self):
        write(self.root, {**self.REGISTRY, **self.LISTENER})
        for call in ("resubmitIncompletePublications(event -> true)",
                     "resubmitIncompletePublicationsOlderThan(Duration.ofMinutes(5))"):
            self.resubmitter("IncompleteEventPublications", call)
            self.assertEqual(self.retry_findings(), [], call)
        self.resubmitter("Object")
        write(self.root, {"src/main/resources/application.properties":
                          "spring.modulith.events.republish-outstanding-events-on-restart=false\n"})
        self.assertEqual(len(self.retry_findings()), 1, "republishing switched off retries nothing")
        write(self.root, {"src/main/resources/application.properties":
                          "spring.modulith.events.republish-outstanding-events-on-restart=true\n"})
        self.assertEqual(self.retry_findings(), [])
        write(self.root, {"src/main/resources/application.properties":
                          "spring.modulith.republish-outstanding-events-on-restart=true\n"})
        self.assertEqual(self.retry_findings(), [], "Spring Modulith 1.x's key")

    def test_failed_publications_resubmitted_without_staleness_leave_a_crashed_instances_events(self):
        write(self.root, {**self.REGISTRY, **self.LISTENER})
        self.resubmitter("FailedEventPublications")
        missing = "spring.modulith.events.staleness.published, .processing, .resubmitted"
        self.assertTrue(self.retry_findings()[0].endswith(missing), self.retry_findings())
        self.resubmitter("IncompleteEventPublications",
                         "resubmitIncompletePublications(ResubmissionOptions.defaults())")
        self.assertTrue(self.retry_findings()[0].endswith(missing), "the options overload reads failed ones only")
        write(self.root, {"src/main/resources/application.yml": """\
            spring:
              modulith:
                events:
                  # staleness.processing: 5m is set per environment
                  staleness:
                    check-interval: 1m
            """})
        self.assertEqual(len(self.retry_findings()), 1, "a check interval alone doesn't switch the monitor on")
        for setting, why in (("{published: 5m, processing: 5m, resubmitted: 5m}", "flow style isn't read"),
                             ("\n            published: 5m\n            resubmitted: 5m\n            processing: 0s", "zero is off"),
                             ("\n            published: 5m\n            resubmitted: 5m\n            processing: ${STALE:0s}", "zero by default"),
                             ("\n            published: 5m\n            resubmitted: 5m", "PROCESSING is left"),
                             ("\n            processing: 5m\n            resubmitted: 5m", "PUBLISHED is left"),
                             ("\n            published: 5m\n            processing: 5m", "RESUBMITTED is left")):
            write(self.root, {"src/main/resources/application.yml":
                              f"spring:\n  modulith:\n    events:\n          staleness: {setting}\n"})
            self.assertEqual(len(self.retry_findings()), 1, why)
        write(self.root, {"src/main/resources/application.yml": """\
            spring:
              modulith:
                events:
                  staleness:
                    published: 5m
                    processing: ${STALE:5m}
                    resubmission: 5m
            """})
        self.assertEqual(self.retry_findings(), [], "2.0 and 2.1 also read resubmission")

    def test_each_profile_is_judged_with_the_base_settings_alone(self):
        write(self.root, {**self.REGISTRY, **self.LISTENER})
        self.resubmitter("FailedEventPublications")
        staleness = "spring.modulith.events.staleness."
        resources = "src/main/resources/application"
        write(self.root, {f"{resources}.properties": f"{staleness}resubmitted=5m\n",
                          f"{resources}-eu.properties": f"{staleness}published=5m\n",
                          f"{resources}-prod.properties": f"{staleness}processing=5m\n"})
        self.assertEqual(len(self.retry_findings()), 1, "two profiles don't add up to one")
        write(self.root, {f"{resources}-prod.properties": f"{staleness}processing=5m\n{staleness}published=5m\n"})
        self.assertEqual(self.retry_findings(), [], "prod with the base has all three")
        write(self.root, {f"{resources}-prod.properties": "",
                          f"{resources}-dev.properties":
                          "spring.modulith.events.republish-outstanding-events-on-restart=true\n"})
        self.assertEqual(len(self.retry_findings()), 1, "a development profile says nothing about production")

    def test_a_profile_that_switches_a_base_setting_off_is_reported(self):
        write(self.root, {**self.REGISTRY, **self.LISTENER})
        self.resubmitter("FailedEventPublications")
        staleness = "spring.modulith.events.staleness."
        resources = "src/main/resources/application"
        write(self.root, {f"{resources}.properties": "".join(f"{staleness}{name}=5m\n" for name in
                                                             ("published", "processing", "resubmitted"))})
        self.assertEqual(self.retry_findings(), [])
        for zero in ("0", "0ms", "PT0S", "P0D", "P0DT0S"):
            write(self.root, {f"{resources}-prod.properties": f"{staleness}resubmitted={zero}\n"})
            self.assertTrue(self.retry_findings()[0].endswith("staleness.resubmitted"), zero)
        for duration in ("10s", "PT10M", "P1D", "0.5h"):
            write(self.root, {f"{resources}-prod.properties": f"{staleness}resubmitted={duration}\n"})
            self.assertEqual(self.retry_findings(), [], duration)

    def test_a_byte_order_mark_does_not_hide_the_first_setting(self):
        write(self.root, {**self.REGISTRY, **self.LISTENER})
        for name, text in (("properties", "spring.modulith.events.republish-outstanding-events-on-restart=true\n"),
                           ("yml", "spring:\n  modulith:\n    events:\n"
                                   "      republish-outstanding-events-on-restart: true\n")):
            write(self.root, {f"src/main/resources/application.{name}": "\ufeff" + text})
            self.assertEqual(self.retry_findings(), [], name)
            (self.root / f"src/main/resources/application.{name}").unlink()

    def test_a_profile_is_a_development_one_when_every_alternative_needs_one(self):
        for profile in ("dev", "development", "localhost", "ci", "ci-test", "docker-dev", "dev | test", "dev & !cloud",
                        "dev & eu"):
            self.assertTrue(assess.development_only(profile), profile)
        for profile in ("prod", "latest", "cicd-prod", "prod | dev", "!dev", "!(dev | test)", "prod & !local",
                        "!dev | test", "!prod | dev"):
            self.assertFalse(assess.development_only(profile), profile)

    def test_a_folder_named_like_a_source_file_is_skipped(self):
        write(self.root, {**self.REGISTRY, **self.LISTENER, "src/main/java/com/acme/shop/Old.java/readme.txt": ""})
        self.assertEqual(len(self.retry_findings()), 1)

    def test_a_profile_document_inside_one_file_is_a_profile(self):
        write(self.root, {**self.REGISTRY, **self.LISTENER})
        for profile, count in (("dev", 1), ("prod", 0)):
            write(self.root, {"src/main/resources/application.yml": f"""\
                spring:
                  application:
                    name: shop
                ---
                spring:
                  config:
                    activate:
                      on-profile: {profile}
                  modulith:
                    events:
                      republish-outstanding-events-on-restart: true
                """})
            self.assertEqual(len(self.retry_findings()), count, profile)

    def test_reading_failed_publications_without_resubmitting_retries_nothing(self):
        write(self.root, {**self.REGISTRY, **self.LISTENER,
                          "src/main/java/com/acme/shop/orders/Admin.java": """\
            package com.acme.shop.orders;

            class Admin {
                int failed(FailedEventPublications publications) {
                    return publications.findAll().size();
                }
            }
            """})
        self.assertIn("nothing resubmits", self.retry_findings()[0])

    def test_a_config_folder_and_commented_gradle_dependencies_are_skipped(self):
        write(self.root, {**self.LISTENER, "src/main/resources/application-docs/readme.txt": "",
                          "build.gradle": """\
            // implementation 'org.springframework.modulith:spring-modulith-starter-jpa'
            /* implementation 'org.springframework.modulith:spring-modulith-starter-jpa'
            */
            """})
        self.assertEqual(self.retry_findings(), [])
        write(self.root, {"build.gradle": """\
            // the event registry
            implementation 'org.springframework.modulith:spring-modulith-starter-jdbc'
            """})
        self.assertTrue(self.retry_findings()[0].startswith("build.gradle:2: spring-modulith-starter-jdbc"))

    def test_a_resubmitter_named_only_in_a_comment_retries_nothing(self):
        write(self.root, {**self.REGISTRY, **self.LISTENER})
        self.resubmitter("Object")
        write(self.root, {"src/main/java/com/acme/shop/orders/Later.java": """\
            package com.acme.shop.orders;

            // TODO call IncompleteEventPublications from a job
            class Later {}
            """})
        self.assertEqual(len(self.retry_findings()), 1)

    def test_a_whole_table_count_in_a_spring_test_is_a_signal(self):
        write(self.root, {
            "src/test/java/com/acme/shop/IntegrationTest.java":
                "package com.acme.shop;\n\n@SpringBootTest\npublic @interface IntegrationTest {}\n",
            "src/test/java/com/acme/shop/orders/OrderApiTests.java": """            package com.acme.shop.orders;

            @IntegrationTest
            class OrderApiTests {
                @Test
                void countsEveryOrder() {
                    assertThat(orders.count()).isEqualTo(1);
                }

                @Test
                void countsWithSql() {
                    assertThat(jdbc.sql("select count(*) from orders").query(Integer.class).single()).isEqualTo(1);
                }

                @Test
                void addsNone() {
                    long before = orders.count();
                    assertThat(orders.count()).isEqualTo(before);
                    assertThat(orders.count()).isEqualTo(0 + before);
                }

                @Test
                void findsItsOwnOrder() {
                    assertThat(orders.findById(id)).isPresent();
                    assertThat(jdbc.sql("select count(*) from orders where id = ?").param(id).query(Integer.class).single()).isEqualTo(1);
                }
            }
            """,
            "src/test/java/com/acme/shop/orders/CartTests.java": """            package com.acme.shop.orders;

            class CartTests {
                @Test
                void countsItems() {
                    assertThat(cart.count()).isEqualTo(1);
                }
            }
            """})
        found = [finding["detail"] for finding in assess.test_signals(self.root, BASE)
                 if finding["rule"] == "test-counts-the-whole-table"]
        self.assertEqual([detail.rsplit(": ", 1)[1] for detail in found],
                         ["OrderApiTests.countsEveryOrder()", "OrderApiTests.countsWithSql()"])

    def unasserted(self) -> list[str]:
        return [finding["detail"].split(": ")[1] for finding in assess.test_signals(self.root, BASE)
                if finding["rule"] == "test-without-assertion"]

    def test_a_java_assert_and_a_scenario_that_waits_are_assertions(self):
        write(self.root, {"src/test/java/com/acme/shop/orders/OrderTests.java": """\
            class OrderTests {
                @Test
                void asserts() { assert !orders.isEmpty(); }

                @Test
                void waitsForAChange(Scenario scenario) {
                    scenario.publish(event).andWaitForStateChange(() -> orders.find());
                }

                @Test
                void waitsForAnEvent(Scenario scenario) {
                    scenario.publish(event).andWaitForEventOfType(Done.class).toArrive();
                }

                @Test
                void staysQuiet(Scenario scenario) {
                    scenario.publish(event).andWaitForEventOfType(Done.class).notToArrive();
                }

                @Test
                void neverRuns(Scenario scenario) { scenario.publish(event).andWaitForEventOfType(Done.class); }
            }
            """})
        self.assertEqual(["OrderTests.neverRuns()"], self.unasserted())

    def test_an_assertion_belongs_to_the_test_that_makes_it(self):
        write(self.root, {"src/test/java/com/acme/shop/orders/OrderTests.java": """\
            class OrderTests {
                static Stream<String> dates() { return Stream.of("today"); }

                @ParameterizedTest
                @MethodSource("dates")
                void dates(String value) { assertThat(value).isNotEmpty(); }

                static Stream<String> names() { assertThat(source).isNotNull(); return source.stream(); }

                @ParameterizedTest
                @MethodSource("names")
                void names(String value) { service.save(value); }

                @Test
                void braceInAString() {
                    request.header("frame", "x}");
                    request.header("quote", "\\"}");
                    request.header("close", '}');
                    response.andExpect(status().isOk());
                }

                @Test
                void braceInATextBlock() {
                    send(\"\"\"
                        } } \\\"\"\" }
                        \"\"\");
                    assertThat(reply).isNotNull();
                }

                @Test
                void quoted() { logger.info("assertThat(x)"); }

                @Test
                void noCheck() { service.save(); }
            }
            """})
        self.assertEqual(["OrderTests.names()", "OrderTests.quoted()", "OrderTests.noCheck()"], self.unasserted())

    PAGES = {"src/test/java/com/acme/shop/ui/OrderPage.java": """\
            class OrderPage extends Page {
                void showsTotal(String total) { assertThat(text("total")).isEqualTo(total); }
                void open() { browser.open("/orders"); }
                void showsPaid() { showsTotal("0"); }
            }
            """, "src/test/java/com/acme/shop/ui/Page.java": """\
            abstract class Page {
                void hasTitle(String title) { assertEquals(title, browser.title()); }
                void login() { browser.open("/login"); }
            }
            """, "src/test/java/com/acme/shop/ui/UiTest.java": """\
            abstract class UiTest {
                void loggedIn() { assertThat(session).isNotNull(); }
                void clean() { database.clean(); }
            }
            """}

    def ui_test(self, body: str) -> list[str]:
        write(self.root, {**self.PAGES, "src/test/java/com/acme/shop/ui/OrderUiTests.java": f"""\
            class OrderUiTests extends UiTest {{
                private final OrderPage page = new OrderPage();

                @Test
                void test() {{ {body} }}
            }}
            """})
        return self.unasserted()

    def test_a_check_in_a_page_object_or_a_base_class_is_an_assertion(self):
        for body in ('page.showsTotal("10");', "page.showsPaid();", 'page.hasTitle("Orders");', "loggedIn();",
                     'OrderPage other = open(); other.showsTotal("10");', 'new OrderPage().showsTotal("10");'):
            with self.subTest(body=body):
                self.assertEqual([], self.ui_test(body))

    def test_a_helper_elsewhere_that_checks_nothing_is_no_assertion(self):
        for body in ("page.open();", "page.login();", "clean();", "menu.showsTotal(total);", "showsTotal(total);",
                     'log("page.showsTotal(1)");'):
            with self.subTest(body=body):
                self.assertEqual(["OrderUiTests.test()"], self.ui_test(body))

    def test_the_nearest_helper_decides_and_every_overload_must_check(self):
        helpers = "void checked(int a) { assertTrue(ok); }\nvoid checked() { checked(1); }"
        for more, body, flagged in (
                ("void loggedIn() { log(); }", "loggedIn();", True), ("", "super.loggedIn();", False),
                ("void loggedIn() { super.loggedIn(); }", "loggedIn();", False), ("void clean() { super.clean(); }", "clean();", True),
                ("void clean() { assertTrue(ok); }", "super.clean();", True),
                ("", "mvc.perform(get(url)).andExpectAll(status().isOk());", False),
                ("void both() { assertTrue(ok); }\nvoid both(int a) { run(a); }", "both(1);", True),
                (helpers, "checked();", False), (helpers, "checked(1);", False),
                ("void showsTotal(String t) { assertTrue(ok); }", "page.open(); menu.showsTotal(t);", False),
                ("void open() { assertTrue(ok); }", "page.open();", True),
                ("Totals totals(int a) { return t; }\nvoid add(int a) { assertTrue(ok); }", "totals(1).add(2);", False)):
            with self.subTest(more=more, body=body):
                write(self.root, {**self.PAGES, "src/test/java/com/acme/shop/ui/OrderUiTests.java": f"""\
                    class OrderUiTests extends UiTest {{
                        private final OrderPage page = new OrderPage();
                        {more}

                        @Test
                        void test() {{ {body} }}
                    }}
                    """})
                self.assertEqual(["OrderUiTests.test()"] if flagged else [], self.unasserted())

    def test_a_long_text_block_does_not_stall_the_scan(self):
        lines = " ".join(["row"] * 3) + "\n"
        write(self.root, {"src/test/java/com/acme/shop/orders/LongTests.java":
                          'class LongTests {\n    @Test\n    void loads() { load("""\n' + lines * 20000 + '""");\n    }\n}\n'})
        started = time.perf_counter()
        self.assertEqual(["LongTests.loads()"], self.unasserted())
        self.assertLess(time.perf_counter() - started, 3)

    def test_a_helper_class_whose_name_two_files_share_is_the_nearest_ones(self):
        other = "class OrderPage {\n    void showsTotal(String t) {}\n}\n"
        write(self.root, {"src/test/java/com/acme/shop/admin/OrderPage.java": other})
        self.assertEqual([], self.ui_test('page.showsTotal("10");'), "its own package's")
        test = "class {0} {{\n    OrderPage page;\n\n    @Test\n    void test() {{ page.showsTotal(total); }}\n}}\n"
        write(self.root, {"src/test/java/com/acme/shop/orders/TotalTests.java": test.format("TotalTests"),
                          "src/integrationTest/java/com/acme/shop/admin/OrderPage.java": other.replace("{}", "{ assertThat(t).isNotNull(); }"),
                          "src/integrationTest/java/com/acme/shop/orders/TotalIT.java": test.format("TotalIT")})
        self.assertEqual(["TotalTests.test()"], self.unasserted(), "two in its folder: neither is followed")

    def test_a_base_class_belongs_to_the_folder_that_has_it(self):
        for folder, annotation in (("test", "@WebMvcTest"), ("integrationTest", "@SpringBootTest")):
            write(self.root, {f"src/{folder}/java/com/acme/shop/BaseTests.java": f"{annotation}\nabstract class BaseTests {{}}\n",
                              f"src/{folder}/java/com/acme/shop/orders/OrderTests.java": "class OrderTests extends BaseTests {}\n"})
        self.assertEqual({("@WebMvcTest",): 1, ("@SpringBootTest",): 1},
                         {tuple(shape["settings"]): len(shape["classes"]) for shape in assess.test_contexts(self.root)["shapes"]})

    def test_tests_that_assert_little_are_signals(self):
        write(self.root, {"src/test/java/com/acme/shop/orders/OrderTests.java": """            package com.acme.shop.orders;

            class OrderTests {
                @Test
                void placesAnOrder() {
                    orders.place(order);
                }

                @Test
                void totalComesFromTheMock() {
                    when(prices.total()).thenReturn(42);
                    assertEquals(42, orders.total());
                }

                @Test
                void totalAddsTax() {
                    when(prices.total()).thenReturn(40);
                    assertEquals(42, orders.total());
                }

                @Test
                void rejectsBadInput() {
                    try {
                        orders.place(null);
                    } catch (IllegalArgumentException expected) {
                        // fine
                    }
                    assertThrows(Exception.class, () -> orders.place(null));
                }

                @Test
                void runsOnLinux() {
                    assumeTrue(isLinux());
                    checkPlaced(orders.place(order));
                }

                private void checkPlaced(Order order) {
                    assertThat(order.placed()).isTrue();
                }

                @Property
                boolean holds(@ForAll int a) {
                    return a == a;
                }

                @Test
                void modulesKeepToThemselves() {
                    MODULES.check(productionClasses);
                }

                @Test
                void callsTheApi() {
                    client.get("http://shop.test/orders"); assertThat(client.calls()).isOne();
                }

                @Test(expected = IllegalStateException.class)
                public void refusesAClosedOrder() {
                    orders.place(closed);
                }

                @ParameterizedTest
                @ValueSource(booleans = {true, false})
                void togglesTheFlag(boolean on) {
                    orders.toggle(on);
                }
            }
            """})
        findings = assess.test_signals(self.root, BASE)
        self.assertEqual([(finding["rule"], finding["detail"].split(": ")[1]) for finding in findings],
                         [("test-without-assertion", "OrderTests.placesAnOrder()"),
                          ("test-echoes-mock", "OrderTests.totalComesFromTheMock()"),
                          ("test-swallows-exception", "OrderTests.rejectsBadInput()"),
                          ("test-expects-any-exception", "OrderTests.rejectsBadInput()"),
                          ("test-assumes", "OrderTests.runsOnLinux()"),
                          ("test-without-assertion", "OrderTests.togglesTheFlag()")])
        self.assertEqual({finding["area"] for finding in findings}, {"tests"})
        self.assertEqual(findings[0]["detail"].split(":")[1], "4")

    def test_tests_are_read_from_every_folder_that_has_them(self):
        write(self.root, {
            "src/main/java/com/acme/shop/orders/Nightly.java": "class Nightly {\n    @Scheduled(cron = \"0\")\n    void run() {}\n}\n",
            "src/main/java/com/acme/shop/orders/Hourly.java": "class Hourly {\n    @Scheduled(cron = \"0\")\n    void run() {}\n}\n",
            "src/main/java/com/acme/shop/orders/Weekly.java": "class Weekly {\n    @Scheduled(cron = \"0\")\n    void run() {}\n}\n",
            "src/integrationTest/java/com/acme/shop/orders/NightlyIT.java":
                "@SpringBootTest\nclass NightlyIT {\n    Nightly nightly;\n\n    @Test\n    void runs() {\n        nightly.run();\n    }\n}\n",
            "src/it/kotlin/com/acme/shop/orders/HourlyIT.kt": "import com.acme.shop.orders.Weekly\n\nclass HourlyIT {\n    @Test\n    fun runs() { Hourly().run() }\n}\n",
            "src/generated/java/com/acme/shop/orders/Jobs.java": "class Jobs {\n    Weekly weekly;\n}\n"})
        self.assertEqual(["Weekly.run() runs @Scheduled"], self.background_findings(), "generated code is no test")
        self.assertEqual({"orders": 1}, assess.test_counts(self.root, BASE))
        self.assertEqual(1, assess.test_contexts(self.root)["spring_test_classes"])
        self.assertEqual([("test-without-assertion", "orders")],
                         [(finding["rule"], finding["module"]) for finding in assess.test_signals(self.root, BASE)])

    def test_the_folders_the_gates_never_see_are_the_ones_the_test_task_doesnt_compile(self):
        test = "class {} {{\n    @Test\n    void runs() {{}}\n}}\n"
        write(self.root, {f"src/{folder}/java/com/acme/shop/{name}.java": test.format(name) for folder, name in (
            ("test", "OrderTests"), ("integrationTest", "OrderIT"), ("it", "StockIT"))})
        write(self.root, {"src/testFixtures/java/com/acme/shop/Orders.java": "class Orders {}\n"})
        self.assertEqual([], assess.folders_not_gated(self.root), "nothing is known where no class is found")
        for name in ("OrderTests", "StockIT"):
            write(self.root, {f"build/classes/java/test/com/acme/shop/{name}.class": ""})
        self.assertEqual(["src/integrationTest"], assess.folders_not_gated(self.root))
        self.assertIn("NOT COVERED: what the gates would say about the tests in src/integrationTest",
                      assess.brief({**modules_report([], {}), "folders_not_gated": ["src/integrationTest"]}))

    def test_each_distinct_test_configuration_is_a_context(self):
        write(self.root, {
            "src/test/java/com/acme/shop/ATests.java": "@SpringBootTest\nclass ATests {}\n",
            "src/test/java/com/acme/shop/BTests.java": "@SpringBootTest\nclass BTests {}\n",
            "src/test/java/com/acme/shop/CTests.java":
                "@SpringBootTest\n@DirtiesContext\nclass CTests {\n    @MockitoBean\n    private Orders orders;\n}\n",
            "src/test/java/com/acme/shop/DTests.java": "@WebMvcTest(X.class)\nclass DTests {}\n",
            "src/test/java/com/acme/shop/Plain.java": "class Plain {}\n"})
        contexts = assess.test_contexts(self.root)
        self.assertEqual({key: contexts[key] for key in ("spring_test_classes", "distinct_contexts", "dirties_context",
                                                         "full_contexts")},
                         {"spring_test_classes": 4, "distinct_contexts": 3, "dirties_context": 1, "full_contexts": 2})
        self.assertEqual(contexts["shapes"][0], {"classes": ["src/test/java/com/acme/shop/ATests.java",
                                                             "src/test/java/com/acme/shop/BTests.java"],
                                                 "settings": ["@SpringBootTest"]})
        # Profiles over several lines are told apart; the same profile spaced differently is one configuration.
        write(self.root, {
            "src/test/java/com/acme/shop/ETests.java": '@SpringBootTest\n@ActiveProfiles({\n    "a"\n})\nclass ETests {}\n',
            "src/test/java/com/acme/shop/FTests.java": '@SpringBootTest\n@ActiveProfiles({\n    "b"\n})\nclass FTests {}\n',
            "src/test/java/com/acme/shop/GTests.java": '@SpringBootTest\n@ActiveProfiles({ "a" })\nclass GTests {}\n'})
        self.assertEqual(assess.test_contexts(self.root)["distinct_contexts"], 5)

    def test_a_mock_is_known_by_the_type_it_replaces(self):
        header = "@SpringBootTest\n"
        write(self.root, {
            "src/test/java/com/acme/shop/ATests.java":
                f'{header}@MockitoBean(name = "orders", types = Orders.class)\nclass ATests {{}}\n',
            "src/test/java/com/acme/shop/BTests.java":
                f"{header}@MockitoBean(types = {{\n    Orders.class, com.acme.shop.Stock.class\n}})\nclass BTests {{}}\n",
            "src/test/java/com/acme/shop/CTests.java":
                f"{header}class CTests {{\n    @MockitoBean private Clock clock;\n    @Autowired\n    Orders orders;\n}}\n",
            "src/test/java/com/acme/shop/DTests.java":
                f'{header}class DTests {{\n    @MockitoSpyBean\n    @Qualifier("a")\n    protected Map<String, Stock> stock;\n}}\n'})
        self.assertEqual({Path(shape["classes"][0]).stem: shape["settings"]
                          for shape in assess.test_contexts(self.root)["shapes"]},
                         {"ATests": ["@MockitoBean Orders", "@SpringBootTest"],
                          "BTests": ["@MockitoBean Orders", "@MockitoBean Stock", "@SpringBootTest"],
                          "CTests": ["@MockitoBean Clock", "@SpringBootTest"],
                          "DTests": ["@MockitoSpyBean Map<String, Stock>", "@SpringBootTest"]})

    def test_a_class_with_its_own_dynamic_properties_is_a_context_of_its_own(self):
        # Spring keys a context on the @DynamicPropertySource methods and @ServiceConnection fields a class declares,
        # so equal annotations don't make two such classes share one; subclasses of one base do.
        dynamic = "    @DynamicPropertySource\n    static void db(DynamicPropertyRegistry registry) {}\n"
        write(self.root, {
            "src/test/java/com/acme/shop/ContainerBase.java":
                f"@SpringBootTest\nabstract class ContainerBase {{\n{dynamic}}}\n",
            "src/test/java/com/acme/shop/ATests.java": f"@SpringBootTest\nclass ATests {{\n{dynamic}}}\n",
            "src/test/java/com/acme/shop/BTests.java": f"@SpringBootTest\nclass BTests {{\n{dynamic}}}\n",
            "src/test/java/com/acme/shop/CTests.java": "class CTests extends ContainerBase {}\n",
            "src/test/java/com/acme/shop/DTests.java": "class DTests extends ContainerBase {}\n",
            "src/test/java/com/acme/shop/ETests.java":
                "@SpringBootTest\nclass ETests {\n    @Container\n    @ServiceConnection\n"
                "    static PostgreSQLContainer<?> db = new PostgreSQLContainer<>(\"postgres\");\n}\n",
            "src/test/java/com/acme/shop/FTests.java": "@SpringBootTest\nclass FTests {}\n"})
        contexts = assess.test_contexts(self.root)
        self.assertEqual((contexts["spring_test_classes"], contexts["distinct_contexts"]), (6, 5))
        self.assertIn({"classes": ["src/test/java/com/acme/shop/CTests.java", "src/test/java/com/acme/shop/DTests.java"],
                       "settings": ["@DynamicPropertySource in ContainerBase", "@SpringBootTest"]},
                      contexts["shapes"])

    def test_a_whole_application_test_of_repositories_alone_is_a_signal(self):
        repository = "    @Autowired\n    OrderRepository orders;\n"
        test = "    @Test\n    void finds() {\n        assertThat(orders.findAll()).isEmpty();\n    }\n"
        write(self.root, {
            "src/main/java/com/acme/shop/orders/OrderRepository.java":
                "package com.acme.shop.orders;\n\n@Repository\nclass OrderRepository {}\n",
            "src/main/java/com/acme/shop/orders/SweepCursor.java":
                "package com.acme.shop.orders;\n\n@Repository\npublic class SweepCursor {}\n",
            "src/main/java/com/acme/shop/orders/Orders.java":
                "package com.acme.shop.orders;\n\n@Service\nclass Orders {}\n",
            "src/test/java/com/acme/shop/orders/OrderRepositoryTests.java":
                "package com.acme.shop.orders;\n\n@SpringBootTest\n@ActiveProfiles(\"test\")\n"
                f"class OrderRepositoryTests {{\n{repository}    @Autowired\n"
                "    @org.springframework.beans.factory.annotation.Qualifier(\"orders\")\n"
                f"    private JdbcClient jdbc;\n\n{test}}}\n",
            "src/test/java/com/acme/shop/orders/SweepCursorTests.java":
                "package com.acme.shop.orders;\n\n@SpringBootTest\nclass SweepCursorTests {\n"
                f"    @Autowired\n    SweepCursor cursor;\n\n    @DynamicPropertySource\n"
                f"    static void db(DynamicPropertyRegistry registry) {{}}\n\n{test}}}\n",
            "src/test/java/com/acme/shop/orders/OrdersTests.java":
                f"package com.acme.shop.orders;\n\n@SpringBootTest\nclass OrdersTests {{\n{repository}"
                f"    @Autowired\n    Orders service;\n\n{test}}}\n",
            "src/test/java/com/acme/shop/orders/OrderApiTests.java":
                "package com.acme.shop.orders;\n\n@SpringBootTest\n@AutoConfigureMockMvc\nclass OrderApiTests {\n"
                f"{repository}    @Autowired\n    MockMvcTester mvc;\n\n{test}}}\n",
            "src/test/java/com/acme/shop/WebBase.java":
                "package com.acme.shop;\n\n@SpringBootTest\nabstract class WebBase {\n"
                "    @Autowired\n    protected MockMvcTester mvc;\n}\n",
            "src/test/java/com/acme/shop/orders/InheritedWebTests.java":
                f"package com.acme.shop.orders;\n\nclass InheritedWebTests extends WebBase {{\n{repository}\n{test}}}\n",
            "src/test/java/com/acme/shop/orders/OrderSliceTests.java":
                f"package com.acme.shop.orders;\n\n@DataJdbcTest\nclass OrderSliceTests {{\n{repository}\n{test}}}\n",
            "src/test/java/com/acme/shop/orders/SchemaTests.java":
                "package com.acme.shop.orders;\n\n@SpringBootTest\nclass SchemaTests {\n"
                f"    @Autowired\n    JdbcClient jdbc;\n\n{test}}}\n",
            # Sharing the API tests' context costs it nothing, and a slice would add one.
            "src/test/java/com/acme/shop/IntegrationTest.java":
                "package com.acme.shop;\n\n@Retention(RUNTIME)\n@SpringBootTest\npublic @interface IntegrationTest {}\n",
            "src/test/java/com/acme/shop/orders/SharedRepositoryTests.java":
                f"package com.acme.shop.orders;\n\n@IntegrationTest\nclass SharedRepositoryTests {{\n{repository}\n{test}}}\n",
            "src/test/java/com/acme/shop/orders/SharedApiTests.java":
                "package com.acme.shop.orders;\n\n@IntegrationTest\nclass SharedApiTests {\n"
                f"    @Autowired\n    RestTestClient client;\n\n{test}}}\n"})
        found = [finding for finding in assess.test_signals(self.root, BASE)
                 if finding["rule"] == "whole-application-repository-test"]
        self.assertEqual([finding["detail"] for finding in found],
                         ["src/test/java/com/acme/shop/orders/OrderRepositoryTests.java:5: OrderRepositoryTests",
                          "src/test/java/com/acme/shop/orders/SweepCursorTests.java:4: SweepCursorTests"])
        self.assertEqual({finding["area"] for finding in found}, {"tests"})
        self.assertIn("JdbcClient jdbc", found[0]["excerpt"])
        # Moving the class changes its setup, not its assertions, and what it costs is startup time.
        self.assertEqual((assess.action_of(found[0]), assess.test_group(found[0]["rule"])), ("fix", "slow"))

    def test_inherited_and_composed_settings_that_are_equal_are_one_shape(self):
        write(self.root, {
            "src/test/java/com/acme/shop/ShopTest.java":
                '@Retention(RUNTIME)\n@SpringBootTest\n@ActiveProfiles("x")\npublic @interface ShopTest {}\n',
            "src/test/java/com/acme/shop/SharedBase.java":
                '@SpringBootTest\n@ActiveProfiles("x")\nabstract class SharedBase {}\n',
            "src/test/java/com/acme/shop/ATests.java": "@ShopTest\nclass ATests {}\n",
            "src/test/java/com/acme/shop/BTests.java": "class BTests extends SharedBase {}\n",
            "src/test/java/com/acme/shop/CTests.java": '@SpringBootTest\n@ActiveProfiles("x")\nclass CTests {}\n'})
        contexts = assess.test_contexts(self.root)
        self.assertEqual((contexts["spring_test_classes"], contexts["full_contexts"]), (3, 1))
        self.assertEqual(contexts["shapes"], [{"classes": ["src/test/java/com/acme/shop/ATests.java",
                                                           "src/test/java/com/acme/shop/BTests.java",
                                                           "src/test/java/com/acme/shop/CTests.java"],
                                               "settings": ['@ActiveProfiles("x")', "@SpringBootTest"]}])

    def test_assess_counts_spring_tests_without_the_lock(self):
        write(self.root, {
            "src/test/java/com/acme/shop/IntegrationTest.java":
                '@Retention(RUNTIME)\n@SpringBootTest\n@ResourceLock("spring-context")\npublic @interface IntegrationTest {}\n',
            "src/test/java/com/acme/shop/LockedTests.java": "@IntegrationTest\nclass LockedTests {}\n",
            "src/test/java/com/acme/shop/IsolatedTests.java": "@SpringBootTest\n@Isolated\nclass IsolatedTests {}\n",
            "src/test/java/com/acme/shop/UnlockedTests.java": "@SpringBootTest\nclass UnlockedTests {}\n",
            "src/test/java/com/acme/shop/OtherLockTests.java":
                '@SpringBootTest\n@ResourceLock("other")\nclass OtherLockTests {}\n',
            "src/test/java/com/acme/shop/QualifiedTests.java":
                '@org.junit.jupiter.api.parallel.ResourceLock("spring-context")\n@SpringBootTest\nclass QualifiedTests {}\n',
            "src/test/java/com/acme/shop/PlainTests.java": "class PlainTests {}\n"})
        contexts = assess.test_contexts(self.root)
        self.assertEqual(contexts["without_context_lock"], ["src/test/java/com/acme/shop/OtherLockTests.java",
                                                            "src/test/java/com/acme/shop/UnlockedTests.java"])
        self.assertEqual(contexts["distinct_contexts"], 1, "a lock doesn't change the context")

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

    def test_churn_counts_a_project_in_a_subfolder_of_its_repository(self):
        write(self.root, {"backend/src/main/java/com/acme/shop/orders/A.java": "a", "frontend/app.ts": "f"})
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "c"],
                       cwd=self.root, check=True)
        self.assertEqual(assess.churn(self.root / "backend", BASE, 90), {"orders": 1})


def finding(rule: str, module: str, number: int, kind: str = "gate") -> dict:
    area = "comments" if kind == "signal" and not rule.startswith("test-") else "tests"
    return {"id": f"{rule}-{module}-{number}", "kind": kind, "area": area, "module": module, "rule": rule,
            "detail": f"{rule} {number}"}


def report_of(findings: list[dict], tests: dict[str, int], note: str = "") -> dict:
    return {"findings": findings, "work_items": assess.work_items(findings), "build_note": note,
            "modules": [{"module": module, "tests": count} for module, count in tests.items()]}


def modules_report(findings: list[dict], churned: dict[str, int], density: dict | None = None) -> dict:
    return {"project": "shop", "commit": "abc", "base_package": BASE, "generated": "now", "days": 90,
            "build_note": "", "test_contexts": {}, "findings": findings, "work_items": assess.work_items(findings),
            "modules": assess.summarise(findings, churned, density or {}, {})}


def module_row(page: str, module: str) -> str:
    """The grid row of one module on the Modules tab."""
    return page.split(f'<tr data-about="module:{module}"')[1].split("</tr>")[0]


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

    def test_the_comments_to_prune_in_a_module_are_one_item_whose_id_survives_partial_fixes(self):
        both = assess.work_items([finding("workaround-comment", "orders", 1, "signal"),
                                  finding("commented-out-code", "orders", 1, "signal"),
                                  finding("suppression", "orders", 1, "signal")])
        self.assertEqual([(item["rule"], item["count"], item["action"]) for item in both],
                         [("comments.prune", 3, "prune")])
        left = assess.work_items([finding("suppression", "orders", 1, "signal")])
        self.assertEqual(left[0]["id"], both[0]["id"])
        self.assertEqual(assess.rule_catalog()["comments.prune"]["title"], "Comments to prune")

    def test_test_methods_are_counted_per_module(self):
        root = Path(tempfile.mkdtemp())
        write(root, {"src/test/java/com/acme/shop/orders/OrderTests.java":
                     "class OrderTests {\n    @Test\n    void a() {}\n    @ParameterizedTest\n    void b() {}\n}\n",
                     "src/test/java/com/acme/shop/catalog/CatalogTests.java":
                         "class CatalogTests {\n    @Test void a() {}\n}\n"})
        self.assertEqual(assess.test_counts(root, BASE), {"orders": 2, "catalog": 1})


class CauseTests(unittest.TestCase):

    def setUp(self):
        def breach(number: int, module: str, reached: str) -> dict:
            return {"id": f"m{number}", "kind": "gate", "area": "modules", "module": module,
                    "rule": "ModuleBoundariesTests.internal",
                    "detail": f"Module 'modules' depends on non-exposed type com.acme.shop.common.{reached} within "
                              f"module 'common'! Method <com.acme.shop.modules.{module}.A.b()> calls it"}
        self.findings = [breach(1, "billing", "Audit"), breach(2, "orders", "Audit"), breach(3, "orders", "Page"),
                         finding("CodeRulesTests.timeComesFromAClock", "orders", 1),
                         finding("CodeRulesTests.timeComesFromAClock", "billing", 1),
                         {**finding("NullAway", "orders", 1), "detail": "src/main/java/com/acme/shop/orders/a/A.java is "
                                                                         "rejected by NullAway today"},
                         finding("CodeRulesTests.x", "orders", 1)]
        self.report = {"project": "shop", "commit": "abc", "base_package": BASE, "build_note": "",
                       "build_warning": "", "modules": [{"module": "orders"}, {"module": "billing"}],
                       "findings": self.findings, "work_items": assess.work_items(self.findings)}

    def test_findings_group_by_what_one_change_fixes(self):
        grouped = assess.causes(self.findings)
        self.assertEqual([(entry["rule"], entry["cause"], entry["count"]) for entry in grouped],
                         [("CodeRulesTests.timeComesFromAClock", "everywhere", 2),
                          ("ModuleBoundariesTests.internal", "uses Audit", 2),
                          ("CodeRulesTests.x", "orders", 1), ("ModuleBoundariesTests.internal", "uses Page", 1),
                          ("NullAway", "com.acme.shop.orders.a", 1)])
        self.assertEqual(grouped[1]["modules"], {"billing": 1, "orders": 1})
        self.assertEqual(grouped[0]["id"], assess.causes(self.findings[3:5])[0]["id"])

    def test_the_brief_lists_causes_with_an_example_and_show_lists_their_findings(self):
        text = assess.brief(self.report, limit=3)
        self.assertIn("2 Time comes from a clock [CodeRulesTests.timeComesFromAClock]: everywhere; orders 1, billing 1",
                      text)
        self.assertIn("    e.g. Module 'modules' depends on non-exposed type Audit", text)
        self.assertIn("Smaller causes, 2 in all", text)
        self.assertIn("  ModuleBoundariesTests.internal: 1 causes, 1 findings", text)
        cause = assess.causes(self.findings)[1]["id"]
        self.assertEqual([line.split()[0] for line in assess.show(self.report, cause).splitlines()], ["m1", "m2"])
        self.assertEqual(len(assess.show(self.report, "ModuleBoundariesTests").splitlines()), 3)
        with self.assertRaises(SystemExit):
            assess.show(self.report, "C-nothing")

    def test_the_brief_starts_with_what_can_misbehave_and_leaves_undeclared_modules_for_last(self):
        runtime = {**finding("CodeRulesTests.transactionsDontWaitOnRemoteCalls", "orders", 1), "area": "correctness"}
        report = {**self.report, "findings": [*self.findings, runtime], "module_api_declared": False}
        rules = [line.split("[")[1].split("]")[0] for line in assess.brief(report).splitlines() if line.startswith("C-")]
        self.assertEqual("CodeRulesTests.transactionsDontWaitOnRemoteCalls", rules[0])
        self.assertEqual(["ModuleBoundariesTests.internal"] * 2, rules[-2:])
        boundary = {entry["id"] for entry in assess.causes(report["findings"])
                    if entry["rule"].startswith("ModuleBoundariesTests.")}
        self.assertFalse(boundary & set(assess.must_check(report)))
        self.assertTrue(boundary & set(assess.must_check({**report, "module_api_declared": True})))

    def test_the_counts_start_from_causes_since_one_cause_is_one_fix(self):
        self.assertEqual("5 causes behind 7 gate findings, 0 signals, 2 modules.", assess.count_line(self.report))
        self.assertIn(": 5 causes behind 7 gate findings", assess.brief(self.report))

    def test_undeclared_modules_turn_boundary_findings_into_a_decision_not_a_count(self):
        undeclared = {**self.report, "module_api_declared": False}
        note = assess.module_api_note(undeclared)
        self.assertIn("No module declares its API", note)
        self.assertIn("the 3 module-boundary findings are mostly types used across modules", note)
        self.assertIn("the most used: Audit (2), Page (1).", note)
        self.assertIn("NOTE: No module declares its API", assess.brief(undeclared))
        self.assertEqual("", assess.module_api_note(self.report), "a report from before the field reads as declared")
        self.assertEqual("", assess.module_api_note({**self.report, "module_api_declared": True}))

    def test_a_module_declares_its_api_with_an_annotation_in_package_info(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        info = root / "src/main/java/com/acme/shop/orders/package-info.java"
        info.parent.mkdir(parents=True)
        info.write_text("package com.acme.shop.orders;\n", encoding="utf-8")
        self.assertFalse(assess.module_api_declared(root))
        info.write_text("@org.springframework.modulith.ApplicationModule(allowedDependencies = \"catalog\")\n"
                        "package com.acme.shop.orders;\n", encoding="utf-8")
        self.assertTrue(assess.module_api_declared(root))


def with_contexts(report: dict, *shapes: tuple[list[str], list[str]]) -> dict:
    full = [{"classes": classes, "settings": settings} for classes, settings in shapes]
    return {**report, "test_contexts": {"shapes": full, "full_contexts": sum(
        any(setting.startswith("@SpringBootTest") for setting in shape["settings"]) for shape in full)}}


class BuildSetupRunTests(unittest.TestCase):

    def test_build_setup_compiles_with_only_nullaway_like_baseline(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        pom = "<project><arg>-Xplugin:ErrorProne -Xep:NullAway:ERROR</arg></project>\n"
        (root / "pom.xml").write_text(pom, encoding="utf-8")
        seen, commands = [], []

        def run(command, cwd, env=None):
            seen.append((root / "pom.xml").read_text(encoding="utf-8"))
            commands.append(command)
            self.assertFalse((root / assess.HARNESS_STORE).exists(), "a recorded problem would read as fixed")
            return subprocess.CompletedProcess(command, 0, "", "")

        write(root, {f"{assess.HARNESS_STORE}/BuildSetupTests.testsRunOnTheProductionDatabase.txt": "pom.xml|h2|test-database\n"})
        with mock.patch.object(assess, "run", run):
            assess.run_build_setup(root)
        self.assertIn("-XepDisableAllChecks", seen[0], "Error Prone's other checks stop the compile otherwise")
        self.assertIn("-Dtest=BuildSetupTests,ConfigurationKeysTests", commands[0])
        self.assertEqual(pom, (root / "pom.xml").read_text(encoding="utf-8"), "the pom is put back")


class RuleRowsTests(unittest.TestCase):
    """Per rule: the level that applies and who set it, what the commit records, whether it ran, and what it found."""

    CLOCK, H2, LOCKS = ("CodeRulesTests.timeComesFromAClock", "BuildSetupTests.testsRunOnTheProductionDatabase",
                        "CodeRulesTests.springTestsHoldTheContextLock")
    EDGES = "ModuleBoundariesTests.modulesRespectTheirBoundaries"

    def project(self, files: dict[str, str]) -> Path:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(assess.remove, root)
        write(root, files)
        return root

    def test_the_teams_choices_are_read_as_the_build_reads_them(self):
        root = self.project({assess.RULE_CHOICES: f"""\
            \ufeff# ours
            {self.H2}=warn H2 keeps the suite fast
            {self.CLOCK}=error
            {self.CLOCK}=warn
            {self.LOCKS}=new-only
            {assess.REMOTE_CALLS}=new-only
            CodeRulesTests.x : warn
            """})
        chosen, mistakes = assess.team_choices(root)
        self.assertEqual({self.H2: ("warn", "H2 keeps the suite fast"), self.CLOCK: ("error", "")}, chosen)
        self.assertEqual([4, 5, 6, 7], [int(re.search(r"line (\d+)", mistake)[1]) for mistake in mistakes])
        self.assertIn("already set above", mistakes[0])
        self.assertIn("keeps no record", mistakes[1])
        self.assertNotIn("CodeRulesTests.x", mistakes[3], "an unreadable line can be anything, a pasted key included")
        self.assertEqual(({}, []), assess.team_choices(self.project({"pom.xml": ""})))

    def test_records_are_counted_per_rule_and_an_empty_one_is_not_a_missing_one(self):
        root = self.project({
            "src/test/java/com/acme/shop/CodeRulesTests.java": """\
                class CodeRulesTests {
                    @Test
                    void timeComesFromAClock() {
                        noClasses().because("a test can't set the time").check(MAIN);
                    }
                }
                """,
            f"{assess.ARCHUNIT_STORE}/stored.rules": "no\\ classes,\\ because\\ a\\ test\\ can't\\ set\\ the\\ time=one\n"
                                                     "our\\ own\\ rule=two\n",
            f"{assess.ARCHUNIT_STORE}/one": "a\nb\n", f"{assess.ARCHUNIT_STORE}/two": "c\n",
            f"{assess.HARNESS_STORE}/{self.H2}.txt": "", assess.MODULITH_STORE: "cycle|a,b\n"})
        self.assertEqual({self.CLOCK: 2, self.H2: 0, self.EDGES: 1}, assess.recorded_counts(root))

    def test_a_rule_that_did_not_run_has_no_count(self):
        found = [finding(self.CLOCK, "orders", 1), finding(self.CLOCK, "billing", 2),
                 finding("ModuleBoundariesTests.cycle", "orders", 3)]
        rows = {row["rule"]: row for row in assess.rule_rows(
            {self.H2: ("warn", "fast")}, {self.CLOCK: 1}, [self.CLOCK, "ModuleBoundariesTests"], found)}
        self.assertEqual({"rule": self.CLOCK, "level": "advice", "default": "advice", "reason": "", "recorded": 1,
                          "ran": True, "found": 2}, rows[self.CLOCK])
        self.assertEqual({"rule": self.H2, "level": "warn", "default": "advice", "reason": "fast", "recorded": None,
                          "ran": False, "found": None}, rows[self.H2])
        self.assertEqual(1, rows[self.EDGES]["found"])
        self.assertEqual("error", rows[self.LOCKS]["default"])
        self.assertEqual("warn", rows[assess.REMOTE_CALLS]["default"])
        self.assertEqual((False, None, "error"), tuple(rows["LogLeakCheck.credential"][key] for key in ("ran", "found", "level")))

    def test_every_rule_a_team_can_choose_a_level_for_has_a_row(self):
        known = (Path(__file__).parent / "fixtures/rule-ids.txt").read_text(encoding="utf-8").split()
        self.assertEqual(known, [row["rule"] for row in assess.rule_rows({}, {}, [], [])])

    def test_what_an_interrupted_run_found_is_kept(self):
        rows = assess.rule_rows({}, {}, [], [finding(self.CLOCK, "orders", 1)])
        self.assertEqual([(self.CLOCK, False, 1)], [(row["rule"], row["ran"], row["found"]) for row in rows if row["found"]])

    def test_a_choice_no_test_reads_is_named(self):
        root = self.project({"src/test/java/com/acme/shop/CodeRulesTests.java": f'chosen("{self.CLOCK}", rule)\n',
                             "src/test/java/com/acme/shop/RuleChoices.java": f'Set.of("{self.LOCKS}")\n'})
        self.assertEqual([self.LOCKS], assess.unread_choices(root, [self.CLOCK, self.LOCKS], True))
        self.assertEqual(["CodeRulesTests.typo"], assess.unread_choices(self.project({"pom.xml": ""}), [self.CLOCK, "CodeRulesTests.typo"], False),
                         "written before the install, which then reads them")

    def test_a_record_or_rule_test_in_another_encoding_does_not_stop_the_assessment(self):
        root = self.project({"src/test/java/com/acme/shop/CodeRulesTests.java": "", assess.ARCHUNIT_STORE + "/stored.rules": "",
                             f"{assess.HARNESS_STORE}/{self.H2}.txt": ""})
        for path in [path for path in root.rglob("*") if path.is_file()]:
            path.write_bytes("caf\xe9=caf\xe9\n".encode("cp1252"))
        self.assertEqual({self.H2: 1}, assess.recorded_counts(root))

    def test_the_brief_and_limits_name_the_choices_their_mistakes_and_the_rules_not_covered(self):
        report = {**modules_report([], {}), "rules": assess.rule_rows({self.H2: ("warn", "fast <suite>")}, {}, [], []),
                  "choice_mistakes": ["harness-rules.properties, line 4: no"], "own_rule_tests": ["PricingArchRuleTests"],
                  "unread_choices": ["CodeRulesTests.typo"]}
        brief = assess.brief(report)
        self.assertIn(f"CHOICE: {self.H2}=warn (default advice): fast <suite>", brief)
        self.assertIn("MISTAKE: harness-rules.properties, line 4: no", brief)
        self.assertIn("NOT READ: harness-rules.properties sets CodeRulesTests.typo", brief)
        self.assertIn("NOT COVERED: the project's own rule tests: PricingArchRuleTests", brief)
        limits = assess.render(report).split('id="blind"')[1]
        for shown in ("harness-rules.properties, line 4: no", "PricingArchRuleTests", "whole test suite", "CodeRulesTests.typo"):
            self.assertIn(shown, limits)
        self.assertNotIn("CHOICE", assess.brief(modules_report([], {})), "a report from before the fields")

    def test_a_first_install_asks_about_the_trade_offs_it_finds_and_a_harnessed_project_keeps_its_levels(self):
        schema = "BuildSetupTests.schemaComesFromMigrations"
        found = [finding(self.H2, "(build)", 1), {**finding(schema, "(build)", 2), "detail": "src/main/resources/a.yml: x"}]
        report = {"findings": found, "rules": assess.rule_rows({}, {}, [self.H2, schema], found)}
        self.assertEqual({self.H2, "LogLeakCheck.email-address"},
                         {row["rule"] for row in assess.with_questions(report) if row.get("asked")},
                         "Hibernate changing the production schema is a mistake, no trade-off")
        self.assertEqual(report["rules"], assess.with_questions({**report, "harnessed": True}))
        chosen = {**report, "rules": assess.rule_rows({self.H2: ("error", "")}, {}, [self.H2], found)}
        self.assertNotIn(self.H2, {row["rule"] for row in assess.with_questions(chosen) if row.get("asked")})

    def test_set_up_has_a_level_for_each_rule_and_escapes_the_reason(self):
        rows = assess.rule_rows({self.CLOCK: ("warn", "Q1 <soon>")}, {}, [self.CLOCK], [finding(self.CLOCK, "orders", 1)])
        page = assess.render({**modules_report([finding(self.CLOCK, "orders", 1)], {}), "rules": rows, "extras_on": ["--formatter"]})
        setup = page.split('id="apply"')[1].split("</section>")[0]
        self.assertEqual(len(rows), setup.count('<select class="level"'))
        clock = setup.split(f'<tr data-rule="{self.CLOCK}">')[1].split("</tr>")[0]
        self.assertIn('<option value="error">Error</option><option value="new-only">New only</option><option value="advice">Advice</option><option value="warn" selected>Warn</option>', clock)
        self.assertIn("Q1 &lt;soon&gt;", clock)
        self.assertEqual(1, setup.count("<th scope=col>Reason</th>"), "only the part with a reason has the column")
        leak = setup.split('<tr data-rule="LogLeakCheck.credential">')[1].split("</tr>")[0]
        self.assertIn("Not run", leak)
        self.assertNotIn("new-only", leak, "it keeps no record")
        self.assertIn('value="--formatter" checked disabled data-on=1', setup)
        self.assertIn('value="--guardrails">', setup)
        self.assertNotIn("level-filter", assess.render(modules_report([], {})).split('id="apply"')[1].split("</section>")[0], "an older report has no rows")

    def test_the_extras_a_project_has_already_are_found(self):
        root = self.project({"pom.xml": "<project><artifactId>spotless-maven-plugin</artifactId></project>",
                             ".claude/hooks/guard.sh": "", "src/test/resources/junit-platform.properties":
                             "junit.jupiter.execution.parallel.enabled = true\n"})
        self.assertEqual(["--guardrails", "--formatter", "--parallel-tests"], assess.extras_on(root))
        self.assertEqual([], assess.extras_on(self.project({"pom.xml": "<project/>"})))

    def test_the_teams_own_rule_tests_are_the_ones_that_use_archunit_and_are_not_the_harnesss(self):
        uses = "import com.tngtech.archunit.lang.ArchRule;\n"
        root = self.project({f"src/test/java/com/acme/shop/{name}.java": text for name, text in {
            "PricingArchRuleTests": uses, "CodeRulesTests": uses, "HarnessSupport": uses, "OrderTests": "class OrderTests {}\n"}.items()})
        write(root, {"src/test/kotlin/com/acme/shop/TaxRules.kt": uses.replace(";", "")})
        write(root, {"src/architectureTest/java/com/acme/shop/LayerTests.java": uses})
        self.assertEqual(["LayerTests", "PricingArchRuleTests", "TaxRules"], assess.own_rule_tests(root))


class RemoteCallFindingsTests(unittest.TestCase):
    """What the rule that only warns found is in the build folder, in no record."""

    HEADING = f"{assess.REMOTE_CALLS}: 2 to decide on. Fix them, or accept them\n"
    PICKUP = ("  Method <com.acme.shop.shipping.Carrier$Client.send(Order)> calls HttpClient.send() inside 3 transactions: "
              "<com.acme.shop.orders.Orders$Desk.place(Order, String[])>, <com.acme.shop.billing.Bills.pay()>, "
              "<com.acme.shop.orders.Orders.stop()>. "
              "One way there, from (Orders.java:12): Orders.place() > Pickup.book() > Client.send()\n")
    MAIL = ("  Method <com.acme.shop.billing.Bills.pay()> calls MailSender.send() inside 1 transaction: "
            "<com.acme.shop.billing.Bills.pay()>. One way there, from (Bills.java:7): Bills.pay()\n")

    def found(self, reports: dict[str, str], build_file: str = "pom.xml") -> list[dict]:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(assess.remove, root)
        write(root, {build_file: ""})
        for folder, text in reports.items():
            write(root, {f"{folder}/{assess.REMOTE_CALLS}.txt": text})
        return assess.reported_calls(root, BASE)

    def test_each_is_a_potential_issue_with_the_transaction_and_the_way_to_the_call(self):
        pickup, mail = self.found({"target/harness-warnings": self.HEADING + self.PICKUP + self.MAIL})
        self.assertEqual(("signal", "correctness", "shipping", assess.REMOTE_CALLS, "fix"),
                         (pickup["kind"], pickup["area"], pickup["module"], pickup["rule"], assess.action_of(pickup)))
        self.assertEqual("src/main/java/com/acme/shop/orders/Orders.java:12: Orders.place() > Pickup.book() > "
                         "Client.send() > HttpClient.send(), and 2 more transactions lead to it", pickup["detail"])
        self.assertEqual(("billing", "src/main/java/com/acme/shop/billing/Bills.java:7: Bills.pay() > MailSender.send()"),
                         (mail["module"], mail["detail"]))

    def test_fixing_the_nearest_transaction_does_not_fix_the_finding(self):
        left = self.PICKUP.replace("3 transactions: <com.acme.shop.orders.Orders$Desk.place(Order, String[])>, ", "2 transactions: ") \
            .replace("(Orders.java:12): Orders.place()", "(Bills.java:7): Bills.pay()")
        self.assertNotEqual(self.PICKUP, left)
        before, now = (report_of(self.found({"target/harness-warnings": self.HEADING + text}), {}) for text in (self.PICKUP, left))
        passed, lines = assess.check({**now, "gates_run": [assess.REMOTE_CALLS]}, before, [before["work_items"][0]["id"]])
        self.assertFalse(passed)
        self.assertIn("1 before, 1 now", lines[0])

    def test_two_gradle_tasks_report_one_call_once(self):
        self.assertEqual(1, len(self.found({"build/harness-warnings/test": self.HEADING + self.PICKUP,
                                            "build/harness-warnings/harnessCheck": self.HEADING + self.PICKUP},
                                           "build.gradle")))

    def test_a_message_sent_before_the_commit_is_a_finding_of_its_own(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(assess.remove, root)
        write(root, {"pom.xml": "", **{f"target/harness-warnings/{rule}.txt": f"{rule}: 1 to decide on.\n{self.MAIL}"
                                       for rule in assess.REPORTED}})
        found = assess.reported_calls(root, BASE)
        self.assertEqual(sorted(assess.REPORTED), sorted(finding["rule"] for finding in found))
        self.assertEqual(2, len({finding["id"] for finding in found}))
        self.assertEqual("warn", assess.default_level(assess.MESSAGES))

    def test_nothing_reported_means_nothing_found(self):
        self.assertEqual([], self.found({}))


class ContextWarningTests(unittest.TestCase):
    SHARED = (["ATests.java", "BTests.java"], ["@SpringBootTest", "@ActiveProfiles(\"test\")"])

    def setUp(self):
        self.item = assess.work_items([finding("CodeRulesTests.x", "orders", 1)])[0]["id"]
        self.previous = with_contexts(report_of([finding("CodeRulesTests.x", "orders", 1)], {"orders": 5}),
                                      self.SHARED)

    def test_check_warns_and_names_the_shape_a_fix_adds(self):
        now = with_contexts(report_of([], {"orders": 5}), self.SHARED,
                            (["CTests.java"], ["@SpringBootTest", "@ActiveProfiles(\"test\")", "@MockitoBean Clock"]))
        passed, lines = assess.check(now, self.previous, [self.item])
        self.assertTrue(passed)
        self.assertIn("WARN full-application test configurations rose from 1 to 2", lines)
        self.assertIn("  CTests.java: adds @MockitoBean Clock", lines)

    def test_a_first_integration_test_warns_but_passes(self):
        previous = with_contexts(report_of([finding("CodeRulesTests.x", "orders", 1)], {"orders": 5}))
        now = with_contexts(report_of([], {"orders": 5}), (["ATests.java"], ["@SpringBootTest"]))
        passed, lines = assess.check(now, previous, [self.item])
        self.assertTrue(passed)
        self.assertIn("WARN full-application test configurations rose from 0 to 1", lines)
        self.assertIn("  ATests.java: @SpringBootTest", lines)

    def test_check_says_nothing_about_a_web_slice(self):
        now = with_contexts(report_of([], {"orders": 5}), self.SHARED, (["OrderControllerTests.java"],
                                                                        ["@WebMvcTest(OrderController.class)"]))
        passed, lines = assess.check(now, self.previous, [self.item])
        self.assertTrue(passed)
        self.assertFalse([line for line in lines if line.startswith("WARN")])

    def test_check_says_nothing_when_the_previous_report_lacks_the_count(self):
        previous = report_of([finding("CodeRulesTests.x", "orders", 1)], {"orders": 5})
        now = with_contexts(report_of([], {"orders": 5}), self.SHARED)
        self.assertFalse([line for line in assess.check(now, previous, [self.item])[1] if line.startswith("WARN")])


def cache_line(identity: str, hits: int, misses: int) -> str:
    return (f"DEBUG org.springframework.test.context.cache : Spring test ApplicationContext cache statistics: "
            f"[DefaultContextCache@{identity} size = {misses}, maxSize = 32, contextUsageCount = 1, "
            f"parentContextCount = 0, hitCount = {hits}, missCount = {misses}, failureCount = 0]")


class ContextStatisticsTests(unittest.TestCase):
    FIXTURES = Path(__file__).parent / "fixtures"

    def test_context_statistics_reads_the_real_maven_log(self):
        log = (self.FIXTURES / "context-cache.txt").read_text(encoding="utf-8")
        measured = assess.context_statistics([("console", log)])
        self.assertEqual({key: measured[key] for key in ("status", "cache_misses", "hits", "caches")},
                         {"status": "complete", "cache_misses": 3, "hits": 86, "caches": 1})
        self.assertIn("identity", measured["note"])

    def test_context_statistics_reads_the_real_gradle_results(self):
        sources = assess.gradle_test_output(self.FIXTURES / "context-cache-gradle", "test")
        self.assertEqual(len(sources), 2)
        measured = assess.context_statistics(sources)
        self.assertEqual((measured["cache_misses"], measured["hits"], measured["caches"]), (3, 61, 1))

    def test_context_statistics_takes_the_highest_counts_per_cache_and_sums_the_caches(self):
        log = "\n".join([cache_line("aa", 0, 1), cache_line("bb", 0, 1), cache_line("aa", 5, 2),
                         cache_line("bb", 7, 1), cache_line("aa", 4, 2)])
        measured = assess.context_statistics([("console", log)])
        self.assertEqual((measured["cache_misses"], measured["hits"], measured["caches"]), (3, 12, 2))

    def test_equal_misses_keep_the_latest_hits(self):
        log = "\n".join([cache_line("aa", 3, 2), cache_line("aa", 9, 2)])
        self.assertEqual(assess.context_statistics([("console", log)])["hits"], 9)

    def test_container_starts_are_timed_without_the_reaper(self):
        container = ("2026-12-14T11:08:09.771+05:30  INFO 32828 --- [shop] [main] [ ] tc.{0}  : "
                     "Container {0} started in {1}")
        log = "\n".join([container.format("testcontainers/ryuk:0.14.0", "PT1.614167S"),
                         container.format("postgres:18-alpine", "PT2.0617627S"),
                         container.format("postgres:18-alpine", "PT1M3.5S"), cache_line("aa", 0, 2)])
        measured = assess.context_statistics([("console", log)])
        self.assertEqual((measured["containers_started"], measured["container_seconds"]), (2, 65.562))
        self.assertIn("65.6 s starting 2 containers", assess.measured_text(measured))

    def test_the_cache_peak_is_its_largest_size(self):
        log = "\n".join([cache_line("aa", 0, 1), cache_line("aa", 4, 3), cache_line("aa", 9, 2)])
        measured = assess.context_statistics([("console", log)])
        self.assertEqual((measured["peak_size"], measured["max_size"]), (3, 32))
        self.assertIn("the cache held at most 3 of its 32", assess.measured_text(measured))

    def test_the_slowest_test_classes_come_from_the_junit_reports(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        reports = root / "target" / "surefire-reports"
        reports.mkdir(parents=True)
        (reports / "TEST-com.acme.shop.orders.OrderTests.xml").write_text(
            '<testsuite><testcase classname="com.acme.shop.orders.OrderTests" name="a" time="2.5"/>'
            '<testcase classname="com.acme.shop.orders.OrderTests" name="b" time="1,000.5"/></testsuite>',
            encoding="utf-8")
        (reports / "TEST-com.acme.shop.catalog.CatalogTests.xml").write_text(
            '<testsuite><testcase classname="com.acme.shop.catalog.CatalogTests" name="c" time="0.25"/></testsuite>',
            encoding="utf-8")
        timed = assess.test_times(root)
        self.assertEqual((timed["tests"], timed["test_seconds"]), (3, 1003.25))
        self.assertEqual(timed["slowest_classes"], [{"class": "OrderTests", "seconds": 1003.0},
                                                    {"class": "CatalogTests", "seconds": 0.25}])
        self.assertIn("3 test methods took 1003.2 s (slowest classes: OrderTests 1003.0 s, CatalogTests 0.2 s)",
                      assess.measured_text({"status": "complete", "cache_misses": 1, "hits": 0, "note": "", **timed}))

    def test_the_suite_is_measured_without_the_harness_in_it(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        gradle = {"build.gradle.kts": "plugins { java }\n", "settings.gradle.kts": "", "gradlew": ""}
        write(root, {**gradle, "pom.xml": "<project/>", "src/main/java/com/acme/App.java":
                     "package com.acme;\n@SpringBootApplication\nclass App {}\n"})
        for command in (["git", "init", "-q"], ["git", "add", "-A"],
                        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "c"]):
            subprocess.run(command, cwd=root, check=True)
        seen = []

        def gates(target, base, log, modules=True):
            self.assertEqual("maven", assess.build_of(target)[0])
            (target / "installed-by-the-harness").touch()
            return [], "", ""

        def measured(target):
            self.assertEqual("maven", assess.build_of(target)[0])
            self.assertFalse((target / "gradlew").exists())
            seen.append((target / "installed-by-the-harness").exists())
            return {"not_run": "stub"}

        for flags in (["--measure-contexts"], ["--measure-contexts", "--no-build"]):
            with self.subTest(flags=flags), mock.patch.object(assess, "assess_gates", gates), \
                    mock.patch.object(assess, "measure_contexts", measured), \
                    mock.patch.object(sys, "argv", ["assess.py", str(root), "--out", str(root / "out"), *flags]), \
                    mock.patch.object(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):
                assess.main()
                report = json.loads((root / "out/report.json").read_text(encoding="utf-8"))
                self.assertIn("Selected Maven" if "--no-build" in flags else "Assessed the Maven build",
                              report["build_warning"])
                page = assess.render(report)
                self.assertIn("Gradle was not assessed", page.split('id="blind"', 1)[1])
                self.assertIn("src/test/java import ArchUnit", page.split('id="apply"', 1)[1].split("</section>")[0])
                self.assertNotIn('class="area"', page)
                self.assertNotIn('id="apply-copy"', page)
                self.assertNotIn("apply_harness.py", page)
        self.assertEqual(seen, [False, False])
        self.assertEqual(gradle, {name: (root / name).read_text(encoding="utf-8") for name in gradle})
        self.assertEqual("<project/>", (root / "pom.xml").read_text(encoding="utf-8"))

    def test_a_suite_without_containers_or_contexts_is_timed_without_docker(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        write(root, {"pom.xml": "<project/>", "mvnw": "", "src/test/java/com/acme/PlainTests.java": "class PlainTests {}",
                     "target/surefire-reports/TEST-com.acme.PlainTests.xml":
                         '<testsuite><testcase classname="com.acme.PlainTests" name="a" time="0.5"/>'
                         '<testcase classname="com.acme.PlainTests" name="b" time="0"><skipped/></testcase>'
                         '<testcase classname="com.acme.CodeRulesTests" name="c" time="2"/></testsuite>'})
        done = subprocess.CompletedProcess([], 0, "BUILD SUCCESS", "")
        with mock.patch.object(assess.shutil, "which", return_value=None), \
                mock.patch.object(assess, "run", return_value=done):
            measured = assess.measure_contexts(root)
            self.assertEqual((measured["tests"], measured["harness_seconds"], measured["cache_misses"]), (2, 2.0, 0))
            self.assertIn("2 test methods took 2.5 s", assess.measured_text(measured))
            write(root, {"src/test/java/com/acme/BuildSetupTests.java": '"spring-boot-testcontainers"'})
            self.assertFalse(assess.uses_containers(root))
            write(root, {"src/test/java/com/acme/DbTests.java": "import org.testcontainers.containers.X;"})
            self.assertIn("Docker", assess.measure_contexts(root)["not_run"])

    FAILSAFE = "<project><build><plugins><plugin><artifactId>maven-failsafe-plugin</artifactId></plugin></plugins></build></project>"

    def measured(self, files: dict[str, str], returncode: int = 0, output: str = "") -> tuple[dict, list[str]]:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        write(root, {"mvnw": "", **files})
        done = subprocess.CompletedProcess([], returncode, output, "")
        with mock.patch.object(assess, "run", return_value=done) as ran:
            return assess.measure_contexts(root), ran.call_args.args[0]

    def test_integration_tests_that_failsafe_runs_are_measured(self):
        unit = {"target/surefire-reports/TEST-com.acme.PlainTests.xml":
                '<testsuite><testcase classname="com.acme.PlainTests" name="a" time="0.5"/></testsuite>'}
        both = {**unit, "target/failsafe-reports/TEST-com.acme.OrderIT.xml":
                '<testsuite><testcase classname="com.acme.OrderIT" name="a" time="3"/></testsuite>'}
        for name, files, goal in (("declared", {"pom.xml": self.FAILSAFE, **both}, "verify"),
                                  ("in a module", {"pom.xml": "<project/>", "shop/pom.xml": self.FAILSAFE, **both}, "verify"),
                                  ("commented out", {"pom.xml": f"<project><!-- {self.FAILSAFE} --></project>", **unit}, "test"),
                                  ("absent", {"pom.xml": "<project/>", **unit}, "test")):
            with self.subTest(name):
                measured, command = self.measured(files, output=cache_line("aa", 0, 1))
                self.assertEqual(goal, command[2])
                self.assertEqual("complete", measured["status"])
        measured, _ = self.measured({"pom.xml": self.FAILSAFE, **both})
        self.assertEqual(2, measured["tests"])

    def test_a_failed_run_names_the_phase_that_failed(self):
        failed = '<testsuite><testcase classname="com.acme.{0}" name="a" time="1"><failure message="x"/></testcase></testsuite>'
        surefire = {"target/surefire-reports/TEST-com.acme.PlainTests.xml": failed.format("PlainTests")}
        failsafe = {"target/failsafe-reports/TEST-com.acme.OrderIT.xml": failed.format("OrderIT")}
        for files, returncode, expected in ((surefire, 0, "the unit tests"), (failsafe, 0, "the integration tests"),
                                            ({**surefire, **failsafe}, 1, "the unit tests, the integration tests and the build"),
                                            ({name: text.replace('<failure message="x"/>', "") for name, text in surefire.items()},
                                             1, "the build")):
            with self.subTest(expected):
                measured, _ = self.measured({"pom.xml": self.FAILSAFE, **files}, returncode, cache_line("aa", 0, 1))
                self.assertEqual("partial", measured["status"])
                self.assertIn(f"from a run in which {expected} failed, so a lower bound", assess.measured_text(measured))

    def test_test_classes_the_run_left_out_are_named(self):
        measured, _ = self.measured({
            "pom.xml": "<project/>",
            "src/test/java/com/acme/PlainTests.java": "class PlainTests {\n    @Test\n    void a() {}\n}\n",
            "src/test/java/com/acme/OuterTests.java": "class OuterTests {\n    @Nested\n    class Inner {\n        @Test\n        void a() {}\n    }\n}\n",
            "src/test/java/com/acme/BaseTests.java": "abstract class BaseTests {\n    @Test\n    void a() {}\n}\n",
            "src/test/java/com/acme/NotesTests.java": "class NotesTests {\n    /*\n    @Test\n    */\n}\n",
            "src/test/java/com/acme/OrderIT.java": "class OrderIT {\n    @ParameterizedTest\n    void a() {}\n}\n",
            "src/test/java/com/acme/OffTests.java": "@org.junit.jupiter.api.Disabled\nclass OffTests {\n    @Test\n    void a() {}\n}\n",
            "target/surefire-reports/TEST-com.acme.PlainTests.xml":
                '<testsuite><testcase classname="com.acme.PlainTests" name="a" time="1"/>'
                '<testcase classname="com.acme.OuterTests$Inner" name="a" time="1"/></testsuite>'})
        self.assertEqual(["src/test/java/com/acme/OrderIT.java"], measured["left_out"])
        self.assertIn("The run left out 1 test class (OrderIT), so its contexts and time are not in these numbers.",
                      assess.measured_text(measured))

    def test_starts_are_counted_without_cache_statistics(self):
        measured = assess.context_statistics([("console", "Started OrderTests in 2.34 seconds (process running for 3)\n"
                                                          "Container postgres:18 started in PT3.5S")])
        self.assertEqual((measured["cache_misses"], measured["load_seconds"], measured["container_seconds"]),
                         (None, 2.34, 3.5))
        self.assertIn("1 context starts logged", assess.measured_text(measured))

    def test_null_checks_are_assessed_though_an_install_leaves_them_out(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        plain = "<project><properties><java.version>25</java.version></properties></project>"
        for pom, expected in ((plain, ["--nullaway", "all"]),
                              (plain.replace("25", "17"), []),
                              (plain.replace("</project>", "<arg>-XepOpt:NullAway:OnlyNullMarked=true</arg></project>"),
                               []),
                              # The installer refuses the harness's NullAway beside the build's own Error Prone.
                              (plain.replace("</project>", "<arg>-Xplugin:ErrorProne</arg></project>"), [])):
            with self.subTest(pom=pom):
                write(root, {"pom.xml": pom})
                self.assertEqual(assess.null_checks(root), expected)

    def test_maven_output_redirected_to_files_is_read_too(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        reports = root / "target" / "surefire-reports"
        reports.mkdir(parents=True)
        (reports / "com.acme.OrderTests-output.txt").write_text(cache_line("aa", 4, 2), encoding="utf-8")
        sources = assess.maven_test_output(root, "BUILD SUCCESS")
        self.assertEqual(assess.context_statistics(sources)["cache_misses"], 2)

    def test_a_hash_seen_in_two_tasks_is_two_caches(self):
        measured = assess.context_statistics([("test", cache_line("aa", 1, 2)),
                                              ("integrationTest", cache_line("aa", 1, 3))])
        self.assertEqual((measured["cache_misses"], measured["caches"]), (5, 2))

    def test_a_failed_run_is_partial(self):
        self.assertEqual(assess.context_statistics([("console", cache_line("aa", 0, 1))], finished=False)["status"],
                         "partial")

    def test_each_context_has_its_load_seconds_slowest_first(self):
        started = ("2026-12-14T10:13:26.895+05:30  INFO 15672 --- [shop] [main] [ ] c.a.s.orders.OrderTests  : "
                   "Started {} in {} seconds (process running for 32.832)")
        log = "\n".join([started.format("OrderTests", "13.518"), cache_line("aa", 0, 1),
                         started.format("PaymentWebTests", "2.949"), cache_line("aa", 3, 2)])
        measured = assess.context_statistics([("console", log)])
        self.assertEqual(measured["contexts"], [{"test": "OrderTests", "load_seconds": 13.518},
                                                {"test": "PaymentWebTests", "load_seconds": 2.949}])
        self.assertEqual(measured["load_seconds"], 16.467)
        self.assertIn("16.5 s starting them (slowest: OrderTests 13.5 s, PaymentWebTests 2.9 s)",
                      assess.measured_text(measured))

    def test_the_build_tools_own_main_class_is_not_named_as_a_test(self):
        # Boot names a start after the class whose main method is running, so an application a test starts itself is
        # logged under Surefire's or Gradle's launcher.
        for launcher in ("ForkedBooter", "GradleWorkerMain"):
            measured = assess.context_statistics([("console", f"Started {launcher} in 6.4 seconds (process running for 9)")])
            self.assertIn("(slowest: an application a test starts itself 6.4 s)", assess.measured_text(measured))

    def test_no_statistics_line_is_not_measured(self):
        self.assertIsNone(assess.context_statistics([("console", "BUILD SUCCESS")]))


class RandomOrderTests(unittest.TestCase):

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def report(self, folder: str, cases: str):
        write(self.root, {f"{folder}/TEST-com.acme.shop.orders.OrderTests.xml":
                          f'<?xml version="1.0"?>\n<testsuite name="com.acme.shop.orders.OrderTests">{cases}</testsuite>\n'})

    def test_failed_tests_come_from_the_junit_reports(self):
        self.report("target/surefire-reports",
                    '<testcase classname="com.acme.shop.orders.OrderTests" name="creates"/>'
                    '<testcase classname="com.acme.shop.orders.OrderTests" name="reads"><failure message="x"/></testcase>'
                    '<testcase classname="com.acme.shop.orders.OrderTests" name="lists()"><error message="y"/></testcase>')
        self.assertEqual(assess.failed_tests(self.root),
                         {"com.acme.shop.orders.OrderTests.reads", "com.acme.shop.orders.OrderTests.lists"})

    def test_random_order_settings_go_into_the_junit_properties(self):
        write(self.root, {"src/test/resources/junit-platform.properties": "junit.jupiter.extensions.autodetection.enabled=true\n"})
        assess.order_randomly(self.root, 42)
        text = (self.root / "src/test/resources/junit-platform.properties").read_text(encoding="utf-8")
        self.assertIn("junit.jupiter.extensions.autodetection.enabled=true", text)
        self.assertIn("junit.jupiter.testclass.order.default=org.junit.jupiter.api.ClassOrderer$Random", text)
        self.assertIn("junit.jupiter.testmethod.order.default=org.junit.jupiter.api.MethodOrderer$Random", text)
        self.assertIn("junit.jupiter.execution.order.random.seed=42", text)

    def test_a_test_that_fails_only_in_random_order_is_a_finding(self):
        write(self.root, {"src/test/java/com/acme/shop/orders/OrderTests.java": "class OrderTests {}\n"})
        findings = assess.order_findings(self.root, BASE, 42, {"com.acme.shop.orders.OrderTests.broken"},
                                         {"com.acme.shop.orders.OrderTests.broken",
                                          "com.acme.shop.orders.OrderTests.readsWhatCreatesLeft",
                                          "com.acme.shop.gone.GoneTests.x"})
        self.assertEqual([(finding["rule"], finding["module"], finding["area"]) for finding in findings],
                         [("test-depends-on-order", "orders", "tests")])
        self.assertEqual(findings[0]["detail"], "src/test/java/com/acme/shop/orders/OrderTests.java:1: "
                         "OrderTests.readsWhatCreatesLeft() fails in random order (seed 42), passes in the default one")
        self.assertEqual(assess.action_of(findings[0]), "fix")
        self.assertEqual(assess.work_items(findings)[0]["action"], "fix")

    def test_an_order_dependent_test_is_fixed_only_when_it_ran_and_passed_in_both_orders(self):
        write(self.root, {"pom.xml": "<project/>", "mvnw": "",
                          "src/test/java/com/acme/shop/orders/OrderTests.java": "class OrderTests {}\n"})
        passes, fails, skipped, retried = "", "<failure message='x'/>", "<skipped/>", "<flakyFailure message='x'/>"

        def assessed(*outcomes: str | None) -> dict:
            left = list(outcomes)

            def build(command, cwd, env=None):
                outcome = left.pop(0) if command[0] != "docker" else None
                if outcome is not None:
                    self.report("target/surefire-reports",
                                f'<testcase classname="com.acme.shop.orders.OrderTests" name="reads">{outcome}</testcase>')
                return subprocess.CompletedProcess([], 0, "", "")

            with mock.patch.object(assess.shutil, "which", return_value="docker"), mock.patch.object(assess, "run", build):
                ordered, findings = assess.random_order(self.root, BASE, 7)
            return {"findings": findings, "work_items": assess.work_items(findings), "build_note": "", "detectors": [],
                    "commit": "abc1234",
                    "signals": ["test-depends-on-order"], "modules": [{"module": "orders", "tests": 1}],
                    "test_contexts": {"random_order": ordered}}

        before = assessed(passes, fails)
        item = before["work_items"][0]["id"]
        for outcomes, start in (((passes, passes), "ok "), ((fails, fails), "FAIL"), ((fails, passes), "FAIL"),
                                ((passes, fails), "FAIL"), ((skipped, skipped), "INCONCLUSIVE"),
                                ((passes, skipped), "INCONCLUSIVE"),
                                ((passes, retried), "INCONCLUSIVE"), ((None, None), "INCONCLUSIVE")):
            with self.subTest(outcomes=outcomes):
                now = assessed(*outcomes)
                fixed, lines = assess.check(now, before, [item])
                self.assertEqual(start == "ok ", fixed)
                self.assertTrue(lines[0].startswith(start), lines)
                self.assertEqual(1 if fixed else 0, sum(row["count"] for row in assess.progress(now, before)["fixed"]))

    def test_a_build_that_breaks_before_every_test_ran_is_no_random_order_result(self):
        write(self.root, {"pom.xml": "<project/>", "mvnw": ""})
        broken = subprocess.CompletedProcess([], 1, "", "")
        with mock.patch.object(assess.shutil, "which", return_value="docker"), \
                mock.patch.object(assess, "run", side_effect=[subprocess.CompletedProcess([], 0, "", ""), broken]):
            ordered, findings = assess.random_order(self.root, BASE, 7)
        self.assertEqual(([], " The random-order run didn't happen: the build failed before it could run every test."),
                         (findings, assess.order_text(ordered)))

    def test_the_page_says_what_the_random_order_run_found(self):
        self.assertEqual(assess.order_text({"seed": 42, "failed_in_both": 1, "only_in_random_order": 2}),
                         " Run in random order with --random-order (seed 42): 2 tests failed only in that order, and 1 "
                         "failed in both orders.")
        self.assertEqual(assess.order_text({"seed": 7, "failed_in_both": 0, "only_in_random_order": 0}),
                         " Run in random order with --random-order (seed 7): no test failed only in that order.")
        self.assertEqual(assess.order_text({"not_run": "Docker isn't running"}),
                         " The random-order run didn't happen: Docker isn't running.")
        self.assertEqual(assess.order_text(None), "")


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

    def test_a_cause_is_checked_across_all_its_modules(self):
        previous = report_of([finding("CodeRulesTests.timeComesFromAClock", "orders", 1),
                              finding("CodeRulesTests.timeComesFromAClock", "billing", 1)], {"orders": 5, "billing": 2})
        cause = assess.causes(previous["findings"])[0]["id"]
        passed, lines = assess.check(report_of([], {"orders": 5, "billing": 2}), previous, [cause])
        self.assertTrue(passed, lines)
        self.assertEqual(lines[0], f"ok   {cause} CodeRulesTests.timeComesFromAClock (everywhere): 2 before, 0 now")
        passed, lines = assess.check(report_of([finding("CodeRulesTests.w", "billing", 1)], {"orders": 5, "billing": 1}),
                                     previous, [cause])
        self.assertFalse(passed)
        self.assertIn("FAIL new CodeRulesTests.w in billing", "\n".join(lines))
        self.assertIn("FAIL billing has 1 test methods, 2 before", lines)

    def test_an_item_the_previous_report_lacks_fails(self):
        passed, lines = assess.check(report_of([], {}), self.previous, ["W-nothere"])
        self.assertFalse(passed)
        self.assertIn("unknown item W-nothere", lines[0])


class HiddenFindingTests(unittest.TestCase):
    """A finding that is gone while its flagged line is still in the code was hidden, or fixed somewhere else: nothing
    may call it fixed. Every rule goes through this, so a new one can't be left out."""

    CLOCK, PATH = "CodeRulesTests.timeComesFromAClock", "src/main/java/com/acme/shop/orders/Old.java"
    OLD = "package com.acme.shop.orders;\n\nclass Old {\n    Instant at() {\n        return Instant.now();\n    }\n}\n"

    def compared(self, rule: str, kept: bool = True) -> tuple[bool, list[str], dict]:
        gone = {**finding(rule, "orders", 1), "detail": "Method <com.acme.shop.orders.Old.at()> calls method "
                "<java.time.Instant.now()> in (Old.java:5)"}
        ran = {"gates_run": [rule, "NullAway", "ErrorProne", "ModuleBoundariesTests"], "signals": [rule], "commit": "abc1234"}
        before = {**report_of([gone], {"orders": 1}), **ran}
        now = {**report_of([], {"orders": 1}), **ran, "unchanged_lines": [gone["id"]] if kept else []}
        return *assess.check(now, before, [before["work_items"][0]["id"]]), assess.progress(now, before)

    def test_no_rule_calls_a_finding_fixed_while_its_line_is_unchanged(self):
        groups = {"ErrorProne", "ModuleBoundariesTests.other", "comments.prune"}
        rules = {*assess.rule_catalog(), "ErrorProne.ArrayEquals", "ModuleBoundariesTests.unheard-of"} - groups
        self.assertGreater(len(rules), 90)
        for rule in sorted(rules):
            with self.subTest(rule):
                _, lines, since = self.compared(rule)
                self.assertEqual([], since["fixed"])
                self.assertFalse([line for line in lines if line.startswith("ok ") and "unchanged" not in line], lines)

    def test_a_rule_whose_flagged_line_is_the_mistake_fails_the_check(self):
        for rule in (self.CLOCK, "commented-out-code"):
            with self.subTest(rule):
                self.assertFalse(self.compared(rule)[0])
        for rule, fix in (("NullAway", "@Nullable on the method"), ("ErrorProne.EqualsHashCode", "a hashCode below it"),
                          ("CodeRulesTests.testsWaitForWhatTheyNeed", "a helper that polls with a deadline"),
                          ("CodeRulesTests.testsWaitWithADeadline", "an atMost on its own line of the chain")):
            with self.subTest(rule):
                self.assertTrue(self.compared(rule)[0], fix + " fixes it and leaves the line")
        self.assertTrue(self.compared(self.CLOCK, kept=False)[0])

    def test_a_comment_finding_only_an_older_version_makes_is_never_called_fixed(self):
        repeated = {**finding("tautology-comment", "orders", 1), "area": "comments", "detail": f"{self.PATH}:4: the time"}
        judged = {**finding("stale-comment", "orders", 2), "area": "comments", "detail": f"{self.PATH}:5: now", "by": "jev"}
        before = {**report_of([repeated, judged], {"orders": 1}), "commit": "abc1234"}
        now = {**report_of([], {"orders": 1}), "commit": "def5678",
               "signals": sorted(rule for rule in assess.FIXED_RULES if rule.endswith("-comment"))}
        since = assess.progress({**now, "unchanged_lines": []}, before)
        self.assertEqual(([], ["stale-comment", "tautology-comment"]),
                         (since["fixed"], sorted(row["rule"] for row in since["unchecked"])))
        cause = next(entry["id"] for entry in assess.causes(before["findings"]) if entry["rule"] == "tautology-comment")
        for item in (cause, before["work_items"][0]["id"]):
            with self.subTest(item):
                self.assertFalse(assess.check({**now, "unchanged_lines": [repeated["id"]]}, before, [item])[0])
                self.assertTrue(assess.check({**now, "unchanged_lines": []}, before, [item])[0])
        self.assertIn("tautology-comment", assess.render(modules_report([repeated], {})))
        self.assertIn("tautology-comment", assess.brief(modules_report([repeated], {})))

    def test_ways_to_hide_a_line_without_fixing_it(self):
        call = {"id": "x", "rule": self.CLOCK, "detail": "Method <com.acme.shop.orders.Old.at()> calls method "
                "<java.time.Instant.now()> in (Old.java:5)"}
        signal = {"id": "y", "rule": "stale-comment", "detail": f"{self.PATH}:5: whatever"}
        config = {"id": "z", "rule": "BuildSetupTests.flywayMigrationsRun", "detail": "pom.xml: no line"}
        for name, files, kept in (
                ("nothing changed, so a filter or a flag hides it", {self.PATH: self.OLD}, ["x", "y"]),
                ("another annotation", {self.PATH: self.OLD.replace("class", "@Configuration\nclass")}, ["x", "y"]),
                ("moved out of the checked packages", {"src/main/java/com/acme/old/Old.java": self.OLD}, ["x", "y"]),
                ("fixed", {self.PATH: self.OLD.replace("now()", "now(clock)")}, []),
                ("deleted", {}, [])):
            with self.subTest(name):
                then, now = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
                for root in (then, now):
                    self.addCleanup(shutil.rmtree, root, ignore_errors=True)
                write(then, {self.PATH: self.OLD})
                write(now, files)
                self.assertEqual(kept, assess.unchanged_lines(then, now, [call, signal, config]))

    def test_a_compiler_check_turned_off_in_the_build_is_not_fixed(self):
        gone = {**finding("ErrorProne.ArrayEquals", "orders", 1), "detail": self.PATH + ":5: Reference equality"}
        for file, text in (("pom.xml", "<arg>-Xplugin:ErrorProne -Xep:ArrayEquals:OFF</arg>"),
                           ("build.gradle", 'options.errorprone { disable("Other", "ArrayEquals") }')):
            with self.subTest(file):
                project = Path(tempfile.mkdtemp())
                self.addCleanup(shutil.rmtree, project, ignore_errors=True)
                write(project, {file: text})
                now = {"silenced": assess.silenced_checks(project)}
                self.assertTrue(assess.switched_off(gone, now, {"silenced": {}}))
                self.assertFalse(assess.switched_off(gone, now, now), "it was off before too")
                self.assertFalse(assess.switched_off({**gone, "rule": "ErrorProne.DeadException"}, now, {"silenced": {}}))
        project = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, project, ignore_errors=True)
        write(project, {"pom.xml": "<!-- -Xep:ArrayEquals:OFF -->"})
        self.assertEqual({}, assess.silenced_checks(project), "a commented-out flag turns nothing off")

    def test_an_ignore_pattern_hides_only_what_archunit_reports(self):
        now = {"silenced": {assess.IGNORED_VIOLATIONS: {".*Old.*": 1}}}
        call = {**finding(self.CLOCK, "orders", 1), "detail": "Method <com.acme.shop.orders.Old.at()> in (Old.java:5)"}
        self.assertTrue(assess.switched_off(call, now, {}))
        for rule in ("BuildSetupTests.schemaComesFromMigrations", "ModuleBoundariesTests.internal"):
            self.assertFalse(assess.switched_off({**call, "rule": rule}, now, {}), rule)

    def test_a_renamed_file_and_a_lost_commit(self):
        project = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, project, ignore_errors=True)
        git = lambda *args: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=project,
                                           check=True, capture_output=True, text=True).stdout.strip()
        git("init", "-q")
        write(project, {self.PATH: self.OLD})
        git("add", "-A"), git("commit", "-qm", "before")
        old = git("rev-parse", "HEAD")
        (project / self.PATH).unlink()
        write(project, {"src/main/java/com/acme/old/Legacy.java": self.OLD.replace("shop.orders", "old").replace("Old", "Legacy")})
        git("add", "-A"), git("commit", "-qm", "rename it out of sight")
        call = {"id": "x", "rule": self.CLOCK, "detail": "Method <com.acme.shop.orders.Old.at()> calls it in (Old.java:5)"}
        self.assertEqual(["x"], assess.lines_unchanged_since(project, {"revision": old}, "HEAD", [call]))
        self.assertEqual(["x"], assess.lines_unchanged_since(project, {"commit": old[:7]}, "HEAD", [call]), "an older report")
        self.assertIsNone(assess.lines_unchanged_since(project, {"revision": "0" * 40}, "HEAD", [call]))
        ran = {"gates_run": [self.CLOCK], "commit": "abc1234"}
        before = {**report_of([finding(self.CLOCK, "orders", 1)], {"orders": 1}), **ran}
        now = {**report_of([], {"orders": 1}), **ran, "unchanged_lines": None}
        _, lines = assess.check(now, before, [before["work_items"][0]["id"]])
        self.assertTrue([line for line in lines if line.startswith("WARN") and "no longer has" in line], lines)
        self.assertTrue([note for note in assess.progress(now, before)["notes"] if "no longer has" in note])

    def test_a_report_saved_before_this_list_still_reads(self):
        since = self.compared(self.CLOCK)[2]
        del since["unexplained"]
        self.assertIn("still there", assess.progress_line(since))
        assess.progress_rows(since)

    def test_one_of_two_equal_lines_fixed_is_a_fix(self):
        then, now = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        for root in (then, now):
            self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        twice = self.OLD.replace("        return", "        return Instant.now();\n        return", 1)
        write(then, {self.PATH: twice})
        write(now, {self.PATH: self.OLD})
        call = {"id": "x", "rule": self.CLOCK, "detail": "Method <com.acme.shop.orders.Old.at()> calls it in (Old.java:6)"}
        self.assertEqual([], assess.unchanged_lines(then, now, [call]))


class ProgressTests(unittest.TestCase):
    """What changed between two reports: a finding that is gone isn't always fixed."""

    CLOCK, SLEEP = "CodeRulesTests.timeComesFromAClock", "CodeRulesTests.testsWaitForWhatTheyNeed"

    def report(self, findings: list[dict], **fields) -> dict:
        return {**modules_report(findings, {}), "gates_run": [self.CLOCK, self.SLEEP, "NullAway", "ErrorProne"], "checks": "1",
                "signals": ["stale-comment", "suppression"], "harnessed": True, "rules_in_build": [self.CLOCK, self.SLEEP],
                "rules": assess.rule_rows({}, {}, [], []), **fields}

    def counts(self, now: dict, before: dict) -> dict:
        since = assess.progress(now, before)
        return {key: sum(row["count"] for row in since[key]) for key, _ in assess.PROGRESS_KINDS if since[key]}

    def null(self, name: str) -> dict:
        path = f"src/main/java/com/acme/shop/orders/{name}.java"
        return {**finding("NullAway", "orders", 1), "id": name, "detail": f"{path}:3: NullAway: may be null"}

    def test_a_finding_is_fixed_only_when_its_check_ran_again(self):
        before = self.report([finding(self.CLOCK, "orders", 1), finding(self.SLEEP, "orders", 1), finding("stale-comment", "orders", 1, "signal")])
        self.assertEqual({"fixed": 3}, self.counts(self.report([]), before))
        self.assertEqual({"fixed": 2, "unchecked": 1}, self.counts(self.report([], gates_run=[self.CLOCK]), before))
        before["findings"].append(self.null("Desk"))
        self.assertEqual({"fixed": 3, "unchecked": 1}, self.counts(self.report([], build_note="BuildSetupTests didn't finish"), before),
                         "a rule in gates_run finished; the compiler's checks may not have")

    def test_a_check_that_did_not_run_before_brings_no_new_problems(self):
        now = self.report([finding(self.CLOCK, "orders", 1), finding(self.SLEEP, "orders", 1), finding("suppression", "orders", 1, "signal")])
        self.assertEqual({"new": 1, "first_checked": 2}, self.counts(now, self.report([], gates_run=[self.SLEEP], signals=[])))

    def test_a_test_that_needs_an_order_is_fixed_only_in_the_same_order(self):
        failing = {**finding("test-depends-on-order", "orders", 1, "signal"), "detail": "A.java:1: A.b() fails in random order (seed 7), passes"}
        before = self.report([failing], test_contexts={"random_order": {"seed": 7}})
        passed = [failing["id"]]
        for ordered, expected in (({"seed": 7, "passed": passed}, "fixed"), ({"seed": 8, "passed": passed}, "unchecked"),
                                  ({"seed": 7}, "unchecked"), ({"not_run": "x"}, "unchecked"), (None, "unchecked")):
            with self.subTest(ordered):
                self.assertEqual({expected: 1}, self.counts(self.report([], test_contexts={"random_order": ordered}), before))

    def test_a_check_switched_off_in_the_code_is_accepted_not_fixed(self):
        root = Path(tempfile.mkdtemp())
        write(root, {
            "src/main/java/com/acme/shop/orders/Marked.java": "@org.jspecify.annotations.NullUnmarked class Marked {}\n",
            "src/main/java/com/acme/shop/orders/Fixed.java": "// @NullUnmarked was here\nclass Fixed {}\n",
            "src/main/java/com/acme/shop/orders/Older.java": "@SuppressWarnings({\"unchecked\", \"NullAway\"}) class Older {}\n",
            "src/main/java/com/acme/shop/orders/Eq.java": "@SuppressWarnings(\"EqualsHashCode\") class Eq {}\n"})
        marks = assess.silenced_checks(root)
        older = "src/main/java/com/acme/shop/orders/Older.java"
        equals = {**finding("ErrorProne.EqualsHashCode", "orders", 1), "detail": "src/main/java/com/acme/shop/orders/Eq.java:1: no"}
        before = self.report([self.null("Marked"), self.null("Fixed"), self.null("Older"), equals], silenced={older: marks[older]})
        self.assertEqual({"fixed": 2, "accepted": 2}, self.counts(self.report([], silenced=marks), before), "Older had its mark before")
        package = {"src/main/java/com/acme/shop/orders/package-info.java": {"NullAway": 1}}
        self.assertEqual({"accepted": 1}, self.counts(self.report([], silenced=package), self.report([self.null("Fixed")])))

    def test_null_checks_cut_down_to_marked_packages_fix_nothing(self):
        root = Path(tempfile.mkdtemp())
        marked = "src/main/java/com/acme/shop/desk/package-info.java"
        write(root, {"pom.xml": "<!-- <arg>-XepOpt:NullAway:AnnotatedPackages=com.acme </arg> -->", marked: "@NullMarked\npackage com.acme.shop.desk;\n",
                     "src/main/java/com/acme/shop/orders/Desk.java": "// not @NullMarked yet\nclass Desk {}\n"})
        self.assertIsNone(assess.null_marked(root))
        with mock.patch.object(assess, "nullaway_mode", return_value="marked"):
            self.assertEqual([marked], assess.null_marked(root))
        covered = {**self.null("Desk"), "id": "2", "detail": "src/main/java/com/acme/shop/desk/Desk.java:3: NullAway: x"}
        before = self.report([self.null("Desk"), covered])
        self.assertEqual({"fixed": 1, "unchecked": 1}, self.counts(self.report([], null_marked=[marked]), before))

    def test_a_silenced_or_no_longer_covered_item_is_not_confirmed_fixed(self):
        before = self.report([self.null("Desk")])
        item, path = before["work_items"][0]["id"], "src/main/java/com/acme/shop/orders/Desk.java"
        self.assertTrue(assess.check(self.report([]), before, [item])[0])
        for now, said in ((self.report([], silenced={path: {"NullAway": 1}}), "FAIL"), (self.report([], null_marked=[]), "INCONCLUSIVE")):
            with self.subTest(said):
                passed, lines = assess.check(now, before, [item])
                self.assertFalse(passed)
                self.assertTrue(all(line.startswith(said) for line in lines), lines)

    def test_an_order_dependent_test_is_confirmed_only_by_the_same_order(self):
        failing = {**finding("test-depends-on-order", "orders", 1, "signal"), "detail": "A.java:1: A.b() fails in random order (seed 7), passes"}
        before = self.report([failing], test_contexts={"random_order": {"seed": 7}})
        item = before["work_items"][0]["id"]
        passed, lines = assess.check(self.report([]), before, [item])
        self.assertFalse(passed)
        self.assertIn("--random-order 7", lines[0])
        ordered = {"seed": 7, "passed": [failing["id"]]}
        self.assertTrue(assess.check(self.report([], test_contexts={"random_order": ordered}), before, [item])[0])

    def test_the_teams_own_setting_for_marked_code_only_is_read(self):
        root = Path(tempfile.mkdtemp())
        option = "-Xplugin:ErrorProne -XepOpt:NullAway:OnlyNullMarked=true"
        write(root, {"pom.xml": f"<project><arg>{option}</arg></project>", "src/main/java/com/acme/A.java": "@NullMarked class A {}\n"})
        self.assertEqual(["src/main/java/com/acme/A.java"], assess.null_marked(root))
        write(root, {"src/main/java/module-info.java": "@NullMarked module shop {}\n"})
        self.assertIsNone(assess.null_marked(root), "a marked module covers everything in it")
        write(root, {"pom.xml": f"<project><!-- {option} --></project>", "src/main/java/module-info.java": "module shop {}\n"})
        self.assertIsNone(assess.null_marked(root))
        gradle = Path(tempfile.mkdtemp())
        write(gradle, {"build.gradle.kts": 'option("NullAway:OnlyNullMarked", "true")\n'})
        self.assertEqual([], assess.null_marked(gradle))

    def test_the_marks_of_an_older_report_are_read_from_its_commit(self):
        root = Path(tempfile.mkdtemp()).resolve()
        path = "src/main/java/com/acme/shop/orders/Desk.java"
        write(root, {path: "@SuppressWarnings(\"NullAway.Init\") class Desk {}\n"})
        for command in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "old"]):
            subprocess.run(["git", *command], cwd=root, check=True, capture_output=True)
        rev = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
        self.assertEqual({path: {"NullAway": 1}}, assess.silenced_before(root, {"revision": rev}))
        self.assertEqual({}, assess.silenced_before(root, {"revision": "0" * 40}))
        self.assertEqual({}, assess.silenced_before(root, {}))
        self.assertEqual({"A": {}}, assess.silenced_before(root, {"revision": rev, "silenced": {"A": {}}}))

    def test_the_same_problem_in_another_class_of_that_name_is_new_when_the_first_class_is_still_there(self):
        def reads(package: str) -> dict:
            return {**finding(self.CLOCK, package, 1), "detail": f"Method <com.acme.shop.{package}.Desk.now()> calls method <java.time.Instant.now()>"}
        before, now = self.report([reads("orders"), self.null("Desk")]), self.report([reads("billing"), {
            **self.null("Desk"), "id": "2", "detail": "src/main/java/com/acme/shop/billing/Desk.java:3: NullAway: x"}])
        self.assertEqual((2, 0), tuple(assess.progress(now, before, [f"shop/src/main/java/com/acme/shop/{package}/Desk.java" for package in paths])["moved"]
                                       for paths in (["billing"], ["billing", "orders"])))

    def test_a_class_moved_to_another_package_is_neither_fixed_nor_new(self):
        def reads(package: str, line: int) -> dict:
            return {**finding(self.CLOCK, package, 1), "detail": f"Method <com.acme.shop.{package}.Desk.now()> calls method "
                                                                 f"<java.time.Instant.now()> in (Desk.java:{line})"}
        before = self.report([reads("orders", 3), {**self.null("Desk"), "id": "old"}])
        there = {**self.null("Desk"), "id": "new", "detail": "src/main/java/com/acme/shop/desk/Desk.java:9: NullAway: other"}
        since = assess.progress(self.report([reads("desk", 9), there]), before)
        self.assertEqual((2, 2, [], []), tuple(since[key] for key in ("unchanged", "moved", "fixed", "new")))

    def test_more_recorded_problems_are_named_and_a_weaker_level_is_loosened(self):
        before = self.report([], rules=assess.rule_rows({self.SLEEP: ("warn", "")}, {self.CLOCK: 2}, [], []))
        now = self.report([], rules=assess.rule_rows({self.CLOCK: ("warn", "until Q2")}, {self.CLOCK: 5}, [], []))
        since = assess.progress(now, before)
        self.assertEqual([{"rule": self.CLOCK, "before": 2, "now": 5}], since["recorded"])
        self.assertIn("0 still there; 3 more saved in the baseline", assess.progress_line(since))
        self.assertEqual([{"rule": self.CLOCK, "before": "advice", "now": "warn", "reason": "until Q2"}], since["loosened"])
        older = self.report([], rules=[{**row, "level": "new-only", "default": "new-only"} for row in
                                       assess.rule_rows({}, {}, [], [])])
        self.assertEqual([], assess.progress(self.report([], rules=assess.rule_rows({}, {}, [], [])), older)["loosened"],
                         "a harness update changed the default, not the team")
        gone = assess.progress(self.report([], rules_in_build=[self.SLEEP]), before)["loosened"]
        self.assertEqual([(self.CLOCK, "not in the build")], [(row["rule"], row["now"]) for row in gone])

    def test_a_first_baseline_is_one_row(self):
        first = [{"rule": rule, "before": 0, "now": 2} for rule in (self.CLOCK, self.SLEEP)]
        since = {**assess.progress(self.report([]), self.report([])), "recorded": first}
        self.assertEqual([("saved in the baseline", "2 rules", "4 older problems, in rules with none saved before: the build lets them through")],
                         assess.progress_rows(since))
        since["recorded"] = [first[0], {**first[1], "before": 1}]
        self.assertEqual([self.CLOCK, self.SLEEP], [name for _, name, _ in assess.progress_rows(since)])

    def test_adopting_the_harness_loosens_nothing(self):
        now = self.report([], rules=assess.rule_rows({self.CLOCK: ("warn", "")}, {}, [], []), rules_in_build=[self.CLOCK])
        self.assertEqual([], assess.progress(now, self.report([], harnessed=False, rules_in_build=[]))["loosened"])

    def test_an_older_report_is_still_compared_and_the_gaps_are_named(self):
        before = modules_report([finding(self.CLOCK, "orders", 1)], {})
        now = self.report([finding(self.CLOCK, "orders", 2), finding(self.SLEEP, "orders", 1)])
        since = assess.progress(now, before)
        self.assertEqual({"new": 1, "fixed": 1, "first_checked": 1}, self.counts(now, before))
        self.assertEqual(2, len(since["notes"]))
        self.assertEqual([], since["loosened"])
        oldest = {key: before[key] for key in ("commit", "findings", "modules")}
        self.assertEqual(1, len(assess.progress(self.report([]), oldest)["fixed"]))

    def test_fewer_tests_are_named_beside_the_fixes(self):
        before, now = self.report([]), self.report([])
        before["modules"], now["modules"] = [{"module": "orders", "tests": 3}], [{"module": "orders", "tests": 1}]
        self.assertEqual([{"module": "orders", "before": 3, "now": 1}], assess.progress(now, before)["fewer_tests"])

    def test_the_brief_and_the_page_show_it(self):
        before = self.report([finding(self.CLOCK, "orders", 1)])
        now = self.report([finding(self.SLEEP, "orders", 1)], rules=assess.rule_rows({self.SLEEP: ("warn", "Q1 <soon>")}, {}, [], []))
        now["progress"] = assess.progress(now, before)
        line = "Since abc (now): 1 new, 1 fixed or removed, 1 rule loosened, 0 still there"
        self.assertIn(line, assess.brief(now))
        self.assertIn(f"  loosened: {self.SLEEP}: advice before, warn now: Q1 <soon>", assess.brief(now))
        page = assess.render(now)
        self.assertIn(line, page)
        self.assertIn("Q1 &lt;soon&gt;", page.split('id="progress"')[1].split("</table>")[0])
        self.assertNotIn('id="progress"', assess.render(before))


class PartialInstallCheckTests(unittest.TestCase):
    def test_a_rule_that_did_not_run_proves_nothing_fixed(self):
        broken = finding("ModuleBoundariesTests.cycle", "orders", 1)
        previous = report_of([broken], {"orders": 1})
        item = previous["work_items"][0]["id"]
        now = {**report_of([], {"orders": 1}), "gates_run": ["CodeRulesTests.timeComesFromAClock"]}
        passed, lines = assess.check(now, previous, [item])
        self.assertFalse(passed)
        self.assertIn("INCONCLUSIVE", lines[0])
        self.assertTrue(assess.check({**now, "gates_run": ["ModuleBoundariesTests"]}, previous, [item])[0])

    def test_whole_cycles_of_an_earlier_report_are_not_fixed_by_listing_their_dependencies(self):
        def cycles(*details: str) -> dict:
            found = [{**finding("ModuleBoundariesTests.cycle", "orders", number), "id": detail, "detail": detail}
                     for number, detail in enumerate(details)]
            return {**report_of(found, {"orders": 1}), "gates_run": ["ModuleBoundariesTests"], "commit": "abc"}
        whole, each = cycles("catalog,orders"), cycles("catalog -> orders", "orders -> catalog")
        since = assess.progress(each, whole)
        self.assertEqual([[], [], 1, 2], [since["fixed"], since["new"], since["unchecked"][0]["count"],
                                          since["first_checked"][0]["count"]])
        item = whole["work_items"][0]["id"]
        passed, lines = assess.check(each, whole, [item])
        self.assertFalse(passed)
        self.assertIn("one report lists whole cycles", lines[0])
        self.assertEqual(1, assess.progress(cycles(), whole)["fixed"][0]["count"], "no cycle is left")
        self.assertTrue(assess.check(cycles(), whole, [item])[0])
        self.assertEqual(1, assess.progress(cycles("catalog -> orders"), each)["fixed"][0]["count"])

    def test_a_harnessed_project_whose_lock_git_ignores_is_assessed_by_every_rule(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        write(root, {"pom.xml": "<project><properties><java.version>25</java.version></properties></project>",
                     "mvnw": "", ".gitignore": ".claude/\n", "src/main/java/com/acme/App.java":
                     "package com.acme;\n@SpringBootApplication\nclass App {}\n"})
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        installer = [sys.executable, str(SCRIPT.with_name("apply_harness.py")), str(root), "--areas", "correctness"]
        self.assertIn("git add -f .claude/harness.lock",
                      subprocess.run(installer, capture_output=True, text=True, encoding="utf-8").stdout)
        rules = root / "src/test/java/com/acme/CodeRulesTests.java"
        rules.write_text(rules.read_text(encoding="utf-8") + "// formatted\n", encoding="utf-8")
        shutil.rmtree(root / ".claude")
        run = assess.run
        with mock.patch.object(assess, "run", side_effect=lambda command, *rest: run(command, *rest)
                               if "apply_harness.py" in " ".join(command) else subprocess.CompletedProcess([], 1, "", "")):
            assess.assess_gates(root, "com.acme", root / "build.log")
        ran = assess.declared_rules(root, assess.HARNESS_TESTS) | set(assess.gates_run(root))
        for rule in ("CodeRulesTests.springBootTestsShareOneConfiguration", "DesignRulesTests.parameterListsStayShort",
                     "CodeRulesTests.recordsKeepSecretsOutOfToString", "NullAway"):
            self.assertIn(rule, ran)

    def test_what_the_build_rules_found_comes_from_the_run_without_their_record(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        write(root, {"pom.xml": "<project><properties><java.version>17</java.version></properties></project>", "mvnw": "",
                     "src/test/java/com/acme/BuildSetupTests.java": "class BuildSetupTests { @Test void a() {}\n@Test void b() {} }",
                     "src/test/java/com/acme/CodeRulesTests.java": "class CodeRulesTests { @Test void one() {} }"})
        report = root / "target/surefire-reports/TEST-com.acme.BuildSetupTests.xml"

        def assessed(**follow_up: str) -> tuple[str, str]:
            def run(command, *_):
                if "baseline.py" in " ".join(command):
                    case = '<testcase classname="com.acme.BuildSetupTests" name="{}"/>'.format
                    self.assertIn("--keep-partial", command)
                    write(root, {"target/harness-rules-ran.txt": "BuildSetupTests.a\nCodeRulesTests.one\n",
                                 assess.RULE_CHOICES: "BuildSetupTests.a=warn\n",
                                 report.relative_to(root).as_posix(): f"<testsuite>{case('a')}{case('b')}</testsuite>"})
                elif "-B" in command and follow_up:
                    levels = (root / assess.RULE_CHOICES).read_text(encoding="utf-8")
                    self.assertNotIn("=warn", levels, "a rule at warn would hide what it finds")
                    self.assertIn("BuildSetupTests.testsRunOnTheProductionDatabase=new-only\n", levels, "and so would one that only advises")
                    report.write_text("<testsuite>" + "".join(
                        f'<testcase classname="com.acme.BuildSetupTests" name="{name}">{inner}</testcase>'
                        for name, inner in follow_up.items()) + "</testsuite><!-- again -->", encoding="utf-8")
                return subprocess.CompletedProcess(command, 0, "", "")
            with mock.patch.object(assess, "run", run):
                _, note, warning = assess.assess_gates(root, "com.acme", root / "build.log")
            return note, warning

        note, _ = assessed()
        self.assertIn("didn't run BuildSetupTests.a, BuildSetupTests.b", note, "the reports are from baseline.py's own run")
        self.assertEqual(["CodeRulesTests.one"], assess.gates_run(root))
        note, warning = assessed(a="<skipped/>", b="")
        self.assertEqual("", note)
        self.assertIn("Not checked: BuildSetupTests.a.", warning)
        self.assertEqual(["BuildSetupTests.b", "CodeRulesTests.one"], assess.gates_run(root), "b is older than its record")

    def test_a_partial_install_is_assessed_by_every_rule(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        write(root, {"pom.xml": "<project><properties><java.version>17</java.version></properties></project>", "mvnw": "",
                     "src/test/java/com/acme/CodeRulesTests.java": "class CodeRulesTests {}",
                     "src/test/java/com/acme/CodeRulesSupport.java": "final class CodeRulesSupport {}"})
        failed = subprocess.CompletedProcess([], 1, "", "stop here")
        with mock.patch.object(assess, "run", return_value=failed) as ran:
            assess.assess_gates(root, "com.acme", root / "build.log")
        command = ran.call_args_list[0].args[0]
        self.assertIn("design,correctness,tests,determinism,observability", command)
        self.assertIn("--no-observability", command)
        self.assertFalse((root / "src/test/java/com/acme/CodeRulesSupport.java").exists(),
                         "a partial support class kept beside the full rule test doesn't compile")


class CatalogTests(unittest.TestCase):

    def test_rule_methods_read_as_sentences(self):
        self.assertEqual(assess.sentence("timeComesFromAClock"), "Time comes from a clock")
        self.assertEqual(assess.sentence("controllersDontUseRepositories"), "Controllers don't use repositories")
        self.assertEqual(assess.sentence("testsUseJUnit5"), "Tests use JUnit 5")
        self.assertEqual(assess.sentence("springBootTestsShareOneConfiguration"), "Spring Boot tests share one configuration")
        self.assertEqual(assess.sentence("recordsKeepSecretsOutOfToString"), "Records keep secrets out of toString")

    def test_apply_effect_counts_in_words(self):
        self.assertIn("Today's violation is saved as a baseline, and new ones are reported; under some rules a new one fails", assess.effect("tests", 1, 4))
        self.assertIn("Nothing breaks them today", assess.effect("observability", 0, 4))

    def test_findings_the_record_cant_hold_are_not_promised_a_passing_build(self):
        self.assertFalse(assess.fails_until_fixed({"rule": "BuildSetupTests.flywayMigrationsRun"}))
        self.assertFalse(assess.fails_until_fixed({"rule": "ConfigurationKeysTests.shippedConfigHasNoStandInDefaults"}))
        self.assertTrue(assess.fails_until_fixed({"rule": "BuildSetupTests.parallelSettingsLiveInOneFile"}))
        self.assertTrue(assess.fails_until_fixed({"rule": "CodeRulesTests.springTestsHoldTheContextLock"}))
        self.assertFalse(assess.fails_until_fixed({"rule": "CodeRulesTests.timeComesFromAClock"}))
        bug = {"rule": "ErrorProne.BoxedPrimitiveEquality"}
        self.assertTrue(assess.fails_until_fixed(bug) and assess.installed_whatever_is_chosen(bug), "it stops the compile")
        self.assertTrue(assess.installed_whatever_is_chosen({"rule": "BuildSetupTests.flywayMigrationsRun"}))
        self.assertTrue(assess.installed_whatever_is_chosen({"rule": "ConfigurationKeysTests.everyBootKeyIsDefinedAndCurrent"}))
        self.assertFalse(assess.installed_whatever_is_chosen({"rule": "BuildSetupTests.parallelSettingsLiveInOneFile"}))
        self.assertFalse(assess.installed_whatever_is_chosen({"rule": "CodeRulesTests.springTestsHoldTheContextLock"}))
        mixed = assess.effect("correctness", 3, 40, fix=2)
        self.assertIn("Today's violation is saved as a baseline", mixed)
        self.assertIn("2 findings can't be saved in the baseline, so the build fails until they are fixed.", mixed)
        only = assess.effect("correctness", 1, 40, fix=1)
        self.assertNotIn("saved as a baseline,", only)
        self.assertNotIn("Nothing breaks them", only)
        self.assertIn("1 finding can't be saved in the baseline, so the build fails until it is fixed.", only)

    def test_every_rule_says_why_in_full(self):
        catalog = assess.rule_catalog()
        self.assertEqual([], [key for key, entry in catalog.items() if not entry["why"]])
        self.assertNotIn("MAX_PARAMETERS", catalog["DesignRulesTests.parameterListsStayShort"]["why"])
        self.assertTrue(catalog["DesignRulesTests.parameterListsStayShort"]["why"].endswith("by responsibility."))
        self.assertEqual("determinism", catalog["CodeRulesTests.timeComesFromAClock"]["area"])

    def test_details_drop_package_prefixes(self):
        self.assertEqual(assess.shorten("Method <com.acme.shop.Orders.place(java.lang.String)> uses software.amazon.sqs"),
                         "Method <Orders.place(String)> uses software.amazon.sqs")

    def test_details_are_cut_at_a_word(self):
        self.assertEqual(assess.clip("prints accessToken, refreshToken, tokenType", 34), "prints accessToken, refreshToken…")
        self.assertEqual(assess.clip("prints accessToken, refreshToken, tokenType", 30), "prints accessToken…")
        self.assertEqual(assess.clip("short", 30), "short")
        self.assertEqual(assess.clip("x" * 40, 10), "x" * 9 + "…")

    def test_a_note_about_an_sdk_is_not_a_rule(self):
        self.assertIsNone(assess.CONSTRAINT.search("NOTE: this API wants ADF for bodies"))
        self.assertIsNone(assess.CONSTRAINT.search("IMPORTANT: Jira paginates from 0"))
        self.assertIsNotNone(assess.CONSTRAINT.search("leave on queue, do not delete the message"))

    def test_the_agents_text_is_escaped_with_code_spans(self):
        self.assertEqual(assess.inline("See `Orders` <b>"), "See <code>Orders</code> &lt;b&gt;")


class ExcerptTests(unittest.TestCase):

    def test_the_lines_around_a_place_come_from_the_assessed_commit(self):
        folder = Path(tempfile.mkdtemp())
        try:
            write(folder, {"src/A.java": "class A {\n  int b() {\n    return 1;\n  }\n}\n"})
            for command in (["git", "init", "-q"], ["git", "add", "."],
                            ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "a"]):
                subprocess.run(command, cwd=folder, check=True)
            revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=folder, capture_output=True,
                                      text=True).stdout.strip()
            (folder / "src/A.java").write_text("changed since\n", encoding="utf-8")
            report = {"revision": revision, "project_path": str(folder), "commit": revision[:7]}
            shown = assess.excerpt(report, "src/A.java:3", around=1)
            # The indent the shown lines share is dropped, so the snippet doesn't scroll sideways.
            self.assertIn("<li><span>2</span>int b() {</li><li class=at><span>3</span>  return 1;</li>"
                          "<li><span>4</span>}</li>", shown)
            self.assertIn(f"line 3 at {revision[:7]}", shown)
            self.assertEqual("", assess.excerpt(report, "src/A.java"))
            self.assertEqual("", assess.excerpt(report, "src/A.java:99"))
            self.assertEqual("", assess.excerpt(report, "../outside.java:1"))
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class ApplyPanelTests(unittest.TestCase):

    def test_a_page_whose_every_cause_is_ruled_out_offers_no_fix_anywhere(self):
        findings = [{"id": "a1", "kind": "gate", "area": "determinism", "module": "orders",
                     "rule": "CodeRulesTests.timeComesFromAClock", "detail": "Method <com.acme.shop.orders.A.b()> "
                     "calls method <java.time.Instant.now()> in (A.java:3)"},
                    {"id": "b1", "kind": "gate", "area": "correctness", "module": "(build)",
                     "rule": "BuildSetupTests.flywayMigrationsRun", "detail": "pom.xml: add spring-boot-starter-flyway"}]
        report = {"project": "shop", "project_path": "/p", "assess_script": "/h/scripts/assess.py",
                  "report_path": "/p/report.json", "commit": "abc", "base_package": "com.acme.shop",
                  "generated": "now", "days": 90, "build_note": "",
                  "test_contexts": {"spring_test_classes": 0, "distinct_contexts": 0, "dirties_context": 0},
                  "modules": assess.summarise(findings, {}, {}, {}), "findings": findings,
                  "work_items": assess.work_items(findings)}
        guard, wrong = (entry["id"] for entry in assess.causes(findings))
        checked = [{"id": guard, "verdict": "guarded", "why": "A Clock bean.", "where": "src/A.java",
                    "proved": "mvn test: 1 failure with it removed"},
                   {"id": wrong, "verdict": "false-positive", "why": "Flyway is set up.", "where": "pom.xml"}]
        # An empty list is an answer, and isn't filled up; a missing one is.
        bug = {"id": wrong, "verdict": "bug", "why": "It fails.", "where": "pom.xml"}
        page = assess.render(report, {"checked": [checked[0], bug], "first": []})
        self.assertNotIn('class="lead-card', page)
        self.assertIn("No fixes recommended: 1 confirmed below, 1 ruled out.", page)
        linked = {"id": "D-1", "title": "It fails", "verdict": "bug", "why": "w", "where": "pom.xml", "cause": wrong}
        page = assess.render(report, {"checked": [checked[0], bug], "first": [], "found": [linked]})
        self.assertIn("No fixes recommended: 1 confirmed below, 1 ruled out.", page)
        clean = {**report, "findings": [], "work_items": []}
        alone = {key: value for key, value in linked.items() if key != "cause"}
        self.assertIn("No fixes recommended: 1 confirmed below.", assess.render(clean, {"first": [], "found": [alone]}))
        self.assertIn('class="lead-card', assess.render(report, {"checked": [checked[0], bug]}))
        # The same verdict reaches every place a cause is offered: Fix first, What the agent checked, the cards.
        for first in ([], [{"item": guard, "why": "x"}, {"item": wrong, "why": "y"}]):
            page = assess.render(report, {"checked": checked, "first": first})
            self.assertNotIn('data-full="/springboot-architecture:fix-audit', page)
            self.assertIn("No fixes recommended: 2 ruled out.", page)
            boxes = re.findall(r'<input type="checkbox" value="C-[^"]*"[^>]*>', page)
            self.assertEqual(2, len(boxes))
            self.assertTrue(all("disabled" in box for box in boxes), boxes)

    def test_each_part_can_be_left_out_and_the_agents_conclusions_are_rendered_again(self):
        folder = Path(tempfile.mkdtemp())
        try:
            findings = [{"id": "a1", "kind": "gate", "area": "determinism", "module": "orders",
                         "rule": "CodeRulesTests.timeComesFromAClock", "detail": "Method <com.acme.shop.orders.A.b()> "
                         "calls method <java.time.Instant.now()> in (A.java:3)"}]
            report = {"project": "shop", "project_path": str(folder), "assess_script": "/h/scripts/assess.py",
                      "report_path": str(folder / "report.json"), "commit": "abc", "base_package": "com.acme.shop",
                      "generated": "now", "days": 90, "build_note": "",
                      "test_contexts": {"spring_test_classes": 0, "distinct_contexts": 0, "dirties_context": 0},
                      "modules": assess.summarise(findings, {}, {}, {}), "findings": findings,
                      "work_items": assess.work_items(findings)}
            page = assess.render(report)
            for area in set(assess.INSTALLABLE) - {"observability"}:
                self.assertIn(f'class="area" value="{area}" checked', page)
            self.assertIn('class="area" value="observability" id=', page)
            self.assertIn("APPLY.apply + ' --areas ' + chosen.join(',')", page)
            self.assertIn("$('apply-copy').disabled = !chosen.length;", page)
            self.assertIn('"replace": false, "built": true, "pack": false, "nullaway": true}', page)
            self.assertIn("APPLY.replace && left.length ? ' --replace-areas' : ''", page)
            # On a project the harness is installed in, the ticks name the whole set, as the installed pack is ticked.
            harnessed = assess.render({**report, "harnessed": True, "observability_installed": True})
            self.assertIn('"replace": true, "built": true, "pack": true, "nullaway": true}', harnessed)
            self.assertIn('class="area" value="observability" checked', harnessed)
            self.assertIn('"determinism": {"findings": 1, "fix": 0, "kept": 0,', page)
            # Each part's count opens the causes applying it covers, and names where Findings files them.
            self.assertIn('<a href="#causes?part=determinism">1</a>', page)
            self.assertIn("In Findings under Tests may miss a bug", page)
            self.assertIn('<select id="filter-part"><option value="">Any part</option><option value="determinism">', page)
            self.assertIn("&& (!part.value || card.dataset.part === part.value)", page)
            self.assertIn("const kept = left.filter(area => AREA_DATA[area].kept);", page)
            # The Agent panel starts closed and counts unread replies; sorting says its scope and is kept in the address.
            self.assertIn("draw(); open(left === '1');", page)
            self.assertIn("toggle.textContent = 'Agent' + (replies > read ? ' · ' + (replies - read) + ' new' : '');", page)
            self.assertIn("const readKey = 'assess-agent-read:' + REPORT_PATH;", page)
            self.assertIn('<label>Sort within each rule <select id="filter-sort">', page)
            self.assertIn("const filters = {module, harm, part, action, review, q: search, sort};", page)
            self.assertIn("(fix ? fix + (fix === 1 ? ' finding' : ' findings') + ' can’t be saved in the baseline", page)
            setup = {"id": "b1", "kind": "gate", "area": "correctness", "module": "(build)",
                     "rule": "BuildSetupTests.flywayMigrationsRun", "detail": "pom.xml: add spring-boot-starter-flyway"}
            with mock.patch.object(assess, "NEVER_RECORDED", {"flywayMigrationsRun"}):
                failing = assess.render({**report, "findings": [*findings, setup],
                                         "modules": assess.summarise([*findings, setup], {}, {}, {}),
                                         "work_items": assess.work_items([*findings, setup])})
            self.assertIn('"correctness": {"findings": 1, "fix": 0, "kept": 1,', failing)
            self.assertIn("1 finding can&#x27;t be saved in the baseline, so the build fails until it is fixed.", failing)
            self.assertIn('<div class="limits" id="fix-first" hidden><h3>Fix these before the build passes</h3>', failing)
            card = next(entry["id"] for entry in assess.causes([setup]))
            self.assertIn(f'<li data-area="correctness" data-kept data-about="{card}"', failing)
            self.assertIn('<code title="pom.xml: add spring-boot-starter-flyway">pom.xml: add spring-boot-starter-flyway'
                          f'</code> (always installed) <a href="#{card}">Open in Findings</a>'
                          '<span class="agent-acts" hidden>', failing)
            self.assertNotIn('id="fix-first"', page)
            self.assertIn("chosen.set('parts',", page)
            self.assertIn('<div class="pickbar" id="picked" aria-live="polite" hidden><span></span><code id="command">', page)
            self.assertIn(" outside the current filters", page)
            self.assertIn("The command fixes all of them.", page)
            self.assertNotIn('value="comments"', page)
            self.assertIn("<b>Code reads the current time directly, so tests can&#x27;t set it</b>", page)
            cause = assess.causes(findings)[0]["id"]
            self.assertIn('"CodeRulesTests.timeComesFromAClock": "A test can\'t set the time this code sees', page)
            self.assertIn(f'"FINDINGS": {{"{cause}": [["a1", "orders", "Method <A.b()> '
                          'calls method <Instant.now()> in (A.java:3)", "A.b() \\u2192 Instant.now() \\u00b7 A.java:3"]]}', page)
            self.assertIn(f'<ul data-findings="{cause}"></ul>', page)
            self.assertIn(f'data-about="{cause}"', page)
            self.assertNotIn('<li id="f-a1"', page)
            self.assertIn('apply_harness.py', page)
            self.assertNotIn('id="checked"', page, "no empty section")
            self.assertIn("Worst harm first, until the agent ranks them.", page)
            self.assertIn("<b>0 of 1</b>", page)
            unbuilt = assess.render({**report, "build_note": "no build wrapper", "build_warning": ""})
            self.assertNotIn("<b>0 of 1</b>", unbuilt)
            self.assertIn("<b>not run</b>", unbuilt)
            self.assertIn('"replace": false, "built": false, "pack": false, "nullaway": true}', unbuilt)
            self.assertIn("whether it passes is unknown", unbuilt)
            self.assertIn("Not assessed: the build didn&#x27;t run.", unbuilt)
            self.assertNotIn("the baseline is archunit_store", unbuilt)
            boot3 = assess.render({**report, "boot_version": "3.5.0"})
            self.assertIn("Not assessed: this part needs Spring Boot 4", boot3)
            java17 = assess.render({**report, "main_classes": 3, "build_warning": (
                "Assessed without NullAway: the build targets Java 17, and it compiles only on JDK 21.0.8 or later.")})
            self.assertIn("Not assessed: NullAway compiles only on JDK 21.0.8 or later", java17)
            self.assertIn("null-safety findings are missing here, not zero", java17)
            self.assertNotIn("Classes NullAway accepts", java17)
            # The command the Set up tab builds leaves null-safety out, so the installer leaves NullAway out too.
            self.assertIn('<input type="checkbox" class="area" value="null-safety" id=', java17)
            self.assertIn('"nullaway": false}', java17)
            self.assertIn('<input type="checkbox" class="area" value="null-safety" checked',
                          assess.render({**report, "main_classes": 3}))
            self.assertIn("Classes NullAway accepts", assess.render({**report, "main_classes": 3}))
            warned = assess.render({**report, "build_warning": "No build wrapper in this commit; audited with mvn."})
            self.assertIn("<b>0 of 1</b>", warned)
            self.assertIn("audited with mvn.", warned)
            item = report["work_items"][0]["id"]
            (folder / "report.json").write_text(json.dumps(report), encoding="utf-8")
            unchecked = subprocess.run([sys.executable, str(SCRIPT), "--render", str(folder)], capture_output=True,
                                       text=True)
            self.assertEqual(1, unchecked.returncode)
            self.assertIn(f"no conclusions.json: read the code behind {cause}", unchecked.stderr)
            self.assertFalse((folder / "report.html").exists())
            conclusions = {"author": "an agent", "verdict": "Time is read from the wall clock in `orders`.",
                           "commit": "abc",
                           "checked": [{"id": cause, "verdict": "bug", "why": "`now()` decides expiry.",
                                        "where": "src/A.java:1",
                                        "proved": "With a fixed clock, `./mvnw test` fails: expired sent 1"}],
                           "conclusions": [{"title": "Orders can't be tested at a set time", "seen": "One call to now()",
                                            "why": "Tests of expiry guess the time.", "check": "grep -rn now() src",
                                            "evidence": [item, "a1", "CodeRulesTests.timeComesFromAClock",
                                                         "src/A.java"]}],
                           "first": [{"item": item, "why": "It blocks the expiry tests.", "title": "Inject the Clock"},
                                     {"item": "src/A.java", "why": "Read, not measured."},
                                     {"item": "a1", "why": "The one call to fix first."},
                                     {"item": assess.causes(findings)[0]["id"], "why": "One Clock bean."}],
                           "questions": ["Where else is the clock read?"]}
            write(folder, {"src/A.java": "class A {}"})
            (folder / "conclusions.json").write_text(json.dumps(conclusions), encoding="utf-8")
            drawn = subprocess.run([sys.executable, str(SCRIPT), "--render", str(folder)], check=True, capture_output=True,
                                   text=True, encoding="utf-8")
            # The agent that draws the page is told to offer the served one: its reader can't know there is one.
            self.assertIn("Offer the user to serve it", drawn.stdout)
            self.assertIn(f'serve.py" start "{(folder / "report.html").resolve()}"', drawn.stdout)
            page = (folder / "report.html").read_text(encoding="utf-8")
            # The agent's verdict alone heads the page; the counts it replaces are in the tiles.
            self.assertIn('<p class="headline"><b>Time is read from the wall clock in <code>orders</code>.</b> ', page)
            self.assertNotIn('Largest:', page.split('<nav')[0])
            # Ask why beside it quotes the verdict: the server refuses a question about an empty quote.
            self.assertIn('data-quote="Time is read from the wall clock in `orders`."', page)
            self.assertNotIn('<p class="verdict">', page)
            self.assertIn("<dt>To check</dt>", page)
            self.assertNotIn("<dt>Not known</dt>", page)
            cause = assess.causes(findings)[0]["id"]
            self.assertIn(f'<a href="#{cause}">Code reads the current time directly, so tests can&#x27;t set it in orders</a>', page)
            self.assertIn(f'<a href="#{cause}">Code reads the current time directly, so tests can&#x27;t set it</a>', page)
            self.assertIn("Picked by the agent, most important first.", page)
            self.assertIn('<h2><a href="#f-a1">Method &lt;A.b()&gt;', page)
            self.assertIn('<h2><code>src/A.java</code></h2>', page)
            # The agent found a bug behind the cause: its words name it, it leads, and the rule moves inside the card.
            self.assertIn(f'<span class="meta">1 finding in orders</span><code class="cid">{cause}</code></p>'
                          f'<h2><a href="#{cause}">now() decides expiry</a></h2>', page)
            self.assertNotIn('<span class="cause-of">everywhere</span>', page)
            self.assertIn('<tr class="bug"><th><button type="button" data-harm="bug">', page)
            self.assertNotIn('<tr class="t4">', page)
            self.assertIn(f'data-harm="bug"', page)
            self.assertIn('<p class="key">Code reads the current time directly, so tests can&#x27;t set it · Rule <code>', page)
            # The page leads with the agent's fixes, each with the command that hands it over, copied where it is read.
            self.assertIn('<button type="button" role="tab" id="tab-start" data-panel="start" aria-controls="start">'
                          'Fix first<span class=c title="4 things to fix first">4</span></button>', page)
            self.assertIn('<p class="kicker">Fix 1 <span class="verdict-tag v-bug">Bug</span> '
                          '<span class="verdict-tag v-sure">Proven</span><span class="meta">', page)
            self.assertIn(f'</p><h2><a href="#{cause}">Inject the Clock</a></h2>', page)
            self.assertIn(f' {cause}</code><button class="primary" type="button" data-copy="fix-1">Copy</button></div>',
                          page)
            self.assertNotIn("Select for fix", page)
            self.assertIn('data-label="Fix 1: Inject the Clock"', page)
            # The agent panel opens as the reader left it, and a narrow screen stacks the tables.
            self.assertIn("localStorage.getItem('assess-agent-open')", page)
            self.assertIn('<table class="areas parts stack">', page)
            self.assertIn('<td class="num" data-label="Findings today">', page)
            self.assertIn('<p class="status">Agent review: 1 of 1 causes checked: <a href="#checked-bug">1 bug</a>. ',
                          page)
            self.assertIn('<h3 class="group" id="checked-bug">Bugs <span class="c">1</span></h3>', page)
            # Set up names the group the cause is really drawn in once the agent found a bug behind it.
            self.assertIn("In Findings under Confirmed bugs", page)
            # Fix first shows the cause, so the list under it points there instead of saying it again.
            self.assertNotIn(f'id="chk-{cause}"', page)
            self.assertIn('<p class="small">Shown above: <a href="#fix-card-1">Fix 1</a>.</p>', page)
            self.assertEqual(1, page.count('<details class="conclusion">'))
            self.assertNotIn("<h2>What the agent concluded</h2>", page)
            self.assertIn('<details class="conclusion"><summary>Orders can&#x27;t be tested at a set time</summary>', page)
            self.assertIn('<code>src/A.java</code>', page)
            self.assertIn('"STARTERS": ["Where else is the clock read?"]', page)
            self.assertIn('<span class="verdict-tag v-bug">Bug</span>', page)
            self.assertIn('<b>Checked:</b> <code>now()</code> decides expiry. <code>src/A.java:1</code>', page)
            self.assertIn('<b>Proved:</b> With a fixed clock, <code>./mvnw test</code> fails: expired sent 1', page)
            self.assertIn('data-intent="prove">Prove it</button>', page)
            for broken, problem in (
                    ({"checked": []}, f"checked: no verdict for {cause}"),
                    ({"commit": "def"}, "commit: def is not the assessed commit abc"),
                    ({"checked": [{"id": "C-invented", "verdict": "maybe", "why": ""}]},
                     "checked 1: id C-invented is not a cause of this report"),
                    ({"checked": [{"id": cause, "verdict": "maybe", "why": ""}]},
                     "checked 1: verdict must be one of bug, real, guarded, false-positive, unknown"),
                    ({"checked": [{"id": cause, "verdict": "guarded", "why": "a lock"}]},
                     "checked 1: where must be a file of the project"),
                    ({"checked": [{"id": cause, "verdict": "bug", "why": "x", "where": "src/A.java", "proved": " "}]},
                     "checked 1: proved is the command you ran and what it printed")):
                (folder / "conclusions.json").write_text(json.dumps({**conclusions, **broken}), encoding="utf-8")
                refused = subprocess.run([sys.executable, str(SCRIPT), "--render", str(folder)],
                                         capture_output=True, text=True)
                self.assertEqual(1, refused.returncode)
                self.assertIn(problem, refused.stderr)
            (folder / "conclusions.json").write_text(json.dumps(
                {**conclusions, "checked": [{"id": cause, "verdict": "unknown", "why": "Needs a run."}]}),
                encoding="utf-8")
            subprocess.run([sys.executable, str(SCRIPT), "--render", str(folder)], check=True, capture_output=True)
            self.assertIn('<span class="verdict-tag v-unknown">Suspected</span>',
                          (folder / "report.html").read_text(encoding="utf-8"))
            (folder / "conclusions.json").write_text(json.dumps(
                {**conclusions, "checked": [{"id": cause, "verdict": "guarded", "why": "A Clock bean.",
                                             "where": "src/A.java"}]}), encoding="utf-8")
            subprocess.run([sys.executable, str(SCRIPT), "--render", str(folder)], check=True, capture_output=True)
            page = (folder / "report.html").read_text(encoding="utf-8")
            # A guard nobody ran is a claim: it isn't ruled out, and its cause is still something to do.
            self.assertNotIn("ruled out</span>", page)
            self.assertIn(f'id="{cause}" data-order="0" data-harm="t4" data-action="fix" data-review="untested"', page)
            self.assertIn('<option value="untested">Guard not proved by a run</option>', page)
            self.assertIn("1 guard not proved by a run", page.split('<p class="status">')[1].split("</p>")[0])
            self.assertNotIn("ntested guard", page, "a test may cover the guard; what is missing is a run that proves it")
            self.assertIn("No test run shows this guard holds yet.", page)
            self.assertIn('<h3 class="group" id="checked-untested">Guards awaiting proof <span class="c">1</span></h3>',
                          page)
            self.assertNotIn('Ruled out: nothing to fix', page)
            # Once a run proved it, it is ruled out and recorded as known, not fixed.
            (folder / "conclusions.json").write_text(json.dumps(
                {**conclusions, "checked": [{"id": cause, "verdict": "guarded", "why": "A Clock bean.",
                                             "where": "src/A.java", "proved": "mvn test: 1 failure with it removed"}]}),
                encoding="utf-8")
            subprocess.run([sys.executable, str(SCRIPT), "--render", str(folder)], check=True, capture_output=True)
            page = (folder / "report.html").read_text(encoding="utf-8")
            self.assertIn('<span class="small">1 ruled out</span>', page)
            self.assertIn(f'id="{cause}" data-order="0" data-harm="t4" data-action="record" data-review="ruled-out"', page)
            self.assertIn('<span class="act record">Record as known</span>', page)
            self.assertIn('<h3 class="group" id="checked-guarded">Proven guards <span class="c">1</span></h3>', page)
            # Nothing to fix, so it can't be ticked into a /fix-audit command.
            self.assertIn(f'<input type="checkbox" value="{cause}" disabled title="Ruled out: nothing to fix" ', page)
            # Fix first offers no command for it either, even when the agent ranked it first.
            self.assertNotIn('data-full="/springboot-architecture:fix-audit', page)
            (folder / "conclusions.json").write_text(json.dumps(
                {**conclusions, "first": [], "checked": [{"id": cause, "verdict": "false-positive", "why": "A test clock.",
                                                          "where": "src/A.java"}]}), encoding="utf-8")
            subprocess.run([sys.executable, str(SCRIPT), "--render", str(folder)], check=True, capture_output=True)
            page = (folder / "report.html").read_text(encoding="utf-8")
            self.assertNotIn('data-full="/springboot-architecture:fix-audit', page)
            self.assertIn('<p class="lead">No fixes recommended: 1 ruled out. '
                          '<a href="#causes?review=ruled-out">See the evidence</a>.</p>', page)
            (folder / "conclusions.json").write_text(json.dumps(
                {**conclusions, "conclusions": [{**conclusions["conclusions"][0], "evidence": ["W-invented", "../outside.java"],
                                                 "run": "x"}], "first": [{"item": "W-invented"}, "W-invented"]}), encoding="utf-8")
            refused = subprocess.run([sys.executable, str(SCRIPT), "--render", str(folder)], capture_output=True,
                                     text=True)
            self.assertEqual(1, refused.returncode)
            for problem in ("evidence W-invented is neither in report.json nor a file of the project",
                            "evidence ../outside.java is neither", "unknown field run",
                            "first 1: item W-invented is not a cause, a work item, a finding id, a found id or a file of the project",
                            "first 1: why is required", "first 2: must be an object {item, why, title}"):
                self.assertIn(problem, refused.stderr)
            self.assertIn("No fixes recommended: 1 ruled out.", (folder / "report.html").read_text(encoding="utf-8"))
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class FoundProblemTests(unittest.TestCase):
    """Problems the agent found by reading, which no rule points at."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        write(self.folder, {"src/A.java": "class A {}"})
        findings = [{"id": "a1", "kind": "gate", "area": "determinism", "module": "orders",
                     "rule": "CodeRulesTests.timeComesFromAClock", "detail": "Method <com.acme.shop.orders.A.b()> "
                     "calls method <java.time.Instant.now()> in (A.java:3)"}]
        self.report = {"project": "shop", "project_path": str(self.folder), "assess_script": "/h/scripts/assess.py",
                       "report_path": str(self.folder / "report.json"), "commit": "abc",
                       "base_package": "com.acme.shop", "generated": "now", "days": 90, "build_note": "",
                       "test_contexts": {"spring_test_classes": 0, "distinct_contexts": 0, "dirties_context": 0},
                       "modules": assess.summarise(findings, {}, {}, {}), "findings": findings,
                       "work_items": assess.work_items(findings)}
        self.cause = assess.causes(findings)[0]["id"]

    @staticmethod
    def problem(name, **fields):
        return {"id": name, "title": f"Deleting loses {name}", "verdict": "bug", "why": "The cascade reaches it.",
                "where": "src/A.java:1", **fields}

    def conclusions(self, found, first=(), verdict="bug"):
        return {"author": "an agent", "verdict": "Fix the deletes.", "commit": "abc",
                "checked": [{"id": self.cause, "verdict": verdict, "why": "It decides expiry.", "where": "src/A.java:1"}],
                "found": found, "first": [{"item": name, "why": "It loses data."} for name in first]}

    def problems(self, conclusions):
        (self.folder / "conclusions.json").write_text(json.dumps(conclusions), encoding="utf-8")
        return assess.read_conclusions(self.folder, self.report)[1]

    def page(self, conclusions):
        self.assertEqual([], self.problems(conclusions))
        return assess.render(self.report, conclusions)

    def setup_of(self, steps=1, **parts):
        chosen = {part: {"when": "no", "why": f"No {part} here."} for part in assess.INSTALLABLE}
        chosen.update({part: {"when": when, "why": why} for part, (when, why) in parts.items()})
        return {"parts": chosen, "steps": [{"title": f"Step {number}", "change": "Move `now()` out", "done": "A test fails before it",
                                            "next": "It is merged"} for number in range(steps)]}

    def test_the_page_ticks_what_the_agent_recommends_and_says_why(self):
        setup = self.setup_of(2, determinism=("now", "`src/A.java` reads the clock."), guardrails=("now", "Agents edit rules."),
                              formatter=("ask", "Is one reformat commit <worth> it?"), tests=("later", "After the clock."))
        page = self.page({**self.conclusions([]), "setup": setup})
        self.assertIn('class="area" value="determinism" checked', page)
        for area in set(assess.INSTALLABLE) - {"determinism"}:
            self.assertIn(f'class="area" value="{area}" id=', page)
        self.assertIn('<b class="when now">Install now</b> <code>src/A.java</code> reads the clock.', page)
        self.assertIn('<b class="when later">Later</b> After the clock.', page)
        self.assertIn('<b class="when ask">Ask the team</b> Is one reformat commit &lt;worth&gt; it?', page)
        self.assertIn('class="extra" value="--guardrails" checked>', page)
        self.assertIn('class="extra" value="--formatter">', page)
        steps = page.split('id="adoption"')[1].split("</ol>")[0]
        self.assertEqual(2, steps.count("<li>"))
        self.assertIn("Move <code>now()</code> out", steps)
        self.assertIn("The agent recommends installing Determinism and Agent hooks and their CI check now, in 2 steps.", page)
        self.assertIn('class="area" value="observability" checked', self.page(
            {**self.conclusions([]), "setup": self.setup_of(1, observability=("now", "Agents read its traces."))}))
        nothing = self.page({**self.conclusions([]), "setup": self.setup_of(1)})
        self.assertNotRegex(nothing, 'class="area" value="[a-z-]+" checked')
        self.assertIn("The agent recommends installing nothing yet, and 1 step.", nothing)

    def test_a_first_install_leaves_the_teams_own_parallel_tests_alone(self):
        self.report["extras_on"] = ["--parallel-tests"]
        self.assertIn("(APPLY.replace && parallel && parallel.dataset.on && !chosen.includes('tests') ? ' --no-parallel-tests' : '')",
                      self.page({**self.conclusions([]), "setup": self.setup_of(1)}))

    def test_without_a_recommendation_the_page_says_the_ticks_are_no_advice(self):
        page = self.page(self.conclusions([]))
        self.assertIn('class="area" value="determinism" checked', page)
        self.assertIn("Ticked is what this run could check, not advice", page)
        self.assertNotIn('id="adoption"', page)

    def test_a_setup_the_report_does_not_support_is_refused(self):
        def said(setup, **report):
            with mock.patch.dict(self.report, report):
                return " | ".join(self.problems({**self.conclusions([]), "setup": setup}))
        good = self.setup_of(1, modules=("now", "`orders` and `billing` own their data."))
        self.assertEqual("", said(good))
        self.assertIn("setup: modules now: this run didn't check it", said(
            good, build_warning=f"{assess.MODULES_UNCHECKED}: nothing in the project declares modules."))
        self.assertIn("setup: modules now: this run didn't check it", said(good, build_note="no wrapper"))
        self.assertIn("setup: modules now: the harness needs Spring Boot 4", said(good, boot_version="3.5.1"))
        self.assertEqual("", said(self.setup_of(1), boot_version="3.5.1"), "install nothing yet is a plan")
        self.assertIn("setup: the harness is installed already", said(good, harnessed=True))
        # The page has no command for these.
        self.assertIn("setup: guardrails now: it needs a part installed now", said(self.setup_of(1, guardrails=("now", "x"))))
        parallel = {"parallel-tests": ("now", "x"), "design": ("now", "x")}
        self.assertIn("setup: parallel-tests now: it needs tests installed now", said(self.setup_of(1, **parallel)))
        self.assertEqual("", said(self.setup_of(1, **parallel, tests=("now", "x"))))
        for broken in ([], {"parts": good["parts"], "steps": []}, self.setup_of(1, speed=("no", "x")),
                       self.setup_of(1, tests=("soon", "x")), self.setup_of(1, tests=("no", " ")),
                       {"parts": {"tests": {"when": "no", "why": "x"}}, "steps": good["steps"]},
                       {**good, "steps": [{"title": "a", "change": "b"}]}, self.setup_of(1, tests=([], "x")),
                       {**good, "steps": [{**good["steps"][0], "next": True}]}):
            self.assertIn("setup: write", said(broken))

    def test_two_bugs_in_one_file_are_counted_labelled_and_handed_over_whatever_their_order(self):
        two = [self.problem("D-1", verify="Other pets stay."), self.problem("D-2", proved="mvn test printed pets = 0")]
        for found in (two, two[::-1]):
            page = self.page(self.conclusions(found, ["D-1", "D-2"]))
            self.assertIn('<b>3 confirmed bugs</b></a>, 2 of them found during code review.', page)
            self.assertIn("Agent review: 1 of 1 causes checked: ", page)
            self.assertIn('<h3 class="group" id="checked-bug">Bugs <span class="c">3</span></h3>', page)
            for name, sure in (("D-1", "Confirmed"), ("D-2", "Proven")):
                self.assertEqual(1, page.count(f'id="{name}"'))
                card = page.split(f'id="{name}"')[1].split('data-copy="fix-')[0]
                self.assertIn(f'v-bug">Bug</span> <span class="verdict-tag v-sure">{sure}</span>', card)
                self.assertIn(f"<h2>Deleting loses {name}</h2>", card)
                self.assertIn("Where: src/A.java:1 (at commit abc)", card)
            self.assertIn("How to verify: Other pets stay.", page)
            self.assertEqual({self.cause}, set(re.findall(r'data-full="/springboot-architecture:fix-audit \S+ ([^"]+)"', page)))

    def test_the_findings_tab_counts_the_problems_found_beside_its_causes(self):
        for found, said in (([], None), ([self.problem("D-1")], "1 more found during code review is under"),
                            ([self.problem("D-1"), self.problem("D-2")], "2 more found during code review are under"),
                            ([self.problem("D-1", cause=self.cause)], None)):
            with self.subTest(found=len(found), said=said):
                shown = re.search(r"\d+ more found during code review \w+ under", self.page(self.conclusions(found)))
                self.assertEqual(said, shown and shown.group())

    def test_a_found_bug_that_is_a_causes_bug_counts_once(self):
        page = self.page(self.conclusions([self.problem("D-1", cause=self.cause)], ["D-1"]))
        self.assertIn('<b>1 confirmed bug</b></a>, found during code review.', page)
        self.assertIn("Agent review: 1 of 1 causes checked: ", page)
        self.assertNotIn(f'id="chk-{self.cause}"', page)

    def test_a_suspected_problem_is_investigated_and_not_counted_as_a_bug(self):
        page = self.page(self.conclusions([self.problem("D-1", verdict="unknown")], ["D-1"], verdict="real"))
        self.assertNotIn("confirmed bug", page.split("<nav")[0])
        self.assertIn('1 other problem <a href="#checked">found during code review</a>.', page)
        self.assertIn('v-unknown">Suspected</span>', page)
        self.assertIn("Investigate this suspected problem; change no code.", page)
        self.assertIn(">Copy investigation prompt</button>", page)

    def test_a_found_bug_that_isnt_ranked_is_listed_and_leads_when_nothing_is(self):
        page = self.page(self.conclusions([self.problem("D-1")], [self.cause]))
        self.assertIn('<details class="checked-item" id="D-1"', page)
        unranked = self.conclusions([self.problem("D-1")])
        del unranked["first"]
        self.assertIn('id="D-1"', self.page(unranked).split('id="checked"')[0])

    def test_conclusions_about_one_ranked_problem_move_into_its_card(self):
        both = [{"title": title, "seen": "s", "why": "w", "evidence": evidence} for title, evidence in (
            ("About one", ["D-1", "src/A.java"]), ("About two", ["D-1", self.cause]))]
        page = self.page({**self.conclusions([self.problem("D-1")], ["D-1"]), "conclusions": both})
        top, below = page.split("<h2>What the agent concluded</h2>")
        self.assertIn("About one", top)
        self.assertIn("About two", below)
        self.assertNotIn("About one", below)

    def test_what_is_wrong_with_found_is_named(self):
        for found, problem in (
                ("x", "found: a list of"),
                ([self.problem("1")], "found 1: id is D- and a name"),
                ([self.problem("D-1"), self.problem("D-1")], "found 2: id D-1 is used twice"),
                ([self.problem("D-1", verdict="guarded")], "found 1: verdict must be one of bug, real, unknown"),
                ([self.problem("D-1", where="src/B.java:1")], "found 1: where must be a file of the project"),
                ([self.problem("D-1", title="")], "found 1: title is required"),
                ([self.problem("D-1", cause="C-no")], "found 1: cause C-no is not a cause of this report"),
                ([self.problem("D-1", cause=self.cause, verdict="real")], "its checked verdict must match")):
            self.assertIn(problem, "\n".join(self.problems(self.conclusions(found))))
        twice = self.conclusions([self.problem("D-1", cause=self.cause)], ["D-1", self.cause])
        self.assertIn(f"first: D-1 and {self.cause} are the same problem; keep one", self.problems(twice))

    def test_a_first_item_that_is_only_a_file_renders_with_a_warning_and_no_verdict(self):
        (self.folder / "report.json").write_text(json.dumps(self.report), encoding="utf-8")
        old = self.conclusions([], ["src/A.java"])
        del old["found"]
        (self.folder / "conclusions.json").write_text(json.dumps(old), encoding="utf-8")
        done = subprocess.run([sys.executable, str(SCRIPT), "--render", str(self.folder)], capture_output=True, text=True)
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertIn("WARN: first item src/A.java is only a file", done.stderr)
        card = (self.folder / "report.html").read_text(encoding="utf-8").split('<p class="kicker">Fix 1')[1]
        self.assertTrue(card.startswith('<span class="meta">Found during code review</span>'), card[:200])


class PlainWordsTests(unittest.TestCase):
    def test_every_harness_rule_has_a_plain_title(self):
        named = {key: entry["problem"] for key, entry in assess.rule_catalog().items() if "problem" in entry}
        self.assertTrue(named)
        self.assertEqual([], [key for key, problem in named.items() if problem.startswith("Breaks")])

    def test_the_builds_limits_read_as_what_was_skipped_and_what_to_do(self):
        warning = ("No build wrapper in this commit; audited with the system mvn. Add mvnw before applying the harness. "
                   "Spring Boot 3.5.0: assessed without the parts that need Boot 4 (the observability pack, and the "
                   "Jackson 3 and Flyway starter rules), on Spring Modulith 1.4. The harness installs without them "
                   "too. Something new.")
        skipped, todo, other = assess.plain_limits(warning)
        self.assertEqual(1, len(skipped))
        self.assertIn("This project is on Spring Boot 3.5.0", skipped[0])
        self.assertEqual(["Commit a build wrapper (mvnw)", "Upgrade to Spring Boot 4"],
                         [step.split(":")[0].split(" (the")[0].split(",")[0] for step in todo])
        self.assertEqual(["Something new."], other)

    def test_a_flagged_comment_says_why_and_shows_its_lines(self):
        root = Path(tempfile.mkdtemp())
        try:
            write(root, {"src/A.java": "class A {\n  void b() {\n    // revisit once billing moves\n    c();\n  }\n}\n"})
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "a"], cwd=root,
                           check=True)
            revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
            report = {"revision": revision, "project_path": str(root)}
            comment = {"id": "w1", "kind": "signal", "area": "comments", "module": "a", "rule": "workaround-comment",
                       "detail": "src/A.java:3: revisit once billing moves"}
            test = {"id": "t1", "kind": "signal", "area": "tests", "module": "a", "rule": "whole-application-repository-test",
                    "detail": "src/test/ATest.java:4: b()", "excerpt": "when(x.y()).thenReturn(1);\nassertThat(a.b()).isEqualTo(1);"}
            shown = assess.previews(report, [comment, test])
            self.assertEqual({"why": "Listed because it says “revisit”.", "start": 1, "at": 3,
                              "lines": ["class A {", "  void b() {", "    // revisit once billing moves", "    c();", "  }"]},
                             shown["w1"])
            self.assertEqual(["when(x.y()).thenReturn(1);", "assertThat(a.b()).isEqualTo(1);"], shown["t1"]["lines"])
            self.assertEqual("Listed because it hides the compiler's “unchecked” warning here: fix the cause, or say why "
                             "it is safe.", assess.flagged_for({"rule": "suppression", "detail": "src/A.java:2: "
                                                                "@SuppressWarnings(\"unchecked\")"}))
        finally:
            shutil.rmtree(root, ignore_errors=True)


class ErrorProneTests(unittest.TestCase):
    def test_error_prone_errors_other_than_nullaway_are_findings_once_each(self):
        target = Path(tempfile.mkdtemp())
        error = ("[ERROR] /C:/T/project/src/main/java/com/acme/shop/orders/Ledger.java:[12,9] [ReturnValueIgnored] "
                 "Return value of 'orElseThrow' must be used\n")
        output = error + error + ("[ERROR] /C:/T/project/src/main/java/com/acme/shop/orders/A.java:[3,1] [NullAway] "
                                  "dereferenced expression is @Nullable\n")
        listed = "src/main/java/com/acme/shop/orders/Ledger.java:12: error: [ReturnValueIgnored] Return value of 'orElseThrow' must be used\n"
        self.assertEqual(assess.error_prone_findings(target, BASE, error), assess.error_prone_findings(target, BASE, listed),
                         "as baseline.py lists it")
        findings = assess.error_prone_findings(target, BASE, output)
        self.assertEqual([("ErrorProne.ReturnValueIgnored", "orders", "correctness")],
                         [(f["rule"], f["module"], f["area"]) for f in findings])
        self.assertTrue(findings[0]["detail"].startswith("src/main/java/com/acme/shop/orders/Ledger.java:12: "))
        self.assertEqual("ErrorProne", assess.rule_key(findings[0]))
        again = output + error.replace("[12,9]", "[26,9]") + error
        self.assertEqual(["src/main/java/com/acme/shop/orders/Ledger.java:12", "src/main/java/com/acme/shop/orders/Ledger.java:26"],
                         [f["detail"].split(": ")[0] for f in assess.error_prone_findings(target, BASE, again)])
        self.assertEqual(findings[0]["id"], assess.error_prone_findings(target, BASE, again)[0]["id"])
        shutil.rmtree(target, ignore_errors=True)

    def test_a_baseline_failure_keeps_its_headline_and_cause_however_long_the_build_output(self):
        message = ("ERROR: the ArchUnit rule tests failed while recording today's violations.\nA JVM ran out of heap."
                   "\nFull build output: /out/build.log\nIts last lines:\n" + "[ERROR] stack\n" * 400)
        failure = assess.baseline_failure("NullAway: marked 3 methods\nERROR: an earlier round\n" + message)
        self.assertEqual(message, failure)
        self.assertEqual("x" * 2000, assess.baseline_failure("y" + "x" * 2000))


class UndeclaredModulesTests(unittest.TestCase):
    """A project whose packages are layers got hundreds of module findings, or a build that Spring Modulith stopped."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        write(self.root, {"pom.xml": "<project><properties><java.version>17</java.version></properties></project>", "mvnw": "",
                          "src/main/java/com/acme/App.java": "package com.acme;\n@SpringBootApplication\nclass App {}\n",
                          "src/main/java/com/acme/modules/billing/Bill.java": "package com.acme.modules.billing;\n@Entity\npublic class Bill {}\n",
                          "src/main/java/com/acme/web/BillController.java": "package com.acme.web;\n\n"
                          "import com.acme.modules.billing.Bill;\n\n@RestController\nclass BillController { Bill bill; }\n"})
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)

    def gates(self, modules: bool | None = None) -> tuple[str, str, dict]:
        """The warning, why modules are left out, and the environment baseline.py ran in; only the installer runs for real."""
        run, seen = assess.run, {}

        def only_the_installer(command, folder, env=None):
            if "apply_harness.py" in " ".join(command):
                return run(command, folder)
            if "baseline.py" in " ".join(command):
                seen.update(env or {})
            return subprocess.CompletedProcess(command, 1, "", "stop here")
        why = assess.modules_left_out(self.root, "com.acme", modules)
        with mock.patch.object(assess, "run", only_the_installer):
            return assess.assess_gates(self.root, "com.acme", self.root / "build.log", modules)[2], why, seen

    def test_undeclared_modules_are_not_checked_and_the_report_says_so(self):
        _, why, _ = self.gates()
        warning = assess.MODULES_UNCHECKED + why + "."
        self.assertEqual("nothing in the project declares modules", why)
        self.assertFalse((self.root / "src/test/java/com/acme/ModuleBoundariesTests.java").exists())
        skipped, _, other = assess.plain_limits(warning)
        self.assertEqual([], other)
        self.assertIn("Module boundaries", skipped[0])
        self.assertIn("--modules", skipped[0])

    def test_asked_for_modules_are_checked(self):
        for asked, names in ((True, "MODULES = List.of();"), (["modules.billing"], 'MODULES = List.of("modules.billing");')):
            _, why, env = self.gates(modules=asked)
            self.assertEqual("", why)
            self.assertIn(names, (self.root / "src/test/java/com/acme/ModuleBoundariesTests.java").read_text(encoding="utf-8"))
            self.assertNotIn("SPRING_MODULITH_DETECTION_STRATEGY", env, "it would win over the project's own")
        self.gates()
        self.assertIn('"modules.billing"', (self.root / "src/test/java/com/acme/ModuleBoundariesTests.java").read_text(encoding="utf-8"))

    def test_a_class_belongs_to_the_innermost_named_module(self):
        self.addCleanup(assess.NAMED_MODULES.clear)
        module = lambda name: assess.module_of_class(name, "com.acme")
        self.assertEqual("modules", module("com.acme.modules.billing.Bill"))
        self.assertEqual("domain", module("com.acme.domain.entity.Order"), "a layer isn't a folder of modules")
        assess.NAMED_MODULES[:] = ["modules.billing", "orders"]
        self.assertEqual(["modules.billing", "orders", "modules", "web", "(root)"], [module(f"com.acme.{name}") for name in (
            "modules.billing.internal.Secret", "orders.Order", "modules.Page", "web.BillController", "App")])

    def test_the_modules_come_from_the_caller_the_installed_test_or_the_annotations(self):
        names = lambda asked=None: assess.module_names(self.root, "com.acme", asked)
        self.assertEqual([], names())
        write(self.root, {"src/main/java/com/acme/modules/billing/package-info.java":
                          "@org.springframework.modulith.ApplicationModule\npackage com.acme.modules.billing;\n",
                          "src/main/java/com/acme/web/package-info.java": "// @ApplicationModule\npackage com.acme.web;\n"})
        self.assertEqual(["modules.billing"], names())
        self.gates(modules=["web"])
        self.assertEqual(["web"], names())
        self.assertEqual(["modules.billing"], names(True), "asked for all, as the installer then forgets the names")
        self.assertEqual(["modules"], names(["modules"]))

    def test_an_installed_check_stays_when_the_lock_is_not_in_the_commit(self):
        self.gates(modules=True)
        shutil.rmtree(self.root / ".claude")
        self.assertEqual("", assess.modules_left_out(self.root, "com.acme", None))
        write(self.root, {".claude/harness.lock": '{"options": {"modules": false}}'})
        self.assertEqual("the installed harness leaves them out", assess.modules_left_out(self.root, "com.acme", None))

    def test_the_packages_are_listed_for_an_agent_to_tell_layers_from_modules(self):
        facts = assess.package_facts(self.root, "com.acme")
        self.assertEqual(["(root): classes 1", "modules: classes 1, directly in it 0 (entity 1); inside: billing 1",
                          "web: classes 1 (controller 1); uses modules 1"], facts)
        shown = subprocess.run([sys.executable, str(SCRIPT), str(self.root), "--packages"], capture_output=True, text=True,
                               encoding="utf-8")
        self.assertEqual(0, shown.returncode, shown.stderr)
        self.assertIn("web: classes 1 (controller 1); uses modules 1", shown.stdout)

    def test_the_install_command_names_the_modules_the_report_checked(self):
        page = assess.render({**modules_report([finding("CodeRulesTests.x", "web", 1)], {}), "modules_flag": "--modules orders,modules.billing"})
        self.assertIn('"modules": "--modules orders,modules.billing"', page)
        self.assertIn("chosen.includes('modules') ? ' ' + APPLY.modules", page)

    def test_the_page_and_the_brief_say_it_first_and_leave_the_part_unticked(self):
        warning = assess.MODULES_UNCHECKED + self.gates()[1] + "."
        report = {**modules_report([finding("CodeRulesTests.x", "web", 1)], {}), "build_warning": warning,
                  "packages": assess.package_facts(self.root, "com.acme")}
        page = assess.render(report)
        self.assertIn("Module boundaries were not checked", page.split('class="tabs"')[0])
        self.assertIn('value="modules" id="part-modules"', page)
        self.assertIn("Not assessed: nothing in the project declares modules", page)
        shown = assess.brief(report).splitlines()
        self.assertIn("Module boundaries weren't checked", shown[1])
        self.assertTrue(any("web: classes 1 (controller 1)" in line for line in shown))


class BootVersionTests(unittest.TestCase):
    def test_the_boot_version_comes_from_the_parent_or_the_plugin(self):
        project = Path(tempfile.mkdtemp())
        try:
            self.assertEqual("", assess.boot_version(project))
            write(project, {"build.gradle.kts": 'plugins {\n    id("org.springframework.boot") version "3.5.4"\n}\n'})
            self.assertEqual("3.5.4", assess.boot_version(project))
            write(project, {"pom.xml": "<project><parent>\n  <groupId>org.springframework.boot</groupId>\n"
                                       "  <artifactId>spring-boot-starter-parent</artifactId>\n"
                                       "  <version>4.1.1</version>\n</parent></project>"})
            self.assertEqual("4.1.1", assess.boot_version(project))
        finally:
            shutil.rmtree(project, ignore_errors=True)


class WrapperTests(unittest.TestCase):
    def test_a_project_without_a_build_wrapper_gets_a_plain_note_and_no_findings(self):
        project = Path(tempfile.mkdtemp())
        try:
            (project / "pom.xml").write_text("<project/>", encoding="utf-8")
            for command in (["init", "-q"], ["add", "."],
                            ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "x"]):
                subprocess.run(["git", *command], cwd=project, check=True)
            with mock.patch.object(assess.shutil, "which", return_value=None):
                findings, note, warning = assess.assess_gates(project, "com.acme", project / "build.log")
            self.assertEqual([], findings)
            self.assertIn("no build wrapper", note)
            self.assertIn("No mvn or gradle on PATH", note)
            self.assertEqual("", warning)
        finally:
            shutil.rmtree(project, ignore_errors=True)

    def test_a_missing_wrapper_is_made_with_the_build_tool_on_path(self):
        project = Path(tempfile.mkdtemp())
        try:
            (project / "build.gradle.kts").write_text("", encoding="utf-8")
            done = subprocess.CompletedProcess([], 0, "", "")
            with mock.patch.object(assess.shutil, "which", return_value="/usr/bin/gradle"), \
                    mock.patch.object(assess, "run", return_value=done) as ran:
                self.assertEqual(("gradle", ""), assess.system_wrapper(project))
            ran.assert_called_once_with(["/usr/bin/gradle", "wrapper"], project)
            failed = subprocess.CompletedProcess([], 1, "", "no network")
            with mock.patch.object(assess.shutil, "which", return_value="/usr/bin/gradle"), \
                    mock.patch.object(assess, "run", return_value=failed):
                self.assertEqual(("gradle", "no network"), assess.system_wrapper(project))
        finally:
            shutil.rmtree(project, ignore_errors=True)


class ReportTests(unittest.TestCase):

    def test_the_page_lists_modules_by_churn_and_findings_and_escapes_details(self):
        findings = [{"id": "a1", "kind": "gate", "area": "tests", "module": "orders", "rule": "CodeRulesTests.x",
                     "detail": "Method <a> calls </script><b>"},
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
        self.assertIn(r'["a1", "orders", "Method <a> calls <\/script><b>", "a \u2192 /script"]', page)
        self.assertEqual(page.count("</script>"), 2)
        self.assertIn("Show the causes in orders · comment lines 20% · 0 why comments", page)
        self.assertIn("Show the causes in catalog · comment lines – · 0 why comments", page)
        self.assertIn('"REPORT_PATH": "/tmp/r/report.json"', page)
        self.assertIn('<p class="headline"><b>1 rule violation today, in orders.</b>', page)
        self.assertNotIn("http", page.split("<body>")[1])
        json.dumps(report)

    def test_a_boundary_finding_reads_as_text_not_as_its_key(self):
        for key, said in (("cycle|catalog|orders", "catalog -> orders"), ("unused-allowance|orders|billing", "orders -> billing"),
                          ("wide-allowance|orders|billing", "orders -> billing"), ("wildcard-allowance|orders|*", "orders -> *"),
                          ("layer-interface|orders|service", "orders :: service"),
                          ("open|orders|depends|billing", "orders depends billing"),
                          ("other|Module 'orders' is odd", "Module 'orders' is odd")):
            kind, _, rest = key.partition("|")
            self.assertEqual(said, assess.boundary_text(kind, rest))

    def test_a_package_that_holds_only_tests_is_not_counted_as_a_module(self):
        findings = [finding("CodeRulesTests.x", module, 1) for module in ("orders", "integration", "(root)")]
        lines = {"lines": 10, "comments": 1, "decisions": 0}
        report = {**modules_report(findings, {"orders": 1}, {"orders": lines, "catalog": lines, "(root)": lines}),
                  "main_classes": 9}
        self.assertIn(", 2 modules.", assess.count_line(report))
        page = assess.render(report)
        self.assertIn('Modules<span class=c title="2 modules">2</span>', page)
        self.assertIn("9 main\nclasses in 2 modules", page)
        self.assertIn("<b>1 of 2</b>", page.split("Modules with no rule violations")[1][:60])
        # Its findings stay in reach, apart from the modules.
        apart = page.split("<summary>Project root, build and test-only packages · 2 findings</summary>")[1]
        self.assertIn('data-module="integration"', apart.split("</details>")[0])

    def test_modules_are_ranked_and_count_gates_before_signals(self):
        findings = [finding("CodeRulesTests.x", "orders", 1), finding("CodeRulesTests.x", "orders", 2),
                    finding("todo", "orders", 1, "signal"), finding("CodeRulesTests.x", "catalog", 1),
                    finding("CodeRulesTests.x", "(root)", 1)]
        page = assess.render(modules_report(findings, {"orders": 5, "catalog": 1}))
        orders, catalog = module_row(page, "orders"), module_row(page, "catalog")
        self.assertIn('data-label="rank">1<', orders)
        self.assertIn('data-label="build-rule findings"><b>2</b></td><td class="num" data-label="read from the code">1<', orders)
        self.assertIn('data-label="rank">2<', catalog)
        self.assertIn("(changes + 1) × (build-rule findings + 1)", orders)
        self.assertIn('aria-controls="modules">Modules<span class=c title="2 modules">2</span>', page)

    def test_each_module_has_one_bar_scaled_to_the_largest_module(self):
        findings = ([{**finding("ModuleBoundariesTests.x", "orders", number), "area": "modules"} for number in range(3)]
                    + [finding("CodeRulesTests.x", "orders", 9), finding("CodeRulesTests.x", "catalog", 1),
                       finding("CodeRulesTests.x", "catalog", 2)])
        page = assess.render(modules_report(findings, {"orders": 1}, {"orders": {"lines": 50, "comments": 6,
                                                                                  "decisions": 3}}))
        orders, catalog = module_row(page, "orders"), module_row(page, "catalog")
        self.assertIn('<span style="--w:75%;--c:var(--t2)" title="Blocks safe change: 3"></span>'
                      '<span style="--w:25%;--c:var(--t4)" title="Tests may miss a bug: 1"></span>', orders)
        self.assertIn('<span style="--w:50%;--c:var(--t4)" title="Tests may miss a bug: 2"></span>', catalog)
        self.assertIn("comment lines 12% · 3 why comments", orders)
        legend = page.split('<p class="legend">')[1].split("</p>")[0]
        self.assertLess(legend.index("Blocks safe change"), legend.index("Tests may"))
        self.assertNotIn("Can misbehave", legend)
        self.assertNotIn('class="heat', page)

    def test_start_with_prefers_a_confirmed_bug_then_an_improvement_then_the_largest_unchecked(self):
        findings = ([finding("CodeRulesTests.a", "orders", 1)]
                    + [finding("CodeRulesTests.b", "orders", number) for number in range(5)]
                    + [finding("CodeRulesTests.c", "orders", number) for number in range(9)])
        report = modules_report(findings, {"orders": 1})
        ids = {entry["rule"]: entry["id"] for entry in assess.causes(findings)}
        bug = {"id": ids["CodeRulesTests.a"], "verdict": "bug", "why": "The total goes negative."}
        real = {"id": ids["CodeRulesTests.b"], "verdict": "real", "why": "Worth fixing."}
        link = '<td class="start-with" data-label="start with"><a href="#causes?module=orders" title="{0}">{2} ({1})</a>'
        # A confirmed bug is named by the agent's words, as its card is.
        self.assertIn(link.format("CodeRulesTests.a", 1, "The total goes negative"),
                      module_row(assess.render(report, {"checked": [bug, real]}), "orders"))
        self.assertIn(link.format("CodeRulesTests.b", 5, "CodeRulesTests.b"),
                      module_row(assess.render(report, {"checked": [real]}), "orders"))
        self.assertIn(link.format("CodeRulesTests.c", 9, "CodeRulesTests.c"), module_row(assess.render(report), "orders"))

    def test_start_with_skips_causes_the_agent_dismissed(self):
        findings = [finding("CodeRulesTests.a", "catalog", 1), finding("CodeRulesTests.b", "catalog", 1)]
        ids = {entry["rule"]: entry["id"] for entry in assess.causes(findings)}
        checked = [{"id": ids["CodeRulesTests.a"], "verdict": "false-positive", "why": "Not here."},
                   {"id": ids["CodeRulesTests.b"], "verdict": "guarded", "why": "Guarded."}]
        page = assess.render(modules_report(findings, {}), {"checked": checked})
        self.assertIn('<td class="start-with muted" data-label="start with">–</td>', module_row(page, "catalog"))

    def test_a_few_modules_holding_most_findings_are_named_above_the_table(self):
        sizes = {"m1": 40, "m2": 40, "m3": 5, "m4": 5, "m5": 5, "m6": 5}
        findings = [finding("CodeRulesTests.x", module, number) for module, size in sizes.items()
                    for number in range(size)]
        self.assertIn('<p class="insight">2 of the 6 modules with findings hold 80% of them.</p>',
                      assess.render(modules_report(findings, {})))

    def test_no_concentration_line_when_findings_are_spread_or_modules_few(self):
        spread = [finding("CodeRulesTests.x", f"m{module}", 1) for module in range(6)]
        few = [finding("CodeRulesTests.x", f"m{module}", number) for module in range(3) for number in range(module * 9 + 1)]
        root = [finding("CodeRulesTests.x", "(root)", 1)]
        for findings in (spread, few, root):
            self.assertNotIn('class="insight"', assess.render(modules_report(findings, {})))

    def test_quiet_modules_and_project_rows_fold_under_the_table(self):
        findings = [finding("CodeRulesTests.x", "orders", 1), finding("CodeRulesTests.x", "(root)", 1),
                    finding("CodeRulesTests.x", "(build)", 1)]
        page = assess.render(modules_report(findings, {"orders": 1, "catalog": 4}))
        main, rest = page.split('<section class="panel" id="modules"')[1].split("</table>", 1)
        self.assertIn('data-module="orders"', main)
        for folded in ("catalog", "(root)", "(build)"):
            self.assertNotIn(f'data-module="{folded}"', main)
        quiet = rest.split('<details class="quiet"><summary>1 module without findings</summary>')[1].split("</details>")[0]
        self.assertIn('data-module="catalog"', quiet)
        project = rest.split('<details class="project"><summary>Project root and build · 2 findings</summary>')[1]
        project = project.split("</details>")[0]
        self.assertIn('data-module="(root)"', project)
        self.assertIn('data-module="(build)"', project)
        self.assertNotIn('data-label="rank">1<', project)
        self.assertNotIn('<details class="quiet"', assess.render(modules_report(findings, {"orders": 1})))

    def test_the_null_fix_preview_opens_on_a_click_and_shows_the_diff_and_a_caller(self):
        findings = [{"id": "n1", "kind": "gate", "area": "null-safety", "module": "orders", "rule": "NullAway",
                     "detail": "src/main/java/com/acme/shop/orders/Orders.java:9: NullAway: passing @Nullable"}]
        record = "src/main/java/com/acme/shop/orders/Agent.java"
        preview = {"errors": 5, "classes": 2, "settled": 3, "left": 2, "decisions": 1,
                   "components": [{"name": "Agent.email", "file": record, "errors": 3,
                                   "sites": [{"file": "src/main/java/com/acme/shop/orders/Orders.java", "line": 9,
                                              "code": ["        return new Agent(", '                "<id>",', "                null);"],
                                              "argument": "null"}]},
                                  {"name": "Agent.id", "file": record, "errors": 1,
                                   "sites": [{"file": record, "line": 2, "code": ["x(null);"], "argument": "null"}]}],
                   "diffs": {record: ["@@ -3,3 +3,4 @@", " import java.util.List;", "+import org.jspecify.annotations.Nullable;",
                                      " ", "-public record Agent(String id, String email) {}",
                                      "+public record Agent(String id, @Nullable String email) {}"]}}
        report = {"project": "shop", "commit": "abc", "base_package": BASE, "generated": "now", "days": 90,
                  "build_note": "", "test_contexts": {}, "findings": findings,
                  "modules": assess.summarise(findings, {}, {}, {}), "work_items": assess.work_items(findings)}
        self.assertNotIn('id="np-toggle"', assess.render(report))
        page = assess.render({**report, "nullaway_preview": preview})
        self.assertIn('<div class="np" data-about="rule:NullAway"', page)
        self.assertIn('id="np-toggle" aria-expanded="false" aria-controls="np-body">Preview null fixes</button>', page)
        self.assertIn('<div id="np-body" hidden>', page)
        self.assertIn("5 NullAway errors today:</p><ul class=\"np-counts\"><li><b>3</b> are callers passing", page)
        self.assertIn('<tr class="add"><td class="ln">+4</td><td class="src">import org.jspecify.annotations.Nullable;',
                      page)
        self.assertIn('<tr class="rem"><td class="ln">−5</td>', page)
        self.assertIn('<td class="ln">+6</td><td class="src">public record Agent(String id, @Nullable String email) {}'
                      '</td></tr><tr class="pin-row"><td class="ln"></td><td><div class="c-pin"><b>Gets null in 3 calls</b>',
                      page)
        self.assertIn('<tr class=""><td class="ln">9</td><td class="src">return new Agent(</td></tr>', page)
        self.assertIn('<tr class="hl"><td class="ln">11</td><td class="src">        <mark>null</mark>);</td></tr>'
                      '<tr class="pin-row"><td class="ln"></td><td><div class="c-pin"><b>Passes <code>null</code></b>',
                      page)
        self.assertIn('<td class="src">        &quot;&lt;id&gt;&quot;,</td>', page)
        self.assertIn("and 2 more calls", page)
        # Agent.id is in the same record, so its diff would repeat: it is listed, not shown again.
        self.assertEqual(1, page.count('<figure class="np-ex">'))
        self.assertIn("<code>Agent.id</code>", page)

    def test_each_cause_is_a_card_the_filters_sort_and_search_can_read(self):
        findings = [{"id": f"m{number}", "kind": "gate", "area": "modules", "module": module,
                     "rule": "ModuleBoundariesTests.internal",
                     "detail": f"Module 'modules' depends on non-exposed type com.acme.shop.common.Audit within module "
                               f"'common'! Method <com.acme.shop.modules.{module}.A.b()> calls it"}
                    for number, module in enumerate(("orders", "orders", "billing"))]
        findings.append({"id": "t1", "kind": "signal", "area": "tests", "module": "orders",
                         "rule": "test-depends-on-order", "detail": "src/test/java/OrderTests.java:4: placed()"})
        report = {"project": "shop", "commit": "abc", "base_package": BASE, "generated": "now", "days": 90,
                  "build_note": "", "test_contexts": {},
                  "modules": assess.summarise(findings, {"orders": 7, "billing": 2}, {}, {}), "findings": findings,
                  "work_items": assess.work_items(findings)}
        page = assess.render(report)
        breach, test = assess.causes(findings)
        self.assertEqual(page.count('<details class="cause"'), 2)
        self.assertIn(f'<details class="cause" id="{breach["id"]}" data-order="0" data-harm="t2" '
                      'data-action="fix" data-review="open" data-rule="ModuleBoundariesTests.internal" '
                      'data-part="modules" data-count="3" data-churn="9" '
                      'data-modules="orders:2 billing:1" data-text="a module reaches into another&#x27;s internals '
                      f'uses audit moduleboundariestests.internal {breach["id"].lower()}"', page)
        self.assertIn(f'<input type="checkbox" value="{breach["id"]}"', page)
        self.assertIn('<span class="cause-of">uses Audit</span>', page)
        self.assertNotIn('<span class="cause-of">orders</span>', page)
        self.assertNotIn('<option value="prune">', page)
        self.assertIn('<option value="orders">orders (3)</option>', page)
        self.assertIn('<button type="button" class="link" data-module="orders"', page)
        # Until the agent ranks them, the worst causes are the fixes, worst first.
        self.assertIn(f'<code class="cid">{breach["id"]}</code></p><h2><a href="#{breach["id"]}">', page)
        self.assertIn(f'<code class="cid">{test["id"]}</code></p><h2><a href="#{test["id"]}">', page)
        self.assertIn('<p class="kicker">Fix 2<span class="meta">', page)
        for gone in ('id="items"', 'id="rules"'):
            self.assertNotIn(gone, page)
        # The header ranks the findings by harm, each row opening Causes filtered to it, like the AWS account review.
        self.assertIn('<tr class="t2"><th><button type="button" data-harm="t2">', page)
        self.assertIn('Blocks safe change</button></th><td class="num">3</td>', page)
        self.assertIn(f'largest: <a href="#{breach["id"]}">A module reaches into another&#x27;s internals: uses Audit'
                      '</a> (3).', page)
        self.assertIn('<tr class="slow"><th><button type="button" data-harm="slow">', page)
        self.assertNotIn('<tr class="t4">', page)
        self.assertNotIn('<tr class="t1">', page)
        self.assertNotIn('class="triage"', page)
        self.assertIn('id="tab-causes" data-panel="causes" aria-controls="causes">Findings<span class=c title="2 causes">2</span>', page)
        self.assertIn('<button type="button" role="tab" id="tab-tests" data-panel="tests" aria-controls="tests">Tests'
                      '</button>', page)
        # The causes sit under their harm; a rule with one cause shows its card alone.
        self.assertIn('<div class="tier" data-harm="t2"><h3 class="group"><span class="sw" style="background:var(--t2)">'
                      '</span>Blocks safe change</h3><details class="cause"', page)
        self.assertNotIn('<details class="rule-group"', page)
        # Each group in the lead links to its own heading.
        self.assertIn('<a href="#tests-slow">', page)
        self.assertIn('<h3 id="tests-slow">Slow or flaky tests</h3>', page)
        self.assertIn('data-harm="" data-search="test-depends-on-order">Show causes', page,
                      "a confirmed bug's card has moved to another harm")
        # The units once: gates and signals add up to the findings, grouped into causes, none reviewed yet.
        self.assertIn('<p class="status">Agent review: no cause checked. <a href="#causes?review=open">2 not checked yet</a>. '
                      '<span class="small">4 findings in 2 causes: 3 from the build&#x27;s rules, 1 read from the code.'
                      '</span></p>', page)
        self.assertNotIn('review=bug', page.split('<main')[0])
        self.assertNotIn('id="checked"', page)
        self.assertIn('Part not assessed: observability', assess.render({**report, "boot_version": "3.5.0"}))
        # A second type reached into makes a second cause of the same rule: the two fold into one line.
        more = findings + [{**findings[0], "id": "m9", "detail": findings[0]["detail"].replace("Audit", "Billing")}]
        page = assess.render({**report, "findings": more, "modules": assess.summarise(more, {"orders": 7, "billing": 2},
                                                                                       {}, {}),
                              "work_items": assess.work_items(more)})
        self.assertIn('<details class="rule-group" data-rule="ModuleBoundariesTests.internal"><summary><b>A module '
                      'reaches into another&#x27;s internals</b><span class="how">2 causes · 4 findings'
                      '<span class="g-shown"></span></span></summary><details class="cause"', page)

    def slow_tests(self, contexts: dict) -> str:
        page = assess.render({"project": "shop", "commit": "abc", "base_package": BASE, "generated": "now", "days": 90,
                              "build_note": "", "test_contexts": contexts, "modules": [], "findings": [], "work_items": []})
        return page.split('<h3 id="tests-slow">')[1].split("<h3")[0]

    def test_the_test_setups_say_what_is_shared_once_and_what_differs_per_class(self):
        shared = ['@ActiveProfiles("test")', "@SpringBootTest"]
        shapes = [{"classes": ["src/test/java/OrderTests.java", "src/test/java/StockTests.java"], "settings": shared}]
        shapes += [{"classes": [f"src/test/java/Lone{number}Tests.java"],
                    "settings": ['@ActiveProfiles("test")', f"@MockitoBean Clock{number}", f"@MockitoBean Port<{number}>",
                                 f"@MockitoSpyBean Mail{number}", "@SpringBootTest"]} for number in range(11)]
        shapes.append({"classes": ["src/test/java/WebTests.java"], "settings": ["@WebMvcTest(OrderController.class)"]})
        section = self.slow_tests({"spring_test_classes": 14, "distinct_contexts": 13, "dirties_context": 0,
                                   "full_contexts": 12, "shapes": shapes, "without_context_lock": ["a", "b"]})
        self.assertNotIn("&lt;code", section)
        self.assertIn('hold no <code>@ResourceLock(&quot;spring-context&quot;)</code>', section)
        self.assertEqual(section.count("@ActiveProfiles"), 2, "said once for all, and where a setup lacks it")
        self.assertIn("without <code>@ActiveProfiles(&quot;test&quot;)</code>", section)
        self.assertIn("<td><code>OrderTests</code>, <code>StockTests</code></td>", section)
        self.assertIn("mocks <code>Clock3</code>, <code>Port&lt;3&gt;</code>; spies on <code>Mail3</code>", section)
        self.assertIn("<code>@WebMvcTest(OrderController.class)</code>", section)
        # The first ten show; the rest open on a click.
        shown, rest = section.split("<summary>Show 3 more setups</summary>")
        self.assertEqual((shown.count("<tr><td>"), rest.split("</details>")[0].count("<tr><td>")), (10, 3))

    def test_the_measured_time_is_a_table_not_a_paragraph(self):
        contexts = {"spring_test_classes": 1, "distinct_contexts": 1, "dirties_context": 0, "full_contexts": 1,
                    "shapes": [{"classes": ["src/test/java/OrderTests.java"], "settings": ["@SpringBootTest"]}]}
        measured = {"status": "complete", "cache_misses": 3, "hits": 40, "load_seconds": 12.34, "note": "How it counts.",
                    "contexts": [{"test": "OrderTests", "load_seconds": 9.0}, {"test": "ForkedBooter", "load_seconds": 3.34}],
                    "containers_started": 2, "container_seconds": 5.5, "peak_size": 32, "max_size": 32, "tests": 1400,
                    "test_seconds": 53.1, "slowest_classes": [{"class": "SlowTests", "seconds": 7.7}], "run_seconds": 90,
                    "left_out": ["src/it/java/StockIT.java"]}
        section = self.slow_tests({**contexts, "measured": measured})
        for row in ('<th scope="row">The whole run</th><td class="num" data-label="Time">90.0 s</td>',
                    '<th scope="row">Starting contexts</th><td class="num" data-label="Time">12.3 s</td>',
                    '<th scope="row">Starting containers</th><td class="num" data-label="Time">5.5 s</td>',
                    '<th scope="row">Test methods</th><td class="num" data-label="Time">53.1 s</td>'):
            self.assertIn(row, section)
        self.assertIn("3 built, reused 40 times", section)
        self.assertIn("an application a test starts itself 3.3 s", section)
        self.assertNotIn("Half of", section, "two starts are too few to say what a typical one costs")
        # The first start is the slow one and stays whatever is shared, so the saving is a later start's time.
        starts = [{"test": f"T{number}Tests", "load_seconds": seconds} for number, seconds in enumerate((37.0, 4.0, 3.0, 2.0))]
        self.assertIn("Half of them took 3.0 s or less: one setup fewer saves about that or less, not the slowest start&#x27;s time.",
                      self.slow_tests({**contexts, "measured": {**measured, "contexts": starts}}))
        self.assertIn("held 32 of the 32", section)
        self.assertIn("The run left out 1 test class (StockIT)", section)
        self.assertIn("How it counts.", section.split("<summary>How this was counted</summary>")[1])
        self.assertIn("a lower bound", self.slow_tests({**contexts, "measured": {**measured, "status": "partial"}}))
        self.assertIn("Contexts were not measured: no Docker.",
                      self.slow_tests({**contexts, "measured": {"not_run": "no Docker"}}))
        self.assertIn("<code>--measure-contexts</code>", self.slow_tests(contexts))

    def test_slow_tests_are_not_counted_as_tests_that_may_miss_a_bug(self):
        rules = ["springBootTestsShareOneConfiguration"] * 3 + ["testsAreNotDisabled"]
        findings = [{"id": f"t{number}", "kind": "gate", "area": "tests", "module": "orders",
                     "rule": f"CodeRulesTests.{rule}", "detail": f"Class <{BASE}.orders.A{number}Tests> x"}
                    for number, rule in enumerate(rules)]
        page = assess.render(modules_report(findings, {"orders": 1}))
        self.assertIn('Tests may miss a bug</button></th><td class="num">1</td>', page)
        self.assertIn('Slow or flaky tests</button></th><td class="num">3</td>', page)
        self.assertIn('title="Tests may miss a bug: 1"></span><span style="--w:75%;--c:var(--slow)" '
                      'title="Slow or flaky tests: 3"></span>', module_row(page, "orders"))
        self.assertRegex(page, r"--slow:#[0-9a-f]{6}")

    def test_a_rule_that_reports_one_class_several_times_says_how_many_classes(self):
        shares, waits = "CodeRulesTests.springBootTestsShareOneConfiguration", "test-depends-on-order"
        details = [(shares, f"Class <{BASE}.orders.{name}> declares @{setting} itself") for name, setting in (
            ("OrderTests", "Import"), ("OrderTests", "ActiveProfiles"), ("OrderTests", "MockitoBean"), ("StockTests", "Import"))]
        details += [(waits, f"src/test/java/com/acme/shop/orders/AgeTests.java:{line}: ages()") for line in (4, 9)]
        findings = [{"id": f"t{number}", "kind": "gate" if rule == shares else "signal", "area": "tests",
                     "module": "orders", "rule": rule, "detail": detail} for number, (rule, detail) in enumerate(details)]
        page = assess.render({"project": "shop", "commit": "abc", "base_package": BASE, "generated": "now", "days": 90,
                              "build_note": "", "test_contexts": {}, "modules": assess.summarise(findings, {}, {}, {}),
                              "findings": findings, "work_items": assess.work_items(findings)})
        self.assertIn('data-label="Classes">2</td><td class="num" data-label="Findings">4</td>', page)
        self.assertIn('data-label="Classes">1</td><td class="num" data-label="Findings">2</td>', page)

    def test_a_reader_of_the_plain_file_learns_that_it_can_be_served(self):
        start = assess.render(modules_report([], {})).split('id="start"')[1].split("</section>")[0]
        self.assertIn('id="serve-hint"', start)
        self.assertIn("Ask the agent that made this report to serve it", start)
        self.assertIn("$('serve-hint').remove()", assess.AGENT_JS)

    def test_rules_about_time_and_order_sit_with_the_slow_or_flaky_tests(self):
        for rule in ("springBootTestsShareOneConfiguration", "springTestsTakeContainersFromTheContext",
                     "webTestsLoadOnlyTheWebLayer", "testsLeaveTheContextClean", "springTestsHoldTheContextLock",
                     "integrationTestsCleanUpInsteadOfRollingBack", "testsThatChangeGlobalStateHoldItsLock"):
            self.assertEqual(assess.test_group(f"CodeRulesTests.{rule}"), "slow", rule)
        self.assertEqual(assess.test_group("CodeRulesTests.testsAreNotDisabled"), "wrong")

    def test_no_build_reports_signals_without_touching_the_project(self):
        root = Path(tempfile.mkdtemp())
        write(root, {"src/main/java/com/acme/shop/ShopApplication.java":
                     "package com.acme.shop;\n\n@SpringBootApplication\nclass ShopApplication {}\n",
                     "src/main/java/com/acme/shop/orders/A.java": "package com.acme.shop.orders;\n// TODO later\nclass A {}\n",
                     "src/test/java/com/acme/shop/CodeRulesTests.java":
                         "package com.acme.shop;\n\nclass CodeRulesTests {\n    @Test\n    void timeComesFromAClock() {\n        RULE.check(CLASSES);\n    }\n}\n"})
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "c"],
                       cwd=root, check=True)
        out = root.parent / (root.name + "-out")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self.addCleanup(shutil.rmtree, out, ignore_errors=True)
        # Neither an untracked file nor an uncommitted edit is part of the commit, so neither is reported.
        write(root, {"src/main/java/com/acme/shop/orders/B.java": "package com.acme.shop.orders;\n// TODO later\nclass B {}\n",
                     "src/main/java/com/acme/shop/orders/A.java": "package com.acme.shop.orders;\n// TODO later\n"
                                                                  "// for now\nclass A {}\n"})
        before = subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True).stdout
        result = subprocess.run([sys.executable, str(SCRIPT), str(root), "--no-build", "--out", str(out)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual([finding["rule"] for finding in report["findings"]], ["workaround-comment"])
        self.assertEqual(["src/main/java/com/acme/shop/orders/A.java"],
                         [finding["detail"].split(":")[0] for finding in report["findings"]])
        self.assertTrue(report["harnessed"])
        self.assertFalse((out / "report.html").exists())
        self.assertIn("write " + str(out.resolve() / "conclusions.json") + " with a verdict for each", result.stdout)
        status = subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True).stdout
        self.assertEqual(before, status)


    def test_no_build_on_java_17_leaves_null_safety_out_of_the_command(self):
        root = Path(tempfile.mkdtemp())
        write(root, {"pom.xml": "<project><parent><artifactId>spring-boot-starter-parent</artifactId><version>3.5.0"
                                "</version></parent><properties><java.version>17</java.version></properties></project>\n",
                     "src/main/java/com/acme/shop/ShopApplication.java":
                     "package com.acme.shop;\n\n@SpringBootApplication\nclass ShopApplication {}\n"})
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "c"],
                       cwd=root, check=True)
        out = root.parent / (root.name + "-out")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self.addCleanup(shutil.rmtree, out, ignore_errors=True)
        result = subprocess.run([sys.executable, str(SCRIPT), str(root), "--no-build", "--out", str(out)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertIn("Assessed without NullAway: the build targets Java 17", report["build_warning"])
        page = assess.render(report)
        self.assertIn('<input type="checkbox" class="area" value="null-safety" id=', page)
        self.assertIn('"nullaway": false}', page)


class ReadingListTests(unittest.TestCase):
    """What only a reader can judge is handed to the agent, and is no finding of the report."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_suspicious_tests_and_background_work_are_listed_for_the_agent_and_never_counted(self):
        project, out = self.root / "shop", self.root / "out"
        write(project, {
            "pom.xml": "<project/>\n",
            "src/main/java/com/acme/shop/ShopApplication.java":
                "package com.acme.shop;\n\n@SpringBootApplication\nclass ShopApplication {}\n",
            "src/main/java/com/acme/shop/orders/Weekly.java":
                "package com.acme.shop.orders;\nclass Weekly {\n    @Scheduled(cron = \"0 0 * * *\")\n    void run() {}\n}\n",
            "src/test/java/com/acme/shop/orders/OrderTests.java":
                "package com.acme.shop.orders;\nclass OrderTests {\n    @Test\n    void places() {\n        orders.place();\n    }\n}\n"})
        for command in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "c"]):
            subprocess.run(["git", *command], cwd=project, check=True)
        subprocess.run([sys.executable, str(SCRIPT), str(project), "--no-build", "--out", str(out)],
                       capture_output=True, text=True, check=True)
        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(([], [], []), (report["findings"], report["causes"], report["work_items"]))
        self.assertEqual({"async-code-without-test-reference", "test-without-assertion"},
                         {entry["rule"] for entry in report["to_read"]})
        self.assertFalse(assess.TO_READ & set(report["signals"]), "a later report can't call one of them fixed")
        self.assertIn("TO READ: 1 test and 1 method that runs later", assess.brief(report))
        listed = assess.show(report, "to-read")
        self.assertIn("OrderTests.java:3: OrderTests.places()", listed)
        self.assertIn("Weekly.run() runs @Scheduled", listed)
        self.assertIn("No recognized assertion [test-without-assertion]", listed)
        self.assertNotIn("Weekly", assess.show(report, "test-without-assertion"))
        page = assess.render(report)
        self.assertIn("1 test and 1 method that runs later looked worth reading", page)
        self.assertNotIn("OrderTests", page)

    def test_a_report_without_them_says_nothing_about_a_list(self):
        report = {**report_of([], {"orders": 1}), "project": "shop", "commit": "abc", "base_package": BASE, "to_read": []}
        self.assertNotIn("TO READ", assess.brief(report))
        with self.assertRaises(SystemExit):
            assess.show(report, "to-read")

    def test_an_older_reports_flagged_test_is_never_called_fixed(self):
        for rule in sorted(assess.TO_READ):
            with self.subTest(rule):
                previous = {**report_of([{**finding(rule, "orders", 1, "signal"), "area": "tests"}], {"orders": 1}), "commit": "abc"}
                now = {**report_of([], {"orders": 1}), "signals": []}
                since = assess.progress(now, previous)
                self.assertEqual(([], 1), (since["fixed"], since["unchecked"][0]["count"]))
                passed, lines = assess.check(now, previous, [assess.causes(previous["findings"])[0]["id"]])
                self.assertFalse(passed)
                self.assertIn("INCONCLUSIVE", lines[0])
                self.assertNotIn("prune", {item["action"] for item in previous["work_items"]}, "a test is no comment to remove")

    def test_an_older_reports_merged_test_item_is_inconclusive(self):
        found = [finding(rule, "orders", 1, "signal") for rule in ("test-assumes", "test-echoes-mock")]
        previous = {**report_of(found, {"orders": 1}), "work_items": [
            {"id": "W-0ld7e575", "action": "strengthen", "kind": "signal", "rule": "tests.strengthen", "module": "orders",
             "area": "tests", "count": 2, "findings": [entry["id"] for entry in found]}]}
        passed, lines = assess.check({**report_of([], {"orders": 1}), "signals": []}, previous, ["W-0ld7e575"])
        self.assertFalse(passed)
        self.assertTrue(lines[0].startswith("INCONCLUSIVE W-0ld7e575 tests.strengthen: "), lines)


class FindingBriefTests(unittest.TestCase):
    def test_archunit_sentences_keep_the_code_they_name_and_where(self):
        self.assertEqual("A.b() → Instant.now() · A.java:3",
                         assess.finding_brief("Method <A.b()> calls method <Instant.now()> in (A.java:3)"))
        self.assertEqual("Job.run()", assess.finding_brief("Method <Job.run()> is @Scheduled without a distributed lock"))
        self.assertEqual("pom.xml: add spring-boot-starter-flyway",
                         assess.finding_brief("pom.xml: add spring-boot-starter-flyway"))


class MustCheckTests(unittest.TestCase):
    def test_the_largest_causes_are_chosen_by_size_whether_gate_or_signal(self):
        findings = [finding(f"DesignRulesTests.r{n}", "orders", 1) for n in range(5)]
        findings += [finding("suppression", "billing", n, "signal") for n in range(3)]
        signal_cause = next(entry["id"] for entry in assess.causes(findings)
                            if entry["rule"] == "suppression")
        self.assertIn(signal_cause, assess.must_check({"findings": findings}))


class RevisionTests(unittest.TestCase):
    def test_evidence_must_be_a_file_of_the_assessed_commit(self):
        root = Path(tempfile.mkdtemp())
        try:
            write(root, {"src/A.java": "class A {}\n"})
            for command in (["init", "-q"], ["add", "."],
                            ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "x"]):
                subprocess.run(["git", *command], cwd=root, check=True)
            revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True,
                                      check=True).stdout.strip()
            write(root, {"src/B.java": "class B {}\n"})
            report = {"project_path": str(root), "revision": revision}
            self.assertTrue(assess.source_file(report, "src/A.java"))
            self.assertFalse(assess.source_file(report, "src/B.java"))
            self.assertFalse(assess.source_file(report, "../outside.java"))
        finally:
            shutil.rmtree(root, ignore_errors=True)


class UncheckedBuildTests(unittest.TestCase):
    """What a build the assessment needs and can't finish leaves behind: a run that says so, never a clean result."""

    def setUp(self):
        # Resolved, as main() does with the project: a Windows temp folder can be a short name such as RUNNER~1.
        self.folder = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.root = self.folder / "shop"
        write(self.root, {"pom.xml": "<project/>", "src/main/java/com/acme/shop/ShopApplication.java":
                          "package com.acme.shop;\n\n@SpringBootApplication\nclass ShopApplication {}\n"})
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "c")

    def git(self, *command: str) -> str:
        return subprocess.run(["git", *command], cwd=self.root, check=True, capture_output=True, text=True).stdout

    def assess(self, findings: list[dict], note: str, *flags: str) -> tuple[int, str, dict]:
        """The exit code, what the run printed and its report, with this for the build's outcome."""
        shown, code = io.TextIOWrapper(io.BytesIO(), encoding="utf-8"), 0
        with mock.patch.object(assess, "assess_gates", lambda *_: (findings, note, "")), \
                mock.patch.object(sys, "argv", ["assess.py", str(self.root), "--out", str(self.folder / "out"), *flags]), \
                mock.patch.object(sys, "stdout", shown):
            try:
                assess.main()
            except SystemExit as stopped:
                code = stopped.code
        shown.seek(0)
        return code, shown.read(), json.loads((self.folder / "out/report.json").read_text(encoding="utf-8"))

    def test_a_rule_that_needs_modules_did_not_run_where_nothing_declares_them(self):
        rule = "CodeRulesTests.unitTestsRunTheirOwnModulesServices"
        with mock.patch.object(assess, "gates_run", lambda _: [rule, "CodeRulesTests.timeComesFromAClock"]):
            self.assertEqual(["CodeRulesTests.timeComesFromAClock"], self.assess([], "")[2]["gates_run"])
            self.assertIn(rule, self.assess([], "", "--modules")[2]["gates_run"])

    def test_an_assessment_against_an_earlier_one_checks_the_same_modules(self):
        boundary = {**finding("ModuleBoundariesTests.cycle", "orders", 1), "area": "modules"}
        report, seen = self.folder / "out/report.json", []

        def run(*flags: str) -> dict:
            def gates(target, base, log, modules=True):
                seen.append(modules)
                return [boundary] if modules else [], "", ""
            with mock.patch.object(assess, "assess_gates", gates), \
                    mock.patch.object(assess, "gates_run", lambda _: ["ModuleBoundariesTests"] if seen[-1] else []), \
                    mock.patch.object(sys, "argv", ["assess.py", str(self.root), "--out", str(report.parent), *flags]), \
                    mock.patch.object(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):
                assess.main()
            return json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(["(root): classes 1"], run("--modules")["packages"], "for the agent to say which are none")
        seen.clear()
        earlier = self.folder / "earlier.json"
        earlier.write_text(json.dumps(run("--modules")), encoding="utf-8")
        same = run("--against", str(earlier))
        self.assertEqual([True, True], seen)
        self.assertNotIn("Module boundaries weren't checked", same["build_warning"])
        without = run("--against", str(earlier), "--no-modules")
        self.assertFalse(seen[-1])
        previous = json.loads(earlier.read_text(encoding="utf-8"))
        passed, lines = assess.check(without, previous, [previous["causes"][0]["id"]])
        self.assertFalse(passed)
        self.assertIn("INCONCLUSIVE", lines[0])
        self.assertIn("Module boundaries weren't checked: nothing in the project declares modules.", run("--no-build")["build_warning"])

    def test_names_in_the_installed_test_stay_when_two_assessments_are_compared(self):
        write(self.root, {"src/main/java/com/acme/shop/orders/A.java": "", "src/main/java/com/acme/shop/common/B.java": "",
                          "src/test/java/com/acme/shop/ModuleBoundariesTests.java":
                          'List<String> MODULES = List.of("orders");\nList<String> NOT_MODULES = List.of("common");\n'})
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "named")
        boundary, seen = {**finding("ModuleBoundariesTests.cycle", "orders", 1), "area": "modules"}, []

        def run(found: list[dict], *flags: str) -> dict:
            def gates(target, base, log, modules=None):
                seen.append(modules)
                return found, "", ""
            with mock.patch.object(assess, "assess_gates", gates), mock.patch.object(assess, "gates_run", lambda _: ["ModuleBoundariesTests"]), \
                    mock.patch.object(sys, "argv", ["assess.py", str(self.root), "--out", str(self.folder / "out"), *flags]), \
                    mock.patch.object(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):
                assess.main()
            return json.loads((self.folder / "out/report.json").read_text(encoding="utf-8"))
        first = run([boundary])
        self.assertEqual(["orders"], first["modules_named"])
        earlier = self.folder / "earlier.json"
        earlier.write_text(json.dumps(first), encoding="utf-8")
        item = first["causes"][0]["id"]
        self.assertTrue(assess.check(run([], "--against", str(earlier)), first, [item])[0])
        self.assertEqual([None, None], seen, "the installer reads them, and what isn't a module, from the test")
        other = run([], "--against", str(earlier), "--modules", "common")
        self.assertEqual([["common"], "--modules common"], [seen[-1], other["modules_flag"]])
        passed, lines = assess.check(other, first, [item])
        self.assertFalse(passed)
        self.assertIn("this run checked other modules; check again with --modules orders", lines[0])
        self.assertEqual([[], 1], [other["progress"]["fixed"], other["progress"]["unchecked"][0]["count"]])

    def test_the_build_runs_in_a_repository_of_its_own_with_the_projects_line_endings(self):
        write(self.root, {"untracked.txt": "x"})
        for ending, autocrlf in ((b"\r\n", "true"), (b"\n", "false")):
            self.git("config", "core.autocrlf", autocrlf)
            with self.subTest(autocrlf=autocrlf), \
                    assess.snapshot(self.root, self.git("rev-parse", "HEAD").strip()) as copy:
                # git-commit-id-plugin and others read .git as a folder; in a worktree it is a file.
                self.assertTrue((copy / ".git").is_dir())
                self.assertFalse((copy / "untracked.txt").exists())
                self.assertIn(b"shop;" + ending, (copy / "src/main/java/com/acme/shop/ShopApplication.java").read_bytes())
                (copy / ".git/objects/read-only").touch()
                (copy / ".git/objects/read-only").chmod(0o444)
            self.assertFalse(copy.parent.exists())
        self.assertEqual(1, len(self.git("worktree", "list").splitlines()))

    def test_a_project_in_a_subfolder_is_assessed_there(self):
        write(self.root, {"backend/pom.xml": "<project/>"})
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "backend")
        with assess.snapshot(self.root / "backend", self.git("rev-parse", "HEAD").strip()) as copy:
            self.assertEqual("backend", copy.name)
            self.assertTrue((copy / "pom.xml").is_file())

    def test_a_failed_build_exits_1_and_shows_no_zero_counts(self):
        code, shown, report = self.assess([], "baseline.py failed, so the gate findings are incomplete:\nBOOM")
        self.assertEqual(1, code)
        self.assertIn("Couldn't check the build's rules. 0 signals, 0 modules.", shown)
        self.assertIn("BOOM", shown)
        self.assertNotIn("0 causes", shown)
        self.assertIn("Couldn't check the build's rules", assess.brief(report))
        page = re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style)[\s\S]*?</\1>", "", assess.render(report)))
        self.assertIn("Couldn&#x27;t check the build&#x27;s rules", page)
        for claim in ("Nothing breaks", "No findings", "No test findings", "without findings", "No module has findings",
                      "more found during code review"):
            self.assertNotIn(claim, page)
        self.assertNotRegex(page, r"\b0 (findings|from the build|causes)")
        # The filter line and the Set up line are written by the page's script.
        script = assess.render(report)
        self.assertIn("APPLY.built === false && !cards.length ? ''", script)
        self.assertIn("APPLY.built === false ? 'The build didn’t finish, so how many of today’s violations", script)

    def test_a_build_that_failed_part_way_counts_what_it_found_as_a_minimum(self):
        found = [finding("CodeRulesTests.timeComesFromAClock", "orders", number) for number in range(2)]
        code, shown, report = self.assess(found, "BuildSetupTests and ConfigurationKeysTests didn't run")
        self.assertEqual(1, code)
        self.assertIn("Couldn't check every build rule. So far: 1 causes behind 2 gate findings", shown)
        self.assertEqual("Couldn't check every rule: at least 2 rule violations today, all of them in orders",
                         assess.headline(report, assess.rule_catalog())[0])

    def test_a_rule_that_fails_for_a_reason_this_cant_read_is_not_a_clean_one(self):
        read = "BuildSetupTests > flywayMigrationsRun() FAILED\n    Expecting empty but was: [\"pom.xml: add it\"]\n"
        broke = "BuildSetupTests > parallelSettingsLiveInOneFile() FAILED\n    java.io.IOException at BuildSetupTests.java:3\n"
        for log, missing in ((read, ""), (broke, "parallelSettingsLiveInOneFile"), (read + broke, "parallelSettingsLiveInOneFile")):
            note = assess.build_setup_note(log, 1, assess.build_setup_findings(log, self.root, BASE), set())
            self.assertEqual(bool(missing), bool(note), note)
            self.assertIn(missing, note)
            self.assertNotIn("flywayMigrationsRun", note.partition("\n")[0])

    def test_a_build_that_skips_its_tests_checked_nothing(self):
        note = assess.build_setup_note("[INFO] Tests are skipped.\n", 0, [], {"BuildSetupTests.b", "BuildSetupTests.a"})
        self.assertIn("didn't run BuildSetupTests.a, BuildSetupTests.b", note)
        self.assertEqual("", assess.build_setup_note("BUILD SUCCESSFUL\n", 0, [], set()))

    def test_only_what_baseline_checked_counts_as_run(self):
        self.assertEqual([], assess.gates_run(self.root), "it stopped before the end")
        write(self.root, {"target/harness-rules-ran.txt": "CodeRulesTests.one\nModuleBoundariesTests.modulesRespect\n"})
        self.assertEqual(["CodeRulesTests.one", "ModuleBoundariesTests"], assess.gates_run(self.root))

    def test_a_secret_a_build_message_quotes_is_masked_in_its_finding(self):
        log = 'BuildSetupTests > x() FAILED\n    Expecting empty but was: ["pom.xml: password=FAKE-CANARY"]\n'
        found = assess.build_setup_findings(log, self.root, BASE)
        self.assertEqual(["pom.xml: password=***"], [finding["detail"] for finding in found])

    def test_the_clone_keeps_the_projects_own_filters_such_as_lfs(self):
        self.git("config", "filter.shout.smudge", "tr a-z A-Z")
        self.git("config", "filter.shout.clean", "tr A-Z a-z")
        write(self.root, {".gitattributes": "*.txt filter=shout\n", "note.txt": "quiet\n"})
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "filtered")
        with assess.snapshot(self.root, self.git("rev-parse", "HEAD").strip()) as copy:
            self.assertEqual("QUIET", (copy / "note.txt").read_text(encoding="utf-8").strip())

    def test_the_clone_reads_lfs_files_from_the_store_the_project_uses(self):
        self.git("config", "filter.lfs.smudge", "git-lfs smudge -- %f")
        git_dir, elsewhere = (self.root / ".git").resolve(), (self.root / "elsewhere").resolve()
        for configured, expected in ((None, git_dir / "lfs"), ("media", git_dir / "media"), (elsewhere.as_posix(), elsewhere)):
            if configured:
                self.git("config", "lfs.storage", configured)
            with self.subTest(configured), assess.snapshot(self.root, self.git("rev-parse", "HEAD").strip()) as copy:
                self.assertEqual(expected, Path(self.git("-C", str(copy), "config", "lfs.storage").strip()))

    def test_a_secret_in_the_build_output_reaches_neither_the_report_nor_the_page(self):
        note = "baseline.py failed, so the gate findings are incomplete:\nApp env {SOME_API_KEY=FAKE-CANARY, A=b}"
        _, shown, report = self.assess([], note)
        for text in (shown, json.dumps(report), assess.render(report)):
            self.assertIn("SOME_API_KEY=***", text)
            self.assertNotIn("FAKE-CANARY", text)

    def test_a_finished_build_and_one_skipped_on_purpose_exit_0(self):
        code, shown, report = self.assess([], "")
        self.assertEqual(0, code)
        self.assertIn("0 causes behind 0 gate findings", shown)
        self.assertEqual("Nothing breaks the harness's rules today",
                         assess.headline(report, assess.rule_catalog())[0])
        code, shown, _ = self.assess([], "", "--no-build")
        self.assertEqual(0, code)
        self.assertNotIn("0 causes", shown)


if __name__ == "__main__":
    unittest.main()
