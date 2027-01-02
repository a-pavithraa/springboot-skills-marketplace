#!/usr/bin/env python3
"""Make an existing project's build pass under the harness without hiding new problems.

Usage:
    python3 baseline.py <project-dir> [--dry-run | --adopt]

Run it after apply_harness.py and the one-time formatting commit. It runs ./mvnw, or ./gradlew on a Gradle build. It holds new code to the gates and records what
already fails:

- NullAway: each method or constructor that fails today gets @NullUnmarked, so NullAway skips it while the rest of its
  class, and new and clean classes, are checked. An error outside a method, such as a field initialised to null, marks
  the whole class. The opt-out is visible in the code; remove it once the code is fixed.
- ArchUnit: CodeRulesTests, DesignRulesTests and UnusedCodeTests run once and record today's violations in src/test/resources/archunit_store. New
  violations fail; fixed ones drop out of the record. Only this script creates the record: without it, every violation
  fails, so a fresh checkout or CI never records violations by itself. A rule the record doesn't list fails in full
  too; after a harness update adds rules, run this again to record theirs.
- Build and configuration: BuildSetupTests and ConfigurationKeysTests run with them and record today's problems in
  src/test/resources/harness_store, one file per rule, empty for a rule that found nothing. A rerun records only rules
  with no file yet.
- Spring Modulith: when the project has ModuleBoundariesTests, it runs once in record mode and writes today's
  module-boundary violations to src/test/resources/modulith_store, one per line. Each is keyed by what it is, not
  where: a dependency on a cycle, or a disallowed one, by its two modules, an internal-type access by caller and
  callee. New violations fail; a fixed one drops out the next time the test passes. Without the record, every
  violation fails. A rerun adds nothing to the record: a violation that is new since then fails it.

A run that stops leaves the records as they were. The first one that finishes also puts the trade-offs it finds, such as
H2 in the tests, to the team: a line at warn, without a reason, in src/test/resources/harness-rules.properties. A later
run records only what an update added, changes no level, and marks nothing for NullAway unless its version or the
packages it checks changed. --adopt starts over and accepts what every rule finds today.

A build can pass without running a test. So the rules that ran are read from the reports this run wrote, and one that
is missing stops the script. They are listed in target/harness-rules-ran.txt (build/ on Gradle).

Those runs switch Error Prone's other checks off, and on Maven they name the rule classes, which goes around the build's
own choice of tests. So last comes the project's own build: compiled with every check on and, on Maven, a dry run of its
tests with the default profiles. The script stops when it doesn't compile or leaves a rule out; the records stay.
"""

import argparse
import contextlib
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

ANNOTATION = "@org.jspecify.annotations.NullUnmarked"
# Rules whose violations are never recorded as accepted: a recorded race is still a race, and a tolerated parallel
# setting in the build file would have the lock rules read the wrong one. Their failures don't stop the recording; they
# are printed for the team to fix, and the assessment reports them.
NEVER_RECORDED = frozenset({"springTestsHoldTheContextLock", "testsThatChangeGlobalStateHoldItsLock",
                            "parallelSettingsLiveInOneFile"})
# "[ERROR]   CodeRulesTests.rule:812 ..." on Maven, "CodeRulesTests > rule() FAILED" on Gradle.
FAILED_RULE = re.compile(r"^\[ERROR\]\s+(\w+)\.(\w+):\d+|^(\w+) > (\w+)\(\) FAILED", re.M)
MARKED = re.compile(r"@(?:org\.jspecify\.annotations\.)?NullUnmarked\b")
JAVA_NON_CODE = re.compile(r'//[^\r\n]*|/\*.*?\*/|"""(?:\\.|(?!""").)*"""|"(?:\\.|[^"\\])*"|'
                           r"'(?:\\.|[^'\\])*'", re.S)
STATEMENTS = {"if", "for", "while", "switch", "catch", "synchronized", "try", "do", "else", "return", "throw", "yield",
              "assert", "case", "default", "new"}
# Maven prints "[ERROR] path:[line,column] [NullAway]", Gradle "path:line: error: [NullAway]".
NULLAWAY_ERROR = re.compile(r"^(?:\[ERROR\] (?P<maven>.+?\.java):\[(?P<mline>\d+),\d+\]|"
                            r"(?P<gradle>\S.*?\.java):(?P<gline>\d+): error:) \[NullAway\] ?(?P<message>.*)$", re.M)
# Every other Error Prone error in the same output.
OTHER_ERROR = re.compile(NULLAWAY_ERROR.pattern.replace(r"\[NullAway\]", r"\[(?P<check>(?!NullAway\])\w+)\]"), re.M)
TYPE_DECLARATION = re.compile(
    r"^(?:(?:public|protected|private|abstract|final|sealed|non-sealed|static|strictfp)\s+)*"
    r"(?:class|interface|enum|record)\s+\w", re.M)
MAX_ROUNDS = 10
RULE_TESTS = ("CodeRulesTests.java", "DesignRulesTests.java", "UnusedCodeTests.java")
BUILD_TESTS = ("BuildSetupTests.java", "ConfigurationKeysTests.java")
BOUNDARY_TEST = "ModuleBoundariesTests.java"
RECORD_FLAG = "modulith.store.record=true"
# The recording steps build code the formatter hasn't run on yet (the harness's own tests, the @NullUnmarked marks);
# a format check bound to compile or test would fail them before anything is recorded. main() formats at the end.
SKIP_FORMAT_CHECK = ("-Dspotless.check.skip=true", "-Dspring-javaformat.skip=true", "-Dformatter.skip=true")
# The rules write their records one after the other: ArchUnit's share an index. Not parallel.enabled=false, which would
# tell the two test-lock rules that the project's tests take turns.
ONE_AT_A_TIME = ("-Djunit.jupiter.execution.parallel.mode.default=same_thread",
                 "-Djunit.jupiter.execution.parallel.mode.classes.default=same_thread")
ARCHUNIT_STORE = "src/test/resources/archunit_store"
MODULITH_STORE = "src/test/resources/modulith_store"
HARNESS_STORE = "src/test/resources/harness_store"
# In HARNESS_STORE, without .txt: it holds what NullAway checked, not problems.
NULL_CHECKS = "NullAway"
NULL_CHECK = re.compile(r"<nullaway\.version>([^<]+)|nullaway:nullaway:([\w.${}-]+)|<harness\.base-package>([^<]+)"
                        r"|NullAway:((?:AnnotatedPackages|OnlyNullMarked)\W+[\w.${}-]+)")
# The levels the team chose, one "<rule>=<level> <reason>" a line. BuildSetupTests fails on a line it can't read.
RULE_CHOICES = "src/test/resources/harness-rules.properties"
CHOICE = re.compile(r"([A-Za-z0-9]+\.[A-Za-z0-9-]+)=(error|new-only|advice|warn)(?: .*)?")
CHOICES_HEADER = """# The team's exceptions to the harness's rules: <rule>=<level> <reason>, with the level error, new-only, advice or warn.
# A line at warn without a reason is a question the team still has to answer.
"""
# What a team may mean to keep, and says so with a reason.
TRADE_OFFS = ("BuildSetupTests.testsRunOnTheProductionDatabase", "BuildSetupTests.testsRunTheMigrations",
              "BuildSetupTests.schemaComesFromMigrations")
EMAIL_IN_LOGS = "LogLeakCheck.email-address"
BOUNDARY_RULE = "ModuleBoundariesTests.modulesRespectTheirBoundaries"
# The rules the last run checked, one a line, in the build folder.
RULES_RAN = "harness-rules-ran.txt"
RULE = re.compile(r"@(?:org\.junit\.jupiter\.api\.)?Test\b(?:\s*@[\w.]+(?:\([^)]*\))?)*\s+"
                  r"(?:(?:public|protected|final)\s+)*void\s+(\w+)\s*\(")
# The Maven plugin that runs npm in a Java build, and the goal of it that failed.
FRONTEND = re.compile(r"Failed to execute goal com\.github\.eirslett:frontend-maven-plugin:[^:\s]+:([\w-]+)")
# What skips the install that a goal of it runs on.
FRONTEND_INSTALLS = {"npm": "installnodenpm", "npx": "installnodenpm", "yarn": "installyarn", "pnpm": "installnodepnpm",
                     "bun": "installbun", "corepack": "installnodecorepack"}
# What a failed build's last lines often hide, found in the whole output, and what to do about each.
KNOWN_FAILURES = (
    ("harness-rules.properties, line ", "Fix the line of harness-rules.properties that the output names: every rule stops "
     "until it can be read."),
    ("TypeTag :: UNKNOWN", "An annotation processor is older than the JDK running the build: Lombok before 1.18.40 "
     "fails like this on JDK 25. Raise lombok.version, or build on JDK 21.0.8 or later."),
    ("Java heap space", "A JVM ran out of heap. If it was the test fork, which loads every class for the rule tests, "
     "rerun with -DargLine=-Xmx2g (Maven) or set test.maxHeapSize (Gradle); if it was the compiler, raise -Xmx in "
     "MAVEN_OPTS or org.gradle.jvmargs."),
    ("The forked VM terminated without properly saying goodbye", "The test JVM was killed, usually because the "
     "machine or container ran out of memory. Give it more memory, or lower the heaps."),
    ("surefire.junit4.JUnit4Provider", "Surefire ran the tests as JUnit 4, so it saw no JUnit 5 or later test, the "
     "project's own included. The old junit-platform-runner dependency makes it do that: remove it."),
    ("warnings found and -Werror specified", "The build turns compiler warnings into errors. If the warnings are Error "
     "Prone's, switch those off: -XepDisableAllWarnings after the harness's -Xplugin:ErrorProne in the pom, or "
     "options.errorprone.disableAllWarnings = true for compileJava in the Gradle build. The checks that fail the build "
     "stay on."),
)


def gradle_build_file(project: Path) -> Path | None:
    """The Gradle build file of a project without a pom, which apply_harness.py treats as a Gradle build."""
    if (project / "pom.xml").exists():
        return None
    return next((project / name for name in ("build.gradle.kts", "build.gradle") if (project / name).exists()), None)


def format_goal(project: Path) -> str:
    """The goal that formats the project, or "" without a formatter: apply_harness.py keeps Spring Java Format or
    formatter-maven-plugin where the build uses one."""
    if gradle_build_file(project):
        # apply_harness.py resolved the formatter, catalog aliases included, and configured Spotless only for it.
        script = project / "gradle" / "harness.gradle"
        text = script.read_text(encoding="utf-8") if script.exists() else ""
        if "adds no formatter" in text:
            return ""
        return "spotlessApply" if re.search(r"^\s*spotless\s*\{", text, re.M) else "format"
    pom = project / "pom.xml"
    text = re.sub(r"<!--.*?-->", "", pom.read_text(encoding="utf-8"), flags=re.S) if pom.exists() else ""
    if re.search(r"<artifactId>\s*spring-javaformat-maven-plugin\s*</artifactId>", text):
        return "spring-javaformat:apply"
    if re.search(r"<artifactId>\s*formatter-maven-plugin\s*</artifactId>", text):
        return "formatter:format"
    text = re.sub(r"<pluginManagement>.*?</pluginManagement>", "", text, flags=re.S)
    return "spotless:apply" if re.search(r"<artifactId>\s*spotless-maven-plugin\s*</artifactId>", text) else ""


def nullaway_errors(output: str) -> dict[Path, list[str]]:
    """Each source file with NullAway errors in the build's output, and its errors as "line: message", each once:
    Maven repeats them in its summary. Maven prints Windows paths as /D:/..."""
    found = {}
    for match in NULLAWAY_ERROR.finditer(output):
        path = match.group("maven") or match.group("gradle")
        found.setdefault(Path(path[1:] if re.match(r"/[A-Za-z]:/", path) else path), {})[
            f"{match['mline'] or match['gline']}: {match['message'].strip()}"] = None
    return {path: list(errors) for path, errors in found.items()}


def other_errors(output: str, project: Path) -> list[str]:
    """Error Prone's errors that no mark or record accepts, each once, as javac prints them: assess.py reads them."""
    return list(dict.fromkeys(
        f"{shown(Path(re.sub(r'^/(?=[A-Za-z]:/)', '', match['maven'] or match['gradle'])), project)}:"
        f"{match['mline'] or match['gline']}: error: [{match['check']}] {match['message'].strip()}"
        for match in OTHER_ERROR.finditer(output)))


def first_errors(output: str) -> dict[Path, str]:
    """Each source file with NullAway errors in the build's output, and its first one as "line: message"."""
    return {path: errors[0] for path, errors in nullaway_errors(output).items()}


def shown(path: Path, project: Path) -> str:
    return path.relative_to(project).as_posix() if path.is_relative_to(project) else str(path)


def failing_files(output: str) -> set[Path]:
    """Source files with NullAway errors in the build's output."""
    return set(first_errors(output))


def java_code(source: str) -> str:
    """Hide comments and literals while preserving positions used to edit the original source."""
    return JAVA_NON_CODE.sub(lambda match: re.sub(r"[^\r\n]", " ", match[0]), source)


def mark(source: str) -> str | None:
    """The source with its top-level type marked @NullUnmarked, or None if it's already marked or has no type."""
    code = java_code(source)
    declaration = TYPE_DECLARATION.search(code)
    if declaration is None or MARKED.search(code, code.rfind(";", 0, declaration.start()) + 1, declaration.start()):
        return None
    line_end = "\r\n" if "\r\n" in source else "\n"
    return source[:declaration.start()] + ANNOTATION + line_end + source[declaration.start():]


@dataclass(frozen=True)
class Member:
    """A method or constructor with a body: where a mark goes, and the lines it covers."""
    name: str
    insert_at: int
    first_line: int
    last_line: int
    marked: bool


def member_name(header: str, parent: str) -> str | None:
    """The method or constructor a block header declares inside a type body whose header is parent, or None for a
    statement, lambda, initializer or type."""
    type_name = re.search(r"\b(?:class|interface|enum|record)\s+([A-Za-z_$][\w$]*)", parent)
    if type_name is None and not re.search(r"\bnew\s+[\w$.<>?,\s]+\(.*\)\s*$", parent, re.S):
        return None
    text = re.sub(r"\s+throws\s+[\w$.<>?,\s]+$", "", header.rstrip())
    if not text.endswith(")"):
        # A record's compact constructor: the record's name and no parameter list.
        bare = re.sub(r"@[\w$.]+(?:\s*\([^)]*\))?|\b(?:public|protected|private)\b", " ", text).strip()
        return bare if type_name and bare == type_name[1] and re.search(r"\brecord\s", parent) else None
    depth = 0
    for index in range(len(text) - 1, -1, -1):
        depth += {")": 1, "(": -1}.get(text[index], 0)
        if depth == 0:
            break
    before = text[:index].rstrip()
    name = re.search(r"[A-Za-z_$][\w$]*$", before)
    if name is None or name[0] in STATEMENTS:
        return None
    preceding = before[:name.start()].strip()
    if re.search(r"(?:\bnew|\b(?:class|interface|enum|record)|[.,])$", preceding):
        return None
    # Only a constructor has no type before its name; an enum constant with a body has none either.
    if not preceding and not (type_name and name[0] == type_name[1]):
        return None
    return name[0]


def members(code: str) -> list[Member]:
    """Each method and constructor with a body in code, comments and literals already hidden by java_code."""
    found, open_blocks = [], []  # each enclosing block: (header start, header text, member name or None)
    boundary = -1
    for index, char in enumerate(code):
        if char == "{":
            header = code[boundary + 1:index]
            parent = open_blocks[-1][1] if open_blocks else ""
            open_blocks.append((boundary + 1, header, member_name(header, parent)))
            boundary = index
        elif char == "}":
            if open_blocks:
                start, header, name = open_blocks.pop()
                if name:
                    skipped = re.match(r"[\s)]*", header).end()
                    found.append(Member(name, start + skipped, line_of_offset(code, start + skipped),
                                        line_of_offset(code, index),
                                        MARKED.search(header) is not None))
            boundary = index
        elif char == ";":
            boundary = index
    return found


@dataclass(frozen=True)
class Marks:
    source: str
    names: list[str]          # "class", or the methods and constructors marked
    inserted: list[int]       # the original lines a new line was put before, to map NullAway's line numbers


def mark_errors(source: str, lines: list[int]) -> Marks | None:
    """The source with each method or constructor holding an error line marked @NullUnmarked. An error outside a
    method, or in one already marked, marks the top-level type instead. None if nothing is left to mark."""
    code = java_code(source)
    candidates = members(code)
    chosen: dict[int, Member] = {}
    for number in lines:
        enclosing = [member for member in candidates if member.first_line <= number <= member.last_line]
        innermost = min(enclosing, key=lambda member: member.last_line - member.first_line, default=None)
        if innermost is None or innermost.marked:
            whole = mark(source)
            if whole is None:
                return None
            return Marks(whole, ["class"], [line_of_offset(code, TYPE_DECLARATION.search(code).start())])
        chosen[innermost.insert_at] = innermost
    line_end = "\r\n" if "\r\n" in source else "\n"
    inserted = []
    for at in sorted(chosen, reverse=True):
        line_start = source.rfind("\n", 0, at) + 1
        indent = source[line_start:at]
        if indent.strip():
            source = source[:at] + ANNOTATION + " " + source[at:]
        else:
            source = source[:line_start] + indent + ANNOTATION + line_end + source[line_start:]
            inserted.append(chosen[at].first_line)
    return Marks(source, [chosen[at].name for at in sorted(chosen)], sorted(inserted))


def line_of_offset(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def marks_summary(marked: dict[Path, list[str]], project: Path, verb: str) -> str:
    """One heading line, then a line per file: "path (class)" or "path: method, method"."""
    classes = sum(names == ["class"] for names in marked.values())
    methods = sum(len(names) for names in marked.values() if names != ["class"])
    lines = [f"NullAway: {verb} @NullUnmarked in {len(marked)} files: {classes} whole classes, "
             f"{methods} methods or constructors"]
    for path in sorted(marked):
        names = marked[path]
        lines.append(f"  {shown(path, project)}" + (" (class)" if names == ["class"] else ": " + ", ".join(names)))
    return "\n".join(lines)


SECRET_NAME = r"(?:passw(?:or)?d|passphrase|secret|credential|token|(?:api|access|private)[_-]?key|authorization)"
QUOTE = r"\\*[\"']"
SECRETS = (
    # First: the next one would take the BEGIN line of a key for its whole value.
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S), "***"),
    # A name that says it is a secret, then = or : and its value. TokenService.java:12 and, the first group,
    # [ERROR] TokenServiceIT.aTest:45 are places in the code; what follows BadCredentialsException: is its message.
    (re.compile(rf"(?i)(\[ERROR\][ \t]+(?-i:\w*(?:Test|IT)\w*)\.\w+:\d+ )|({SECRET_NAME}(?:[\w-]|\.(?!(?:java|kt):)){{0,60}}(?<!Exception)(?<!Error)"
                rf"(?:{QUOTE})?[ \t]*[=:][ \t]*)(?!null\b)"
                rf"(?:({QUOTE}).*?\3|(?:(?:basic|bearer)[ \t]+)?[^\s,{{}}\[\]\"']+)"),
     lambda match: match[1] or match[2] + "***"),
    (re.compile(r"(?i)(\bbearer[ \t]+)[\w.~+/=-]{8,}"), r"\1***"),
    (re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]*"), "***"),
    (re.compile(r"(://[^\s/:@]*:)[^\s/@]+@"), r"\1***@"),
)


def masked(output: str) -> str:
    """Build output with its secrets taken out, before it is saved or shown: an app that logs its environment at
    startup puts them in a failed build's last lines. It knows the usual ways to write one, and the value of each
    environment variable named like one, unless that is a plain word such as postgres or shorter than 8, as the 4096 of
    MAX_TOKENS is; a secret under another name stays."""
    values = {value for name, value in os.environ.items() if re.search(SECRET_NAME, name, re.I)
              and len(value) >= 8 and not value.isalpha()}
    for value in sorted(values, key=len, reverse=True):
        output = output.replace(value, "***")
    for pattern, replacement in SECRETS:
        output = pattern.sub(replacement, output)
    return output


def build_folder(project: Path) -> Path:
    return project / ("build" if gradle_build_file(project) else "target")


def frontend_advice(output: str) -> str:
    """What to do about a failed JavaScript build, or "": each goal has a flag of its own."""
    failed = FRONTEND.search(output)
    if not failed:
        return ""
    tool = re.sub(r"^install-(?:node-and-)?", "", failed[1])
    flags = " ".join(f"-Dskip.{name}=true" for name in (tool, FRONTEND_INSTALLS.get(tool)) if name)
    return (f"\nThe JavaScript build failed, not the Java code: what {tool} printed is in the output. Fix it, or leave it "
            f"out of this run with MAVEN_ARGS=\"{flags}\", unless the Java code or its tests need the files it makes.")


def failure(project: Path, headline: str, output: str) -> str:
    """The message for a failed build: the known causes found anywhere in its output and where the whole output was
    saved, since the last lines are often only the build tool's stack trace. HARNESS_BUILD_LOG names the file."""
    log = Path(os.environ.get("HARNESS_BUILD_LOG") or build_folder(project) / "harness-build.log")
    log.parent.mkdir(parents=True, exist_ok=True)
    causes = "".join(f"\n{advice}" for signature, advice in KNOWN_FAILURES if signature in output)
    causes += frontend_advice(output)
    output = masked(output)
    log.write_text(output, encoding="utf-8")
    return f"ERROR: {headline}{causes}\nFull build output: {log}\nIts last lines:\n{output[-3000:]}"


def build(project: Path, *args: str) -> tuple[int, str]:
    # A test run isn't quiet: when no test ran, only the build tool's own lines say why.
    quiet = [] if "test" in args else ["-q"]
    if gradle_build_file(project):
        command = [str(project / "gradlew.bat")] if os.name == "nt" else ["./gradlew"]
        command += quiet
    else:
        command = [str(project / "mvnw.cmd")] if os.name == "nt" else ["./mvnw"]
        command += [*quiet, "-B"]

    def run(command: list[str]) -> tuple[int, str]:
        result = subprocess.run([*command, *args], cwd=project, capture_output=True, text=True,
                                encoding="utf-8", errors="replace")
        return result.returncode, result.stdout + result.stderr

    code, output = run(command)
    if code != 0 and quiet and FRONTEND.search(output):
        # It logs what npm prints, a linter's findings included, as information, which -q hides.
        code, output = run([part for part in command if part not in quiet])
    return code, output


@contextlib.contextmanager
def nullaway_only(project: Path, errors_too: bool = False):
    """Error Prone's other checks off while the block runs, the build file put back after. On a real codebase a
    compile with NullAway alone took 74 s against 236 s with every default check. errors_too leaves on the ones that
    fail the build, which cost little: 48 s against 45 s on another. A build file the harness didn't write is left as
    it is, only slower."""
    gradle = gradle_build_file(project) is not None
    path = project / ("gradle/harness.gradle" if gradle else "pom.xml")
    off = "AllWarnings" if errors_too else "AllChecks"
    anchor, replacement = (("options.errorprone {", f"options.errorprone {{\n        disable{off} = true") if gradle
                           else ("-Xplugin:ErrorProne ", f"-Xplugin:ErrorProne -XepDisable{off} "))
    original = path.read_bytes() if path.is_file() else None
    text = original.decode("utf-8") if original is not None else ""
    if text.count(anchor) != 1:
        yield
        return
    path.write_bytes(text.replace(anchor, replacement).encode("utf-8"))
    try:
        yield
    finally:
        path.write_bytes(original)


def choices(project: Path) -> dict[str, str]:
    """The level of each rule the team's file names."""
    file = project / RULE_CHOICES
    lines = file.read_text(encoding="utf-8-sig", errors="replace").splitlines() if file.is_file() else []
    return {choice[1]: choice[2] for choice in map(CHOICE.fullmatch, lines) if choice}


def never_recorded_failures(output: str, levels: dict[str, str]) -> list[str]:
    """The failed rules, when every one is a rule that is never recorded or that the team set to error; else none, and
    the failure stops."""
    failed = sorted({f"{match[1] or match[3]}.{match[2] or match[4]}" for match in FAILED_RULE.finditer(output)})
    return failed if failed and all(
        rule.split(".")[1] in NEVER_RECORDED or levels.get(rule) == "error" for rule in failed) else []


def unrecorded_violations(output: str) -> list[tuple[str, str]]:
    """Each violation ArchUnit lists under a failed rule, once: Maven prints a failure twice, Gradle indents it."""
    found: list[tuple[str, str]] = []
    matches = list(FAILED_RULE.finditer(output))
    for index, match in enumerate(matches):
        rule = f"{match[1] or match[3]}.{match[2] or match[4]}"
        block = output[match.end():matches[index + 1].start() if index + 1 < len(matches) else len(output)]
        for line in block.splitlines():
            violation = re.sub(r" in \(\w+\.java:\d+\)$", "", line.strip())
            if re.match(r"[A-Z][\w ]* <", violation) and (rule, violation) not in found:
                found.append((rule, violation))
    return found


def recording_tests(project: Path) -> list[str]:
    """The test classes that record. A BuildSetupTests or ConfigurationKeysTests from before its record existed, which
    the installer leaves alone when the team edited it, can only fail."""
    build_tests = [name for name in BUILD_TESTS if any("RuleChoices" in path.read_text(encoding="utf-8", errors="replace")
                                                       for path in (project / "src" / "test").rglob(name))]
    return [name.removesuffix(".java") for name in (*RULE_TESTS, *build_tests)]


def declared_rules(project: Path, tests: Iterable[str]) -> set[str]:
    """The rules in the project's copies of these test classes, as CodeRulesTests.timeComesFromAClock."""
    return {f"{name}.{rule}" for name in tests for path in (project / "src" / "test").rglob(name + ".java")
            for rule in RULE.findall(java_code(path.read_text(encoding="utf-8", errors="replace")))}


def test_reports(project: Path) -> dict[Path, tuple[int, int]]:
    """Each JUnit XML report under the project, wherever its build writes them, with what changes when a run writes it
    again. A module of its own is left out: its rules are not this project's."""
    found = {}
    for folder, children, files in os.walk(project):
        children[:] = [child for child in children if child not in {"src", "node_modules", ".git", ".gradle"}
                       and not any((Path(folder) / child / build).exists()
                                   for build in ("pom.xml", "build.gradle", "build.gradle.kts"))]
        for name in files:
            if name.startswith("TEST-") and name.endswith(".xml"):
                with contextlib.suppress(FileNotFoundError):  # a link to nothing
                    state = (Path(folder) / name).stat()
                    found[Path(folder) / name] = (state.st_mtime_ns, state.st_size)
    return found


def rules_run(project: Path, before: dict[Path, tuple[int, int]]) -> tuple[set[str], set[str]]:
    """The rules that ran and the ones that were skipped, from the reports written since before: an older report says
    nothing about this run."""
    ran, skipped = set(), set()
    for report, state in test_reports(project).items():
        if before.get(report) == state:
            continue
        try:
            cases = list(ElementTree.parse(report).iter("testcase"))
        except ElementTree.ParseError:
            continue  # a report a killed fork left half-written proves nothing
        for case in cases:
            # Gradle writes rule(), and a display name generator can put words before it.
            rule = re.split(r"\W", re.split(r"[\[({]", case.get("name", ""))[0])[-1]
            (ran if case.find("skipped") is None else skipped).add(
                f"{case.get('classname', '').rsplit('.', 1)[-1]}.{rule}")
    return ran, skipped - ran


def checked(project: Path, tests: Iterable[str], before: dict[Path, tuple[int, int]], output: str) -> set[str]:
    """The rules of these test classes that this run checked. One the reports don't name stops: the build left
    it out, and a record from an earlier run would make that read as a pass."""
    ran, skipped = rules_run(project, before)
    declared = declared_rules(project, tests)
    missing = sorted(declared - ran - skipped)
    if missing:
        which = (" and ".join(sorted({rule.split(".")[0] for rule in missing})) if len(missing) == len(declared) else
                 f"{len(missing)} of {len(declared)} rules")
        named = "" if len(missing) == len(declared) else f" ({', '.join(missing)})"
        sys.exit(failure(project, f"{which} didn't run{named}, so nothing shows what they would find. Something in the "
                         "build skips them, such as skipTests, a test group, an exclude or a stop at the first "
                         "failed test in the build file, or it writes no JUnit XML reports that name the test "
                         "methods.", output))
    if declared & skipped:
        print(f"Not checked (skipped in the test run): {', '.join(sorted(declared & skipped))}")
    return declared & ran


def steps(project: Path) -> dict[str, tuple[str, ...]]:
    """The build arguments for each step. gradle/harness.gradle turns -Pharness.record=true into the record flags,
    since Gradle passes no -D to the test JVM; --rerun stops Gradle skipping a test run it thinks is up to date. A build
    that stops at the first failure still runs every rule: the script switches failFast off, and Surefire has a property."""
    record_modules = () if (project / MODULITH_STORE).exists() else (
        "-Pharness.record=true" if gradle_build_file(project) else f"-D{RECORD_FLAG}",)
    if gradle_build_file(project):
        return {"compile": ("compileJava",), "plain": ("testClasses",),
                "rules": ("test", "--rerun", *(part for name in recording_tests(project) for part in ("--tests", f"*.{name}")),
                          "-Pharness.record=true"),
                "modules": ("test", "--rerun", "--tests", "*.ModuleBoundariesTests", *record_modules)}
    return {"compile": ("compile", *SKIP_FORMAT_CHECK),
            "plain": ("test", "-Djunit.platform.execution.dryRun.enabled=true", *SKIP_FORMAT_CHECK),
            "rules": ("test", "-Dtest=" + ",".join(recording_tests(project)),
                      "-Darchunit.freeze.store.default.allowStoreCreation=true", "-Dharness.store.record=true",
                      *ONE_AT_A_TIME, "-Dsurefire.failIfNoSpecifiedTests=false", "-Dsurefire.skipAfterFailureCount=0",
                      *SKIP_FORMAT_CHECK),
            "modules": ("test", "-Dtest=ModuleBoundariesTests", "-Dsurefire.failIfNoSpecifiedTests=false",
                        *SKIP_FORMAT_CHECK, *record_modules)}


def wrapper_and_verify(project: Path) -> tuple[str, str]:
    return ("./gradlew", "./gradlew build") if gradle_build_file(project) else ("./mvnw", "./mvnw verify")


def record_module_violations(project: Path) -> set[str]:
    """Records the module-boundary violations, and returns the rules it checked."""
    if not any((project / "src" / "test").rglob(BOUNDARY_TEST)):
        print("Module boundaries: not checked, since the project has no ModuleBoundariesTests. apply_harness.py --modules adds it")
        return set()
    level = choices(project).get(BOUNDARY_RULE, "new-only")
    if level not in ("new-only", "advice"):
        print(f"Spring Modulith: {BOUNDARY_RULE} is set to {level}, so its violations aren't recorded")
        return set()
    store = project / MODULITH_STORE
    rerun, before = store.exists(), test_reports(project)
    code, output = build(project, *steps(project)["modules"])
    if code != 0:
        sys.exit(failure(project, "ModuleBoundariesTests failed while recording today's module-boundary violations."
                         + (f" A rerun adds none to {MODULITH_STORE}: fix the new ones. If the team accepts all of "
                            "today's, or a harness update added the check, delete that file and run this again, or "
                            "accept what every rule finds with --adopt."
                            if rerun else ""), output))
    ran = checked(project, [BOUNDARY_TEST.removesuffix(".java")], before, output)
    count = len(store.read_text(encoding="utf-8").splitlines()) if store.exists() else 0
    print(f"Spring Modulith: recorded {count} module-boundary violations in {MODULITH_STORE}")
    return ran


def record_rule_violations(project: Path) -> set[str]:
    """Records the violations of the other rules, and returns the rules it checked."""
    # Gradle, unlike Surefire here, fails a run whose --tests match no class.
    if gradle_build_file(project) and not any(any((project / "src" / "test").rglob(name + ".java"))
                                              for name in recording_tests(project)):
        return set()
    before = test_reports(project)
    code, output = build(project, *steps(project)["rules"])
    unrecorded = never_recorded_failures(output, choices(project)) if code != 0 else []
    if code != 0 and not unrecorded:
        new = sorted({f"{match[1] or match[3]}.{match[2] or match[4]}" for match in FAILED_RULE.finditer(output)})
        sys.exit(failure(project, "the rule tests failed while recording today's violations"
                         + (f": {', '.join(new)}" if new else "") + ". A rule recorded before takes no new ones: fix "
                         "those. If the team accepts everything there is today, run this with --adopt.", output))
    ran = checked(project, recording_tests(project), before, output)
    if unrecorded:
        print(f"Not recorded (fix these): {', '.join(unrecorded)}")
        for rule, violation in unrecorded_violations(output):
            print(f"  {rule}: {violation}")
    index = project / ARCHUNIT_STORE / "stored.rules"
    if index.is_file():
        # ArchUnit writes this one file with the machine's own line endings.
        index.write_bytes(index.read_bytes().replace(b"\r\n", b"\n"))
    print("ArchUnit: recorded today's violations in src/test/resources/archunit_store")
    # A rule at warn records nothing, and one at advice nothing new, so its report is the only trace of what it found.
    for report in sorted((build_folder(project) / "harness-warnings").rglob("*.txt")):
        heading = report.read_text(encoding="utf-8").split("\n", 1)[0]
        if " accepted: " not in heading:
            print(f"Only reported: {heading.partition('. ')[0]}, listed in {report.relative_to(project).as_posix()}")
    problems = {record.stem: len(record.read_text(encoding="utf-8").splitlines())
                for record in sorted((project / HARNESS_STORE).glob("*.txt"))}
    if problems:
        print(f"Build and configuration: {sum(problems.values())} problems are recorded in {HARNESS_STORE}")
        for rule, count in problems.items():
            if count:
                print(f"  {rule}: {count}")
    return ran


def not_enforced(project: Path, ran: set[str]) -> str:
    """Why the project's own build wouldn't fail on the rules this run checked, or "". JUnit's dry run picks the tests
    as that build does and runs none; a JUnit too old for it runs them, which shows the same. Gradle's --tests keeps to
    the build's own filters, so the run before showed that already."""
    if not ran:
        return ""
    before = test_reports(project)
    code, output = build(project, *steps(project)["plain"])
    selected = ran if gradle_build_file(project) and code == 0 else set().union(*rules_run(project, before))
    left_out = sorted({rule.split(".")[0] for rule in ran - selected})
    if not left_out:
        return ""
    kept = "What was recorded is in place"
    if code != 0:
        return failure(project, f"the project's own build fails with the harness in it. {kept}: fix the build and run "
                       "this again.", output)
    _, verify = wrapper_and_verify(project)
    return (f"ERROR: {verify} doesn't run {', '.join(left_out)}, so it passes whatever their rules would find. {kept}: "
            "let the build run these classes and run this again. Look at Surefire's includes, excludes and groups, or "
            "skipTests. Where it lists <includes>, add "
            + "".join(f"<include>**/{name}.java</include>" for name in left_out) + ".")


def records(project: Path) -> dict[Path, bytes]:
    """Every file baseline.py records in, with its content. ArchUnit's store can hold the team's own rules too."""
    stores = [project / store for store in (ARCHUNIT_STORE, HARNESS_STORE, MODULITH_STORE)]
    return {path: path.read_bytes() for store in stores for path in (store, *store.rglob("*")) if path.is_file()}


def remove_records(project: Path) -> None:
    for path in records(project):
        path.unlink()


def rule_names(test_sources: list[Path]) -> list[tuple[str, str, str]]:
    """(test class, rule method, start of a because text) for each reason a rule gives in the harness's rule tests."""
    found = []
    for source in test_sources:
        text = source.read_text(encoding="utf-8", errors="replace")
        # Up to the next test, not to a closing brace at some depth: the project's formatter chose the indentation.
        for method in re.finditer(r"@Test\s+void (\w+)\(\)(.*?)(?=@Test\b|\Z)", text, re.S):
            for because in re.findall(r'\.because\(\s*"([^"]{1,60})', method.group(2)):
                found.append((source.stem, method.group(1), because))
    return found


def archunit_index(project: Path) -> tuple[list[str], list[str]]:
    """The lines of ArchUnit's index: the harness's rules, known by their reason, and the rest, such as the team's own."""
    index = project / ARCHUNIT_STORE / "stored.rules"
    reasons = [because for _, _, because in rule_names(
        [path for name in RULE_TESTS for path in (project / "src" / "test").rglob(name)])]
    ours, rest = [], []
    for line in index.read_text(encoding="utf-8").splitlines() if index.is_file() else []:
        # A properties file puts a backslash before each space and colon.
        (ours if any(because in line.replace("\\", "") for because in reasons) else rest).append(line)
    return ours, rest


def adopted_before(project: Path) -> bool:
    return bool(archunit_index(project)[0]) or any(path.parent != project / ARCHUNIT_STORE for path in records(project))


def forget_records(project: Path) -> None:
    """Removes what baseline.py recorded and leaves the team's own ArchUnit records."""
    store = project / ARCHUNIT_STORE
    ours, rest = archunit_index(project)
    for path in records(project):
        if path.parent != store:
            path.unlink()
    for line in ours:
        (store / line.rsplit("=", 1)[1].strip()).unlink(missing_ok=True)
    if ours:
        (store / "stored.rules").write_text("".join(line + "\n" for line in rest), encoding="utf-8", newline="")


@contextlib.contextmanager
def all_or_nothing(project: Path, keep_partial: bool):
    """The records as they were when the block stops: half of them would make the next run an update of an adoption
    that never finished."""
    before = records(project)
    try:
        yield
    except BaseException:
        if not keep_partial:
            remove_records(project)
            for path, content in before.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
        raise


def null_checks(project: Path) -> str:
    """What decides which null errors the build finds: NullAway's version and the packages it checks. "" without it."""
    # On Gradle, a build's own NullAway is in its build file, and the harness's in its script.
    build_files = ([project / "gradle/harness.gradle", gradle_build_file(project)] if gradle_build_file(project)
                   else [project / "pom.xml"])
    text = "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in build_files if path.is_file())
    return " ".join(sorted({"".join(found) for found in NULL_CHECK.findall(text)})) if "NullAway:" in text else ""


def recorded_null_checks(project: Path) -> str:
    record = project / HARNESS_STORE / NULL_CHECKS
    return record.read_text(encoding="utf-8").strip() if record.is_file() else ""


def ask_the_team(project: Path, adopted: bool) -> None:
    """Puts the trade-offs to the team. A first adoption sets each it finds to warn, without a reason, which keeps it an
    open question; a later run changes no level, and names the questions nobody answered."""
    file = project / RULE_CHOICES
    levels, found = choices(project), []
    for rule in TRADE_OFFS:
        record = project / HARNESS_STORE / f"{rule}.txt"
        problems = record.read_text(encoding="utf-8").splitlines() if record.is_file() else []
        # Only the tests' schema is a trade-off: Hibernate changing the production schema is a mistake.
        if problems and rule not in levels and (not rule.endswith(".schemaComesFromMigrations")
                                                or all(problem.startswith("src/test/") for problem in problems)):
            found.append(rule)
    if adopted:
        if found:
            print(f"Recorded, and the team can accept them with a reason in {RULE_CHOICES}, at warn: {', '.join(found)}")
        found = []
    log_checks = any("RuleChoices" in path.read_text(encoding="utf-8", errors="replace")
                     for path in (project / "src" / "test").rglob("LogLeakCheck.java"))
    if log_checks and not adopted and EMAIL_IN_LOGS not in levels:
        found.append(EMAIL_IN_LOGS)
    if found:
        # As bytes: a reason saved in another encoding stays as the team wrote it.
        text = file.read_bytes() if file.is_file() else CHOICES_HEADER.encode()
        line_end = b"\r\n" if b"\r\n" in text else b"\n"
        text += b"" if not text or text.endswith(b"\n") else line_end
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text + b"".join(f"{rule}=warn".encode() + line_end for rule in found))
    lines = file.read_text(encoding="utf-8-sig", errors="replace").splitlines() if file.is_file() else []
    undecided = [line.strip().removesuffix("=warn") for line in lines
                 if CHOICE.fullmatch(line) and line.strip().endswith("=warn")]
    if undecided:
        print(f"To decide with the team: accept each in {RULE_CHOICES} by adding a reason, or fix it and delete its line.")
        for rule in undecided:
            print(f"  {rule}")
    if log_checks and not adopted:
        print("Log leaks aren't checked yet: they show when the whole test suite runs. A credential in the logs fails it.")


def mark_null_errors(project: Path, dry_run: bool) -> set[Path]:
    """Marks what NullAway rejects, once: code that fails under a check that ran before is new, and stops. Returns the
    files with an error of Error Prone's that it only lists."""
    checked_before = null_checks(project) and recorded_null_checks(project) == null_checks(project)
    # A mark goes on each method or constructor with an error, so the rest of its class stays checked. An error
    # outside a method, or one a method mark didn't silence, marks the class on the next round.
    marked: dict[Path, list[str]] = {}
    errors: dict[Path, str] = {}
    bugs: list[str] = []
    for number in range(MAX_ROUNDS):
        with nullaway_only(project, errors_too=number == 0):
            code, output = build(project, *steps(project)["compile"])
        found = nullaway_errors(output)
        errors = {**{path: lines[0] for path, lines in found.items()}, **errors}
        if number == 0:
            bugs = other_errors(output, project)
            if bugs:
                print("Not recorded (fix these before the build compiles): Error Prone")
                print("\n".join(map(masked, bugs)))
            if bugs and not found:
                continue
        if code == 0 or not found:
            break
        if checked_before and not dry_run:
            sys.exit("ERROR: NullAway rejects code that is new since this ran before:\n" + "\n".join(
                f"  {shown(path, project)}:{masked(line)}" for path in sorted(found) for line in found[path])
                + "\nAdd @Nullable where null is meant and handle it. @NullUnmarked is for code older than the harness.")
        progress = False
        for path in sorted(found):
            with path.open(encoding="utf-8", newline="") as source:
                marks = mark_errors(source.read(), [int(error.split(":")[0]) for error in found[path]])
            if marks is None:
                continue
            if not dry_run:
                path.write_text(marks.source, encoding="utf-8", newline="")
            marked[path] = ["class"] if "class" in marks.names else [*marked.get(path, []), *marks.names]
            progress = True
        if dry_run:
            break
        if not progress:
            sys.exit("ERROR: NullAway still fails in classes that are already marked:\n"
                     + "\n".join(f"  {path}" for path in sorted(found)))

    print(marks_summary(marked, project, "would mark" if dry_run else "marked"))
    # Why each file was marked, for whoever settles it later: the mark itself says nothing.
    if marked:
        print("NullAway: first error per file")
        for path in sorted(marked):
            print(f"  {shown(path, project)}:{masked(errors.get(path, '?: not reported'))}")
    if code != 0 and not dry_run:
        sys.exit(failure(project, "the project still doesn't compile, for reasons other than NullAway.", output))
    return {project / (bug.partition(".java:")[0] + ".java") for bug in bugs}


def touch(files: set[Path]) -> None:
    """Makes Maven compile them again: it would reuse classes compiled with the check off, and hide the errors."""
    for path in filter(Path.is_file, files):
        path.touch()


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0], allow_abbrev=False)
    parser.add_argument("project")
    parser.add_argument("--dry-run", action="store_true", help="Report the classes NullAway rejects without changing them")
    parser.add_argument("--adopt", action="store_true", help="Forget the records and accept everything the rules find "
                                                             "today, as on the first run. For the team to decide")
    parser.add_argument("--keep-partial", action="store_true", help="Leave what was recorded when a step fails. For "
                                                                    "assess.py, which reports it")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    project = Path(args.project).resolve()
    ran_file = build_folder(project) / RULES_RAN
    if args.dry_run:
        touch(mark_null_errors(project, dry_run=True))
        return
    ran_file.unlink(missing_ok=True)
    with all_or_nothing(project, args.keep_partial):
        if args.adopt:
            forget_records(project)
        adopted = adopted_before(project)
        listed = mark_null_errors(project, dry_run=False)
        # Gradle compiles again when the build file changes, and would stop at what mark_null_errors listed.
        try:
            with nullaway_only(project):
                ran = record_rule_violations(project) | record_module_violations(project)
        finally:
            touch(listed)
        if null_checks(project):
            record = project / HARNESS_STORE / NULL_CHECKS
            record.parent.mkdir(parents=True, exist_ok=True)
            record.write_text(null_checks(project) + "\n", encoding="utf-8", newline="")
        ask_the_team(project, adopted)
    goal = format_goal(project)
    wrapper, verify = wrapper_and_verify(project)
    code, output = build(project, goal) if goal else (0, "")
    if code != 0:
        sys.exit(failure(project, f"{goal} failed, so the marked classes may not be formatted. The NullAway marks "
                         f"and the ArchUnit record are in place; fix the formatter error, rerun {wrapper} {goal}, then "
                         "commit.", output))
    ran_file.parent.mkdir(exist_ok=True)
    ran_file.write_text("".join(rule + "\n" for rule in sorted(ran)), encoding="utf-8")
    if not args.keep_partial:
        # The errors listed above would stop the compile, and say nothing about which tests the build picks.
        with nullaway_only(project) if listed else contextlib.nullcontext():
            problem = not_enforced(project, ran)
        touch(listed)
        if problem:
            sys.exit(problem)
    print(f"\nNext: {verify}, then commit the marked classes, archunit_store, harness_store, modulith_store and "
          "harness-rules.properties.")


if __name__ == "__main__":
    main()
