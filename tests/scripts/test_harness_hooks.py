"""Regression tests for the Claude Code hooks that spring-boot-team-harness adds to a project.

Run from the repository root:
    python3 -m unittest discover -s tests/scripts -v

The hooks are bash scripts. On Windows they run through Git for Windows, as in Claude Code; without bash the
tests are skipped.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import temp_folders  # removes the folders mkdtemp makes, at exit

HOOKS = Path(__file__).resolve().parents[2] / (
    "plugins/springboot-architecture/skills/spring-boot-team-harness/assets/project/.claude/hooks")
BASH = shutil.which("bash")
MIGRATIONS = Path("src", "main", "resources", "db", "migration")


def git(root: Path, *args: str):
    subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args], cwd=root, check=True,
                   capture_output=True)


@unittest.skipUnless(BASH, "bash not found")
class GuardHookTests(unittest.TestCase):

    def guard(self, payload: dict, project: Path | None = None, env: dict | None = None,
              cwd: Path | None = None) -> SimpleNamespace:
        """Runs the hook; it refuses with a deny decision on stdout and exit 0, the form Claude Code and Codex share."""
        env = env or dict(os.environ, CLAUDE_PROJECT_DIR=str(project or Path.cwd()))
        result = subprocess.run([BASH, str(HOOKS / "guard.sh")], input=json.dumps(payload), capture_output=True,
                                text=True, env=env, cwd=cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        decision = json.loads(result.stdout)["hookSpecificOutput"] if result.stdout.strip() else {}
        if decision:
            self.assertEqual((decision["hookEventName"], decision["permissionDecision"]), ("PreToolUse", "deny"))
        return SimpleNamespace(refused=bool(decision), reason=decision.get("permissionDecisionReason", ""))

    def bash(self, command: str) -> subprocess.CompletedProcess:
        return self.guard({"tool_name": "Bash", "tool_input": {"command": command}})

    def test_blocks_destructive_git_commands(self):
        for command in ("git push --force origin main", "git push -f", "git reset --hard HEAD~1", "git clean -fd"):
            result = self.bash(command)
            self.assertEqual(result.refused, True, command)
            self.assertIn("Blocked by the team harness", result.reason)

    def test_blocks_destructive_git_commands_with_quoted_arguments(self):
        for command in ('git -C "/workspace/project" reset --hard HEAD~1',
                        'git -C "/workspace/project" push --force origin main'):
            self.assertEqual(self.bash(command).refused, True, command)

    def test_allows_safe_git_and_build_commands(self):
        for command in ("git push --force-with-lease", "git push -u origin feature", "git reset HEAD file",
                        "./mvnw -q verify"):
            self.assertEqual(self.bash(command).refused, False, command)

    def test_blocks_edits_only_to_migrations_already_on_main(self):
        root = Path(tempfile.mkdtemp())
        (root / MIGRATIONS).mkdir(parents=True)
        git(root, "init", "-q", "-b", "main")
        (root / MIGRATIONS / "V1__orders.sql").write_text("create table orders (id bigint);\n")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "orders")
        git(root, "switch", "-qc", "feature")
        (root / MIGRATIONS / "V2__lines.sql").write_text("create table lines (id bigint);\n")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "lines")
        (root / MIGRATIONS / "V3__notes.sql").write_text("create table notes (id bigint);\n")

        def edit(name: str) -> subprocess.CompletedProcess:
            return self.guard({"tool_name": "Edit", "tool_input": {"file_path": str(root / MIGRATIONS / name)}}, root)

        on_main = edit("V1__orders.sql")
        self.assertEqual(on_main.refused, True)
        self.assertIn("Write a new migration", on_main.reason)
        self.assertEqual(edit("V2__lines.sql").refused, False)
        self.assertEqual(edit("V3__notes.sql").refused, False)

    def test_blocks_edits_to_migrations_on_any_shared_branch_of_the_remote(self):
        for shared, default in (("develop", "main"), ("trunk", "trunk")):
            with self.subTest(shared=shared), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
                root = Path(folder)
                (root / MIGRATIONS).mkdir(parents=True)
                git(root, "init", "-q", "-b", "main")

                def commit(name: str) -> str:
                    (root / MIGRATIONS / name).write_text("select 1;\n")
                    git(root, "add", "-A")
                    git(root, "commit", "-qm", name)
                    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
                                          text=True).stdout.strip()

                git(root, "update-ref", "refs/remotes/origin/main", commit("V1__on_main.sql"))
                git(root, "update-ref", f"refs/remotes/origin/{shared}", commit("V2__shared.sql"))
                git(root, "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{default}")
                commit("V3__only_on_local_main.sql")

                def edit(name: str) -> SimpleNamespace:
                    return self.guard({"tool_name": "Edit",
                                       "tool_input": {"file_path": str(root / MIGRATIONS / name)}}, root)

                self.assertIn("is on origin/main", edit("V1__on_main.sql").reason)
                self.assertIn(f"is on origin/{shared}", edit("V2__shared.sql").reason)
                self.assertEqual(edit("V3__only_on_local_main.sql").refused, False)

    def test_blocks_edits_to_the_archunit_freeze_record(self):
        record = Path("src/test/resources/archunit_store/stored.rules").resolve()
        for tool in ("Edit", "Write"):
            result = self.guard({"tool_name": tool, "tool_input": {"file_path": str(record)}})
            self.assertEqual(result.refused, True, tool)
            self.assertIn("frozen", result.reason)

    def test_blocks_edits_to_the_module_boundary_record(self):
        record = Path("src/test/resources/modulith_store").resolve()
        for tool in ("Edit", "Write"):
            result = self.guard({"tool_name": tool, "tool_input": {"file_path": str(record)}})
            self.assertEqual(result.refused, True, tool)
            self.assertIn("module-boundary violations", result.reason)

    def test_blocks_edits_to_the_record_of_build_problems(self):
        record = Path("src/test/resources/harness_store/BuildSetupTests.testsRunTheMigrations.txt").resolve()
        for tool in ("Edit", "Write"):
            result = self.guard({"tool_name": tool, "tool_input": {"file_path": str(record)}})
            self.assertEqual(result.refused, True, tool)
            self.assertIn("build and configuration problems", result.reason)

    def test_blocks_setting_a_rules_level_also_in_a_new_file(self):
        path = "backend/src/test/resources/harness-rules.properties"
        self.assertIn("the team's decisions", self.guard({"tool_name": "Write", "tool_input": {
            "file_path": str(Path(path).resolve())}}).reason)
        self.assertTrue(self.guard({"tool_name": "Bash", "tool_input": {
            "command": f"echo 'LogLeakCheck.credential=warn' >> {path}"}}).refused)

    def test_blocks_every_edit_to_a_modules_package_info_but_not_creating_one(self):
        root = Path(tempfile.mkdtemp())
        info = root / "src/main/java/com/acme/orders/package-info.java"
        info.parent.mkdir(parents=True)

        def edit(old: str, new: str) -> subprocess.CompletedProcess:
            return self.guard({"tool_name": "Edit",
                               "tool_input": {"file_path": str(info), "old_string": old, "new_string": new}}, root)

        self.assertEqual(self.guard({"tool_name": "Write", "tool_input": {
            "file_path": str(info), "content": '@ApplicationModule(allowedDependencies = "catalog")\npackage x;\n'}},
            root).refused, False)
        info.write_text('@ApplicationModule(allowedDependencies = {"catalog", "shared"})\npackage com.acme.orders;\n')
        widened = edit('"catalog"', '"catalog", "billing"')
        self.assertEqual(widened.refused, True)
        self.assertIn("boundary rules", widened.reason)
        for old, new in (("@ApplicationModule(", "@ApplicationModule(type = Type.OPEN, "),
                         ("shared", "billing"),
                         ("})", ", Deps.BILLING})"),
                         ("package com.acme.orders;", "@NullMarked\npackage com.acme.orders;")):
            with self.subTest(old=old, new=new):
                self.assertEqual(edit(old, new).refused, True)
        self.assertEqual(self.bash(f"sed -i s/shared/billing/ {info.as_posix()}").refused, True)
        info.write_text("@NullMarked\npackage com.acme.orders;\n")
        self.assertEqual(edit("@NullMarked\n", "").refused, False)

    def test_blocks_edits_to_the_archunit_freeze_settings(self):
        settings = Path("src/test/resources/archunit.properties").resolve()
        result = self.guard({"tool_name": "Edit", "tool_input": {"file_path": str(settings)}})
        self.assertEqual(result.refused, True)
        self.assertIn("store creation allowed", result.reason)

    def test_blocks_writes_to_archunit_ignore_patterns(self):
        path = "src/test/resources/archunit_ignore_patterns.txt"
        for tool in ("Write", "Edit"):
            with self.subTest(tool):
                result = self.guard({"tool_name": tool, "tool_input": {"file_path": path}})
                self.assertEqual(result.refused, True)
        for action in ("Add File", "Update File"):
            with self.subTest(action):
                change = "+.*\n" if action == "Add File" else "@@\n+.*\n"
                self.assertEqual(self.patch(f"*** {action}: {path}\n{change}", Path.cwd()).refused, True)
        self.assertEqual(self.bash(f"echo '.*' >> {path}").refused, True)
        self.assertEqual(self.bash(f"cat {path}").refused, False)

    def test_blocks_edits_to_existing_rule_tests_but_not_new_ones(self):
        root = Path(tempfile.mkdtemp())
        rules = root / "src/test/java/com/acme/CodeRulesTests.java"
        result = self.guard({"tool_name": "Write", "tool_input": {"file_path": str(rules)}}, root)
        self.assertEqual(result.refused, False)
        rules.parent.mkdir(parents=True)
        rules.write_text("class CodeRulesTests {}\n")
        for name in ("CodeRulesTests", "DesignRulesTests", "BuildSetupTests", "RuleChoices", "UnusedCodeTests", "ArchUnitTests",
                     "LogLeakCheck", "FreshEntitiesPerRequest", "AuditBeforeReadArchRuleTests", "OrderPropertyTests"):
            path = rules.with_name(f"{name}.java")
            path.write_text("")
            result = self.guard({"tool_name": "Edit", "tool_input": {"file_path": str(path)}}, root)
            self.assertEqual(result.refused, True, name)
            self.assertIn(f"{name}.java holds the team's build rules", result.reason)
        for name in ("PricingRuleTests", "MailPropertiesTests"):
            domain = rules.with_name(f"{name}.java")
            domain.write_text("")
            self.assertEqual(self.guard({"tool_name": "Edit", "tool_input": {"file_path": str(domain)}}, root).refused,
                             False, name)

    def test_a_refusal_is_recorded_without_the_command(self):
        root = Path(tempfile.mkdtemp())
        git(root, "init", "-q")
        payload = {"session_id": "s9", "tool_name": "Bash", "tool_input": {"command": "git push --force origin secret-branch"}}
        self.assertEqual(self.guard(payload, root).refused, True)
        lines = (root / ".git/harness/events.jsonl").read_text().splitlines()
        event = json.loads(lines[-1])
        self.assertEqual((event["hook"], event["session"], event["result"], event["rule"]),
                         ("guard", "s9", "refused", "force-push"))
        self.assertNotIn("secret-branch", lines[-1])

    def test_allowed_actions_record_nothing(self):
        root = Path(tempfile.mkdtemp())
        git(root, "init", "-q")
        self.assertEqual(self.guard({"tool_name": "Bash", "tool_input": {"command": "./mvnw verify"}}, root).refused, False)
        self.assertFalse((root / ".git/harness/events.jsonl").exists())

    def test_blocks_bash_commands_that_write_protected_files(self):
        for command in ("sed -i 's/x//' src/test/resources/archunit_store/stored.rules",
                        "sed -E -i 's/rule//' src/test/java/com/acme/CodeRulesTests.java",
                        "echo x >> src/test/resources/archunit_store/abc",
                        "python3 -c \"open('src/test/resources/archunit.properties', 'w')\"",
                        "rm -rf src/test/resources/archunit_store",
                        "echo 'cycle|a,b' >> src/test/resources/modulith_store",
                        "echo 'pom.xml|h2|test-database' > src/test/resources/harness_store/A.b.txt"):
            result = self.bash(command)
            self.assertEqual(result.refused, True, command)
            self.assertIn("Blocked by the team harness", result.reason)

    def test_allows_bash_commands_that_only_read_protected_files(self):
        for command in ("cat src/test/resources/archunit_store/stored.rules 2>/dev/null",
                        "sed -n 1,40p src/test/java/com/acme/CodeRulesTests.java | grep -i transactional",
                        "git diff src/test/resources/archunit_store"):
            self.assertEqual(self.bash(command).refused, False, command)

    def test_blocks_maven_flags_that_record_violations_as_accepted(self):
        for command in ("./mvnw test -Darchunit.freeze.store.default.allowStoreCreation=true",
                        "./mvnw verify -Darchunit.freeze.refreeze=true",
                        "./mvnw test -Dtest=ModuleBoundariesTests -Dmodulith.store.record=true",
                        "./mvnw test -Dtest=BuildSetupTests -Dharness.store.record=true",
                        "./gradlew harnessCheck -Pharness.record=true",
                        "python3 ~/skills/scripts/baseline.py . --adopt", "baseline.py --adopt .",
                        "python3 \"/my skills/baseline.py\" . '--adopt'"):
            self.assertEqual(self.bash(command).refused, True, command)
        self.assertEqual(self.bash("python3 scripts/baseline.py .").refused, False)

    def test_blocks_gate_runs_that_skip_tests_or_checks(self):
        for command in ("./mvnw verify -DskipTests", "./mvnw -B verify -Dmaven.test.skip=true",
                        "mvnw.cmd verify '-Djacoco.skip'", "./mvnw install -Denforcer.skip=true",
                        "./gradlew build -x test", "./gradlew check --exclude-task :test"):
            self.assertEqual(self.bash(command).refused, True, command)
        for command in ("./mvnw package -DskipTests", "./mvnw verify -DskipTests=false", "./mvnw verify",
                        "./gradlew bootJar -x test", "./mvnw verify -DskipTestsReport"):
            self.assertEqual(self.bash(command).refused, False, command)

    def test_blocks_gate_runs_that_ignore_test_failures(self):
        for command in ("./mvnw verify -Dmaven.test.failure.ignore=true", "./mvnw -B test -Dmaven.test.failure.ignore",
                        "./mvnw -fn verify", "./mvnw verify --fail-never"):
            self.assertEqual(self.bash(command).refused, True, command)
        for command in ("./mvnw verify -Dmaven.test.failure.ignore=false", "./mvnw -fae verify",
                        "./gradlew build --continue", "./mvnw package -Dmaven.test.failure.ignore=true"):
            self.assertEqual(self.bash(command).refused, False, command)

    def patch(self, body: str, project: Path) -> subprocess.CompletedProcess:
        return self.guard({"tool_name": "apply_patch",
                           "tool_input": {"command": f"*** Begin Patch\n{body}*** End Patch\n"}}, project)

    def test_blocks_codex_patches_that_change_protected_files(self):
        root = Path(tempfile.mkdtemp())
        rules = root / "src/test/java/com/acme/CodeRulesTests.java"
        rules.parent.mkdir(parents=True)
        rules.write_text("class CodeRulesTests {}\n")
        info = root / "src/main/java/com/acme/orders/package-info.java"
        info.parent.mkdir(parents=True)
        info.write_text('@ApplicationModule(allowedDependencies = "catalog")\npackage com.acme.orders;\n')
        cases = {"update rule test": f"*** Update File: {rules.as_posix()}\n@@\n-class CodeRulesTests {{}}\n+x\n",
                 "delete rule test": f"*** Delete File: {rules.as_posix()}\n",
                 "update module rules": f"*** Update File: {info.as_posix()}\n@@\n-x\n+y\n",
                 "move onto the record": "*** Update File: src/A.java\n*** Move to: src/test/resources/modulith_store\n",
                 "update freeze record": "*** Update File: src/test/resources/archunit_store/stored.rules\n@@\n+x\n",
                 "second file in the patch": "*** Add File: src/main/java/B.java\n+class B {}\n"
                                             "*** Update File: src/test/resources/archunit.properties\n@@\n+x\n"}
        for name, body in cases.items():
            with self.subTest(name):
                result = self.patch(body, root)
                self.assertEqual(result.refused, True, result.reason)
                self.assertIn("Blocked by the team harness", result.reason)

    def test_allows_codex_patches_that_add_files_or_change_other_code(self):
        root = Path(tempfile.mkdtemp())
        for body in ("*** Add File: src/test/java/com/acme/billing/CodeRulesTests.java\n+class CodeRulesTests {}\n",
                     "*** Add File: src/main/java/com/acme/orders/package-info.java\n+package com.acme.orders;\n",
                     "*** Update File: src/main/java/com/acme/A.java\n@@\n-a\n+b\n"):
            with self.subTest(body):
                self.assertEqual(self.patch(body, root).refused, False)

    def test_without_a_project_variable_a_session_in_a_subfolder_finds_the_repository(self):
        root = Path(tempfile.mkdtemp())
        backend = root / "backend"
        (backend / MIGRATIONS).mkdir(parents=True)
        git(root, "init", "-q", "-b", "main")
        (backend / MIGRATIONS / "V1__orders.sql").write_text("create table orders (id bigint);\n")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "orders")
        env = {key: value for key, value in os.environ.items() if key != "CLAUDE_PROJECT_DIR"}
        patch = f"*** Begin Patch\n*** Update File: {MIGRATIONS.as_posix()}/V1__orders.sql\n@@\n+x\n*** End Patch\n"
        result = self.guard({"session_id": "c1", "tool_name": "apply_patch", "tool_input": {"command": patch}},
                            env=env, cwd=backend)
        self.assertEqual(result.refused, True, result.reason)
        self.assertIn("Write a new migration", result.reason)
        self.assertTrue((root / ".git/harness/events.jsonl").exists())

    def test_ignores_other_files(self):
        result = self.guard({"tool_name": "Write", "tool_input": {"file_path": str(Path("src/main/java/A.java").resolve())}})
        self.assertEqual(result.refused, False)


CHECK = HOOKS.parents[1] / ".github" / "harness" / "check-protected.sh"
EXTENSIONS = "src/test/resources/META-INF/services/org.junit.jupiter.api.extension.Extension"
JUNIT = "src/test/resources/junit-platform.properties"
AUTODETECTION = "junit.jupiter.extensions.autodetection.enabled"


CHOICES = "# ours\nA.strict=error\nA.asked=warn\nA.kept=new-only we know\n"


@unittest.skipUnless(BASH, "bash not found")
class IntegrityCheckTests(unittest.TestCase):
    """The CI backstop for the guard hook: what a pull request may change, whichever tool changed it."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.write({"src/test/resources/archunit_store/stored.rules": "rule-1=abc\n",
                    "src/test/resources/archunit_store/abc": "A uses B\nC uses D\n",
                    "src/test/resources/archunit.properties": "freeze.store.default.allowStoreCreation=false\n",
                    "src/test/resources/modulith_store": "cycle|catalog,orders\ndependency|inventory|catalog\n",
                    "src/test/resources/harness_store/B.a.txt": "pom.xml|h2|test-database\n",
                    "src/test/resources/harness-rules.properties": CHOICES,
                    "src/test/java/com/acme/CodeRulesTests.java": "class CodeRulesTests {}\n",
                    "src/test/java/com/acme/AuditBeforeReadArchRuleTests.java": "class AuditBeforeReadArchRuleTests {}\n",
                    "src/test/java/com/acme/OrderPropertyTests.java": "class OrderPropertyTests {}\n",
                    "src/test/java/com/acme/PricingRuleTests.java": "class PricingRuleTests {}\n",
                    str(MIGRATIONS / "V1__orders.sql"): "create table orders (id bigint);\n",
                    ".claude/hooks/guard.sh": "#!/usr/bin/env bash\n",
                    "src/main/java/com/acme/A.java": "class A {}\n"})
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "base")
        self.base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.root, capture_output=True, text=True,
                                   check=True).stdout.strip()
        git(self.root, "switch", "-qc", "feature")

    def write(self, files: dict[str, str]):
        for name, text in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text, encoding="utf-8", newline="\n")

    def check(self, files: dict[str, str | None], label: bool = False) -> subprocess.CompletedProcess:
        for name, text in files.items():
            if text is None:
                (self.root / name).unlink()
            else:
                self.write({name: text})
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "change", "--allow-empty")
        env = dict(os.environ, HARNESS_RULE_CHANGE="true" if label else "false")
        return subprocess.run([BASH, str(CHECK), self.base], cwd=self.root, capture_output=True, text=True, env=env)

    def test_ordinary_changes_and_new_migrations_and_rule_tests_pass(self):
        result = self.check({"src/main/java/com/acme/A.java": "class A { int x; }\n",
                             str(MIGRATIONS / "V2__lines.sql"): "create table lines (id bigint);\n",
                             "src/test/java/com/acme/billing/ModularityTests.java": "class ModularityTests {}\n",
                             "src/test/java/com/acme/OwnershipArchRuleTests.java": "class OwnershipArchRuleTests {}\n",
                             "src/test/java/com/acme/InvoicePropertyTests.java": "class InvoicePropertyTests {}\n",
                             "src/test/java/com/acme/PricingRuleTests.java": "class PricingRuleTests { int x; }\n"})
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_removing_fixed_violations_from_the_record_passes(self):
        result = self.check({"src/test/resources/archunit_store/abc": "A uses B\n"})
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_only_added_archunit_ignore_patterns_fail(self):
        path = "src/test/resources/archunit_ignore_patterns.txt"
        with self.subTest("new file"):
            result = self.check({path: ".*\n"})
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn(path, result.stdout)
        self.commit_as_base({path: "one\ntwo\n"})
        for patterns, expected in (("one\ntwo\n", 0), ("one\n", 0), ("one\ntwo\n.*\n", 1), (".*\n", 1)):
            with self.subTest(patterns):
                result = self.check({path: patterns})
                self.assertEqual(result.returncode, expected, result.stdout)

    MODULE_INFO = "src/main/java/com/acme/orders/package-info.java"

    def module_info(self, annotation: str) -> str:
        return f"/** Orders. */\n{annotation}\npackage com.acme.orders;\n\nimport org.springframework.modulith.ApplicationModule;\n"

    def test_narrowing_a_modules_allowed_dependencies_passes_and_widening_fails(self):
        base = self.module_info('@ApplicationModule(\n        allowedDependencies = {"catalog", "shared"})')
        passing = {"narrowed": '@ApplicationModule(allowedDependencies = {"catalog"})',
                   "reformatted": '@ApplicationModule(allowedDependencies = {"catalog",\n    "shared"})',
                   "another annotation": '@ApplicationModule(allowedDependencies = {"catalog", "shared"})\n@NullMarked'}
        failing = {"widened": '@ApplicationModule(allowedDependencies = {"catalog", "shared", "billing"})',
                   "removed": "@ApplicationModule",
                   "opened": '@ApplicationModule(allowedDependencies = {"catalog"}, type = ApplicationModule.Type.OPEN)',
                   "widened by a constant": '@ApplicationModule(allowedDependencies = {"catalog", Deps.BILLING})',
                   "widened by a unicode escape":
                       '@ApplicationModule(allowedDependencies = {"catalog", \\u0022billing\\u0022})'}
        for name, annotation in {**passing, **failing}.items():
            with self.subTest(name):
                self.setUp()
                self.move_base({self.MODULE_INFO: base})
                result = self.check({self.MODULE_INFO: self.module_info(annotation)})
                self.assertEqual(result.returncode, 1 if name in failing else 0, result.stdout)

    def test_a_new_module_passes_and_deleting_a_modules_rules_fails(self):
        open_module = self.module_info("@ApplicationModule(type = ApplicationModule.Type.OPEN)")
        self.assertEqual(self.check({self.MODULE_INFO: open_module}).returncode, 0)
        self.setUp()
        self.move_base({self.MODULE_INFO: open_module})
        result = self.check({self.MODULE_INFO: None})
        self.assertEqual(result.returncode, 1, result.stdout)

    def move_base(self, files: dict[str, str]):
        """Adds the files to the base commit the check compares against."""
        self.write(files)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "base files")
        self.base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.root, capture_output=True, text=True,
                                   check=True).stdout.strip()

    def test_removing_fixed_violations_from_the_module_boundary_record_passes(self):
        self.assertEqual(self.check({"src/test/resources/modulith_store": "cycle|catalog,orders\n"}).returncode, 0)
        self.assertEqual(self.check({"src/test/resources/modulith_store": None}).returncode, 0)
        self.assertEqual(self.check({"backend/src/test/resources/modulith_store": ""}).returncode, 0, "nothing found")

    def test_removing_a_fixed_build_problem_or_recording_that_a_rule_found_none_passes(self):
        self.assertEqual(self.check({"src/test/resources/harness_store/B.a.txt": ""}).returncode, 0)
        self.assertEqual(self.check({"src/test/resources/harness_store/B.new.txt": ""}).returncode, 0)

    def test_a_rules_level_may_rise_but_not_fall(self):
        rules = "src/test/resources/harness-rules.properties"
        for passes, change in {
                "a reason": CHOICES.replace("A.asked=warn", "A.asked=warn H2 is faster"),
                "stricter": CHOICES.replace("A.asked=warn", "A.asked=new-only").replace("A.kept=new-only we know", "A.kept=error"),
                "back to the default": CHOICES.replace("A.asked=warn\n", "").replace("A.kept=new-only we know\n", ""),
                "a new strict rule, Windows line endings": (CHOICES + "\nB.new=error why\n").replace("\n", "\r\n"),
                "a byte order mark": "\ufeff" + CHOICES[CHOICES.index("A.strict"):],
                "a log leak named at its default": CHOICES + "LogLeakCheck.jwt=error\n"}.items():
            with self.subTest(passes):
                self.setUp()
                self.assertEqual(self.check({rules: change}).returncode, 0)
        for named, change in {
                "A.strict": CHOICES.replace("A.strict=error\n", ""),
                "A.kept": CHOICES.replace("A.kept=new-only we know", "A.kept=warn we know"),
                "B.new": CHOICES + "B.new=warn a reason\n",
                "LogLeakCheck.jwt": CHOICES + "LogLeakCheck.jwt=new-only\n",
                "A.asked:warn": CHOICES.replace("A.asked=warn", "A.asked:warn"),
                "A.\\u0061sked=warn": CHOICES + "A.\\u0061sked=warn\n"}.items():
            with self.subTest(named):
                self.setUp()
                result = self.check({rules: change})
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f"::error file={rules}::", result.stdout)
                self.assertIn(named, result.stdout)
        self.setUp()
        self.assertIn("A.strict", self.check({rules: None}).stdout, "the file deleted")
        self.setUp()
        git(self.root, "switch", "-q", "main")
        self.write({"backend/src/test/java/com/acme/RuleChoices.java": "class RuleChoices {}\n",
                    "src/test/java/com/acme/RuleChoices.java": 'class RuleChoices {\n    Set<String> ADVISED = Set.of(\n'
                    '            "A.named",\n            "A.raised",\n            "A.lowered");\n}\n'})
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "rules that only advise")
        self.base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.root, capture_output=True, text=True,
                                   check=True).stdout.strip()
        git(self.root, "switch", "-qC", "feature")
        advised = self.check({rules: CHOICES + "A.named=advice\nA.raised=new-only\nA.lowered=warn why\nA.name=advice\n"
                                               "LogLeakCheck.jwt=advice\n"}).stdout
        self.assertIn("before, or can't be read: A.lowered, A.name, LogLeakCheck.jwt. Fix", advised)
        self.setUp()
        self.assertEqual(self.check({f"backend/{rules}": "C.x=warn\n"}).returncode, 1, "a new file")

    def test_each_protected_change_fails(self):
        cases = {"src/test/resources/archunit_store/abc": "A uses B\nC uses D\nE uses F\n",
                 "src/test/resources/archunit_store/new": "X uses Y\n",
                 "src/test/resources/modulith_store": "cycle|catalog,orders\ncycle|billing,orders\ndependency|inventory|catalog\n",
                 "backend/src/test/resources/modulith_store": "cycle|a,b\n",
                 "src/test/resources/harness_store/B.a.txt": "pom.xml|h2|test-database\npom.xml|hsqldb|test-database\n",
                 "src/test/resources/harness_store/B.new.txt": "pom.xml|x|classic\n",
                 "src/test/resources/archunit.properties": "freeze.store.default.allowStoreCreation=true\n",
                 "src/test/java/com/acme/CodeRulesTests.java": "class CodeRulesTests { /* weaker */ }\n",
                 "src/test/java/com/acme/AuditBeforeReadArchRuleTests.java": "class AuditBeforeReadArchRuleTests { /* weaker */ }\n",
                 "src/test/java/com/acme/OrderPropertyTests.java": "class OrderPropertyTests { /* fewer cases */ }\n",
                 str(MIGRATIONS / "V1__orders.sql"): "create table orders (id bigint, x int);\n",
                 ".claude/hooks/guard.sh": "#!/usr/bin/env bash\nexit 0\n"}
        for name, text in cases.items():
            with self.subTest(name):
                self.setUp()
                result = self.check({name: text})
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f"::error file={Path(name).as_posix()}::", result.stdout)

    def test_deleting_an_applied_migration_or_a_rule_test_fails(self):
        result = self.check({str(MIGRATIONS / "V1__orders.sql"): None,
                             "src/test/java/com/acme/CodeRulesTests.java": None})
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(result.stdout.count("::error"), 2)

    def test_adding_null_unmarked_fails_and_removing_it_passes(self):
        marked = "import org.jspecify.annotations.NullUnmarked;\n\n@NullUnmarked\nclass A {}\n"
        for name, text in {"short name": marked,
                           "qualified name": "@org.jspecify.annotations.NullUnmarked\nclass A {}\n"}.items():
            with self.subTest(name):
                self.setUp()
                result = self.check({"src/main/java/com/acme/A.java": text})
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("::error file=src/main/java/com/acme/A.java::", result.stdout)
        self.setUp()
        self.move_base({"src/main/java/com/acme/A.java": marked})
        result = self.check({"src/main/java/com/acme/A.java": "class A {}\n",
                             "src/main/java/com/acme/B.java": "@NullUnmarkedLater\nclass B {}\n"})
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_the_label_accepts_the_change_but_still_lists_it(self):
        result = self.check({"src/test/java/com/acme/CodeRulesTests.java": "class CodeRulesTests { /* new rule */ }\n"},
                            label=True)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("::warning file=src/test/java/com/acme/CodeRulesTests.java::", result.stdout)

    def commit_as_base(self, files: dict[str, str | None]):
        self.check(files)
        self.base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.root, capture_output=True, text=True,
                                   check=True).stdout.strip()

    HOOKS_REGISTERED = {"hooks": {
        "PreToolUse": [{"matcher": "Bash|Edit|Write|MultiEdit", "hooks": [
            {"type": "command", "command": 'bash "$CLAUDE_PROJECT_DIR/.claude/hooks/guard.sh"'}]}],
        "Stop": [{"hooks": [{"type": "command", "command": 'bash "$CLAUDE_PROJECT_DIR/.claude/hooks/verify-on-stop.sh"'}]}]}}
    POM = ("<project>\n<!-- harness:begin plugins -->\n<arg>-Xep:NullAway:ERROR</arg>\n<!-- harness:end plugins -->\n"
           "<version>1</version>\n</project>\n")
    JVM_CONFIG = "--add-exports=jdk.compiler/com.sun.tools.javac.api=ALL-UNNAMED\n-Xmx1g\n"

    def install_harness_files(self):
        self.commit_as_base({".claude/settings.json": json.dumps(self.HOOKS_REGISTERED, indent=2),
                             ".codex/hooks.json": json.dumps(self.HOOKS_REGISTERED, indent=2),
                             ".claude/harness.lock": json.dumps({".github/workflows/verify.yml": "abc"}),
                             ".github/workflows/verify.yml": "run: ./mvnw -B verify\n",
                             ".github/workflows/ci.yml": "run: npm test\n",
                             "pom.xml": self.POM,
                             ".mvn/jvm.config": self.JVM_CONFIG})

    def test_weakening_what_the_hooks_and_the_build_depend_on_fails(self):
        narrowed = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": 'bash "$CLAUDE_PROJECT_DIR/.claude/hooks/guard.sh"'}]}]}}
        cases = {"settings without the Stop hook": {".claude/settings.json": json.dumps(narrowed)},
                 "codex hooks deleted": {".codex/hooks.json": None},
                 "codex hooks not JSON": {".codex/hooks.json": "{"},
                 "verify workflow deleted": {".github/workflows/verify.yml": None},
                 "verify workflow changed": {".github/workflows/verify.yml": "run: echo skipped\n"},
                 "NullAway removed": {"pom.xml": self.POM.replace("<arg>-Xep:NullAway:ERROR</arg>\n", "")},
                 "markers removed": {"pom.xml": "<project>\n<version>1</version>\n</project>\n"},
                 "jvm option removed": {".mvn/jvm.config": "-Xmx1g\n"}}
        for name, files in cases.items():
            with self.subTest(name):
                self.setUp()
                self.install_harness_files()
                result = self.check(files)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f"::error file={next(iter(files))}::", result.stdout)

    def test_ordinary_changes_to_settings_pom_and_workflows_pass(self):
        self.install_harness_files()
        own = json.loads(json.dumps(self.HOOKS_REGISTERED))
        own["model"] = "opus"
        own["hooks"]["PostToolUse"] = [{"hooks": [{"type": "command", "command": "python3 notify.py"}]}]
        result = self.check({".claude/settings.json": json.dumps(own),
                             ".codex/hooks.json": json.dumps(own),
                             ".github/workflows/ci.yml": None,
                             "pom.xml": self.POM.replace("<version>1</version>", "<version>2</version>"),
                             ".mvn/jvm.config": self.JVM_CONFIG + "-Xss4m\n"})
        self.assertEqual(result.returncode, 0, result.stdout)

    GRADLE_BUILD = "plugins { id 'java' }\n\napply from: \"gradle/harness.gradle\"\n"
    KOTLIN_BUILD = "plugins { java }\n\napply(from = \"gradle/harness.gradle\")\n"

    def test_weakening_the_gradle_gates_fails(self):
        cases = {"script changed": {"gradle/harness.gradle": "// NullAway off\n"},
                 "script deleted": {"gradle/harness.gradle": None},
                 "groovy build stops applying it": {"build.gradle": "plugins { id 'java' }\n"},
                 "kotlin build stops applying it": {"build.gradle.kts": "plugins { java }\n"}}
        for name, files in cases.items():
            with self.subTest(name):
                self.setUp()
                self.commit_as_base({"gradle/harness.gradle": "// gates\n", "build.gradle": self.GRADLE_BUILD,
                                     "build.gradle.kts": self.KOTLIN_BUILD})
                result = self.check(files)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f"::error file={next(iter(files))}::", result.stdout)

    def test_ordinary_changes_to_a_gradle_build_pass(self):
        self.commit_as_base({"build.gradle": self.GRADLE_BUILD})
        result = self.check({"build.gradle": self.GRADLE_BUILD.replace("plugins { id 'java' }",
                                                                       "plugins { id 'java'; id 'jacoco' }"),
                             "gradle/harness.gradle": "// gates\n"})
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_a_verify_workflow_the_harness_did_not_write_is_the_teams(self):
        self.commit_as_base({".github/workflows/verify.yml": "run: ./mvnw -B verify\n"})
        result = self.check({".github/workflows/verify.yml": "run: ./mvnw verify\n"})
        self.assertEqual(result.returncode, 0, result.stdout)

    def install_log_leak_check(self):
        self.commit_as_base({"src/test/java/com/acme/LogLeakCheck.java": "class LogLeakCheck {}\n",
                             EXTENSIONS: "com.acme.Other\ncom.acme.LogLeakCheck\n",
                             JUNIT: f"{AUTODETECTION}=true\n"})

    def test_each_way_of_switching_off_log_leak_check_fails(self):
        cases = {"changed": {"src/test/java/com/acme/LogLeakCheck.java": "class LogLeakCheck { /* weaker */ }\n"},
                 "deleted": {"src/test/java/com/acme/LogLeakCheck.java": None},
                 "unregistered": {EXTENSIONS: "com.acme.Other\n"},
                 "commented out": {EXTENSIONS: "com.acme.Other\n# com.acme.LogLeakCheck\n"},
                 "services file deleted": {EXTENSIONS: None},
                 "autodetection off": {JUNIT: f"{AUTODETECTION}=false\n"},
                 "autodetection overridden": {JUNIT: f"{AUTODETECTION}=true\n{AUTODETECTION}=false\n"},
                 "autodetection line removed": {JUNIT: "junit.jupiter.execution.parallel.enabled=true\n"},
                 "properties file deleted": {JUNIT: None}}
        for name, change in cases.items():
            with self.subTest(name):
                self.setUp()
                self.install_log_leak_check()
                result = self.check(change)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f"::error file={next(iter(change))}::", result.stdout)

    def test_taking_fresh_entities_out_of_spring_factories_fails(self):
        factories = "src/test/resources/META-INF/spring.factories"
        key = "org.springframework.test.context."
        both = (f"{key}ContextCustomizerFactory=com.acme.FreshEntitiesPerRequest,com.acme.Own\n"
                f"{key}TestExecution\\\n  Listener = \\\n  com.acme.FreshEntitiesPerRequest\n")
        for name, text, code in (("one entry", both.replace("com.acme.FreshEntitiesPerRequest,", ""), 1),
                                 ("commented out", both.replace(f"{key}TestEx", f"# {key}TestEx"), 1),
                                 ("misspelt key", both.replace("CustomizerFactory", "CustomizerFactories"), 1),
                                 ("overridden", both + f"{key}ContextCustomizerFactory=com.acme.Own\n", 1), ("deleted", None, 1),
                                 ("another class beside it", both.replace("com.acme.Own", "com.acme.Own,com.acme.More"), 0)):
            with self.subTest(name):
                self.setUp()
                self.commit_as_base({factories: both})
                result = self.check({factories: text})
                self.assertEqual(result.returncode, code, result.stdout)

    def test_other_edits_to_the_junit_files_pass(self):
        self.install_log_leak_check()
        result = self.check({EXTENSIONS: "com.acme.LogLeakCheck\ncom.acme.Another\n",
                             JUNIT: f"{AUTODETECTION} = true\njunit.jupiter.execution.parallel.enabled=true\n"})
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_the_junit_files_are_free_without_log_leak_check(self):
        self.commit_as_base({EXTENSIONS: "com.acme.Other\n", JUNIT: f"{AUTODETECTION}=true\n"})
        result = self.check({EXTENSIONS: "com.acme.Another\n", JUNIT: f"{AUTODETECTION}=false\n"})
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_the_label_accepts_switching_off_log_leak_check(self):
        self.install_log_leak_check()
        result = self.check({JUNIT: f"{AUTODETECTION}=false\n"}, label=True)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn(f"::warning file={JUNIT}::", result.stdout)


FAKE_MVNW = """#!/usr/bin/env bash
echo "$*" >> mvnw.log
case "$*" in
  *spotless:apply*)
    [ -f fail-format ] && { [ -s fail-format ] && cat fail-format || echo "[ERROR] spotless failed"; exit 1; }
    [ -f reformat-two ] && echo "// formatted" >> src/main/java/two/B.java ;;
  *formatter:validate*)
    [ -f unformatted ] && { echo "[ERROR] File '/x/$(cat unformatted)' has not been previously formatted."; exit 1; } ;;
  *spring-javaformat:validate*)
    [ -f unformatted ] && { echo "[ERROR] Formatting violations found in the following files:"; sed 's|^|[ERROR]  * /x/|' unformatted; exit 1; } ;;
  *test*) [ -f fail-tests ] && { cat fail-tests; exit 1; } ;;
esac
exit 0
"""

SIZE_CHECK = HOOKS.parents[1] / ".github" / "harness" / "check-file-size.sh"
LARGE = "class Big {}\n" + "// x\n" * 6400


@unittest.skipUnless(BASH, "bash not found")
class FileSizeCheckTests(unittest.TestCase):
    """Source files a change takes over the limit, or grows past it, are pointed out; nothing fails."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.write({"src/main/java/com/acme/Old.java": LARGE, "src/main/java/com/acme/A.java": "class A {}\n",
                    "src/main/java/com/acme/A3.java": "class A3 {}\n"})
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "base")
        self.base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.root, capture_output=True, text=True,
                                   check=True).stdout.strip()
        git(self.root, "switch", "-qc", "feature")

    def write(self, files: dict[str, str]):
        for name, text in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text, encoding="utf-8", newline="\n")

    def run_check(self, *args: str, listed: str | None = None) -> str:
        result = subprocess.run([BASH, str(SIZE_CHECK), *args], input=listed, cwd=self.root, capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return result.stdout

    def check(self, files: dict[str, str]) -> str:
        """What a pull request with these files shows."""
        self.write(files)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "change", "--allow-empty")
        return self.run_check(self.base)

    def test_a_pull_request_warns_on_the_file_it_takes_over_the_limit(self):
        output = self.check({"src/main/java/com/acme/New.java": LARGE, "src/main/java/com/acme/A.java": LARGE})
        self.assertIn("::warning file=src/main/java/com/acme/New.java::This new or moved file is over the limit.", output)
        self.assertIn("::warning file=src/main/java/com/acme/A.java::This change takes the file over the limit.", output)
        self.assertIn("not OrderHelper", output)
        self.assertNotIn("Old.java", output)

    def test_the_harnesss_own_files_and_projects_an_old_lock_doesnt_name(self):
        own = "backend/src/main/java/com/acme/HandledFailureFilter.java"
        lock = {".claude/harness.lock": '{\n  "%s": "abc"\n}\n' % own}
        self.assertEqual(self.check({**lock, own: LARGE}), "")
        output = self.check({"backend/src/main/java/com/acme/New.java": LARGE, "scripts/tool.py": LARGE})
        self.assertIn("backend/src/main/java/com/acme/New.java", output)
        self.assertNotIn("tool.py", output)

    def test_an_old_file_over_the_limit_is_named_only_when_it_grows_a_lot(self):
        for text in (LARGE.replace("Big", "Bag"), LARGE + "// more\n", LARGE + "// x\n" * 990):
            self.assertEqual(self.check({"src/main/java/com/acme/Old.java": text}), "")
        output = self.check({"src/main/java/com/acme/Old.java": LARGE + "// x\n" * 1000})
        self.assertIn("Old.java::This file was over the limit already and grew by 5 KB or more.", output)
        self.assertIn("Leave the code that was there before where it is", output)

    def test_windows_line_endings_do_not_count_as_growth(self):
        under = "// x\n" * 5900
        self.assertEqual(self.check({"src/main/java/com/acme/Edge.java": under}), "")
        for name, text in (("Old", LARGE.replace("// x\n", "", 1)), ("Edge", under)):
            (self.root / f"src/main/java/com/acme/{name}.java").write_text(text, encoding="utf-8", newline="\r\n")
        listed = "src/main/java/com/acme/Old.java\nsrc/main/java/com/acme/Edge.java\n"
        self.assertEqual(self.run_check("HEAD", "-", listed=listed), "")

    def test_the_size_of_a_test_is_left_out_but_not_its_numbered_name(self):
        tests = ("src/test/java/com/acme/BigTests.java", "src/integrationTest/java/com/acme/BigIT.java",
                 "src/testFixtures/kotlin/com/acme/Data.kt", "src/main/frontend/src/__tests__/Big.tsx",
                 "src/main/frontend/src/Big.spec.ts", "src/app/test_models.py")
        self.assertEqual(self.check(dict.fromkeys(tests, LARGE)), "")
        output = self.check({"src/test/java/com/acme/BigTests2.java": LARGE})
        self.assertEqual(output.count("::warning"), 1, output)
        self.assertIn("BigTests2.java::This is a new numbered copy", output)

    def test_a_production_package_or_folder_that_sounds_like_a_test_is_not_one(self):
        output = self.check({"src/main/java/com/acme/test/New.java": LARGE, "src/contest/src/main/java/Rank.java": LARGE})
        self.assertIn("New.java::", output)
        self.assertIn("Rank.java::", output)

    def test_small_files_generated_code_migrations_and_other_formats_are_left_out(self):
        self.assertEqual(self.check({"src/main/java/com/acme/A.java": "class A { int x; }\n",
                                     "target/generated-sources/Q.java": LARGE,
                                     "src/main/resources/db/migration/V2__data.sql": LARGE,
                                     "src/main/resources/db/migration/V3__seed.java": LARGE,
                                     "frontend/package-lock.json": LARGE}), "")

    def test_a_new_numbered_copy_is_named_and_an_old_one_or_another_name_is_not(self):
        output = self.check({"src/main/java/com/acme/A2.java": "class A2 {}\n",
                             "src/main/java/com/acme/A3.java": "class A3 { int x; }\n",
                             "src/main/java/com/acme/Base64.java": "class Base64 {}\n",
                             "src/main/java/com/acme/OrderHelper.java": "class OrderHelper {}\n",
                             "src/app/order_utils.py": "x = 1\n"})
        self.assertEqual(output.count("::warning"), 1, output)
        self.assertIn("com/acme/A2.java::This is a new numbered copy", output)

    def test_a_pull_request_that_touches_only_other_projects_shows_nothing(self):
        frontend = {"frontend/src/Big.tsx": LARGE, "frontend/src/App.ts": "1\n", "tools/src/big.py": LARGE}
        for options, inside in (("options", "src/main/java/com/acme/Big.java"),
                                ("options:backend", "backend/src/main/java/com/acme/Big.java")):
            self.write({".claude/harness.lock": json.dumps({options: {"modules": True}}, indent=2) + "\n"})
            self.assertEqual(self.check(frontend), "", options)
            output = self.check({inside: LARGE})
            self.assertIn(f"file={inside}::", output)
            self.assertNotIn("frontend", output)
            (self.root / inside).unlink()

    def test_files_on_stdin_are_compared_with_the_given_commit_and_come_as_advice(self):
        self.write({"src/main/java/com/acme/New.java": LARGE, "src/main/java/com/acme/A2.java": "class A2 {}\n"})
        listed = "".join(f"src/main/java/com/acme/{name}.java\n" for name in ("New", "Old", "A2", "Gone"))
        lines = self.run_check("HEAD", "-", listed=listed).splitlines()
        self.assertEqual([line.split(":")[0] for line in lines],
                         ["File size", "  src/main/java/com/acme/New.java", "Numbered copy", "  src/main/java/com/acme/A2.java"])


SOURCES = {"A": "src/main/java/one/A.java", "B": "src/main/java/two/B.java", "A2": "src/main/java/two/A.java"}


class StopHookFixture:
    """A git repository with a Maven project in `folder` and a fake mvnw that logs its calls."""

    folder = ""
    message = None

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.project = self.root / self.folder if self.folder else self.root
        for relative in SOURCES.values():
            path = self.project / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"package {path.parent.name};\n\nclass {path.stem} {{}}\n")
        (self.project / "pom.xml").write_text("<project><plugin><artifactId>spotless-maven-plugin</artifactId></plugin></project>\n")
        mvnw = self.project / "mvnw"
        mvnw.write_text(FAKE_MVNW, newline="\n")
        mvnw.chmod(0o755)
        (self.root / "frontend").mkdir()
        (self.root / "frontend" / "app.js").write_text("1\n")
        (self.root / ".gitignore").write_text("mvnw.log\nfail-*\nreformat-*\nunformatted\ntarget/\n")
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "start")

    def hook(self, *args: str, active: bool = False, env: dict | None = None,
             cwd: Path | None = None, session: str = "s1") -> SimpleNamespace:
        """Runs the hook; it blocks with a block decision on stdout and exit 0, the form Claude Code and Codex share."""
        env = env or dict(os.environ, CLAUDE_PROJECT_DIR=str(self.root))
        # The fake mvnw, whatever Maven the machine running the tests has.
        env.setdefault("HARNESS_MAVEN", "./mvnw")
        folder = [self.folder] if self.folder else []
        payload = {"session_id": session, "stop_hook_active": active}
        if self.message is not None:
            payload["last_assistant_message"] = self.message
        result = subprocess.run([BASH, str(HOOKS / "verify-on-stop.sh"), *args, *folder], input=json.dumps(payload),
                                capture_output=True, text=True, env=env, cwd=cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout) if result.stdout.strip() else {}
        blocked = output.get("decision") == "block"
        return SimpleNamespace(blocked=blocked, reason=output.get("reason", ""), stdout=result.stdout)

    def start_session(self):
        self.assertEqual(self.hook("--session-start").blocked, False)

    def stop(self, active: bool = False, session: str = "s1") -> SimpleNamespace:
        return self.hook(active=active, session=session)

    def log(self) -> str:
        log = self.project / "mvnw.log"
        return log.read_text() if log.exists() else ""

    def checks_run(self) -> int:
        return self.log().count(" test ")

    def edit(self, key: str):
        path = self.project / SOURCES[key]
        path.write_text(path.read_text().replace("{}", "{ int x; }"))

    def error_in(self, key: str, message: str = "[NullAway] returning @Nullable") -> str:
        prefix = f"{self.folder}/" if self.folder else ""
        return f"[ERROR] /x/{prefix}{SOURCES[key]}:[3,9] {message}\n"

    def fail_with(self, text: str):
        (self.project / "fail-tests").write_text(text)

    def events(self) -> list[dict]:
        path = self.root / ".git/harness/events.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def results(self) -> list[str]:
        return [event["result"] for event in self.events()]


@unittest.skipUnless(BASH, "bash not found")
class StopHookTests(StopHookFixture, unittest.TestCase):

    def test_a_session_that_changes_no_code_is_not_checked(self):
        self.fail_with(self.error_in("B"))
        self.start_session()
        self.assertEqual(self.stop().blocked, False)
        self.assertEqual(self.checks_run(), 0)

    def test_without_a_recorded_session_start_the_first_stop_says_the_turn_was_not_checked(self):
        self.edit("A")
        result = self.stop()
        self.assertEqual(result.blocked, False)
        self.assertIn("this turn's changes were not checked", json.loads(result.stdout)["systemMessage"])
        self.assertEqual(self.checks_run(), 0)
        self.assertEqual(self.results(), ["no-baseline"])
        self.edit("B")
        self.stop()
        self.assertEqual(self.checks_run(), 1)

    def test_a_session_in_use_outlives_sessions_that_started_after_it(self):
        self.start_session()
        for n in range(19):
            self.hook("--session-start", session=f"older{n}")
        stamps = self.root / ".git/harness"
        os.utime(stamps / "session-s1", (1000, 1000))
        for n in range(19):
            os.utime(stamps / f"session-older{n}", (2000 + n, 2000 + n))
        self.stop()
        for n in range(5):
            self.hook("--session-start", session=f"newer{n}")
        self.assertTrue((stamps / "session-s1").exists(), "a session still in use was pruned")
        self.assertEqual(len(list(stamps.glob("session-*"))), 20)

    def test_committed_changes_are_checked_and_a_pass_is_remembered(self):
        self.start_session()
        self.edit("A")
        git(self.root, "commit", "-qam", "change")
        self.assertEqual(self.stop().blocked, False)
        self.assertEqual(self.checks_run(), 1, "a committed change was not checked")
        self.assertEqual(self.stop().blocked, False)
        self.assertEqual(self.checks_run(), 1, "code that passed was checked again")

    def test_blocks_on_errors_in_files_changed_in_this_session(self):
        self.start_session()
        self.edit("A")
        self.fail_with(self.error_in("A") + self.error_in("B", "[NullAway] already broken"))
        result = self.stop()
        self.assertEqual(result.blocked, True)
        self.assertIn("one/A.java:[3,9]", result.reason)
        self.assertNotIn("already broken", result.reason)
        self.assertEqual(self.stop(active=True).blocked, False, "a second block on the same code would loop")

    def test_blocks_on_archunit_violations_in_classes_changed_in_this_session(self):
        self.start_session()
        self.edit("A")
        self.fail_with("Rule 'no classes should access standard streams' was violated (1 times):\n"
                       "Method <one.A.print()> gets field <java.lang.System.out> in (A.java:3)\n"
                       "[ERROR]   CodeRulesTests.codeLogsInsteadOfPrinting:123 Architecture Violation - Rule "
                       "'no classes should access standard streams' was violated (1 times):\n")
        result = self.stop()
        self.assertEqual(result.blocked, True)
        self.assertIn("Method <one.A.print()>", result.reason)
        self.assertNotIn("codeLogsInsteadOfPrinting:123", result.reason, "Surefire's summary repeats the violation")

    def advice(self, **rules: str):
        reports = self.project / "target/harness-warnings"
        shutil.rmtree(reports, ignore_errors=True)
        reports.mkdir(parents=True)
        for rule, lines in rules.items():
            (reports / f"CodeRulesTests.{rule}.txt").write_text(f"CodeRulesTests.{rule}: 9 to decide on. Fix them\n{lines}")

    def test_gives_the_agent_advice_on_changed_files_once(self):
        self.start_session()
        self.edit("A")
        self.advice(a='  Method <one.A.print()> prints "x\\q" in (A.java:3)\n  Method <two.B.print()> prints\n',
                    b="  Method <two.B.c()> waits\n")
        (self.project / "target/harness-warnings/CodeRulesTests.c.txt").write_text(
            "CodeRulesTests.c: 3 accepted: <one.A> is a legacy class\n")
        result = self.stop()
        self.assertTrue(result.blocked, "the only feedback both agents read")
        self.assertIn("advice on code you changed, not a failure", result.reason)
        self.assertIn('CodeRulesTests.a: 9 to decide on. Fix them\n  Method <one.A.print()> prints "x\\q"', result.reason)
        for other in ("two.B", "CodeRulesTests.b", "CodeRulesTests.c"):
            self.assertNotIn(other, result.reason)
        self.assertEqual(["passed", "advised"], self.results()[-2:])
        self.edit("B")
        self.advice(a='  Method <one.A.print()> prints "x\\q" in (A.java:7)\n  Method <one.A.read()> reads\n')
        reason = self.stop().reason
        self.assertIn("one.A.read", reason)
        self.assertNotIn("one.A.print", reason, "told before, and only its line moved")
        self.edit("A2")
        self.advice(a='  Method <one.A.print()> prints "x\\q" in (A.java:9)\n')
        self.assertEqual("", self.stop().stdout, "nothing new, nothing to say")
        self.assertEqual(3, self.checks_run())

    def test_asks_once_more_for_advice_the_agent_left_unanswered(self):
        for message, edited, asked in (("Two notes.\nA keeps print: the console is this tool's output, A.java:3", False, False),
                                       ("Kept BA.print and A2.", False, True), ("Done.", True, True), (None, False, False)):
            with self.subTest(message):
                self.setUp()
                # Only the message counts, not a name elsewhere in the hook's input.
                self.hook("--session-start", session="A")
                self.edit("A")
                self.advice(a="  Method <one.A.print()> prints in (A.java:3)\n")
                self.assertIn("one.A.print", self.stop(session="A").reason)
                if edited:
                    self.edit("B")
                self.message = message
                self.assertEqual(asked, "one.A.print" in self.stop(session="A").reason)
                self.message = "Still nothing."
                self.assertEqual("", self.stop(session="A").stdout, "asked once, not for ever")

    def test_sends_the_agent_back_for_advice_three_times_a_turn_at_most(self):
        self.start_session()
        self.edit("A")
        self.advice(a="".join(f"  Method <one.A.m{number}()> prints\n" for number in range(100)))
        self.assertEqual([20, 20, 20, 0], [self.stop(active=turn > 0).reason.count("one.A.m") for turn in range(4)])
        self.assertEqual(20, self.stop().reason.count("one.A.m"), "the rest follows on the user's next message")

    def test_does_not_ask_again_for_advice_the_agent_followed(self):
        self.start_session()
        self.edit("A")
        self.advice(a="  Method <one.A.print()> prints in (A.java:3)\n")
        self.stop()
        self.edit("B")
        self.advice(a="  Method <one.A.read()> reads in (A.java:3)\n")
        self.message = "Done."
        reason = self.stop().reason
        self.assertIn("one.A.read", reason)
        self.assertNotIn("one.A.print", reason)

    def test_gives_advice_to_a_second_session_on_code_that_already_passed(self):
        for session in ("s1", "s2"):
            self.hook("--session-start", session=session)
        self.edit("A")
        self.advice(a="  Method <one.A.print()> prints in (A.java:3)\n")
        for session in ("s1", "s2"):
            self.assertIn("one.A.print", self.stop(session=session).reason)
        self.assertEqual(1, self.checks_run())
        (self.root / ".git/harness/warnings").unlink()
        self.stop(session="s2")
        self.assertEqual(2, self.checks_run(), "a pass from before the hook kept its warnings")

    def test_gives_long_advice_in_parts_and_each_place_of_a_repeated_finding(self):
        self.start_session()
        self.edit("A")
        self.advice(a="".join(f"  Method <one.A.print()> prints in (A.java:{line})\n" for line in range(1, 26)))
        self.assertEqual([20, 5, 0], [self.stop().reason.count("one.A.print") for _ in range(3)])
        self.assertEqual(1, self.checks_run())

    def test_asks_for_the_class_a_finding_is_in_not_one_it_starts_with_or_mentions(self):
        self.start_session()
        self.edit("A")
        (self.project / "src/main/java/one/AB.java").write_text("package one;\n\nclass AB {}\n")
        self.advice(a="  Method <one.AB.print(one.A)> prints in (AB.java:3)\n")
        self.stop()
        self.message = "AB is the console tool."
        self.assertEqual("", self.stop().stdout)

    def test_a_warning_about_a_changed_file_does_not_block_when_something_else_fails(self):
        self.start_session()
        build = self.project / "pom.xml"
        build.write_text(build.read_text() + "\n")
        # mvnd can put a prefix before a test's output.
        self.fail_with("[INFO] [stdout] [WARNING] harness:   pom.xml: the tests run on h2\n" + self.error_in("B", "already broken"))
        result = self.stop()
        self.assertEqual(result.blocked, False, result.reason)
        self.assertIn("this session changed pom.xml", json.loads(result.stdout)["systemMessage"])

    def test_does_not_block_on_errors_only_in_code_the_session_did_not_change(self):
        self.start_session()
        self.edit("A")
        self.fail_with(self.error_in("B", "[NullAway] already broken"))
        result = self.stop()
        self.assertEqual(result.blocked, False)
        self.assertIn("could not be fully verified", json.loads(result.stdout)["systemMessage"])

    def test_a_file_with_the_same_name_in_another_package_is_not_the_sessions(self):
        self.start_session()
        self.edit("A")
        self.fail_with(self.error_in("A2", "[NullAway] already broken")
                       + "Method <two.A.print()> gets field <java.lang.System.out> in (A.java:3)\n")
        self.assertEqual(self.stop().blocked, False)

    def test_a_pom_change_does_not_make_every_failure_the_sessions(self):
        self.start_session()
        (self.project / "pom.xml").write_text("<project><!-- note --></project>\n")
        self.fail_with(self.error_in("B", "[NullAway] already broken"))
        result = self.stop()
        self.assertEqual(result.blocked, False)
        self.assertIn("pom.xml", json.loads(result.stdout)["systemMessage"])

    def test_a_build_setup_failure_after_a_pom_change_is_the_sessions(self):
        self.start_session()
        (self.project / "pom.xml").write_text("<project><!-- flyway in test scope --></project>\n")
        self.fail_with("[ERROR]   BuildSetupTests.bootDependenciesAreNotTestOnly:44\n"
                       "Expecting empty but was: [\"pom.xml: spring-boot-starter-flyway is on the test classpath "
                       "only, so the tests pass with it and the application runs without it\"]\n")
        result = self.stop()
        self.assertEqual(result.blocked, True)
        self.assertIn("spring-boot-starter-flyway is on the test classpath only", result.reason)
        self.assertEqual(self.events()[-1]["gates"], "build-setup")

    def fake_maven_on_path(self, name: str) -> dict:
        tools = self.root / "tools"
        tools.mkdir(exist_ok=True)
        maven = tools / name
        maven.write_text(FAKE_MVNW.replace('echo "$*" >> mvnw.log', f'echo "{name} $*" >> mvnw.log'), newline="\n")
        maven.chmod(0o755)
        return dict(os.environ, CLAUDE_PROJECT_DIR=str(self.root), PATH=f"{tools}{os.pathsep}{os.environ['PATH']}")

    def test_runs_maven_through_the_daemon_when_mvnd_is_on_the_path(self):
        env = self.fake_maven_on_path("mvnd")
        env["HARNESS_MAVEN"] = ""
        self.assertEqual(self.hook("--session-start", env=env).blocked, False)
        self.edit("A")
        self.assertEqual(self.hook(env=env).blocked, False)
        calls = self.log().splitlines()
        self.assertEqual([call.split()[0] for call in calls], ["mvnd", "mvnd"], calls)
        self.assertIn(" test ", calls[-1])

    def test_rules_that_read_the_tests_wait_while_only_production_code_changed(self):
        test = self.project / "src/test/java/one/ATests.java"
        for change, waits in ((lambda: self.edit("A"), True),
                              (lambda: (test.parent.mkdir(parents=True), test.write_text("class ATests {}\n")), False)):
            self.start_session()
            change()
            self.assertEqual(self.stop().blocked, False)
            self.assertEqual("-Dharness.productionOnly=true" in self.log().splitlines()[-1], waits)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "tests")
        self.assertEqual(self.hook("--session-start", session="s2").blocked, False)
        pom = self.project / "pom.xml"
        pom.write_text(pom.read_text() + "\n")
        self.assertEqual(self.hook(session="s2").blocked, False)
        self.assertNotIn("productionOnly", self.log().splitlines()[-1], "the build file changed")

    def test_a_pass_without_the_rules_on_tests_does_not_count_for_a_session_that_changed_a_test(self):
        self.start_session()
        test = self.project / "src/test/java/one/ATests.java"
        test.parent.mkdir(parents=True)
        test.write_text("class ATests {}\n")
        self.assertEqual(self.hook("--session-start", session="s2").blocked, False)
        self.edit("A")
        for session, runs in (("s2", 1), ("s2", 1), ("s1", 2), ("s2", 2)):
            self.assertEqual(self.hook(session=session).blocked, False)
            self.assertEqual(self.checks_run(), runs, session)

    def test_leaves_out_the_front_end(self):
        self.start_session()
        self.edit("A")
        self.assertEqual(self.stop().blocked, False)
        self.assertLessEqual({"-Dskip.npm", "-Dskip.installnodenpm"}, set(self.log().splitlines()[-1].split()))

    def test_the_rule_jvm_starts_fast_and_keeps_the_developers_options(self):
        env = self.fake_maven_on_path("maven-of-choice")
        maven = self.root / "tools" / "maven-of-choice"
        maven.write_text('#!/usr/bin/env bash\necho "$1 $2 $3 $JDK_JAVA_OPTIONS" >> mvnw.log\n', newline="\n")
        env.update(HARNESS_MAVEN=str(maven), JDK_JAVA_OPTIONS="-Dours=1")
        self.assertEqual(self.hook("--session-start", env=env).blocked, False)
        self.edit("A")
        self.assertEqual(self.hook(env=env).blocked, False)
        self.assertEqual("-q -B test -Dours=1 -XX:TieredStopAtLevel=1", self.log().splitlines()[-1])
        daemon = self.root / "tools" / "mvnd"
        daemon.write_text(maven.read_text(), newline="\n")
        daemon.chmod(0o755)
        self.edit("B")
        self.assertEqual(self.hook(env=dict(env, HARNESS_MAVEN=str(daemon))).blocked, False)
        self.assertEqual("-q -B test -Dours=1", self.log().splitlines()[-1], "a daemon would keep it")

    def test_harness_maven_names_the_maven_to_run(self):
        env = self.fake_maven_on_path("mvnd")
        self.fake_maven_on_path("maven-of-choice")
        env["HARNESS_MAVEN"] = str(self.root / "tools" / "maven-of-choice")
        self.assertEqual(self.hook("--session-start", env=env).blocked, False)
        self.edit("A")
        self.assertEqual(self.hook(env=env).blocked, False)
        self.assertEqual({call.split()[0] for call in self.log().splitlines()}, {"maven-of-choice"})

    def test_a_build_that_cannot_start_says_why_and_does_not_block(self):
        no_jvm = "Unrecognized option: --add-exports\nError: Could not create the Java Virtual Machine.\n"
        old_jdk = "[ERROR] Fatal error compiling: error: release version 25 not supported -> [Help 1]\n"
        for step, broken in (("fail-format", no_jvm), ("fail-tests", no_jvm), ("fail-tests", old_jdk)):
            self.start_session()
            self.edit("A")
            (self.project / step).write_text(broken)
            result = self.stop()
            (self.project / step).unlink()
            self.assertEqual(result.blocked, False, step)
            message = json.loads(result.stdout)["systemMessage"]
            self.assertIn("could not run", message)
            self.assertIn(broken.splitlines()[0].removesuffix(" -> [Help 1]"), message)
            self.assertNotIn("already fails", message)
            self.assertEqual((self.events()[-1]["result"], self.events()[-1]["gates"]), ("unverified", "environment"))
            git(self.root, "checkout", "--", ".")

    def test_a_failing_test_with_no_known_error_line_is_not_a_broken_environment(self):
        self.start_session()
        self.edit("A")
        (self.project / "fail-tests").write_text("There were failing tests. See the report at: x.html\n")
        message = json.loads(self.stop().stdout).get("systemMessage", "")
        self.assertNotIn("could not run", message)

    def test_runs_on_the_jdk_mise_pins_for_the_project(self):
        env = self.fake_maven_on_path("maven-of-choice")
        maven = self.root / "tools" / "maven-of-choice"
        maven.write_text('#!/usr/bin/env bash\necho "JAVA_HOME=$JAVA_HOME" >> mvnw.log\n', newline="\n")
        mise = self.root / "tools" / "mise"
        mise.write_text('#!/usr/bin/env bash\n[ "$*" = "where java" ] && echo /jdks/pinned\n', newline="\n")
        mise.chmod(0o755)
        env["HARNESS_MAVEN"] = str(maven)
        env["JAVA_HOME"] = "/jdks/default"
        for pinned, changed, expected in ((False, "A", "/jdks/default"), (True, "B", "/jdks/pinned")):
            if pinned:
                (self.root / "mise.toml").write_text('[tools]\njava = "temurin-25"\n')
            self.hook("--session-start", env=env)
            self.edit(changed)
            self.hook(env=env)
            self.assertIn(expected, self.log().splitlines()[-1])
            git(self.root, "checkout", "--", "src")

    def test_formats_only_the_files_the_session_changed(self):
        self.start_session()
        self.edit("A")
        self.stop()
        spotless = next(line for line in self.log().splitlines() if "spotless:apply" in line)
        self.assertIn(r"-DspotlessFiles=.*src[\\/]main[\\/]java[\\/]one[\\/]A\.java", spotless)
        self.assertNotIn("two", spotless)

    def test_on_formatter_maven_plugin_the_sessions_files_are_checked_not_formatted(self):
        (self.project / "pom.xml").write_text(
            "<project><build><plugins><plugin><artifactId>formatter-maven-plugin</artifactId></plugin>"
            "</plugins></build></project>\n")
        self.start_session()
        self.edit("A")
        (self.project / "unformatted").write_text(SOURCES["A"])
        result = self.stop()
        self.assertEqual(result.blocked, True)
        self.assertIn("Run ./mvnw formatter:format", result.reason)
        self.assertIn(SOURCES["A"], result.reason)
        self.assertNotIn("spotless", self.log())

    def test_a_project_without_a_formatter_isnt_formatted(self):
        (self.project / "pom.xml").write_text("<project></project>\n")
        self.start_session()
        self.edit("A")
        self.assertEqual(self.stop().blocked, False)
        self.assertNotIn("spotless", self.log())

    def test_on_spring_java_format_the_sessions_files_are_checked_not_formatted(self):
        (self.project / "pom.xml").write_text(
            "<project><build><plugins><plugin><artifactId>spring-javaformat-maven-plugin</artifactId></plugin>"
            "</plugins></build></project>\n")
        self.start_session()
        self.edit("A")
        (self.project / "unformatted").write_text(SOURCES["A"] + "\n")
        result = self.stop()
        self.assertEqual(result.blocked, True)
        self.assertIn("Run ./mvnw spring-javaformat:apply", result.reason)
        self.assertIn(SOURCES["A"], result.reason)
        self.assertNotIn("spotless", self.log())

        (self.project / "unformatted").write_text(SOURCES["B"] + "\n")
        self.assertEqual(self.stop().blocked, False, "a file the session didn't change blocked the turn")

    def test_a_file_reformatted_by_the_check_is_not_the_sessions(self):
        self.start_session()
        self.edit("A")
        (self.project / "reformat-two").write_text("")
        self.fail_with(self.error_in("B", "[NullAway] already broken"))
        self.assertEqual(self.stop().blocked, False)

    def test_formatting_failure_blocks_and_is_not_recorded_as_passed(self):
        self.start_session()
        (self.project / "fail-format").write_text("")
        self.edit("A")
        result = self.stop()
        self.assertEqual(result.blocked, True)
        self.assertIn("spotless failed", result.reason)

        (self.project / "fail-format").unlink()
        runs = self.checks_run()
        self.assertEqual(self.stop().blocked, False)
        self.assertEqual(self.checks_run(), runs + 1, "the failed run was cached as a pass")

    def test_each_stop_is_recorded_with_its_result(self):
        self.start_session()
        self.stop()
        self.edit("A")
        self.stop()
        self.stop()
        self.assertEqual(self.results(), ["started", "no-change", "passed", "already-passed"])
        passed = self.events()[2]
        self.assertEqual((passed["hook"], passed["session"], passed["files"]), ("stop", "s1", 1))
        self.assertIsInstance(passed["seconds"], int)

    def test_a_block_records_the_gate_and_no_paths(self):
        self.start_session()
        self.edit("A")
        self.fail_with(self.error_in("A"))
        self.stop()
        self.stop(active=True)
        blocked, gave_up = self.events()[-2:]
        self.assertEqual((blocked["result"], blocked["gates"]), ("blocked", "nullaway"))
        self.assertEqual(gave_up["result"], "gave-up")
        log = (self.root / ".git/harness/events.jsonl").read_text()
        self.assertNotIn("A.java", log)
        self.assertNotIn("one/", log)

    def test_rule_and_format_blocks_and_unverified_turns_name_their_gate(self):
        self.start_session()
        self.edit("A")
        self.fail_with("Method <one.A.print()> gets field <java.lang.System.out> in (A.java:3)\n")
        self.stop()
        self.assertEqual(self.events()[-1]["gates"], "rules")

        self.fail_with(self.error_in("B", "[NullAway] already broken"))
        self.stop()
        self.assertEqual((self.events()[-1]["result"], self.events()[-1]["gates"]), ("unverified", "nullaway"))

        (self.project / "fail-format").write_text("")
        self.edit("B")
        self.stop()
        self.assertEqual((self.events()[-1]["result"], self.events()[-1]["gates"]), ("blocked", "format"))

    def test_the_event_log_is_capped(self):
        path = self.root / ".git/harness/events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        line = '{"ts":"2026-01-01T00:00:00Z","hook":"stop","session":"old","result":"no-change","gates":"","seconds":0,"files":0}\n'
        path.write_text(line * 2500)
        self.start_session()
        self.assertEqual(len(path.read_text().splitlines()), 2000)
        self.assertEqual(self.results()[-1], "started")


@unittest.skipUnless(BASH, "bash not found")
class StopHookInSubfolderTests(StopHookFixture, unittest.TestCase):

    folder = "backend"

    def test_checks_only_changes_to_the_maven_project(self):
        self.start_session()
        (self.root / "frontend" / "app.js").write_text("2\n")
        git(self.root, "commit", "-qam", "frontend")
        self.stop()
        self.assertEqual(self.checks_run(), 0, "a frontend change ran the backend checks")

        self.edit("A")
        git(self.root, "commit", "-qam", "backend")
        self.stop()
        self.assertEqual(self.checks_run(), 1, "a committed backend change was not checked")

    def test_blocks_on_errors_in_changed_files_inside_the_subfolder(self):
        self.start_session()
        self.edit("A")
        self.fail_with(self.error_in("A"))
        self.assertEqual(self.stop().blocked, True)

    def size_check(self, *old: str):
        """Installs the file-size check, with these sources already over its limit."""
        (self.root / ".github/harness").mkdir(parents=True)
        shutil.copy(SIZE_CHECK, self.root / ".github/harness")
        for source in old:
            self.write_source(source, LARGE)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "size check")

    def write_source(self, source: str, text: str):
        (self.project / source).parent.mkdir(parents=True, exist_ok=True)
        (self.project / source).write_text(text, newline="\n")

    def test_a_large_file_is_advice_after_the_gates_pass_and_settles_with_an_answer(self):
        kotlin = "src/main/kotlin/one/Old.kt"
        self.size_check(kotlin)
        self.start_session()
        self.write_source(SOURCES["A"], LARGE)
        self.write_source(kotlin, LARGE * 2)
        result = self.stop()
        self.assertEqual(result.blocked, True)
        self.assertIn("This is advice", result.reason)
        self.assertIn(f"{SOURCES['A']}: This change takes the file over the limit", result.reason)
        self.assertIn(f"{kotlin}: This file was over the limit already and grew", result.reason)
        self.assertEqual(self.results()[-2:], ["passed", "advised"])
        self.message = "A and Old stay whole: the new lines belong to what is there."
        self.write_source(kotlin, LARGE * 2 + "// more\n")
        self.assertEqual(self.stop().blocked, False, "the same advice came back because the file changed size")

    def test_a_pass_of_another_session_does_not_hide_a_large_file(self):
        self.size_check()
        self.start_session()
        self.write_source(SOURCES["A"], LARGE)
        self.assertEqual(self.hook("--session-start", session="s2").blocked, False)
        self.edit("B")
        self.assertEqual(self.stop(session="s2").blocked, False)
        result = self.stop()
        self.assertEqual(self.results()[-2:], ["already-passed", "advised"])
        self.assertIn("A.java: This change takes the file over the limit", result.reason)

    def test_a_file_the_session_committed_is_still_new_to_the_size_check(self):
        self.size_check()
        self.start_session()
        self.write_source("src/main/java/one/A2.java", "package one;\n\nclass A2 {}\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "helper")
        self.assertIn("src/main/java/one/A2.java: This is a new numbered copy", self.stop().reason)

    def test_without_a_project_variable_a_session_started_in_the_subfolder_is_checked(self):
        env = {key: value for key, value in os.environ.items() if key != "CLAUDE_PROJECT_DIR"}
        self.assertEqual(self.hook("--session-start", env=env, cwd=self.project / "src").blocked, False)
        self.edit("A")
        self.fail_with(self.error_in("A"))
        self.assertEqual(self.hook(env=env, cwd=self.project / "src").blocked, True)


FAKE_GRADLEW = """#!/usr/bin/env bash
echo "$*" >> mvnw.log
case "$*" in
  *spotlessApply*) [ -f fail-format ] && { echo "spotless failed"; exit 1; } ;;
  *checkFormat*)
    [ -f unformatted ] && { echo "Formatting violations found in the following files:"; sed 's|^| * /x/|' unformatted; exit 1; } ;;
  *harnessCheck*) [ -f fail-tests ] && { cat fail-tests; exit 1; } ;;
esac
exit 0
"""


@unittest.skipUnless(BASH, "bash not found")
class GradleStopHookTests(StopHookFixture, unittest.TestCase):
    """The same hook on a Gradle build: gradle/harness.gradle's tasks, and Gradle's way of printing failures."""

    def setUp(self):
        super().setUp()
        (self.project / "pom.xml").unlink()
        (self.project / "mvnw").unlink()
        (self.project / "build.gradle").write_text("plugins { id 'java' }\n")
        (self.project / "gradle").mkdir()
        (self.project / "gradle/harness.gradle").write_text("spotless {\n    java {}\n}\n")
        gradlew = self.project / "gradlew"
        gradlew.write_text(FAKE_GRADLEW, newline="\n")
        gradlew.chmod(0o755)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "gradle")

    def checks_run(self) -> int:
        return self.log().count("harnessCheck")

    def error_in(self, key: str, message: str = "[NullAway] returning @Nullable") -> str:
        prefix = f"{self.folder}/" if self.folder else ""
        return f"/x/{prefix}{SOURCES[key]}:3: error: {message}\n"

    def test_formats_the_sessions_files_by_path_then_runs_the_fast_gates(self):
        self.start_session()
        self.edit("A")
        self.assertEqual(self.stop().blocked, False)
        calls = self.log().splitlines()
        self.assertEqual(calls, [f"-q spotlessApply -PharnessFiles={SOURCES['A']}",
                                 "-q harnessCheck -Pharness.productionOnly=true"])

    def test_blocks_on_compiler_errors_in_files_changed_in_this_session(self):
        self.start_session()
        self.edit("A")
        self.fail_with(self.error_in("A") + self.error_in("B", "[NullAway] already broken")
                       + "\n* What went wrong:\nExecution failed for task ':compileJava'.\n"
                       + "  " + self.error_in("A"))
        result = self.stop()
        self.assertEqual(result.blocked, True)
        self.assertEqual(result.reason.count("one/A.java:3: error: [NullAway]"), 1, result.reason)
        self.assertNotIn("already broken", result.reason)
        self.assertEqual(self.events()[-1]["gates"], "nullaway")

    def test_blocks_on_indented_archunit_violations_in_classes_changed_in_this_session(self):
        self.start_session()
        self.edit("A")
        self.fail_with("CodeRulesTests > codeLogsInsteadOfPrinting() FAILED\n"
                       "    java.lang.AssertionError: Architecture Violation [Priority: MEDIUM] - Rule 'no classes "
                       "should access standard streams' was violated (1 times):\n"
                       "    Method <one.A.print()> gets field <java.lang.System.out> in (A.java:3)\n")
        result = self.stop()
        self.assertEqual(result.blocked, True)
        self.assertIn("Method <one.A.print()>", result.reason)

    def test_a_build_setup_failure_after_a_build_file_change_is_the_sessions(self):
        self.start_session()
        (self.project / "build.gradle").write_text("plugins { id 'java' }\n// flyway in test scope\n")
        self.fail_with("BuildSetupTests > bootDependenciesAreNotTestOnly() FAILED\n"
                       "    Expecting empty but was: [\"build.gradle: spring-boot-starter-flyway is on the test "
                       "classpath only, so the tests pass with it and the application runs without it\"]\n")
        result = self.stop()
        self.assertEqual(result.blocked, True)
        self.assertIn("spring-boot-starter-flyway is on the test classpath only", result.reason)
        self.assertEqual(self.events()[-1]["gates"], "build-setup")

    def test_mentions_the_warnings_of_the_task_it_runs(self):
        self.start_session()
        self.edit("A")
        left_by_maven = self.project / "target/harness-warnings"
        left_by_maven.mkdir(parents=True)
        (left_by_maven / "CodeRulesTests.a.txt").write_text("CodeRulesTests.a: old\n  Method <one.A.print()> prints\n")
        for task in ("harnessCheck", "test"):
            reports = self.project / "build/harness-warnings" / task
            reports.mkdir(parents=True)
            (reports / "CodeRulesTests.a.txt").write_text(f"CodeRulesTests.a: {task}\n  Method <one.A.print()> prints\n")
        message = self.stop().reason
        self.assertEqual(1, message.count("one.A.print"), "the other task's report can be older")
        self.assertIn("harnessCheck", message)

    def test_failures_elsewhere_name_the_gradle_build(self):
        self.start_session()
        (self.project / "build.gradle").write_text("plugins { id 'java'; id 'jacoco' }\n")
        self.fail_with(self.error_in("B", "[NullAway] already broken"))
        message = json.loads(self.stop().stdout)["systemMessage"]
        self.assertIn("changed build.gradle", message)
        self.assertIn("./gradlew build", message)

    def test_a_project_without_a_formatter_isnt_formatted(self):
        (self.project / "gradle/harness.gradle").write_text("// The harness adds no formatter here.\n")
        self.start_session()
        self.edit("A")
        self.assertEqual(self.stop().blocked, False)
        self.assertNotIn("ormat", self.log())

    def test_on_spring_java_format_the_sessions_files_are_checked_not_formatted(self):
        # Applied through a catalog alias: the harness's script, which leaves Spotless out, says which formatter.
        (self.project / "build.gradle").write_text("plugins { alias(libs.plugins.spring.javaformat) }\n")
        (self.project / "gradle/harness.gradle").write_text("apply plugin: net.ltgt.gradle.errorprone.ErrorPronePlugin\n")
        self.start_session()
        self.edit("A")
        (self.project / "unformatted").write_text(SOURCES["A"] + "\n")
        result = self.stop()
        self.assertEqual(result.blocked, True)
        self.assertIn("Run ./gradlew format", result.reason)
        self.assertNotIn("spotless", self.log())


if __name__ == "__main__":
    unittest.main()
