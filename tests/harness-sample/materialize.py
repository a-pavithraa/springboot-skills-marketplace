"""Write the Java files a template of creating-springboot-projects stands for, so the sample compiles the template's
own text rather than a copy of it.

    materialize.py TEMPLATE SOURCE_ROOT NAME=Product MODULE=products ...

Each KEY=VALUE replaces {{KEY}}. Every top-level type of the template goes to a file of its own, in the package the
template declares, with the template's imports. A commented block that starts with `// package ...;` is a file of its
own too: it is uncommented and written to that package, its package line as the template has it. Other commented
blocks are examples and stay out. A type with no closing brace at column 0 fails, rather than be left out.
"""
import re
import sys
from pathlib import Path

TYPE = re.compile(r"^(?:public |abstract |final |sealed |non-sealed )*(?:class|interface|record|enum|@interface) (\w+)")
TOP_LEVEL = re.compile(r"^(?:@\w|/\*\*|(?:public |abstract |final |sealed |non-sealed )*(?:class|interface|record|enum|@interface) )")


def write(root: Path, package: str, header: list[str], body: list[str]) -> Path:
    name = next(match[1] for line in body if (match := TYPE.match(line)))
    path = root / package.replace(".", "/") / f"{name}.java"
    path.parent.mkdir(parents=True, exist_ok=True)
    while body and not body[0].strip():
        body = body[1:]
    path.write_text("".join(header + ["\n"] + body).rstrip("\n") + "\n", encoding="utf-8")
    return path


def materialize(template: str, root: Path) -> list[Path]:
    lines = template.splitlines(keepends=True)
    package = re.search(r"^package ([\w.]+);", template, re.M)[1]
    header = [line for line in lines[:next(i for i, line in enumerate(lines) if TOP_LEVEL.match(line))]
              if line.startswith(("package ", "import "))]
    written = []
    # Top-level types: from a declaration, its annotations or its Javadoc, to the closing brace at column 0.
    start = None
    for i, line in enumerate(lines):
        if start is None and TOP_LEVEL.match(line):
            start = i
        if start is not None and (line.startswith("}") or (TYPE.match(line) and line.rstrip().endswith("{}"))):
            written.append(write(root, package, header, lines[start:i + 1]))
            start = None
    if start is not None:
        sys.exit(f"line {start + 1}: no closing brace at column 0 for {''.join(lines[start:start + 3]).strip()}")
    # Commented files: a run of // lines whose first line names a package.
    i = 0
    while i < len(lines):
        match = re.match(r"^// package ([\w.]+)", lines[i])
        if not match:
            i += 1
            continue
        block = []
        while i < len(lines) and lines[i].startswith("//"):
            block.append(re.sub(r"^// ?", "", lines[i]))
            i += 1
        imports = [line for line in block if line.startswith("import ")]
        body = [line for line in block[1:] if not line.startswith("import ")]
        written.append(write(root, match[1], block[:1] + (["\n"] + imports if imports else []), body))
    return written


def main() -> None:
    template, root, *pairs = sys.argv[1:]
    text = Path(template).read_text(encoding="utf-8")
    for key, value in (pair.split("=", 1) for pair in pairs):
        text = text.replace("{{" + key + "}}", value)
    if leftover := re.findall(r"\{\{\w+}}", text):
        sys.exit(f"{template}: no value for {', '.join(sorted(set(leftover)))}")
    for path in materialize(text, Path(root)):
        print(path)


if __name__ == "__main__":
    main()
