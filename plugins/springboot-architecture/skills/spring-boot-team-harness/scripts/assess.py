#!/usr/bin/env python3
"""Show what the harness would find in a project, without changing the project.

Usage:
    python3 assess.py <project-dir> [--out <dir>] [--days 90] [--no-build]
    python3 assess.py <project-dir> --check <item,...> --against <report.json>

It checks out the project's last commit in a temporary git worktree, applies the harness there and runs baseline.py,
which records what fails today: the classes NullAway rejects, the ArchUnit rule violations and the module-boundary
violations, including those a record in the commit already tolerates. A class already marked @NullUnmarked isn't
reported. Those are the gate findings, and also what adopting the harness would freeze on day one. Uncommitted
changes are not assessed. Then it scans the project's own files for signals no gate checks: comment density,
commented-out code, comments that state a constraint or a workaround, suppressions, how many Spring test contexts
the tests start, and how often each module changed in the last --days days.

It writes report.json and report.html to --out (default: a new folder in the system temp directory) and prints both
paths. --no-build skips the worktree and the build, for a quick look at the signals alone.

The report groups the findings into work items, one per rule and module, to hand to an agent with the fix-audit
project skill. --check W-1,W-2 --against <earlier report.json> confirms them on the last commit: it exits 1 unless
each item has no findings left, no new finding appeared under its rule or in its module, and the module kept all its
test methods.
"""

import argparse
import hashlib
import html
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
MODULITH_STORE = "src/test/resources/modulith_store"
ARCHUNIT_STORE = "src/test/resources/archunit_store"
RULE_TESTS = ("CodeRulesTests", "DesignRulesTests", "UnusedCodeTests")
TEST_AREAS = {"testsUseJUnit5", "testsAreNotDisabled", "testsWaitForWhatTheyNeed", "unitTestsRunTheirOwnModulesServices"}
AREA_OF_RULE = {"timeComesFromAClock": "determinism", "threadsComeFromTheExecutor": "determinism",
                "entryPointsAreNotTimedByHand": "observability", "openTelemetryComesFromBoot": "observability",
                "codeLogsInsteadOfPrinting": "observability", "exceptionsGoToTheLogger": "observability"}
AREA_OF_CLASS = {"CodeRulesTests": "correctness", "DesignRulesTests": "design", "UnusedCodeTests": "design"}
AREAS = ("modules", "design", "correctness", "null-safety", "tests", "determinism", "observability", "comments")
SPRING_TESTS = re.compile(r"^@(SpringBootTest|WebMvcTest|WebFluxTest|DataJpaTest|DataJdbcTest|JdbcTest|JsonTest|"
                          r"RestClientTest|GraphQlTest|ApplicationModuleTest)\b", re.M)
CONTEXT_SHAPERS = re.compile(r"^\s*@(SpringBootTest|WebMvcTest|WebFluxTest|DataJpaTest|DataJdbcTest|JdbcTest|JsonTest|"
                             r"RestClientTest|GraphQlTest|ApplicationModuleTest|ActiveProfiles|TestPropertySource|Import|"
                             r"ContextConfiguration|AutoConfigureMockMvc|Testcontainers)\b.*$|"
                             r"^\s*@(MockitoBean|MockitoSpyBean)\b[^\n]*\n\s*(?:private\s+|final\s+)*([\w.<>]+)", re.M)
CONSTRAINT = re.compile(r"do not (remove|change|delete|touch)|don't (remove|change|delete|touch)|keep in sync|"
                        r"must (run|be called|happen) (before|after)|\bIMPORTANT\b|\bNOTE:", re.I)
WORKAROUND = re.compile(r"\b(TODO|FIXME|HACK|XXX)\b|workaround|for now|temporar(y|ily)", re.I)
SUPPRESSION = re.compile(r"@SuppressWarnings|//\s*noinspection|NOPMD|NOSONAR")
TEST_METHOD = re.compile(r"^\s*@(Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate|Property)\b", re.M)
CODE_LIKE = re.compile(r"(;|\{|\})\s*$|^\s*(return|if|for|while|import|private|public|@\w+)\b")


def run(command: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(command, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def finding_id(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:10]


def base_package(project: Path) -> str:
    for source in sorted((project / "src" / "main" / "java").rglob("*.java")):
        text = source.read_text(encoding="utf-8", errors="replace")
        if "@SpringBootApplication" in text:
            package = re.search(r"^\s*package\s+([\w.]+)\s*;", text, re.M)
            if package:
                return package.group(1)
    sys.exit("ERROR: no @SpringBootApplication class under src/main/java.")


def module_of_class(name: str, base: str) -> str:
    if name != base and not name.startswith(base + "."):
        return "(outside)"
    rest = name[len(base) + 1:]
    return rest.split(".")[0] if "." in rest else "(root)"


def module_of_path(path: Path, root: Path, base: str) -> str | None:
    """The module of a source file under src/main/java or src/test/java, or None for any other file."""
    parts = path.relative_to(root).as_posix().split("/")
    base_dirs = base.split(".")
    for source_root in (["src", "main", "java"], ["src", "test", "java"]):
        start = len(source_root)
        if parts[:start] == source_root and parts[start:start + len(base_dirs)] == base_dirs:
            rest = parts[start + len(base_dirs):]
            return rest[0] if len(rest) > 1 else "(root)"
    return None


def read_archunit_store(store: Path) -> dict[str, list[str]]:
    """Each rule's recorded violations, keyed by the rule's description. A violation that spans lines is stored with
    each line but the last ending in a backslash."""
    index = store / "stored.rules"
    if not index.is_file():
        return {}
    rules = {}
    for line in index.read_text(encoding="utf-8").splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        description, file_id = line.rsplit("=", 1)
        description = re.sub(r"\\u([0-9a-fA-F]{4})", lambda code: chr(int(code.group(1), 16)), description)
        description = re.sub(r"\\(.)", r"\1", description)
        violations, current = [], []
        path = store / file_id.strip()
        for row in path.read_text(encoding="utf-8").splitlines() if path.is_file() else []:
            if row.endswith("\\"):
                current.append(row[:-1])
            else:
                violations.append("\n".join([*current, row]))
                current = []
        rules[description] = violations
    return rules


def rule_names(test_sources: list[Path]) -> list[tuple[str, str, str]]:
    """(test class, rule method, start of its because text) for every rule in the harness's rule tests."""
    found = []
    for source in test_sources:
        text = source.read_text(encoding="utf-8")
        for method in re.finditer(r"void (\w+)\(\) \{(.*?)\n    \}", text, re.S):
            because = re.search(r'\.because\(\s*"([^"]{1,60})', method.group(2))
            if because:
                found.append((source.stem, method.group(1), because.group(1)))
    return found


def name_rule(description: str, names: list[tuple[str, str, str]]) -> tuple[str, str]:
    for test_class, method, because in names:
        if because in description:
            return test_class, method
    return "ArchUnit", description.split(", because")[0][:80]


def gate_findings(worktree: Path, base: str, baseline_output: str) -> list[dict]:
    findings = []
    names = rule_names([path for name in RULE_TESTS for path in (worktree / "src" / "test").rglob(name + ".java")])
    for description, violations in read_archunit_store(worktree / ARCHUNIT_STORE).items():
        test_class, rule = name_rule(description, names)
        area = "tests" if rule in TEST_AREAS else AREA_OF_RULE.get(rule, AREA_OF_CLASS.get(test_class, "design"))
        for violation in violations:
            classes = re.findall(r"<(" + re.escape(base) + r"\.[\w.$]+)", violation)
            module = module_of_class(classes[0].split("$")[0], base) if classes else "(root)"
            findings.append({"id": finding_id(test_class, rule, violation), "kind": "gate", "area": area,
                             "module": module, "rule": f"{test_class}.{rule}", "detail": violation.splitlines()[0]})
    store = worktree / MODULITH_STORE
    for key in store.read_text(encoding="utf-8").splitlines() if store.is_file() else []:
        kind, _, rest = key.partition("|")
        named = re.search(r"Module '([^']+)'", rest)
        module = named.group(1) if named else rest.split("|")[0].split(",")[0]
        findings.append({"id": finding_id("modulith", key), "kind": "gate", "area": "modules", "module": module,
                         "rule": f"ModuleBoundariesTests.{kind}", "detail": rest})
    marked = re.search(r"NullAway: marked \d+ classes @NullUnmarked\n((?:  .+\n?)*)", baseline_output)
    for line in (marked.group(1).splitlines() if marked else []):
        path = line.strip()
        module = module_of_path(worktree / path, worktree, base) or "(root)"
        findings.append({"id": finding_id("nullaway", path), "kind": "gate", "area": "null-safety", "module": module,
                         "rule": "NullAway", "detail": f"{path} is rejected by NullAway today"})
    return findings


def comment_signals(project: Path, base: str) -> tuple[list[dict], dict[str, dict]]:
    """Comment lines per module of main code, and a finding for each commented-out line, constraint, workaround or
    suppression. A comment block at the top of a file, before the package line, is a licence header and isn't counted."""
    findings, density = [], defaultdict(lambda: {"lines": 0, "comments": 0})
    for source in sorted((project / "src" / "main" / "java").rglob("*.java")):
        module = module_of_path(source, project, base)
        if module is None:
            continue
        relative = source.relative_to(project).as_posix()
        lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
        in_block, past_package = False, False
        for number, line in enumerate(lines, 1):
            stripped = line.strip()
            past_package = past_package or stripped.startswith("package ")
            comment = None
            if in_block:
                comment = stripped.lstrip("*").strip()
                in_block = "*/" not in stripped
            elif stripped.startswith("/*"):
                comment = stripped.lstrip("/*").strip()
                in_block = "*/" not in stripped
            elif "//" in stripped and not re.search(r'"[^"]*//', stripped):
                comment = stripped.split("//", 1)[1].strip()
            if stripped:
                density[module]["lines"] += 1
            if SUPPRESSION.search(line):
                findings.append(signal("suppression", module, relative, number, stripped))
            if comment is None or not past_package:
                continue
            density[module]["comments"] += 1
            if stripped.startswith("//") and CODE_LIKE.search(comment):
                findings.append(signal("commented-out-code", module, relative, number, comment))
            elif CONSTRAINT.search(comment):
                findings.append(signal("constraint-comment", module, relative, number, comment))
            elif WORKAROUND.search(comment):
                findings.append(signal("workaround-comment", module, relative, number, comment))
    return findings, dict(density)


def signal(rule: str, module: str, path: str, line: int, text: str) -> dict:
    return {"id": finding_id(rule, path, text), "kind": "signal", "area": "comments", "module": module,
            "rule": rule, "detail": f"{path}:{line}: {text[:160]}"}


def test_contexts(project: Path) -> dict:
    """How many distinct Spring test contexts the tests ask for. Spring caches a context per distinct configuration,
    so each new combination of test annotations and @MockitoBean types starts another one."""
    shapes, dirties = Counter(), 0
    for source in (project / "src" / "test" / "java").rglob("*.java"):
        text = source.read_text(encoding="utf-8", errors="replace")
        if not SPRING_TESTS.search(text):
            continue
        dirties += len(re.findall(r"@DirtiesContext\b", text))
        shape = sorted(match.group(0).split("\n")[0].strip() if match.group(1) else f"@MockitoBean {match.group(3)}"
                       for match in CONTEXT_SHAPERS.finditer(text))
        shapes["\n".join(shape)] += 1
    return {"spring_test_classes": sum(shapes.values()), "distinct_contexts": len(shapes), "dirties_context": dirties}


def churn(project: Path, base: str, days: int) -> dict[str, int]:
    """Commits in the last days that touched each module's main or test code."""
    result = run(["git", "log", f"--since={days} days ago", "--name-only", "--format=@@%h"], project)
    counts = Counter()
    for commit in result.stdout.split("@@")[1:]:
        modules = {module_of_path(project / name, project, base) for name in commit.split()[1:]}
        counts.update(module for module in modules if module)
    return dict(counts)


def assess_gates(project: Path, base: str) -> tuple[list[dict], str]:
    """Applies the harness and runs baseline.py on a worktree of HEAD, and reads what they recorded."""
    workdir = Path(tempfile.mkdtemp(prefix="sb-assess-"))
    worktree = workdir / "project"
    added = run(["git", "worktree", "add", "--detach", str(worktree), "HEAD"], project)
    if added.returncode != 0:
        shutil.rmtree(workdir, ignore_errors=True)
        return [], "could not create a worktree: " + added.stderr.strip()
    try:
        relative = project.relative_to(Path(run(["git", "rev-parse", "--show-toplevel"], project).stdout.strip()))
        target = worktree / relative
        for wrapper in ("mvnw", "gradlew"):
            if (target / wrapper).exists():
                (target / wrapper).chmod(0o755)
        applied = run([sys.executable, str(SCRIPTS / "apply_harness.py"), str(target)], target)
        if applied.returncode != 0:
            return [], "apply_harness.py failed:\n" + (applied.stdout + applied.stderr)[-2000:]
        # Records already in the commit tolerate their violations, and baseline.py adds only rules they don't list.
        shutil.rmtree(target / ARCHUNIT_STORE, ignore_errors=True)
        (target / MODULITH_STORE).unlink(missing_ok=True)
        baselined = run([sys.executable, str(SCRIPTS / "baseline.py"), str(target)], target)
        output = baselined.stdout + baselined.stderr
        if baselined.returncode != 0:
            return gate_findings(target, base, output), "baseline.py failed, so the gate findings are incomplete:\n" + output[-2000:]
        return gate_findings(target, base, output), ""
    finally:
        run(["git", "worktree", "remove", "--force", str(worktree)], project)
        shutil.rmtree(workdir, ignore_errors=True)


def test_counts(project: Path, base: str) -> dict[str, int]:
    """Test methods per module, so a fix that deletes tests to clear a finding shows up."""
    counts = Counter()
    for source in (project / "src" / "test" / "java").rglob("*.java"):
        module = module_of_path(source, project, base)
        if module:
            counts[module] += len(TEST_METHOD.findall(source.read_text(encoding="utf-8", errors="replace")))
    return dict(counts)


def work_items(findings: list[dict]) -> list[dict]:
    """One item per rule and module, since a rule's findings in one module share a cause and are fixed together. A
    gate finding is fixed in the code; a constraint comment is encoded as a test or type with the add-rule skill;
    the other comment signals are pruned."""
    grouped = defaultdict(list)
    for finding in findings:
        grouped[(finding["rule"], finding["module"])].append(finding)
    items = []
    for (rule, module), members in grouped.items():
        kind = members[0]["kind"]
        action = "fix" if kind == "gate" else "encode" if rule == "constraint-comment" else "prune"
        items.append({"id": "W-" + finding_id(rule, module)[:8], "action": action, "kind": kind, "rule": rule,
                      "module": module, "area": members[0]["area"], "count": len(members),
                      "findings": [finding["id"] for finding in members]})
    return sorted(items, key=lambda item: (item["kind"] != "gate", -item["count"], item["rule"], item["module"]))


def check(report: dict, previous: dict, wanted: list[str]) -> tuple[bool, list[str]]:
    """Whether each wanted item of the previous report is fixed in this one, and nothing was moved or deleted to get
    there: a new finding under the item's rule or in its module fails, as does a module with fewer test methods."""
    items = {item["id"]: item for item in previous["work_items"]}
    unknown = [item for item in wanted if item not in items]
    if unknown:
        return False, [f"unknown item {item}: not in the previous report" for item in unknown]
    before = {finding["id"] for finding in previous["findings"]}
    now = {item["id"]: item for item in report["work_items"]}
    tests_before = {row["module"]: row["tests"] for row in previous["modules"]}
    tests_now = {row["module"]: row["tests"] for row in report["modules"]}
    lines, passed = [], not report["build_note"]
    if report["build_note"]:
        lines.append("FAIL the build didn't finish, so the gate findings are incomplete")
    for item_id in wanted:
        item = items[item_id]
        left = now.get(item_id, {}).get("count", 0)
        passed &= left == 0
        lines.append(f"{'ok  ' if left == 0 else 'FAIL'} {item_id} {item['rule']} in {item['module']}: "
                     f"{item['count']} before, {left} now")
        moved = [finding for finding in report["findings"] if finding["id"] not in before
                 and (finding["rule"] == item["rule"] or finding["module"] == item["module"])]
        passed &= not moved
        lines += [f"FAIL new {finding['rule']} in {finding['module']}: {finding['detail']}" for finding in moved]
        dropped = tests_now.get(item["module"], 0) < tests_before.get(item["module"], 0)
        passed &= not dropped
        if dropped:
            lines.append(f"FAIL {item['module']} has {tests_now.get(item['module'], 0)} test methods, "
                         f"{tests_before[item['module']]} before")
    others = [finding for finding in report["findings"] if finding["id"] not in before
              and all(finding["rule"] != items[item]["rule"] and finding["module"] != items[item]["module"]
                      for item in wanted)]
    lines += [f"note new elsewhere: {finding['rule']} in {finding['module']}: {finding['detail']}"
              for finding in others]
    return passed, lines


def summarise(findings: list[dict], churned: dict[str, int], density: dict[str, dict],
              tests: dict[str, int]) -> list[dict]:
    """One row per module: findings per area, churn, test methods and comment density, the busiest and most flagged
    first."""
    modules = {finding["module"] for finding in findings} | set(churned) | set(density) | set(tests)
    rows = []
    for module in modules:
        mine = [finding for finding in findings if finding["module"] == module]
        lines = density.get(module, {}).get("lines", 0)
        rows.append({"module": module, "churn": churned.get(module, 0), "tests": tests.get(module, 0),
                     "areas": {area: sum(1 for finding in mine if finding["area"] == area) for area in AREAS},
                     "gate_findings": sum(1 for finding in mine if finding["kind"] == "gate"),
                     "comment_density": round(density.get(module, {}).get("comments", 0) / lines, 3) if lines else 0})
    return sorted(rows, key=lambda row: (-(row["churn"] + 1) * (row["gate_findings"] + 1), row["module"]))


AGENT_PANEL = """<aside id="agent-panel" aria-label="Conversation with the agent" hidden>
<div class="ap-head"><span class="ap-live" title="connecting"></span><h2>Agent</h2>
<button type="button" id="ap-hide">Hide</button></div>
<div class="ap-log" aria-live="polite"><p class="ap-empty">Use Explain, Suggest a fix or Ask on a work item, a module or a
finding, or select any text and Annotate it, then send. The agent answers here. It reads the code and changes nothing
until you confirm in chat.</p></div>
<div class="ap-compose"><div class="chips" aria-label="Added to this message"></div>
<textarea id="ap-text" aria-label="Message for the agent" placeholder="Write a message for the agent…"></textarea>
<div class="ap-send"><span class="small" id="ap-status" aria-live="polite">Ctrl+Enter sends</span>
<button class="primary" id="ap-send" type="button">Send to agent</button></div>
<details class="ap-preview"><summary class="small">What the agent gets</summary><pre></pre></details></div></aside>
<button class="primary" id="agent-toggle" type="button" hidden>Agent</button>
<button class="primary" id="annotate" type="button" hidden>Annotate</button>
<div id="ask-pop" role="dialog" aria-labelledby="ask-what" hidden><b id="ask-what"></b>
<textarea id="ask-note" aria-label="Note for the agent"></textarea>
<div class="ap-send"><span class="small" id="ask-status"></span><span><button type="button" id="ask-cancel">Cancel</button>
<button class="primary" type="button" id="ask-add">Add to message</button></span></div></div>"""

AGENT_CSS = """
.agent-acts{white-space:nowrap}.agent-acts button{font-size:12px;padding:0 .4rem}.agent-acts[hidden]{display:none}
.ask-why{font-size:12px;padding:0 .5rem;margin-left:6px;color:#1f6f7a;border:1px solid #b4d0d6;border-radius:4px;
background:#fff}.ask-why[hidden]{display:none}
.queued{box-shadow:inset 3px 0 0 #1f6f7a} .small{font-size:12.5px;color:#666}
body.agent-on{margin-right:min(400px,38vw)}
#agent-panel{position:fixed;top:0;right:0;bottom:0;width:min(400px,38vw);z-index:20;display:flex;flex-direction:column;
background:#fff;border-left:1px solid #ddd;box-shadow:-6px 0 18px rgba(0,0,0,.06)}
#agent-panel[hidden],#ask-pop[hidden],#agent-toggle[hidden],#annotate[hidden]{display:none}
#annotate{position:absolute;z-index:29}
.ap-head{display:flex;align-items:center;gap:9px;padding:12px 16px;border-bottom:1px solid #ddd}
.ap-head h2{font-size:18px;margin:0;flex:1}
.ap-live{width:9px;height:9px;border-radius:50%;background:#aaa}.ap-live.on{background:#3a8a4a}.ap-live.off{background:#c83c28}
.ap-log{flex:1;overflow-y:auto;padding:14px 16px;display:flex;flex-direction:column;gap:12px;background:#f7f7f5}
.ap-empty{color:#666;font-size:13px;margin:0}
.msg{max-width:94%;padding:9px 12px;border-radius:10px;font-size:14px;white-space:pre-wrap;overflow-wrap:anywhere}
.msg.owner{align-self:flex-end;background:#e1eef0;border:1px solid #c3d9de}
.msg.agent{align-self:flex-start;background:#fff;border:1px solid #ddd}
.msg ul{margin:6px 0 0;padding-left:18px;white-space:normal}
.msg .meta{display:block;font-size:11.5px;color:#666;margin-top:6px;white-space:normal}
.msg .meta.answered{color:#1f6f7a;font-weight:600}
.ap-compose{border-top:1px solid #ddd;padding:12px 16px;display:grid;gap:8px}
.chips{display:flex;flex-wrap:wrap;gap:6px}.chips:empty{display:none}
.chip{display:inline-flex;align-items:center;gap:4px;max-width:100%;font-size:12.5px;padding:2px 3px 2px 10px;
border:1px solid #b4d0d6;border-radius:999px;background:#eef6f7;color:#1f6f7a}
.chip span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.chip button{border:0;background:none;color:inherit;font-size:15px;line-height:1;padding:0 5px}
.ap-compose textarea,#ask-pop textarea{display:block;width:100%;box-sizing:border-box;height:76px;padding:8px 10px;
font:14px/1.45 system-ui,sans-serif;border:1px solid #ddd;border-radius:6px;resize:vertical}
.ap-send{display:flex;gap:8px;align-items:center;justify-content:space-between}
.ap-preview pre{max-height:30vh;overflow:auto;margin:6px 0 0;padding:10px;font-size:11.5px;white-space:pre-wrap;
background:#f7f7f5;border:1px solid #ddd;border-radius:6px}
#agent-toggle{position:fixed;right:18px;bottom:18px;z-index:21}
#ask-pop{position:absolute;z-index:30;width:340px;display:grid;gap:8px;padding:12px;background:#fff;
border:1px solid #ddd;border-radius:8px;box-shadow:0 10px 28px rgba(0,0,0,.2)}
button.primary{background:#1f6f7a;color:#fff;border:1px solid #1f6f7a;border-radius:4px;padding:.2rem .7rem}
@media(max-width:1000px){body.agent-on{margin-right:auto}#agent-panel{top:auto;width:100%;height:65vh}}
@media print{#agent-panel,#agent-toggle,#ask-pop,#annotate,.agent-acts{display:none}}
"""

# Served by serve.py: an Agent panel. Items are added to a message, the reader sends it, and the agent answers into the
# panel. Without serve.py none of this shows. Ported from aws-account-review's render.py; the server is serve.py.
AGENT_JS = r"""
const agent = window.REVIEW_AGENT;
if (agent) {
  const $ = id => document.getElementById(id);
  const panel = $('agent-panel'), toggle = $('agent-toggle'), log = panel.querySelector('.ap-log');
  const chips = panel.querySelector('.chips'), text = $('ap-text'), sendButton = $('ap-send');
  const preview = panel.querySelector('.ap-preview pre'), pop = $('ask-pop'), note = $('ask-note');
  const intents = {explain: 'Explain', fix: 'Suggest a fix', question: 'Ask'};
  const queue = [];
  let pending = null, shown = '';
  function el(tag, cls, content){ const e = document.createElement(tag); if (cls) e.className = cls; if (content) e.textContent = content; return e; }
  function open(on){
    panel.hidden = !on; toggle.hidden = on; document.body.classList.toggle('agent-on', on);
    if (on) log.scrollTop = log.scrollHeight;
  }
  function message(){ return {text: text.value.trim(), items: queue.map(q => q.item)}; }
  function draw(){
    chips.replaceChildren(...queue.map((q, i) => {
      const chip = el('span', 'chip'), remove = el('button', '', '×');
      remove.type = 'button'; remove.setAttribute('aria-label', 'Remove ' + q.label);
      remove.addEventListener('click', () => { queue.splice(i, 1); draw(); });
      chip.append(el('span', '', q.label), remove); chip.title = q.label; return chip;
    }));
    const queued = new Set(queue.filter(q => q.at).map(q => q.at));
    document.querySelectorAll('[data-about]').forEach(e => e.classList.toggle('queued', queued.has(e)));
    sendButton.textContent = 'Send to agent' + (queue.length ? ' (' + queue.length + ')' : '');
    sendButton.disabled = !queue.length && !text.value.trim();
    toggle.textContent = 'Agent' + (queue.length ? ' (' + queue.length + ' to send)' : '');
    preview.textContent = JSON.stringify(message(), null, 2);
  }
  function add(entry){
    const same = queue.findIndex(q => q.key === entry.key);
    if (same >= 0) queue.splice(same, 1, entry); else queue.push(entry);
    draw(); open(true);
  }
  function close(){ pop.hidden = true; pending = null; }
  function show(box){
    note.value = ''; $('ask-status').textContent = '';
    pop.style.top = (box.bottom + window.scrollY + 6) + 'px';
    pop.style.left = Math.max(8, Math.min(box.left, document.documentElement.clientWidth - 356)) + window.scrollX + 'px';
    pop.hidden = false; note.focus();
  }
  function heading(node){
    for (let e = node; e && e !== document.body; e = e.parentElement)
      for (let p = e.previousElementSibling; p; p = p.previousElementSibling)
        if (/^H[1-3]$/.test(p.tagName)) return p.textContent.trim().slice(0, 100);
    return 'Report';
  }
  document.querySelectorAll('.agent-acts').forEach(e => e.hidden = false);
  document.querySelectorAll('.agent-acts button').forEach(button => button.addEventListener('click', event => {
    event.preventDefault();
    const at = button.closest('[data-about]'), intent = button.dataset.intent;
    pending = {at, intent};
    $('ask-what').textContent = intents[intent] + ': ' + at.dataset.label;
    note.placeholder = intent === 'question' ? 'Your question' : 'Anything the agent should know (optional)';
    show(button.getBoundingClientRect());
  }));
  const mark = $('annotate'), inReport = n => n && !panel.contains(n) && !pop.contains(n) && document.body.contains(n);
  function selected(){
    const sel = window.getSelection(), quote = sel.toString().replace(/\s+/g, ' ').trim();
    if (!quote || !sel.rangeCount || !inReport(sel.anchorNode) || !inReport(sel.focusNode)) return null;
    const range = sel.getRangeAt(0), element = node => node.nodeType === 1 ? node : node.parentElement;
    return {quote: quote.slice(0, 1000), range, at: element(range.commonAncestorContainer), start: element(range.startContainer)};
  }
  document.addEventListener('selectionchange', () => { if (!selected()) mark.hidden = true; });
  ['mouseup', 'keyup'].forEach(type => document.addEventListener(type, () => setTimeout(() => {
    const hit = selected();
    if (!hit) return;
    const box = hit.range.getBoundingClientRect();
    mark.style.top = (box.bottom + window.scrollY + 4) + 'px';
    mark.style.left = Math.min(box.right, document.documentElement.clientWidth - 110) + window.scrollX + 'px';
    mark.hidden = false;
  })));
  mark.addEventListener('mousedown', e => e.preventDefault());
  mark.addEventListener('click', () => {
    const hit = selected();
    mark.hidden = true;
    if (hit) annotate('Annotate', hit.quote, hit.at, hit.start, '', hit.range.getBoundingClientRect());
  });
  function annotate(verb, quote, at, start, about, box){
    const row = at.closest('[data-about]');
    pending = {at: row, annotation: {quote, where: heading(start), about: about || (row ? row.dataset.about : '')}};
    $('ask-what').textContent = verb + ': “' + (quote.length > 90 ? quote.slice(0, 90) + '…' : quote) + '”';
    note.placeholder = 'Your question (leave empty to ask why the report says this)';
    show(box);
  }
  // Ask why: beside the page's claims, where a reader wants the reasoning; the quote is the claim itself.
  document.querySelectorAll('.ask-why').forEach(button => {
    button.hidden = false;
    button.addEventListener('click', () =>
      annotate('Ask why', button.dataset.quote, button, button, button.dataset.about, button.getBoundingClientRect()));
  });
  $('ask-cancel').addEventListener('click', close);
  pop.addEventListener('keydown', e => { if (e.key === 'Escape') close(); if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) $('ask-add').click(); });
  $('ask-add').addEventListener('click', () => {
    const {at, intent, annotation} = pending;
    const words = note.value.trim();
    if (annotation) {
      const quote = annotation.quote;
      add({key: 'annotation ' + annotation.where + ' ' + quote, at,
           label: (words ? 'Note' : 'Why') + ': “' + (quote.length > 28 ? quote.slice(0, 28) + '…' : quote) + '”',
           item: {kind: 'annotation', ...annotation,
                  note: words || 'Why does the report say this? What is it based on, and what would change it?'}});
      return close();
    }
    if (intent === 'question' && !words) { $('ask-status').textContent = 'Write a question first'; return; }
    add({key: at.dataset.about + ' ' + intent, at, label: intents[intent] + ': ' + at.dataset.short,
         item: {kind: 'item', about: at.dataset.about, intent, note: words}});
    close();
  });
  text.addEventListener('input', draw);
  text.addEventListener('keydown', e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) sendButton.click(); });
  sendButton.addEventListener('click', () => {
    sendButton.disabled = true; $('ap-status').textContent = 'Sending…';
    fetch('send', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Review-Token': agent.token},
                   body: JSON.stringify(message())})
      .then(r => r.json().then(body => { if (!r.ok) throw new Error(body.error || r.status); }))
      .then(() => { queue.length = 0; text.value = ''; $('ap-status').textContent = 'Sent'; draw(); refresh(); })
      .catch(e => { $('ap-status').textContent = 'Not sent: ' + e.message; draw(); });
  });
  $('ap-hide').addEventListener('click', () => open(false));
  toggle.addEventListener('click', () => open(true));
  function bubble(entry, entries, seen){
    const div = el('div', 'msg ' + entry.from);
    if (entry.text) div.append(entry.text);
    if (entry.items.length) {
      const list = el('ul');
      entry.items.forEach(item => list.append(el('li', '', item.kind === 'annotation'
        ? 'On “' + (item.quote.length > 120 ? item.quote.slice(0, 120) + '…' : item.quote) + '” in ' + item.where + ': ' + item.note
        : intents[item.intent] + ': ' + item.title
          + (item.note ? ' (' + (item.note.length > 140 ? item.note.slice(0, 140) + '…' : item.note) + ')' : ''))));
      div.append(list);
    }
    const time = new Date(entry.at).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
    let state = '', cls = 'meta';
    if (entry.from === 'owner') {
      if (entries.some(e => e.from === 'agent' && e.to === entry.seq)) { state = 'Answered'; cls += ' answered'; }
      else state = seen >= entry.seq ? 'Seen by the agent, working on it' : 'Sent, waiting for the agent to check';
    }
    div.append(el('span', cls, (entry.from === 'owner' ? 'You' : 'Agent') + ' · ' + time + (state ? ' · ' + state : '')));
    return div;
  }
  function refresh(){
    fetch('conversation', {headers: {'X-Review-Token': agent.token}, cache: 'no-store'})
      .then(r => { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(({entries, seen}) => {
        const live = panel.querySelector('.ap-live'); live.className = 'ap-live on'; live.title = 'connected';
        const now = JSON.stringify([entries, seen]);
        if (now === shown) return;
        const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
        shown = now;
        if (entries.length) log.replaceChildren(...entries.map(e => bubble(e, entries, seen)));
        if (atEnd || entries.length && entries[entries.length - 1].from === 'agent') log.scrollTop = log.scrollHeight;
      })
      .catch(() => { const live = panel.querySelector('.ap-live'); live.className = 'ap-live off';
                     live.title = 'the server stopped: run serve.py start again'; });
  }
  draw(); open(false); refresh(); setInterval(refresh, 3000);
}
"""


def agent_acts(intents: tuple[str, ...] = ("explain", "fix", "question")) -> str:
    """Buttons that add the enclosing [data-about] element to the message; serve.py's page shows them."""
    labels = {"explain": "Explain", "fix": "Suggest a fix", "question": "Ask…"}
    return ('<span class="agent-acts" hidden>' + " ".join(
        f'<button type="button" data-intent="{intent}">{labels[intent]}</button>' for intent in intents) + "</span>")


def ask_why(quote: str, about_id: str = "") -> str:
    """Shown only when served: asks the agent for the reasoning behind the claim it sits beside."""
    return (f' <button class="ask-why" type="button" hidden data-quote="{html.escape(" ".join(quote.split())[:1000])}" '
            f'data-about="{html.escape(about_id)}">Ask why</button>')


def about(identifier: str, label: str, short: str) -> str:
    return (f'data-about="{html.escape(identifier)}" data-label="{html.escape(label)}" '
            f'data-short="{html.escape(short)}"')


def render(report: dict) -> str:
    """A page that needs nothing from the network: a strip of totals, the module grid, churn against findings, and
    the work items to hand to an agent, and every finding grouped by module and rule."""
    rows = report["modules"]
    peak = max([max(row["areas"].values()) for row in rows] + [1])
    totals = Counter(finding["area"] for finding in report["findings"])
    gates = sum(1 for finding in report["findings"] if finding["kind"] == "gate")
    contexts = report["test_contexts"]

    def cell(count: int) -> str:
        if not count:
            return '<td class="zero">0</td>'
        alpha = 0.15 + 0.85 * count / peak
        return f'<td style="background:rgba(200,60,40,{alpha:.2f})">{count}</td>'

    grid = "".join(
        f'<tr {about("module:" + row["module"], "module " + row["module"], row["module"])}>'
        f'<th><a href="#m-{html.escape(row["module"])}">{html.escape(row["module"])}</a></th>'
        f'<td>{row["churn"]}</td><td>{row["tests"]}</td>' + "".join(cell(row["areas"][area]) for area in AREAS)
        + f'<td>{row["comment_density"]:.0%}</td><td>{agent_acts(("explain", "question"))}</td></tr>' for row in rows)
    max_churn = max([row["churn"] for row in rows] + [1])
    max_found = max([row["gate_findings"] for row in rows] + [1])
    dots = "".join(
        f'<circle cx="{40 + 520 * row["churn"] / max_churn:.0f}" cy="{260 - 230 * row["gate_findings"] / max_found:.0f}" '
        f'r="6"><title>{html.escape(row["module"])}: {row["churn"]} commits, {row["gate_findings"]} findings</title>'
        f'</circle><text x="{48 + 520 * row["churn"] / max_churn:.0f}" '
        f'y="{264 - 230 * row["gate_findings"] / max_found:.0f}">{html.escape(row["module"])}</text>' for row in rows)
    by_module = defaultdict(lambda: defaultdict(list))
    for finding in report["findings"]:
        by_module[finding["module"]][(finding["kind"], finding["rule"])].append(finding)
    item_rows = "".join(
        f'<tr {about(item["id"], item["id"] + " " + item["rule"] + " in " + item["module"], item["id"])}>'
        f'<td><input type="checkbox" value="{item["id"]}" aria-label="Select {item["id"]}"></td>'
        f'<td><code>{item["id"]}</code></td><td>{item["action"]}</td><td>{html.escape(item["rule"])}</td>'
        f'<td>{html.escape(item["module"])}</td><td>{item["count"]}</td><td>{agent_acts()}</td></tr>'
        for item in report["work_items"])
    details = "".join(
        f'<h3 id="m-{html.escape(module)}">{html.escape(module)}</h3>' + "".join(
            f'<details><summary><span class="{kind}">{kind}</span> {html.escape(rule)} ({len(items)})</summary><ul>'
            + "".join(f'<li {about(finding["id"], finding["rule"] + ": " + finding["detail"][:120], finding["id"])}>'
                      f'<code>{finding["id"]}</code> {html.escape(finding["detail"])} '
                      f'{agent_acts(("explain", "question"))}</li>' for finding in items)
            + "</ul></details>" for (kind, rule), items in sorted(rules.items()))
        for module, rules in sorted(by_module.items()))
    note = (f'<p class="warn">{html.escape(report["build_note"])}</p>' if report["build_note"] else "")
    busiest = rows[0]["module"] if rows else ""
    start_here = f"Start with module {busiest}: it changes most and breaks most rules" if busiest else "Nothing to start with"
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Assessment: {html.escape(report["project"])}</title>
<style>
body{{font:15px/1.5 system-ui,sans-serif;margin:2rem auto;max-width:1100px;padding:0 1rem;color:#222}}
table{{border-collapse:collapse}} th,td{{padding:.3rem .6rem;border:1px solid #ddd;text-align:center}}
th:first-child{{text-align:left}} td.zero{{color:#aaa}} .strip{{display:flex;gap:1rem;flex-wrap:wrap}}
.strip div{{border:1px solid #ddd;border-radius:6px;padding:.5rem 1rem}} .strip b{{font-size:1.4rem;display:block}}
.gate{{background:#c83c28;color:#fff;padding:0 .4rem;border-radius:3px}}
.signal{{background:#d9a400;color:#fff;padding:0 .4rem;border-radius:3px}}
.warn{{background:#fff4d6;border:1px solid #d9a400;padding:.5rem;white-space:pre-wrap}}
svg text{{font-size:11px}} circle{{fill:#c83c28;opacity:.7}} code{{color:#666}}
{AGENT_CSS}
</style></head><body>
<h1>{html.escape(report["project"])}</h1>
<p>Commit <code>{html.escape(report["commit"])}</code>, base package <code>{html.escape(report["base_package"])}</code>,
assessed {html.escape(report["generated"])}. Gate findings are what <code>baseline.py</code> would record today if the
harness were applied; signals are counted from the files and no gate checks them.</p>
{note}
<div class="strip">
<div><b>{gates}</b>gate findings{ask_why(f"{gates} gate findings")}</div>
<div><b>{totals["modules"]}</b>module boundary{ask_why(f"{totals['modules']} module boundary findings")}</div>
<div><b>{totals["tests"]}</b>test rules{ask_why(f"{totals['tests']} test rule findings")}</div>
<div><b>{totals["null-safety"]}</b>classes NullAway rejects{ask_why(f"{totals['null-safety']} classes NullAway rejects")}</div>
<div><b>{contexts["distinct_contexts"]}</b>Spring test contexts ({contexts["spring_test_classes"]} classes,
{contexts["dirties_context"]} @DirtiesContext){ask_why(f"{contexts['distinct_contexts']} distinct Spring test contexts")}</div>
<div><b>{totals["comments"]}</b>comment signals{ask_why(f"{totals['comments']} comment signals")}</div>
</div>
<h2>Modules</h2>
<p>Busiest and most flagged first. Churn counts commits in the last {report["days"]} days.</p>
<table><tr><th>module</th><th>churn</th><th>tests</th>{"".join(f"<th>{area}</th>" for area in AREAS)}<th>comments</th><th></th></tr>
{grid}</table>
<h2>Churn against gate findings</h2>
<p>Top right changes often and breaks many rules: start there.{ask_why(start_here)}</p>
<svg viewBox="0 0 600 290" width="600" role="img" aria-label="Churn against gate findings per module">
<line x1="40" y1="260" x2="580" y2="260" stroke="#999"/><line x1="40" y1="20" x2="40" y2="260" stroke="#999"/>
<text x="500" y="282">commits →</text><text x="4" y="14">findings ↑</text>{dots}</svg>
<h2 id="items">Work items</h2>
<p>One per rule and module. Served with <code>serve.py</code>, each row can also go to the agent from this page:
Explain, Suggest a fix (a plan you confirm in chat) or Ask. <b>fix</b> changes the code until the gate passes, <b>encode</b> turns a constraint
comment into a test or type with the <code>add-rule</code> skill, <b>prune</b> deletes comments that only narrate or
apologise. Tick the ones to hand to an agent, copy the command, and paste it into Claude Code (in Codex, start it with
<code>$fix-audit</code>). The <code>fix-audit</code> skill comes with the harness: apply it first.</p>
<p><button type="button" id="copy">Copy command</button> <code id="command">/fix-audit</code></p>
<table><tr><th></th><th>item</th><th>action</th><th>rule</th><th>module</th><th>findings</th><th></th></tr>
{item_rows}</table>
<script>
const report = {json.dumps(report.get("report_path", "report.json"))};
const command = document.getElementById("command");
const boxes = [...document.querySelectorAll("#items ~ table input[type=checkbox]")];
const update = () => command.textContent = ["/fix-audit", report,
  ...boxes.filter(box => box.checked).map(box => box.value)].join(" ");
boxes.forEach(box => box.addEventListener("change", update));
update();
document.getElementById("copy").addEventListener("click", () => {{
  navigator.clipboard.writeText(command.textContent).catch(() => {{
    const range = document.createRange();
    range.selectNodeContents(command);
    getSelection().removeAllRanges();
    getSelection().addRange(range);
  }});
}});
</script>
<h2>Findings</h2>
{details}
{AGENT_PANEL}
<script>{AGENT_JS}</script>
</body></html>
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("project")
    parser.add_argument("--out", help="Folder for report.json and report.html; default: a new temp folder")
    parser.add_argument("--days", type=int, default=90, help="How far back churn counts commits (default 90)")
    parser.add_argument("--no-build", action="store_true", help="Skip the worktree build; report the signals only")
    parser.add_argument("--check", metavar="ITEMS",
                        help="Comma-separated work item ids from --against: exit 1 unless each is fixed, with no new "
                             "finding under its rule or in its module and no test method lost there")
    parser.add_argument("--against", metavar="REPORT", help="The report.json the --check items come from")
    args = parser.parse_args()
    if bool(args.check) != bool(args.against):
        parser.error("--check and --against go together")
    if args.check and args.no_build:
        parser.error("--check needs the build: a gate item can't be confirmed fixed without it")
    sys.stdout.reconfigure(encoding="utf-8")
    project = Path(args.project).resolve()
    if run(["git", "rev-parse", "HEAD"], project).returncode != 0:
        sys.exit("ERROR: the project must be in a git repository with at least one commit.")
    base = base_package(project)

    findings, note = ([], "The build was skipped (--no-build), so there are no gate findings.") if args.no_build \
        else assess_gates(project, base)
    comments, density = comment_signals(project, base)
    findings += comments
    churned = churn(project, base, args.days)
    out = Path(args.out).resolve() if args.out else Path(tempfile.mkdtemp(prefix="springboot-assess-"))
    report = {"project": project.name, "project_path": str(project), "assess_script": str(Path(__file__).resolve()),
              "report_path": str(out / "report.json"),
              "commit": run(["git", "rev-parse", "--short", "HEAD"], project).stdout.strip(),
              "base_package": base, "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
              "days": args.days, "build_note": note, "test_contexts": test_contexts(project),
              "modules": summarise(findings, churned, density, test_counts(project, base)), "findings": findings,
              "work_items": work_items(findings)}

    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (out / "report.html").write_text(render(report), encoding="utf-8")
    gates = sum(1 for finding in findings if finding["kind"] == "gate")
    print(f"{gates} gate findings, {len(findings) - gates} signals across {len(report['modules'])} modules.")
    if note:
        print(note)
    print(f"Report: {out / 'report.html'}\nData:   {out / 'report.json'}")
    if args.check:
        previous = json.loads(Path(args.against).read_text(encoding="utf-8"))
        passed, lines = check(report, previous, [item.strip() for item in args.check.split(",") if item.strip()])
        print("\n".join(lines))
        sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
