"""The settings that change one of Spring's defaults for the whole app, as AGENTS.md states them.

Each setting here hides: nothing in the code that relies on the default points to it, and a test written on the wrong
assumption still passes. A setting the first test run gives away, such as a wrapped response body, doesn't belong here.
An agent believes what this says, so a setting the source doesn't settle is left out.
"""
import re
from pathlib import Path

HEADING = "## Where this app differs from Spring's defaults"
BEGIN, END = "<!-- differences:begin -->", "<!-- differences:end -->"
BLOCK = re.compile(rf"{re.escape(BEGIN)}(?:(?!{re.escape(BEGIN)})[\s\S])*?{re.escape(END)}[ \t]*\n+")
INTRO = ("The harness found these in the code and rewrites this section when it is applied again, so write your own notes outside "
         "it. Nothing at the code they change points to them, and a test that assumes the default still passes.")

TEXT_BLOCK = r'"""[\s\S]*?"""'
STRING = rf'{TEXT_BLOCK}|"(?:[^"\\\n]|\\.)*"'
TOKEN = re.compile(rf"(?P<block>{TEXT_BLOCK})|{STRING}|'(?:[^'\\\n]|\\.)*'|(?P<comment>/\*|//[^\n]*)")
COMMENT_EDGE = re.compile(r"/\*|\*/")
BRACKET = re.compile(rf"{STRING}|'(?:[^'\\\n]|\\.)*'|[(){{}}\[\]]")
SPACE = re.compile(r"\s*")
ANNOTATION = re.compile(r"@(?:\w+:)?([\w.]+)\s*")

MULTICASTER = "applicationEventMulticaster"
NAME_CONSTANT = re.compile(rf'\b(\w+)\s*(?::\s*String\s*)?=\s*"{MULTICASTER}"')
STEREOTYPES = {"Component", "Service", "Repository", "Controller", "Configuration"}
SIGNATURE = re.compile(r"[^(){};=@]*?\b(\w+)\s*(?=\()")
CLASS = re.compile(r"(?:(?:public|protected|private|internal|abstract|final|open|sealed|non-sealed|static|data|strictfp)\s+)*"
                   r"class\s+(\w+)")
CLASS_HEADER = re.compile(r"\bclass\s+(\w+)((?:[^{;\n]|\n(?!\s*\n))*)")
CLASS_PART = re.compile(rf"{STRING}|[({{;]|\n\s*(?:\n|@|class\b)")
DELIVERS_ITSELF = re.compile(r"\b(?:void|fun)\s+multicastEvent\s*\(")
GETS_AN_EXECUTOR = re.compile(r"\bsetTaskExecutor\s*\(|\btaskExecutor\s*=[^=]|\bgetTaskExecutor\s*\(\s*\)[^;{=]*[{=]")
RUNS_IN_PLACE = re.compile(r"\bSyncTaskExecutor\b")
TENANT = re.compile(r"@(?:\w+:)?TenantId\b")
CATCH_ALL = re.compile(r"\banyRequest\s*(?:\(\s*\)\s*\)?\s*\.|,)\s*(\w+)")
FILTER_CHAIN = re.compile(r"\bSecurityFilterChain\s+\w+\s*\(|\)\s*:\s*SecurityFilterChain\b")
FOR_SOME_PATHS = re.compile(r"\bsecurityMatchers?\s*\(")
NAMED = 6


def blank(text: str) -> str:
    return re.sub(r"[^\n]", " ", text)


def readable(text: str, nested: bool) -> str:
    """The source with comments, and code quoted in a text block, blanked out; lines and offsets stay. Kotlin nests comments."""
    parts, at = [], 0
    while found := TOKEN.search(text, at):
        parts.append(text[at:found.start()])
        end = found.end()
        if found["comment"] == "/*":
            depth = 1
            while depth and (edge := COMMENT_EDGE.search(text, end)):
                depth += -1 if edge[0] == "*/" else 1 if nested else 0
                end = edge.end()
            end = len(text) if depth else end
        token = text[found.start():end]
        parts.append(blank(token) if found["comment"] else
                     token.replace("@", " ").replace("anyRequest", " " * 10) if found["block"] else token)
        at = end
    return "".join(parts) + text[at:]


def closing(text: str, at: int) -> int:
    """Where the bracket that opens at `at` has closed."""
    depth = 0
    for found in BRACKET.finditer(text, at):
        if len(found[0]) == 1:
            depth += 1 if found[0] in "({[" else -1
            if depth <= 0:
                return found.end()
    return len(text)


def annotated(text: str):
    """Each run of annotations as {name: arguments}, where it starts, and where what it annotates follows."""
    at = 0
    while found := ANNOTATION.search(text, at):
        start, run, at = found.start(), {}, found.start()
        while found := ANNOTATION.match(text, at):
            at, arguments = found.end(), ""
            if text.startswith("(", at):
                end = closing(text, at)
                arguments, at = text[at + 1:end - 1], SPACE.match(text, end).end()
            run[found[1].rsplit(".", 1)[-1]] = arguments
        yield run, start, at


def method_end(text: str, parameters: int) -> int:
    """Where the method ends whose parameter list opens at `parameters`: its block, or the expression a Kotlin one returns."""
    at = closing(text, parameters)
    at = re.compile(r"[^{=;]*").match(text, at).end()
    if not text.startswith("=", at):
        return closing(text, at) if text.startswith("{", at) else at
    at = SPACE.match(text, at + 1).end()
    step = re.compile(rf"{STRING}|[({{\[]|\n")
    while found := step.search(text, at):
        if found[0] == "\n":
            if not re.compile(r"\s*(?:\.|\?\.|\?:)").match(text, found.end()):
                return found.start()
            at = found.end()
        else:
            at = closing(text, found.start()) if found[0] in "({[" else found.end()
    return len(text)


def class_end(text: str, at: int) -> int:
    """Where the class ends whose name ends at `at`: its block or, for a Kotlin class without one, its header."""
    while found := CLASS_PART.search(text, at):
        if found[0] == "{":
            return closing(text, found.start())
        if found[0] != "(" and not found[0].startswith('"'):
            return found.start()
        at = closing(text, found.start()) if found[0] == "(" else found.end()
    return len(text)


def own_multicasters(scope: str, sources: dict[str, str]) -> list[str]:
    """The project's multicaster classes that `scope` names, and the classes they extend, each as its source."""
    declared = {found[1]: (found[2], text[found.start():closing(text, found.end()) if text.startswith("{", found.end()) else found.end()])
                for text in sources.values() if "ulticaster" in text or "multicastEvent" in text for found in CLASS_HEADER.finditer(text)}
    wanted, chain = [name for name in re.findall(r"\w+", scope) if name in declared], {}
    while wanted:
        if (name := wanted.pop()) not in chain:
            header, chain[name] = declared[name]
            wanted += [base for base in re.findall(r"\w+", header) if base in declared]
    return list(chain.values()) if any("ApplicationEventMulticaster" in source for source in chain.values()) else []


def event_multicaster(sources: dict[str, str]) -> tuple[str, int, str] | None:
    """Spring's event multicaster where the app replaces it: its file, its place, and "threads" or "its own" delivery."""
    names = {f'"{MULTICASTER}"', "APPLICATION_EVENT_MULTICASTER_BEAN_NAME"}
    names |= {found[1] for text in sources.values() for found in NAME_CONSTANT.finditer(text)}
    name = re.compile("|".join(rf"(?<!\w){re.escape(each)}(?!\w)" for each in sorted(names)))
    for source, text in sources.items():
        if not name.search(text) and MULTICASTER not in text:
            continue
        for run, start, at in annotated(text):
            if "Bean" in run:
                method = SIGNATURE.match(text, at)
                given = re.search(r"\b(?:name|value)\s*=", run["Bean"]) or re.match(r"\s*[^\s\w]|\s*[\w.]+\s*(?:,|$)", run["Bean"])
                if not method or not (name.search(run["Bean"]) if given else method[1] == MULTICASTER):
                    continue
                scope = text[at:method_end(text, method.end())]
            elif any(name.search(run[stereotype]) for stereotype in STEREOTYPES & set(run)) and (bean := CLASS.match(text, at)):
                scope = bean[1]
            else:
                continue
            own = own_multicasters(scope, sources)
            if any(DELIVERS_ITSELF.search(each) for each in own):
                return source, start, "its own"
            code = "\n".join([scope, *own])
            if GETS_AN_EXECUTOR.search(code) and not RUNS_IN_PLACE.search(code):
                # A multicaster class from another module or a library may override the delivery.
                return source, start, "threads" if "SimpleApplicationEventMulticaster" in re.sub(
                    r"\bSimpleApplicationEventMulticaster\s+\w+\s*[=(]", "", code) else "its own"
    return None


def list_of(entities: list[str]) -> str:
    more = len(entities) - NAMED
    return ", ".join(entities[:NAMED]) + (f" and {more} more" if more > 0 else "")


def entity_facts(sources: dict[str, str]) -> list[str]:
    hidden, kept, tenants = [], [], []
    for text in sources.values():
        if "@Entity" not in text and ".Entity" not in text:
            continue
        for run, _, at in annotated(text):
            if "Entity" not in run or not (entity := CLASS.match(text, at)):
                continue
            name = f"`{entity[1]}`"
            restriction = run.get("SQLRestriction", run.get("Where"))
            if restriction is not None:
                condition = re.findall(STRING, restriction)
                hidden.append(f"{name} (`{condition[0].strip(chr(34)).replace('`', '').strip()}`)"
                              if len(condition) == 1 and "+" not in restriction else name)
            elif "SoftDelete" in run:
                hidden.append(name)
            if "SoftDelete" in run or re.search(r'"\s*update\b', run.get("SQLDelete", ""), re.I):
                kept.append(name)
            if TENANT.search(text, at, class_end(text, entity.end())):
                tenants.append(name)
    facts = []
    if hidden:
        facts.append(f"Hibernate hides some rows of {list_of(hidden)} from JPQL and derived queries. Native queries and JDBC see them "
                     "all, so repeat the condition there.")
    if kept:
        facts.append(f"Deleting {list_of(kept)} through Hibernate keeps the row, so unique constraints still count it.")
    if tenants:
        facts.append(f"Hibernate limits {list_of(tenants)} to the current tenant. Native queries and JDBC reach every tenant's rows, so "
                     "add the tenant to the condition there.")
    return facts


def differences(project: Path) -> list[str]:
    sources = {path.relative_to(project).as_posix(): readable(path.read_text(encoding="utf-8", errors="replace"), path.suffix == ".kt")
               for path in sorted((project / "src" / "main").rglob("*")) if path.suffix in (".java", ".kt") and path.is_file()}

    def place(source: str, at: int) -> str:
        return f"`{source}:{sources[source].count(chr(10), 0, at) + 1}`"

    facts = []
    if multicaster := event_multicaster(sources):
        source, at, delivery = multicaster
        facts.append(
            f"Every `@EventListener` runs on another thread, outside the publisher's transaction ({place(source, at)}): it may run "
            "before the commit, and what it writes stays when the publisher rolls back. For work that belongs to the publisher's "
            "transaction, call a method instead; for work after the commit, use `@TransactionalEventListener`, with "
            "`@Transactional(propagation = REQUIRES_NEW)` when it writes." if delivery == "threads" else
            f"This app decides itself how an event reaches its listeners ({place(source, at)}). Read that class before you rely on "
            "the thread or the transaction a listener runs in.")
    facts += entity_facts(sources)
    rules = [(source, found) for source, text in sources.items() for found in CATCH_ALL.finditer(text)]
    # With a second chain, or one for some paths, where a request ends up depends on their order.
    if (rules and all(found[1] == "permitAll" for _, found in rules)
            and sum(len(FILTER_CHAIN.findall(text)) for text in sources.values()) < 2
            and not any(FOR_SOME_PATHS.search(text) for text in sources.values())):
        source, found = rules[0]
        facts.append(f"The security rules let a request they don't name through without a login ({place(source, found.start())}). Give a "
                     "new endpoint its rule, or `@PreAuthorize` where the app uses it, and test it without a login too: a test with a "
                     "signed-in user passes either way.")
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
