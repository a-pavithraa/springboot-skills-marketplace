#!/usr/bin/env python3
"""Show what the harness would find in a project, without changing the project.

Usage:
    python3 assess.py <project-dir> [--out <dir>] [--days 90] [--no-build]

It checks out the project's last commit in a temporary git worktree, applies the harness there and runs baseline.py,
which records what fails today: the classes NullAway rejects, the ArchUnit rule violations and the module-boundary
violations, including those a record in the commit already tolerates. A class already marked @NullUnmarked isn't
reported. Those are the gate findings, and also what adopting the harness would freeze on day one. Uncommitted
changes are not assessed. Then it scans the project's own files for signals no gate checks: comment density,
commented-out code, comments that state a constraint or a workaround, suppressions, how many Spring test contexts
the tests start, and how often each module changed in the last --days days.

It writes report.json and report.html to --out (default: a new folder in the system temp directory) and prints both
paths. --no-build skips the worktree and the build, for a quick look at the signals alone.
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


def summarise(findings: list[dict], churned: dict[str, int], density: dict[str, dict]) -> list[dict]:
    """One row per module: findings per area, churn and comment density, the busiest and most flagged first."""
    modules = {finding["module"] for finding in findings} | set(churned) | set(density)
    rows = []
    for module in modules:
        mine = [finding for finding in findings if finding["module"] == module]
        lines = density.get(module, {}).get("lines", 0)
        rows.append({"module": module, "churn": churned.get(module, 0),
                     "areas": {area: sum(1 for finding in mine if finding["area"] == area) for area in AREAS},
                     "gate_findings": sum(1 for finding in mine if finding["kind"] == "gate"),
                     "comment_density": round(density.get(module, {}).get("comments", 0) / lines, 3) if lines else 0})
    return sorted(rows, key=lambda row: (-(row["churn"] + 1) * (row["gate_findings"] + 1), row["module"]))


def render(report: dict) -> str:
    """A page that needs nothing from the network: a strip of totals, the module grid, churn against findings, and
    every finding grouped by module and rule."""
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
        f'<tr><th><a href="#m-{html.escape(row["module"])}">{html.escape(row["module"])}</a></th>'
        f'<td>{row["churn"]}</td>' + "".join(cell(row["areas"][area]) for area in AREAS)
        + f'<td>{row["comment_density"]:.0%}</td></tr>' for row in rows)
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
    details = "".join(
        f'<h3 id="m-{html.escape(module)}">{html.escape(module)}</h3>' + "".join(
            f'<details><summary><span class="{kind}">{kind}</span> {html.escape(rule)} ({len(items)})</summary><ul>'
            + "".join(f'<li><code>{finding["id"]}</code> {html.escape(finding["detail"])}</li>' for finding in items)
            + "</ul></details>" for (kind, rule), items in sorted(rules.items()))
        for module, rules in sorted(by_module.items()))
    note = (f'<p class="warn">{html.escape(report["build_note"])}</p>' if report["build_note"] else "")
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
</style></head><body>
<h1>{html.escape(report["project"])}</h1>
<p>Commit <code>{html.escape(report["commit"])}</code>, base package <code>{html.escape(report["base_package"])}</code>,
assessed {html.escape(report["generated"])}. Gate findings are what <code>baseline.py</code> would record today if the
harness were applied; signals are counted from the files and no gate checks them.</p>
{note}
<div class="strip">
<div><b>{gates}</b>gate findings</div>
<div><b>{totals["modules"]}</b>module boundary</div>
<div><b>{totals["tests"]}</b>test rules</div>
<div><b>{totals["null-safety"]}</b>classes NullAway rejects</div>
<div><b>{contexts["distinct_contexts"]}</b>Spring test contexts ({contexts["spring_test_classes"]} classes,
{contexts["dirties_context"]} @DirtiesContext)</div>
<div><b>{totals["comments"]}</b>comment signals</div>
</div>
<h2>Modules</h2>
<p>Busiest and most flagged first. Churn counts commits in the last {report["days"]} days.</p>
<table><tr><th>module</th><th>churn</th>{"".join(f"<th>{area}</th>" for area in AREAS)}<th>comments</th></tr>
{grid}</table>
<h2>Churn against gate findings</h2>
<p>Top right changes often and breaks many rules: start there.</p>
<svg viewBox="0 0 600 290" width="600" role="img" aria-label="Churn against gate findings per module">
<line x1="40" y1="260" x2="580" y2="260" stroke="#999"/><line x1="40" y1="20" x2="40" y2="260" stroke="#999"/>
<text x="500" y="282">commits →</text><text x="4" y="14">findings ↑</text>{dots}</svg>
<h2>Findings</h2>
{details}
</body></html>
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("project")
    parser.add_argument("--out", help="Folder for report.json and report.html; default: a new temp folder")
    parser.add_argument("--days", type=int, default=90, help="How far back churn counts commits (default 90)")
    parser.add_argument("--no-build", action="store_true", help="Skip the worktree build; report the signals only")
    args = parser.parse_args()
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
    report = {"project": project.name, "commit": run(["git", "rev-parse", "--short", "HEAD"], project).stdout.strip(),
              "base_package": base, "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
              "days": args.days, "build_note": note, "test_contexts": test_contexts(project),
              "modules": summarise(findings, churned, density), "findings": findings}

    out = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix="springboot-assess-"))
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (out / "report.html").write_text(render(report), encoding="utf-8")
    gates = sum(1 for finding in findings if finding["kind"] == "gate")
    print(f"{gates} gate findings, {len(findings) - gates} signals across {len(report['modules'])} modules.")
    if note:
        print(note)
    print(f"Report: {out / 'report.html'}\nData:   {out / 'report.json'}")


if __name__ == "__main__":
    main()
