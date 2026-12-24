#!/usr/bin/env python3
"""Preview and apply nullable record-component fixes for NullAway.

Usage:
    python3 fix_nullaway.py <project-dir> [--only com.acme.orders] [--apply [--mark-new] | --dry-run]

Run it on a project with the harness applied. It compiles with the baseline marks removed in scope and uses
NullAway's diagnostics to propose nullable record components. Review each proposal against the record's contract.
The default is a preview, also available as --dry-run. --apply writes the proposals, checks for new diagnostics,
restores any existing marks still needed, and formats the edited files. Add --mark-new to temporarily
mark previously passing Java classes that now fail, including readers outside --only, and list the new
diagnostics for follow-up. Remaining findings are listed with their call sites.
"""

import argparse
import difflib
import functools
import json
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import baseline  # noqa: E402

NULLABLE = "org.jspecify.annotations.Nullable"
# The fully qualified annotation baseline.py writes, on a line of its own or before a declaration on its line.
BASELINE_MARK = re.compile(r"^[ \t]*" + re.escape(baseline.ANNOTATION) + r"[ \t]*\r?\n|"
                           + re.escape(baseline.ANNOTATION) + r"[ \t]+", re.M)
# A compiler error on a source line that isn't NullAway's, in Maven's form or Gradle's.
OTHER_ERROR = re.compile(r"^(?:\[ERROR\] .+?\.java:\[\d+,\d+\]|\S.*?\.java:\d+: error:) (?!\[NullAway\]).*$", re.M)
JSPECIFY_MODE_POM = "-XepOpt:NullAway:JSpecifyMode=true"
JSPECIFY_MODE_GRADLE = 'option("NullAway:JSpecifyMode", "true")'
SERIALIZATION_CONFIG = ('<?xml version="1.0" encoding="UTF-8"?><serialization><suggest active="true" enclosing="true"/>'
                        '<fieldInitInfo active="false"/><path>{path}</path></serialization>')
java_code = baseline.java_code


@dataclass(frozen=True)
class Error:
    kind: str
    message: str
    path: Path
    line: int
    target_kind: str | None
    target_class: str | None
    target_method: str | None
    target_param: str | None
    target_path: Path | None


def read_errors(xml_text: str) -> list[Error]:
    """NullAway's errors.xml: one <error> element per error, with no root element around them."""
    root = ET.fromstring("<errors>" + re.sub(r"<\?xml[^>]*\?>", "", xml_text) + "</errors>")
    errors = []
    for element in root.findall("error"):
        target = element.find("nonnull_target")

        def field(name: str) -> str | None:
            value = target.findtext(name) if target is not None else None
            return None if value in (None, "", "null") else value

        path = Path(element.findtext("path"))
        target_path = field("target_path")
        errors.append(Error(element.findtext("message_type"), element.findtext("message"), path,
                            line_of(path, int(element.findtext("offset") or 0)), field("target_kind"),
                            field("target_class"), field("target_method"), field("target_param"),
                            Path(target_path) if target_path else None))
    return errors


def line_of(path: Path, offset: int) -> int:
    text = read_once(path)
    if text is None:
        return 0
    # javac offsets count UTF-16 code units and include both characters in CRLF.
    prefix = text.encode("utf-16-le")[:2 * offset].decode("utf-16-le", errors="ignore")
    return len(re.findall(r"\r\n|\r|\n", prefix)) + 1


@functools.cache
def read_once(path: Path) -> str | None:
    """A source as NullAway compiled it: read before anything here edits it, once however many errors it has."""
    try:
        return path.read_bytes().decode("utf-8")
    except OSError:
        return None


def record_component(error: Error) -> tuple[Path, str, str] | None:
    """The record and component an error's null goes into, when the target is a record's canonical constructor."""
    if error.kind != "PASS_NULLABLE" or error.target_kind != "PARAMETER" or not error.target_path:
        return None
    name = re.split(r"[.$]", error.target_class or "")[-1]
    if not (error.target_method or "").startswith(name + "(") or not error.target_param:
        return None
    try:
        source = error.target_path.read_text(encoding="utf-8")
    except OSError:
        return None
    code = java_code(source)
    declaration = re.escape(name)
    types = list(re.finditer(rf"\b(?:class|interface|enum|record)\s+{declaration}(?![\w$])", code))
    header = components(code, name)
    if len(types) != 1 or not header:
        return None
    # A parenthesized constructor can overload the canonical constructor. Leave those records for review.
    # Ordinary "new Record(...)" calls and compact canonical constructors are safe to keep considering.
    start, spans = header
    tail = code[start + spans[-1][1] + 1:]
    calls = re.finditer(rf"\b(?:(new)\s+)?{declaration}\s*\(", tail)
    if any(call[1] is None for call in calls):
        return None
    return error.target_path, name, error.target_param


def components(source: str, record: str) -> tuple[int, list[tuple[int, int]]] | None:
    """Where a record's header starts, and the span of each component in it, split at top-level commas."""
    header = re.search(rf"\brecord\s+{re.escape(record)}\s*(?:<[^(]*>)?\s*\(", source)
    if not header:
        return None
    start, depth, index = header.end(), 1, header.end()
    while depth and index < len(source):
        depth += {"(": 1, ")": -1}.get(source[index], 0)
        index += 1
    if depth:
        return None
    text, spans, depth, last = source[start:index - 1], [], 0, 0
    for position, char in enumerate(text):
        depth += {"<": 1, "(": 1, "[": 1, ">": -1, ")": -1, "]": -1}.get(char, 0)
        if char == "," and depth == 0:
            spans.append((last, position))
            last = position + 1
    spans.append((last, len(text)))
    return start, spans


def annotate(source: str, record: str, component: str) -> str | None:
    """The source with @Nullable on one record component, or None if it already has it or its type needs it placed
    elsewhere: a qualified type takes it after the package (java.util.@Nullable List), an array before the brackets."""
    code = java_code(source)
    found = components(code, record)
    if not found:
        return None
    start, spans = found
    for begin, end in spans:
        text = code[start + begin:start + end]
        match = re.match(rf"\s*((?:@[\w.]+(?:\([^)]*\))?\s+)*)([\w.]+)(.*?)\s+{re.escape(component)}\s*$", text, re.S)
        if not match:
            continue
        annotations, type_name, rest = match.groups()
        if re.search(r"@(?:[\w.]+\.)?Nullable\b", annotations) or "." in type_name or "[" in rest or "..." in rest:
            return None
        at = start + begin + match.start(2)
        return source[:at] + "@Nullable " + source[at:]
    return None


def with_import(source: str) -> str | None:
    """The source importing JSpecify's @Nullable, or None if it imports another annotation of that name."""
    if re.search(r"^import\s+org\.jspecify\.annotations\.(?:Nullable|\*)\s*;", source, re.M):
        return source
    if re.search(r"^import\s+[\w.]+\.Nullable\s*;", source, re.M):
        return None
    newline = "\r\n" if "\r\n" in source else "\n"
    line = f"import {NULLABLE};{newline}"
    imports = list(re.finditer(r"^import\s[^;]+;[ \t]*\r?\n", source, re.M))
    if imports:
        return source[:imports[-1].end()] + line + source[imports[-1].end():]
    package = re.search(r"^package\s[^;]+;[ \t]*\r?\n", source, re.M)
    at = package.end() if package else 0
    return source[:at] + newline + line + source[at:]


def unmark(source: str) -> str | None:
    """The source without the marks baseline.py wrote, on the type and on its methods and constructors. A mark
    written by hand, @NullUnmarked with an import, stays."""
    marks = list(BASELINE_MARK.finditer(java_code(source)))
    for mark in reversed(marks):
        source = source[:mark.start()] + source[mark.end():]
    return source if marks else None


def with_serialization(text: str, gradle: bool, config: Path) -> str:
    """The harness's build file with NullAway's fix serialization switched on."""
    if gradle:
        extra = (f'{JSPECIFY_MODE_GRADLE}\n        option("NullAway:SerializeFixMetadata", "true")\n'
                 f'        option("NullAway:FixSerializationConfigPath", "{config.as_posix()}")')
        anchor = JSPECIFY_MODE_GRADLE
    else:
        extra = (f"{JSPECIFY_MODE_POM} -XepOpt:NullAway:SerializeFixMetadata=true "
                 f"-XepOpt:NullAway:FixSerializationConfigPath={config.as_posix()}")
        anchor = JSPECIFY_MODE_POM
    if text.count(anchor) != 1:
        sys.exit("ERROR: NullAway isn't set up the way apply_harness.py writes it; apply the harness first.")
    return text.replace(anchor, extra)


def serialized_compile(project: Path, folder: Path) -> tuple[list[Error], int, str]:
    """One compile with NullAway writing what each error is about into folder; the build file is put back after."""
    gradle = baseline.gradle_build_file(project) is not None
    build_file = project / ("gradle/harness.gradle" if gradle else "pom.xml")
    original = build_file.read_bytes()
    config = folder / "nullaway.xml"
    # NullAway fails to start, and so reports nothing, when its output folder doesn't exist.
    (folder / "out").mkdir()
    config.write_text(SERIALIZATION_CONFIG.format(path=escape((folder / "out").as_posix())), encoding="utf-8")
    updated = with_serialization(original.decode("utf-8"), gradle, config)
    try:
        build_file.write_text(updated, encoding="utf-8", newline="")
        code, output = baseline.build(project, *baseline.steps(project)["compile"])
    finally:
        build_file.write_bytes(original)
    errors_xml = folder / "out" / "errors.xml"
    read_once.cache_clear()
    try:
        return (read_errors(errors_xml.read_text(encoding="utf-8")) if errors_xml.exists() else []), code, output
    finally:
        read_once.cache_clear()


def where(error: Error, project: Path) -> str:
    return f"{baseline.shown(error.path.resolve(), project)}:{error.line}"


def rest_by_target(errors: list[Error], project: Path) -> list[str]:
    """One line per thing an error is about, most errors first: what a person or an agent decides once."""
    groups: dict[tuple, list[Error]] = defaultdict(list)
    for error in errors:
        if error.target_class and error.target_method:
            member = f"{error.target_class}.{error.target_method}"
            what = f"{member} parameter {error.target_param}" if error.target_param else f"{member} returns null"
            groups[(error.kind, what)].append(error)
        else:
            groups[(error.kind, f"{error.message} at {where(error, project)}")].append(error)
    lines = []
    for (kind, what), mine in sorted(groups.items(), key=lambda pair: -len(pair[1])):
        sites = ", ".join(where(error, project) for error in mine[:3]) + (f" and {len(mine) - 3} more" if len(mine) > 3
                                                                         else "")
        lines.append(f"  {kind} {what}: {len(mine)} ({sites})" if mine[0].target_class else f"  {kind} {what}")
    return lines


def plan_annotations(errors: list[Error], files: set[Path]):
    """Propose changes only for source files in scope and retain the remaining diagnostics."""
    by_target: dict[tuple[Path, str, str], list[Error]] = defaultdict(list)
    rest = []
    for error in errors:
        target_path = error.target_path.resolve() if error.target_path else None
        target = record_component(error) if target_path in files else None
        if target:
            _, record, name = target
            by_target[(target_path, record, name)].append(error)
        else:
            rest.append(error)
    by_record: dict[tuple[Path, str], list[str]] = defaultdict(list)
    for path, record, name in by_target:
        by_record[(path, record)].append(name)
    changes: dict[Path, str] = {}
    annotated = []
    for (path, record), names in sorted(by_record.items()):
        updated = changes.get(path)
        if updated is None:
            updated = path.read_bytes().decode("utf-8")
        done = []
        for name in sorted(names):
            changed = annotate(updated, record, name)
            if changed is None:
                rest += by_target[(path, record, name)]
            else:
                updated = changed
                done.append(name)
        imported = with_import(updated) if done else None
        if imported is None:
            for name in done:
                rest += by_target[(path, record, name)]
            continue
        for name in done:
            annotated.append((path, f"{record}.{name}", len(by_target[(path, record, name)])))
        changes[path] = imported
    return changes, annotated, rest


def diagnostics(output: str, project: Path) -> dict[Path, list[str]]:
    return {(project / path).resolve(): errors for path, errors in baseline.nullaway_errors(output).items()}


def added_diagnostics(before: dict[Path, list[str]], after: dict[Path, list[str]]) -> dict[Path, list[str]]:
    """Find new diagnostics by message, since edits can shift the line of an existing diagnostic."""
    added = defaultdict(list)
    for path, messages in after.items():
        prior = Counter(message.partition(": ")[2] for message in before.get(path, ()))
        for message in messages:
            what = message.partition(": ")[2]
            if prior[what]:
                prior[what] -= 1
            else:
                added[path].append(message)
    return dict(added)


def diagnostic_lines(project: Path, findings: dict[Path, list[str]]) -> str:
    return "\n".join(f"  {baseline.shown(path, project)}:{message}"
                     for path, messages in sorted(findings.items()) for message in messages)


def after_marks(findings: dict[Path, list[str]], inserted: dict[Path, list[list[int]]]) -> dict[Path, list[str]]:
    """Lines as they read once the marks are in: each mark on a line of its own moves the lines below it down."""
    def moved(path: Path, line: int) -> int:
        for lines in inserted.get(path, []):
            line += sum(before <= line for before in lines)
        return line

    return {path: [f"{moved(path, int(line))}: {message}"
                   for line, _, message in (each.partition(": ") for each in messages)]
            for path, messages in findings.items()}


def error_lines(messages: list[str]) -> list[int]:
    return [int(message.partition(":")[0]) for message in messages]


def calls_into_marked_code(project: Path, files: set[Path], write) -> dict[Path, list[str]]:
    """The package's own errors once every other baseline mark is off too: a null it passes into a method still
    marked @NullUnmarked, which NullAway doesn't check while that mark stays. The caller restores what write wrote."""
    lifted = False
    for path in sorted((project / "src" / "main" / "java").rglob("*.java")):
        path = path.resolve()
        updated = None if path in files else unmark(path.read_bytes().decode("utf-8"))
        if updated is not None:
            write(path, updated)
            lifted = True
    if not lifted:
        return {}
    with baseline.nullaway_only(project):
        code, output = baseline.build(project, *baseline.steps(project)["compile"])
    found = diagnostics(output, project)
    check_compile(code, output, found, "Compile with every mark off")
    return {path: messages for path, messages in found.items() if path in files}


def check_compile(code: int, output: str, found: dict[Path, list[str]], stage: str) -> None:
    other = OTHER_ERROR.findall(output)
    if other or (code != 0 and not found):
        sys.exit(f"ERROR: {stage} failed; source edits reverted:\n" + "\n".join(other[:20] or [output[-3000:]]))


def format_args(project: Path, paths: list[Path]) -> tuple[str, ...]:
    goal = baseline.format_goal(project)
    if goal == "spotlessApply":
        return goal, "-PharnessFiles=" + ",".join(path.relative_to(project).as_posix() for path in paths)
    if goal == "spotless:apply":
        patterns = [re.escape(path.relative_to(project).as_posix()).replace("/", r"[/\\]") for path in paths]
        return goal, "-DspotlessFiles=" + ",".join(f".*{pattern}$" for pattern in patterns)
    # Spring Java Format only formats the whole project. Leave that step to the caller, as the Stop hook does.
    return ()


CALL_LINES = 8


def call_at(path: Path, line: int) -> list[str]:
    """The call NullAway points at, from its first line until its parentheses close: the null is often on a later
    line of a call written over several. At most CALL_LINES lines."""
    lines = path.read_bytes().decode("utf-8").splitlines()[line - 1:line - 1 + CALL_LINES] if line > 0 else []
    depth = 0
    for count, text in enumerate(lines, 1):
        code = java_code(text)
        depth += code.count("(") - code.count(")")
        if depth <= 0 and "(" in java_code("\n".join(lines[:count])):
            return lines[:count]
    return lines


def preview_report(project: Path, files: set[Path], errors: list[Error], changes: dict[Path, str],
                   annotated: list, rest: list[Error], unmarked: set[Path]) -> dict:
    """The preview for a page: each proposed component with its call sites, and each file's change as diff lines.
    Read while the marks are off, so lines and diffs match the project as committed, before baseline.py marked it."""
    sites: dict[tuple[Path, str], list[Error]] = defaultdict(list)
    for error in errors:
        target = record_component(error) if error.target_path and error.target_path.resolve() in files else None
        if target:
            sites[(target[0].resolve(), f"{target[1]}.{target[2]}")].append(error)
    components = [{"name": name, "file": baseline.shown(path.resolve(), project), "errors": count,
                   "sites": [{"file": baseline.shown(error.path.resolve(), project), "line": error.line,
                              "code": call_at(error.path, error.line),
                              "argument": next(iter(re.findall(r"parameter '([^']*)'", error.message or "")), "null")}
                             for error in sites[(path.resolve(), name)][:3]]}
                  for path, name, count in sorted(annotated, key=lambda entry: -entry[2])]
    diffs = {baseline.shown(path.resolve(), project): list(difflib.unified_diff(
        path.read_bytes().decode("utf-8").splitlines(), text.splitlines(), lineterm="", n=2))[2:]
        for path, text in changes.items()}
    return {"errors": len(errors), "classes": len(unmarked), "settled": sum(entry[2] for entry in annotated),
            "left": len(rest), "decisions": len(rest_by_target(rest, project)), "components": components,
            "diffs": diffs}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("project")
    parser.add_argument("--only", help="Package to clear, such as com.acme.orders; default all of src/main/java")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Apply the proposed nullability changes")
    mode.add_argument("--dry-run", action="store_true", help="Preview proposed changes (the default)")
    parser.add_argument("--mark-new", action="store_true",
                        help="With --apply, temporarily mark newly failing classes, including readers outside --only")
    parser.add_argument("--json", action="store_true",
                        help="Print the preview as JSON, each proposal with its diff and call sites; changes nothing")
    args = parser.parse_args()
    if args.mark_new and not args.apply:
        parser.error("--mark-new requires --apply")
    if args.json and args.apply:
        parser.error("--json is a preview; it can't go with --apply")
    sys.stdout.reconfigure(encoding="utf-8")
    project = Path(args.project).resolve()
    sources = project / "src" / "main" / "java"
    if args.only and not re.fullmatch(r"[\w$]+(?:\.[\w$]+)*", args.only):
        parser.error("--only expects a dotted Java package name")
    scope = sources.joinpath(*args.only.split(".")) if args.only else sources
    if not scope.is_dir() or not scope.resolve().is_relative_to(sources):
        sys.exit(f"ERROR: no sources at {scope}")
    files = {path.resolve() for path in scope.rglob("*.java") if path.resolve().is_relative_to(scope)}

    originals: dict[Path, bytes] = {}

    def write(path: Path, text: str):
        if path not in originals:
            originals[path] = path.read_bytes()
        path.write_bytes(text.encode("utf-8"))

    keep = False
    try:
        for path in sorted(files):
            updated = unmark(path.read_bytes().decode("utf-8"))
            if updated is not None:
                write(path, updated)
        unmarked = set(originals)
        with tempfile.TemporaryDirectory() as folder, baseline.nullaway_only(project):
            errors, code, output = serialized_compile(project, Path(folder))
        before = diagnostics(output, project)
        check_compile(code, output, before if errors else {}, "NullAway diagnostic compile")

        changes, annotated, rest = plan_annotations(errors, files)
        if args.json:
            print(json.dumps(preview_report(project, files, errors, changes, annotated, rest, unmarked)))
            return
        print(f"NullAway: {len(errors)} errors in {len({error.path for error in errors})} files "
              f"after taking @NullUnmarked off {len(unmarked)} classes")
        if not args.apply:
            print(f"Proposed @Nullable record components: {len(annotated)}")
            for path, name, count in annotated:
                print(f"  {name} ({count}) in {baseline.shown(path, project)}")
            if annotated:
                print("Run with --apply after checking the proposed nullability contracts.")
        elif unmarked or changes:
            for path, text in changes.items():
                write(path, text)
            compile_args = baseline.steps(project)["compile"]
            with baseline.nullaway_only(project):
                code, output = baseline.build(project, *compile_args)
            found = diagnostics(output, project)
            check_compile(code, output, found, "Compile with proposed annotations")
            added = added_diagnostics(before, found)
            new_marks = found.keys() - unmarked
            if args.mark_new and changes:
                previously_failing = before.keys() | {(project / error.path).resolve() for error in errors}
                blocked = {path: found[path] for path in new_marks
                           if path in previously_failing or not path.is_relative_to(sources)
                           or path.suffix != ".java" or not path.is_file()}
            else:
                blocked = added | {path: found[path] for path in new_marks}
            if blocked:
                sys.exit("ERROR: NullAway reports failures that would need a new suppression or were absent from "
                         "the first compile; source edits reverted:\n" + diagnostic_lines(project, blocked))
            # A file that failed before and is unchanged gets its old marks back, unless it fails in new places too.
            inserted: dict[Path, list[list[int]]] = defaultdict(list)
            method_marks = False
            for path in found:
                if path in unmarked and path not in changes and path not in added:
                    path.write_bytes(originals[path])
                    continue
                marks = baseline.mark_errors(path.read_bytes().decode("utf-8"), error_lines(found[path]))
                if marks is None:
                    sys.exit(f"ERROR: could not mark {baseline.shown(path, project)} @NullUnmarked; "
                             "source edits reverted")
                write(path, marks.source)
                inserted[path].append(marks.inserted)
                method_marks = method_marks or marks.names != ["class"]
            if method_marks:
                # A method mark may leave an error it doesn't cover, such as a field's; the whole class takes those.
                with baseline.nullaway_only(project):
                    code, output = baseline.build(project, *compile_args)
                remaining = diagnostics(output, project)
                check_compile(code, output, remaining, "Compile with the new marks")
                for path in remaining:
                    whole = baseline.mark(path.read_bytes().decode("utf-8")) if path in inserted else None
                    if whole is None:
                        sys.exit(f"ERROR: NullAway still fails in {baseline.shown(path, project)} after marking it; "
                                 "source edits reverted:\n" + diagnostic_lines(project, {path: remaining[path]}))
                    write(path, whole)
                    marked_line = baseline.line_of_offset(whole, baseline.TYPE_DECLARATION.search(
                        baseline.java_code(whole)).start()) - 1
                    inserted[path].append([marked_line])
            changed = sorted(path for path, original in originals.items() if path.read_bytes() != original)
            formatter = format_args(project, changed) if changed else ()
            # A mark only takes NullAway errors away, so the last compile still holds: format, don't compile.
            if formatter:
                code, output = baseline.build(project, *formatter)
                if code != 0:
                    sys.exit("ERROR: formatting failed; source edits reverted:\n" + output[-3000:])
            keep = True
            print(f"Record components made @Nullable: {len(annotated)}, for "
                  f"{sum(count for _, _, count in annotated)} errors")
            print(f"Classes NullAway now accepts: {len(unmarked - found.keys())} of the {len(unmarked)} unmarked; "
                  f"{len(unmarked & found.keys())} existing marks restored")
            if args.mark_new and added:
                print(f"Classes with new NullAway errors, all marked @NullUnmarked: {len(added)}, "
                      f"{len(new_marks)} of them passing before")
                print("Fix these diagnostics and any remaining legacy errors before removing the marks:")
                print(diagnostic_lines(project, after_marks(added, inserted)))
            if changed and not formatter and baseline.format_goal(project):
                print(f"Format with {baseline.wrapper_and_verify(project)[0]} {baseline.format_goal(project)}.")
            print(f"Next: {baseline.wrapper_and_verify(project)[1]}, then commit.")
        if rest:
            print("Rest, by what each is about:")
            print("\n".join(rest_by_target(rest, project)))
        elif args.apply or annotated:
            print("Nothing else.")
        else:
            hidden = calls_into_marked_code(project, files, write)
            if hidden:
                print("Nulls this package passes into methods still marked @NullUnmarked; NullAway checks them once "
                      "those marks go:\n" + diagnostic_lines(project, hidden))
            else:
                print("Nothing else." + (" Run with --apply to take off the marks it no longer needs." if unmarked
                                         else ""))
    finally:
        if not keep:
            for path, original in originals.items():
                path.write_bytes(original)


if __name__ == "__main__":
    main()
