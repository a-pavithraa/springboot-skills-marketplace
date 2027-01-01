"""The docs name every gate, hook, project skill and script test the repository ships.

A new one that no doc names is invisible to the user and to the next agent, so each must appear where a reader
looks for it: in a skill's SKILL.md or a reference it links. Whether the prose around the name is right stays a review job.
"""

import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HARNESS = ROOT / "plugins/springboot-architecture/skills/spring-boot-team-harness"


def text(path: Path) -> str:
    """A doc and, for a skill's SKILL.md, the references it links: a short entry point may leave details to them."""
    content = path.read_text(encoding="utf-8")
    if path.name == "SKILL.md":
        content += "".join(reference.read_text(encoding="utf-8")
                           for reference in sorted((path.parent / "references").glob("*.md"))
                           if f"references/{reference.name}" in content)
    return content


class DocsNameWhatShipsTests(unittest.TestCase):

    def assert_named(self, names: list[str], doc: Path, aliases: dict[str, str] | None = None):
        content = text(doc)
        missing = [n for n in names if n not in content and (aliases or {}).get(n, n) not in content]
        self.assertEqual(missing, [], f"{doc.relative_to(ROOT)} doesn't name these")

    def test_a_reference_counts_only_when_the_skill_links_it(self):
        skill = Path(self._tmp.name) / "SKILL.md"
        (skill.parent / "references").mkdir()
        (skill.parent / "references" / "linked.md").write_text("LinkedGate\n", encoding="utf-8")
        (skill.parent / "references" / "orphan.md").write_text("OrphanGate\n", encoding="utf-8")
        skill.write_text("See `references/linked.md`.\n", encoding="utf-8")
        self.assertIn("LinkedGate", text(skill))
        self.assertNotIn("OrphanGate", text(skill))

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def test_every_skill_reference_is_linked_from_its_skill(self):
        for skill in sorted((ROOT / "plugins").glob("*/skills/*/SKILL.md")):
            content = skill.read_text(encoding="utf-8")
            unlinked = [reference.name for reference in sorted((skill.parent / "references").glob("*.md"))
                        if reference.name not in content]
            with self.subTest(skill=skill.parent.name):
                self.assertEqual(unlinked, [], f"{skill.relative_to(ROOT)} links none of these")

    def test_every_skill_description_fits_tessls_limit(self):
        for skill in sorted((ROOT / "plugins").glob("*/skills/*/SKILL.md")):
            description = re.search(r"^description: (.+)$", skill.read_text(encoding="utf-8"), re.M)[1].strip("\"'")
            with self.subTest(skill=skill.parent.name):
                self.assertLessEqual(len(description), 1024, "tessl plugin lint refuses it, so nothing is published")

    def test_every_gate_is_named_in_the_skill_and_the_projects_gates_skill(self):
        # A rule test's support class holds how its rules check, not a gate of its own.
        gates = sorted(p.stem for p in (HARNESS / "assets/tests").glob("*.java")
                       if not (p.stem.endswith("Support") and (p.parent / f"{p.stem[:-7]}Tests.java").exists()))
        self.assert_named(gates, HARNESS / "SKILL.md")
        self.assert_named(gates, HARNESS / "assets/project-skills/harness-gates/SKILL.template.md")

    def test_no_skill_folder_holds_another_skill(self):
        """Codex lists every SKILL.md under a skills folder, however deep. The harness's templates for a project's
        skills showed up as skills of their own, a second time in a project that had them installed."""
        nested = [p.relative_to(ROOT).as_posix() for p in (ROOT / "plugins").glob("*/skills/*/*/**/SKILL.md")]
        self.assertEqual(nested, [])

    def test_every_hook_is_named_in_the_skill(self):
        hooks = sorted(p.name for p in (HARNESS / "assets/project/.claude/hooks").iterdir() if p.is_file())
        self.assert_named(hooks, HARNESS / "SKILL.md")

    def test_every_project_skill_is_named_in_the_readme_and_the_skill(self):
        skills = sorted(f"`{p.name}`" for p in (HARNESS / "assets/project-skills").iterdir() if p.is_dir())
        self.assert_named(skills, ROOT / "README.md")
        self.assert_named(skills, HARNESS / "SKILL.md")

    def test_every_script_test_is_described_in_the_tests_readme(self):
        tests = sorted(p.name for p in (ROOT / "tests/scripts").glob("test_*.py"))
        self.assert_named(tests, ROOT / "tests/README.md")


if __name__ == "__main__":
    unittest.main()
