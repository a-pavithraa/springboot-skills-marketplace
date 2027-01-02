"""The settings that change one of Spring's defaults for the whole app, as AGENTS.md states them.

Each setting here hides: nothing in the code that relies on the default points to it, and a test written on the wrong
assumption still passes. A setting the first test run gives away, such as a wrapped response body, doesn't belong here.
"""
import re
from pathlib import Path

HEADING = "## Where this app differs from Spring's defaults"
BEGIN, END = "<!-- differences:begin -->", "<!-- differences:end -->"
BLOCK = re.compile(rf"{re.escape(BEGIN)}.*?{re.escape(END)}\n+", re.S)
INTRO = ("The harness found these in the code and updates them when it is applied again. Nothing at the code they change "
         "points to them, and a test that assumes the default still passes.")

STRING = r'"""[\s\S]*?"""|"(?:[^"\\\n]|\\.)*"'
STRING_OR_COMMENT = re.compile(rf"(?P<string>{STRING})|/\*[\s\S]*?\*/|//[^\n]*")

MULTICASTER = "applicationEventMulticaster"
MULTICASTER_BEAN = re.compile(
    rf'@Bean\b[^{{;]*?(?:"{MULTICASTER}"|\b{MULTICASTER}\s*\()|@Component\s*\(\s*(?:value\s*=\s*)?"{MULTICASTER}"')
DELIVERS_ITSELF = re.compile(r"\b(?:void|fun)\s+multicastEvent\s*\(")
GETS_AN_EXECUTOR = re.compile(r"\bsetTaskExecutor\s*\(|\btaskExecutor\s*=[^=]")
ENTITY = re.compile(r"@Entity\b[\s\S]*?\bclass\s+(\w+)")
HIDES_ROWS = re.compile(rf"@(?:SQLRestriction|Where)\s*\(\s*(?:(?:value|clause)\s*=\s*)?({STRING})|@SoftDelete\b")
MARKS_AS_DELETED = re.compile(r"@(?:SQLDelete|SoftDelete)\b")
TENANT = re.compile(r"@TenantId\b")
CATCH_ALL = re.compile(r"\banyRequest\s*(?:\(\s*\)\s*\)?\s*\.|,)\s*(\w+)")
NAMED = 6


def without_comments(text: str) -> str:
    """Comments blanked out, with every line and offset where it was."""
    return STRING_OR_COMMENT.sub(
        lambda found: found.group() if found["string"] else re.sub(r"[^\n]", " ", found.group()), text)


def names(entities: list[str]) -> str:
    more = len(entities) - NAMED
    return ", ".join(entities[:NAMED]) + (f" and {more} more" if more > 0 else "")


def differences(project: Path) -> list[str]:
    sources = {path.relative_to(project).as_posix(): without_comments(path.read_text(encoding="utf-8", errors="replace"))
               for path in sorted((project / "src" / "main").rglob("*")) if path.suffix in (".java", ".kt") and path.is_file()}

    def place(source: str, at: int) -> str:
        return f"`{source}:{sources[source].count(chr(10), 0, at) + 1}`"

    facts = []
    bean = next(((source, found.start()) for source, text in sources.items() if (found := MULTICASTER_BEAN.search(text))), None)
    if bean and any(DELIVERS_ITSELF.search(text) for text in sources.values()):
        facts.append(f"This app decides itself how an event reaches its listeners ({place(*bean)}). Read that class before you rely "
                     "on the thread or the transaction a listener runs in.")
    elif bean and any("ApplicationEventMulticaster" in text and GETS_AN_EXECUTOR.search(text) for text in sources.values()):
        facts.append(f"Every `@EventListener` runs on another thread, outside the publisher's transaction ({place(*bean)}): it can "
                     "run before the commit, and what it writes stays when the publisher rolls back. For work that belongs to the "
                     "publisher's transaction, call a method instead; for work after the commit, use `@TransactionalEventListener`, "
                     "with `@Transactional(propagation = REQUIRES_NEW)` when it writes.")
    hidden, marked, tenants = [], [], []
    for text in sources.values():
        end = 0
        for entity in ENTITY.finditer(text):
            head, name = text[max(end, text.rfind(";", 0, entity.start()) + 1):entity.end()], f"`{entity[1]}`"
            end = entity.end()
            if rows := HIDES_ROWS.search(head):
                hidden.append(f"{name} (`{rows[1].strip(chr(34)).replace('`', '').strip()}`)" if rows[1] else name)
                if MARKS_AS_DELETED.search(head):
                    marked.append(name)
            following = ENTITY.search(text, end)
            if TENANT.search(text, end, following.start() if following else len(text)):
                tenants.append(name)
    if hidden:
        facts.append(f"Hibernate hides some rows of {names(hidden)} from every JPQL query and repository method. Native SQL and "
                     "JDBC see them all, so repeat the condition there."
                     + (f" Deleting {names(marked)} keeps the row, so unique constraints still count it." if marked else ""))
    if tenants:
        facts.append(f"Hibernate limits {names(tenants)} to the current tenant. Native SQL and JDBC read and change every tenant's "
                     "rows, so add the tenant to the condition there.")
    rules = [(source, found) for source, text in sources.items() for found in CATCH_ALL.finditer(text)]
    if rules and all(found[1] == "permitAll" for _, found in rules):
        source, found = rules[0]
        facts.append(f"A request that no security rule matches needs no login ({place(source, found.start())}). Give a new endpoint "
                     "its rule, and test it without a login too: a test with a signed-in user passes either way.")
    return facts


def with_differences(agents: str, facts: list[str]) -> str:
    """AGENTS.md with the section as the code is now: before the harness's section on tests, or gone when nothing differs."""
    agents = BLOCK.sub("", agents)
    start = agents.find("## Done means verify passes")
    at = next((place for heading in ("\n## Tests\n", "\n## How to work here", "\n<!-- harness:end -->")
               if (place := agents.find(heading, max(start, 0))) >= 0), None)
    if not facts or start < 0 or at is None:
        return agents
    section = "\n".join([BEGIN, HEADING, "", INTRO, "", *(f"- {fact}" for fact in facts), END])
    return f"{agents[:at + 1]}{section}\n\n{agents[at + 1:]}"
