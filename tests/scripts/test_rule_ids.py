"""The names under which a team sets a rule's level in harness-rules.properties.

A team's choice is tied to the name. A name that changes or disappears drops the choice, and the build then refuses what
the team accepted, or accepts what it refused.
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HARNESS = ROOT / "plugins/springboot-architecture/skills/spring-boot-team-harness"
sys.path.insert(0, str(HARNESS / "scripts"))

import assess  # noqa: E402
import baseline  # noqa: E402

KNOWN = Path(__file__).parent / "fixtures/rule-ids.txt"
TESTS = {name: (HARNESS / "assets" / folder / f"{name}.java").read_text(encoding="utf-8") for folder, name in (
    ("tests", "BuildSetupTests"), ("tests", "CodeRulesTests"), ("tests", "ConfigurationKeysTests"),
    ("tests", "DesignRulesTests"), ("tests", "ModuleBoundariesTests"), ("tests", "UnusedCodeTests"),
    ("observability", "LogLeakCheck"))}
NAMED = re.compile(r'"((?:%s)\.[A-Za-z0-9-]+)"' % "|".join(TESTS))


class RuleIdTests(unittest.TestCase):

    def test_no_class_has_a_name_that_a_teams_own_rules_are_about(self):
        """A team's rule such as "classes named *Config are @Configuration" reads the harness's classes too."""
        for name, text in TESTS.items():
            self.assertEqual([], re.findall(r"\b(?:class|record|interface|enum) (\w*(?:Config|Configuration|Controller|"
                                            r"Service|Repository|Entity|Dto|Exception|Impl|Interface))\b", text), name)

    def test_no_class_uses_the_standard_streams_a_teams_own_rule_may_ban(self):
        for source in (HARNESS / "assets").rglob("*.java"):
            code = re.sub(r'"(?:[^"\\\n]|\\.)*"|//[^\n]*|/\*.*?\*/', "", source.read_text(encoding="utf-8"), flags=re.S)
            self.assertEqual([], re.findall(r"System\.(?:out|err)\b|\.printStackTrace\(", code), source.name)

    def test_no_name_a_team_may_have_chosen_disappears(self):
        known = KNOWN.read_text(encoding="utf-8").splitlines()
        self.assertEqual(sorted({name for text in TESTS.values() for name in NAMED.findall(text)}), known,
                         f"Add a new rule's name to {KNOWN.name}. Don't change one: keep the old id when a method is renamed")

    def test_each_rule_asks_for_its_own_level(self):
        for test_class, text in TESTS.items():
            methods = list(re.finditer(r"@Test\s+void (\w+)\(\)", text))
            for index, method in enumerate(methods):
                body = text[method.end():methods[index + 1].start() if index + 1 < len(methods) else len(text)]
                expected = f"{test_class}.{method[1]}"
                with self.subTest(expected):
                    named = set(NAMED.findall(body)) | ({expected} if "level(RULE)" in body and f'RULE = "{expected}"' in text
                                                        else set())
                    self.assertEqual(set() if method[1] == "teamChoicesAreReadable" else {expected}, named)

    def test_the_rules_without_a_record_are_the_same_everywhere(self):
        java = (HARNESS / "assets/tests/RuleChoices.java").read_text(encoding="utf-8")
        names = set(NAMED.findall(java[java.index("NEVER_RECORDED"):java.index("REPORTED")]))
        self.assertEqual({name for name in KNOWN.read_text(encoding="utf-8").split() if name.startswith("LogLeakCheck.")},
                         {name for name in names if name.startswith("LogLeakCheck.")})
        rules = {name.split(".")[1] for name in names if not name.startswith("LogLeakCheck.")}
        self.assertEqual(baseline.NEVER_RECORDED, rules)
        check = (HARNESS / "assets/project/.github/harness/check-protected.sh").read_text(encoding="utf-8")
        self.assertEqual(rules, set(re.search(r"\^LogLeakCheck\\\.\|\\\.\(([\w|]+)\)\$", check)[1].split("|")))

    def test_the_rules_that_only_report_are_the_same_everywhere(self):
        java = (HARNESS / "assets/tests/RuleChoices.java").read_text(encoding="utf-8")
        check = (HARNESS / "assets/project/.github/harness/check-protected.sh").read_text(encoding="utf-8")
        self.assertEqual(NAMED.findall(re.search(r"REPORTED =\s+Set\.of\((.+?)\);", java, re.S)[1]),
                         re.findall(r'if \(rule == "([^"]+)"\) return 1', check))
        self.assertEqual(sorted(re.findall(r'if \(rule == "([^"]+)"\) return 1', check)), sorted(assess.REPORTED))

    def test_each_rule_has_one_default(self):
        java = (HARNESS / "assets/tests/RuleChoices.java").read_text(encoding="utf-8")
        known = set(KNOWN.read_text(encoding="utf-8").split())
        self.assertLessEqual(assess.ADVISED, known, "RuleChoices advises on a rule that doesn't exist")
        self.assertEqual([], [rule for rule in assess.ADVISED if java.count(f'"{rule}"') > 1], "in two of the sets")
        self.assertEqual({"advice"}, {assess.default_level(rule) for rule in assess.ADVISED})

    def test_what_breaks_production_or_switches_a_test_off_fails_the_build(self):
        """Moving a rule out of this list is a decision, not a side effect."""
        self.assertEqual({
            "asyncAndSchedulingAreSwitchedOn", "asyncListenersWaitForTheCommit", "controllersDontExposeEntities",
            "enumColumnsAreStoredByName", "everyBootKeyIsDefinedAndCurrent", "flywayMigrationsRun",
            "httpClientsComeFromTheBuilder", "modulesRespectTheirBoundaries", "proxiedMethodsAreNotCalledFromTheirOwnClass",
            "proxiedMethodsCanBeIntercepted", "recordsKeepSecretsOutOfToString", "requestBodiesAreValidated",
            "resilienceAnnotationsAreSwitchedOn", "scheduledJobsRunOnOneInstanceAtATime", "schemaComesFromMigrations",
            "shippedConfigHasNoStandInDefaults", "shippedConfigKeepsActuatorPrivate", "testsAreNotDisabled",
            "transactionsDontWaitOnRemoteCalls",
            "transactionsNameTheirManagerWithSeveralDataSources"},
            {rule.split(".")[1] for rule in KNOWN.read_text(encoding="utf-8").split() if assess.default_level(rule) == "new-only"})

    def test_java_python_and_the_ci_check_read_a_line_the_same_way(self):
        java = (HARNESS / "assets/tests/RuleChoices.java").read_text(encoding="utf-8")
        check = (HARNESS / "assets/project/.github/harness/check-protected.sh").read_text(encoding="utf-8")
        readers = {"Java": re.search(r'LINE = Pattern.compile\("(.+)"\);', java)[1].replace("\\\\", "\\"),
                   "Python": baseline.CHOICE.pattern,
                   "CI": re.search(r"line !~ /\^(.+)\$/\)", check)[1]}
        for line, readable in {"A.b=warn": True, "A.b=warn a reason=x": True, "A.b=warn ": True, "A.e-mail=error": True,
                               "A.b=new-only": True, "A.b=advice why": True, "A.b:warn": False, "A.b = warn": False, "A.b=warn\treason": False,
                               " A.b=warn": False, "A.b=off": False, "A.b=Warn": False, "A=warn": False, "A.b": False,
                               "A.\\u0062=warn": False, "A.b=warning": False}.items():
            for reader, pattern in readers.items():
                with self.subTest(line, reader=reader):
                    self.assertEqual(readable, bool(re.fullmatch(pattern, line)))


if __name__ == "__main__":
    unittest.main()
