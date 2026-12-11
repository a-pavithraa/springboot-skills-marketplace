#!/usr/bin/env python3
"""Align a new progen project with the harness rules, before the harness gates run on it.

  python3 align_progen_project.py /path/to/project

Each edit matches exact generated text: an edit that no longer matches is reported and skipped, because a later
progen may generate different code. Records that would print a credential get a toString that masks it, whatever
their text.
Run it on a new project only. Exit codes: 0 every edit applied or already done, 1 at least one didn't match.
"""

import re
import sys
from pathlib import Path

NULLABLE_IMPORT = "import org.jspecify.annotations.Nullable;\n"
NULLABLE_RETURNS = {
    "AuthUtils.java": ("public static Long getCurrentUserId()",),
    "TokenHelper.java": ("public String getToken(HttpServletRequest request)",
                         "public String getUsernameFromToken(String token)"),
}
EMAIL_LOGS = {
    "AuthController.java": ('LOG.info("Login request for email: {}", req.email());', 'LOG.info("Login request");'),
    "UserRestController.java": ('LOG.info("Registration request for email: {}", req.email());',
                                'LOG.info("Registration request");'),
}
# progen's own ArchUnitTests wants entities package-private, and only users/ uses this one.
PUBLIC_ENTITY = ("public class UserEntity", "class UserEntity")
# BaseEntity's @CreatedDate sets createdAt, so this call (CodeRulesTests.timeComesFromAClock) can go.
CREATED_AT_NOW = "        user.setCreatedAt(Instant.now());\n"
INSTANT_IMPORT = "import java.time.Instant;\n"
CATCH_ALL = re.compile(r'return handleException\(e, "Internal Server Error", List\.of\(e\.getMessage\(\)\),\s*'
                       r'HttpStatus\.INTERNAL_SERVER_ERROR\);')
GENERIC_RESPONSE = ('return ProblemDetail.forStatusAndDetail(HttpStatus.INTERNAL_SERVER_ERROR, '
                    '"Something went wrong");')
DUPLICATE_LOG = '        LOG.error("Error:", e);\n'
HANDLER_LOGGER = '    private static final Logger LOG = LoggerFactory.getLogger(GlobalExceptionHandler.class);\n\n'
HANDLER_IMPORTS = "import org.slf4j.Logger;\nimport org.slf4j.LoggerFactory;\n"

TEMPLATE_PACKAGE = '"dev.sivalabs.feedbackhub"'
JWT_SECRET = re.compile(r"^app\.jwt\.secret=(?!\$\{)(.+)$", re.M)
JWT_FROM_ENV = "app.jwt.secret=${JWT_SECRET}"
COMPOSE_PASSWORD = "      SPRING_DATASOURCE_PASSWORD: postgres\n"
COMPOSE_JWT = "      JWT_SECRET: ${JWT_SECRET:?set JWT_SECRET}\n"
SEED_USERS = re.compile(r"\n+(insert into users\b.*)", re.S | re.I)
LOCAL_SEED = "src/main/resources/db/local/R__local_users.sql"
LOCAL_FLYWAY = "spring.flyway.locations=classpath:/db/migration,classpath:/db/local\n"

# The words CodeRulesTests.recordsKeepSecretsOutOfToString reads as a credential.
SECRET_WORDS = {"password", "passwd", "secret", "secrets", "apikey", "credential", "credentials", "privatekey",
                "token", "jwt", "authorization", "bearer"}
CAMEL_CASE_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|[_-]")
RECORD = re.compile(r"^(?P<indent>[ \t]*)(?:(?:public|protected|private|static|final)\s+)*record\s+(?P<name>\w+)"
                    r"\s*(?:<[^>]*>)?\s*\(", re.M)


def nullable_returns(text: str, signatures: tuple[str, ...]) -> tuple[str, list[str]]:
    missed = []
    for signature in signatures:
        declared = re.sub(r"(public (?:static )?)", r"\1@Nullable ", signature, count=1)
        if signature in text:
            text = text.replace(signature, declared)
        elif declared not in text:
            missed.append(signature)
    if "@Nullable" in text and NULLABLE_IMPORT not in text:
        text = re.sub(r"^import (?!static)", NULLABLE_IMPORT + "import ", text, count=1, flags=re.M)
    return text, missed


def replaced(text: str, old: str, new: str) -> tuple[str, list[str]]:
    if old in text:
        return text.replace(old, new), []
    return text, [] if new in text else [old]


def without_created_at(text: str) -> tuple[str, list[str]]:
    if CREATED_AT_NOW not in text:
        return text, [CREATED_AT_NOW.strip()] if "Instant.now()" in text else []
    text = text.replace(CREATED_AT_NOW, "")
    if not re.search(r"\bInstant\b", text.replace(INSTANT_IMPORT, "")):
        text = text.replace(INSTANT_IMPORT, "")
    return text, []


def safe_handler(text: str) -> tuple[str, list[str]]:
    if GENERIC_RESPONSE in text:
        return text, []
    if not CATCH_ALL.search(text):
        return text, ["the catch-all handler"]
    text = CATCH_ALL.sub(GENERIC_RESPONSE, text)
    for line in (DUPLICATE_LOG, HANDLER_LOGGER, HANDLER_IMPORTS):
        text = text.replace(line, "")
    return text, []


def names_a_secret(name: str) -> bool:
    words = [word.lower() for word in CAMEL_CASE_BOUNDARY.split(name) if word]
    return any(word in SECRET_WORDS or (i + 1 < len(words) and word + words[i + 1] in SECRET_WORDS)
               for i, word in enumerate(words))


def closing(text: str, start: int, opening: str, close: str) -> int:
    """Index of the bracket that closes the one at start, skipping string and char literals."""
    depth, i = 0, start
    while i < len(text):
        char = text[i]
        if char in "\"'":
            i += 1
            while i < len(text) and text[i] != char:
                i += 2 if text[i] == "\\" else 1
        elif char == opening:
            depth += 1
        elif char == close:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ValueError(f"unbalanced {opening} at {start}")


def component_names(header: str) -> list[str]:
    parts, depth, current = [], 0, ""
    for char in header:
        depth += char in "(<"
        depth -= char in ")>"
        if char == "," and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += char
    parts.append(current)
    return [re.search(r"(\w+)\s*$", part.strip()).group(1) for part in parts if part.strip()]


def masked_to_strings(text: str) -> tuple[str, list[str]]:
    """Give each record that would print a credential a toString that prints *** in its place."""
    for match in reversed(list(RECORD.finditer(text))):
        header_end = closing(text, match.end() - 1, "(", ")")
        names = component_names(text[match.end():header_end])
        if not any(names_a_secret(name) for name in names):
            continue
        brace = text.index("{", header_end)
        body_end = closing(text, brace, "{", "}")
        indent, inner = match["indent"], match["indent"] + "    "
        # Only the record's own toString counts, not one of a record nested in it.
        if re.search(rf"^{re.escape(inner)}(?:public\s+)?String\s+toString\s*\(", text[brace:body_end], re.M):
            continue
        shown = ", ".join(f"{name}=***" if names_a_secret(name) else f'{name}=" + {name} + "' for name in names)
        method = (f"{inner}@Override\n{inner}public String toString() {{\n"
                  f'{inner}    return "{match["name"]}[{shown}]";\n{inner}}}\n')
        body = text[brace + 1:body_end]
        body = f"\n\n{method}{indent}" if not body.strip() else f"\n\n{method}{body}"
        text = text[:brace + 1] + body + text[body_end:]
    return text, []


def application_package(sources: list[Path]) -> str | None:
    for path in sources:
        text = path.read_text(encoding="utf-8")
        if "@SpringBootApplication" in text:
            found = re.search(r"^package\s+([\w.]+);", text, re.M)
            return found.group(1) if found else None
    return None


def rewrite(project: Path, path: Path, apply_fix) -> list[str]:
    original = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    text, missed = apply_fix(original)
    if text != original:
        path.write_text(text, encoding="utf-8", newline="\n")
        print(f"changed  {path.relative_to(project).as_posix()}")
    return missed


def add_property(project: Path, path: Path, line: str):
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if line.split("=")[0] + "=" in text:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + ("" if not text or text.endswith("\n") else "\n") + line, encoding="utf-8", newline="\n")
    print(f"changed  {path.relative_to(project).as_posix()}")


def secret_from_environment(project: Path) -> list[str]:
    """Read the JWT secret from JWT_SECRET; the generated one stays for the local profile and the tests only."""
    resources = project / "src/main/resources"
    properties = resources / "application.properties"
    text = properties.read_text(encoding="utf-8") if properties.exists() else ""
    found = JWT_SECRET.search(text)
    if found is None:
        return [] if JWT_FROM_ENV in text else ["app.jwt.secret in application.properties"]
    rewrite(project, properties, lambda current: (JWT_SECRET.sub(JWT_FROM_ENV, current), []))
    for profile in (resources / "application-local.properties",
                    project / "src/test/resources/application-test.properties"):
        add_property(project, profile, f"app.jwt.secret={found.group(1)}\n")
    compose = project / "compose.yml"
    if compose.exists():
        rewrite(project, compose, lambda current: replaced(current, COMPOSE_PASSWORD, COMPOSE_PASSWORD + COMPOSE_JWT))
    return []


def local_seed_users(project: Path) -> list[str]:
    """Seed the sample users, whose passwords are public, in the local profile only, not in every environment."""
    migration = next((project / "src/main/resources/db/migration").glob("V001__*users*.sql"), None)
    if migration is None:
        return ["the V001 users migration (not found)"]
    found = SEED_USERS.search(migration.read_text(encoding="utf-8").replace("\r\n", "\n"))
    if found is None:
        return [] if (project / LOCAL_SEED).exists() else [f"the insert into users in {migration.name}"]
    seed = project / LOCAL_SEED
    seed.parent.mkdir(parents=True, exist_ok=True)
    seed.write_text(found.group(1).rstrip() + "\n", encoding="utf-8", newline="\n")
    print(f"added    {LOCAL_SEED}")
    rewrite(project, migration, lambda text: (text[:SEED_USERS.search(text).start()].rstrip() + "\n", []))
    add_property(project, project / "src/main/resources/application-local.properties", LOCAL_FLYWAY)
    return []


def fix(project: Path) -> int:
    main = sorted((project / "src" / "main" / "java").rglob("*.java"))
    sources = {path.name: path for path in main}
    fixes = {name: (lambda text, wanted=signatures: nullable_returns(text, wanted))
             for name, signatures in NULLABLE_RETURNS.items()}
    fixes |= {name: (lambda text, edit=edit: replaced(text, *edit)) for name, edit in EMAIL_LOGS.items()}
    fixes["GlobalExceptionHandler.java"] = safe_handler
    fixes["UserEntity.java"] = lambda text: replaced(text, *PUBLIC_ENTITY)
    fixes["UserService.java"] = without_created_at
    skipped = []
    for name, apply_fix in fixes.items():
        path = sources.get(name)
        if path is None:
            skipped.append(f"{name} (not found)")
            continue
        skipped += [f"{name}: no match for {item}" for item in rewrite(project, path, apply_fix)]
    for path in main:
        rewrite(project, path, masked_to_strings)

    base_package = application_package(main)
    arch_tests = next((project / "src" / "test" / "java").rglob("ArchUnitTests.java"), None)
    if arch_tests is not None and base_package:
        rewrite(project, arch_tests, lambda text: (text.replace(TEMPLATE_PACKAGE, f'"{base_package}"'), []))
    skipped += secret_from_environment(project)
    skipped += local_seed_users(project)
    for item in skipped:
        print(f"skipped  {item}")
    return 1 if skipped else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(fix(Path(sys.argv[1]).resolve()))
