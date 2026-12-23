"""The worker's prompt, put together from the checkout, so that the expensive model doesn't have to read files or write
a specification before it delegates.

    pack(root, "Make test_add pass", files=["calc.py"], verify="pytest -q tests/test_calc.py", output=...) -> Packet

The caller gives one sentence, the files it expects to change and the check. The rest is read from disk by fixed rules,
with no model involved:

  - the user's own request, word for word, as background
  - which tests fail now, their source with the fixtures they use, and the end of each failure's output
  - the signatures and docstrings of the functions and classes in play, with line numbers
  - where the names the failing tests import are defined, followed through re-exports

Python is read with `ast`. JavaScript, TypeScript, Go and Rust are read by declaration patterns, after comments and
strings are blanked out and braces are matched. Only files inside the repository are read, and only source files, so an
.env file never gets into a prompt. A packet has a size limit; what didn't fit is named in it.

semantic_diff() is the way back: the worker's patch with git's bookkeeping and spare context removed.
"""
from __future__ import annotations

import ast
import os
import re
import subprocess
import warnings
from dataclasses import dataclass, field
from pathlib import Path

from .plateau import is_test_file
from .testruns import TestId, failure_excerpt

PACKET_CHARS = 14_000  # about 4,000 tokens
REQUEST_CHARS = 6_000
MAX_FILE_BYTES = 1_000_000
MAX_TESTS = 3  # shown in full; the others are named
MAX_TEST_LINES = 60
MAX_SYMBOLS = 10  # per file
MAX_TARGETS = 4
MAX_IMPORTS = 8
_LANG = {".py": "python", ".pyi": "python", ".js": "js", ".jsx": "js", ".mjs": "js", ".cjs": "js", ".ts": "js",
         ".tsx": "js", ".go": "go", ".rs": "rust"}
_IDENT = re.compile(r"[A-Za-z_]\w{2,}")
_FRAME = re.compile(r"(?m)(?:File \"([^\"\n]+)\", line (\d+)|^\s*([\w./-]+\.(?:py|js|jsx|ts|tsx|go|rs)):(\d+)\b)")
# too common to say which function matters
_COMMON = set("self cls assert None True False return import from class def test tests for and not with raise the this "
              "that expect describe func let const var function str int list dict set tuple len range print type name "
              "value data args kwargs get add all any".split())


@dataclass(frozen=True)
class Symbol:
    kind: str  # function, class, method, type
    name: str  # with its class: Cart.total
    line: int
    end: int
    signature: str
    doc: str = ""

    @property
    def short(self) -> str:
        return self.name.rsplit(".", 1)[-1]

    def row(self) -> str:
        where = f"L{self.line}" + (f"-{self.end}" if self.end > self.line else "")
        owner = f"{self.name.rsplit('.', 1)[0]}: " if "." in self.name else ""
        return f"{where}  {owner}{self.signature}" + (f"  # {self.doc}" if self.doc else "")


@dataclass
class Packet:
    text: str
    files: list[str] = field(default_factory=list)  # the source files it points the worker to
    tests: list[str] = field(default_factory=list)  # the failing tests whose source is in it
    left_out: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- reading source


def language(path: str) -> str | None:
    return _LANG.get(os.path.splitext(path)[1].lower())


def parse_python(text: str) -> ast.Module | None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # an odd escape in somebody's string isn't for the server's log
        try:
            return ast.parse(text)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return None


def symbols(path: str, text: str) -> list[Symbol]:
    """The functions, classes, methods and types a file declares. Empty if it can't be read."""
    lang = language(path)
    if lang == "python":
        tree = parse_python(text)
        return _python_symbols(tree) if tree else []
    return _pattern_symbols(text, lang) if lang else []


def _short(text: str, n: int = 200) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n - 1] + "…"


def _python_symbols(tree: ast.Module) -> list[Symbol]:
    out: list[Symbol] = []

    def visit(body: list[ast.stmt], prefix: str) -> None:
        for n in body:
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                if isinstance(n, ast.ClassDef):
                    args = ", ".join(ast.unparse(x) for x in [*n.bases, *n.keywords])
                    sig, kind = f"class {n.name}" + (f"({args})" if args else ""), "class"
                else:
                    word = "async def" if isinstance(n, ast.AsyncFunctionDef) else "def"
                    sig = f"{word} {n.name}({ast.unparse(n.args)})" + (f" -> {ast.unparse(n.returns)}" if n.returns
                                                                      else "")
                    kind = "method" if prefix else "function"
                marks = "".join(f"@{ast.unparse(d)} " for d in n.decorator_list)
                doc = (ast.get_docstring(n) or "").strip().splitlines()
                first = min([n.lineno, *(d.lineno for d in n.decorator_list)])
                out.append(Symbol(kind, prefix + n.name, first, n.end_lineno or n.lineno, _short(marks + sig),
                                  _short(doc[0], 110) if doc else ""))
                if isinstance(n, ast.ClassDef):
                    visit(n.body, f"{prefix}{n.name}.")
            elif isinstance(n, ast.If | ast.Try | ast.With):  # declared under a version check, say
                for part in ("body", "orelse", "finalbody"):
                    visit(getattr(n, part, []), prefix)
                for h in getattr(n, "handlers", []):
                    visit(h.body, prefix)

    visit(tree.body, "")
    return out


_STR = r'"(?:\\.|[^"\\\n])*"'
_NOT_CODE = {
    "js": re.compile(rf"//[^\n]*|/\*.*?\*/|{_STR}|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`", re.S),
    "go": re.compile(rf"//[^\n]*|/\*.*?\*/|{_STR}|'(?:\\.|[^'\\\n])+'|`[^`]*`", re.S),
    "rust": re.compile(rf"//[^\n]*|/\*.*?\*/|r(#*)\"(?:.*?)\"\1|{_STR}|'(?:\\[^\n]{{1,8}}?|[^'\\\n])'", re.S),
}
_RUST_PUB = r"(?:pub(?:\([^)\n]*\))?\s+)?"
_DECLARES: dict[str, list[tuple[str, re.Pattern]]] = {
    "js": [("function", re.compile(r"^[ \t]*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*(\w+)", re.M)),
           ("class", re.compile(r"^[ \t]*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+(\w+)", re.M)),
           ("type", re.compile(r"^[ \t]*(?:export\s+)?(?:declare\s+)?(?:interface|type|(?:const\s+)?enum)\s+(\w+)"
                               r"(?=[\s<={])", re.M)),
           ("function", re.compile(r"^[ \t]*(?:export\s+)?(?:const|let|var)\s+(\w+)\s*(?::[^=\n]+)?=\s*(?:async\s*)?"
                                   r"(?:function\b|(?:<[^>\n]*>\s*)?\([^()]*(?:\([^()]*\)[^()]*)*\)\s*(?::[^=\n]+)?=>"
                                   r"|\w+\s*=>)", re.M)),
           ("method", re.compile(r"^[ \t]+(?:(?:public|private|protected|static|async|readonly|override|get|set)\s+)*"
                                 r"\*?(#?(?!(?:if|for|while|switch|catch|function|return|with|await|do|else)\b)\w+)\s*"
                                 r"(?:<[^>\n]*>)?\([^;{}]*\)\s*(?::[^{;\n]+)?\{", re.M))],
    "go": [("function", re.compile(r"^func\s+(?:\([^)\n]*\)\s*)?(\w+)", re.M)),
           ("type", re.compile(r"^(?:type\s+|\t)(\w+)(?:\[[^\]\n]*\])?\s+(?:struct|interface)\b", re.M)),
           ("type", re.compile(r"^type\s+(\w+)\s+(?!struct\b|interface\b)[\w\[*(]", re.M))],
    "rust": [("function", re.compile(rf"^[ \t]*{_RUST_PUB}(?:(?:async|const|unsafe|extern\s+\"[^\"]*\")\s+)*fn\s+(\w+)",
                                     re.M)),
             ("type", re.compile(rf"^[ \t]*{_RUST_PUB}(?:struct|enum|trait|union|type)\s+(\w+)", re.M)),
             ("class", re.compile(r"^[ \t]*(?:unsafe\s+)?impl\b[^{;\n]*?(?:\bfor\s+)?(\w+)(?:<[^{\n]*>)?\s*"
                                  r"(?=(?:where\b[^{]*)?\{)", re.M))],
}
_PAIR = {"(": ")", "[": "]", "{": "}"}


def blank(text: str, lang: str) -> str:
    """The same text, at the same offsets, with comments and the insides of strings replaced by spaces."""
    def hide(m: re.Match) -> str:
        s = m[0]
        if s.startswith(("//", "/*")):
            return re.sub(r"[^\n]", " ", s)
        return s[0] + re.sub(r"[^\n]", " ", s[1:-1]) + s[-1]
    return _NOT_CODE[lang].sub(hide, text)


def _close(code: str, i: int) -> int:
    """The offset just after the bracket that closes the one at i. The end of the text if none does."""
    stack = []
    for k in range(i, len(code)):
        c = code[k]
        if c in _PAIR:
            stack.append(_PAIR[c])
        elif stack and c == stack[-1]:
            stack.pop()
            if not stack:
                return k + 1
    return len(code)


def _extent(code: str, m: re.Match, lang: str) -> tuple[int, int]:
    """(where the signature ends, where the declaration ends)"""
    i = m.end() - 1 if code[m.end() - 1] == "{" else m.end()
    while i < len(code):
        c = code[i]
        if c == "{" and not (lang == "go" and re.search(r"\b(?:interface|struct)\s*$", code[m.start():i])
                             and m[0].startswith("func")):
            return i, _close(code, i)
        if c in "([{":
            i = _close(code, i)
        elif c == ";" or (c == "\n" and lang == "js" and code[m.start():i].rstrip()[-1:] not in ",=>|&(:"):
            return i, i
        elif c == "\n" and lang == "go":
            return i, i
        else:
            i += 1
    return len(code), len(code)


def _comment_above(lines: list[str], line: int) -> str:
    """The first line of the comment that ends just above a declaration."""
    k, found = line - 2, ""
    while k >= 0 and (s := lines[k].strip()) and s.startswith(("//", "/*", "*", "#[", "@")):
        words = re.sub(r"^(?:/{2,}!?|/\*+|\*+/?)\s*|\s*\*+/$", "", s)
        if words and not s.startswith(("#[", "@")) and not words.startswith("@"):
            found = words
        k -= 1
    return _short(found, 110)


def _pattern_symbols(text: str, lang: str) -> list[Symbol]:
    code, lines, found = blank(text, lang), text.splitlines(), []
    for kind, pattern in _DECLARES[lang]:
        for m in pattern.finditer(code):
            start = m.start() + len(m[0]) - len(m[0].lstrip())
            sig, end = _extent(code, m, lang)
            found.append((start, end, kind, m[1], _short(text[start:sig])))
    found.sort(key=lambda x: (x[0], -x[1]))
    out, seen = [], set()
    for start, end, kind, name, sig in found:
        if start in seen:
            continue
        seen.add(start)
        inside = [f for f in found if f[2] in ("class",) and f[0] < start and f[1] >= end]
        if kind == "method" and not inside:
            continue  # a call that looks like one, or a method of an object literal
        if lang == "go" and (r := re.match(r"func\s+\(\s*(?:\w+\s+)?\*?(\w+)", sig)):
            name, kind = f"{r[1]}.{name}", "method"
        elif inside:
            name, kind = f"{inside[-1][3]}.{name}", "method" if kind == "function" else kind
        line = code.count("\n", 0, start) + 1
        out.append(Symbol(kind, name, line, code.count("\n", 0, max(start, end - 1)) + 1, sig,
                          _comment_above(lines, line)))
    return out


# ---------------------------------------------------------------- the repository


class Repo:
    """The files of one checkout. Nothing outside it is read, not even through a symlink."""

    def __init__(self, root: Path):
        self.root = Path(os.path.realpath(root))
        try:
            p = subprocess.run(["git", "ls-files", "-coz", "--exclude-standard"], cwd=self.root, capture_output=True,
                               text=True, errors="replace", timeout=30)
            names = p.stdout.split("\0")
        except (OSError, subprocess.SubprocessError):
            names = []
        self.files = sorted({f for f in names if f and language(f)})
        self._text: dict[str, str | None] = {}

    def read(self, rel: str) -> str | None:
        if rel not in self._text:
            path = Path(os.path.realpath(self.root / rel))
            ok = path.is_relative_to(self.root) and path.is_file() and path.stat().st_size <= MAX_FILE_BYTES
            try:
                self._text[rel] = path.read_text(errors="replace") if ok and language(rel) else None
            except OSError:
                self._text[rel] = None
        return self._text[rel]

    def symbols(self, rel: str) -> list[Symbol]:
        return symbols(rel, self.read(rel) or "")

    def inside(self, path: str, cwd: Path | None = None) -> str | None:
        """A path the caller, a test or a traceback gave, as a path in this repository. None if it's outside."""
        for base in (cwd or self.root, self.root):
            real = os.path.realpath(base / path)
            if real.startswith(str(self.root) + os.sep) and os.path.isfile(real):
                return os.path.relpath(real, self.root)
        return None

    def ending(self, tail: str) -> list[str]:
        """Files whose path ends in `tail`, the shortest path first."""
        return sorted((f for f in self.files if f == tail or f.endswith("/" + tail)), key=lambda f: (len(f), f))

    def module(self, name: str, near: str = "") -> str | None:
        """The file of a dotted Python module. `near` is the importing file: its folder is tried first."""
        tail = name.replace(".", "/")
        folder = os.path.dirname(near)
        for t in (f"{tail}.py", f"{tail}/__init__.py"):
            for exact in (f"{folder}/{t}" if folder else t, t, f"src/{t}", f"lib/{t}"):
                if exact in self.files:
                    return exact
        return next((f for t in (f"{tail}.py", f"{tail}/__init__.py") for f in self.ending(t)), None) \
            if "." in name else None

    def defined(self, module: str, name: str, hops: int = 5) -> tuple[str, Symbol] | None:
        """Where a name imported from a module file is really defined, through `from .x import name` lines."""
        if found := next((s for s in self.symbols(module) if s.name == name), None):
            return module, found
        tree = parse_python(self.read(module) or "") if hops else None
        for node in ast.walk(tree) if tree else ():
            if isinstance(node, ast.ImportFrom):
                source = next((a.name for a in node.names if (a.asname or a.name) == name), None)
                star = any(a.name == "*" for a in node.names)
                target = self.imported(node, module) if source or star else None
                if target and target != module and (hit := self.defined(target, source or name, hops - 1)):
                    return hit
        return None

    def imported(self, node: ast.ImportFrom, near: str) -> str | None:
        if not node.level:
            return self.module(node.module or "", near)
        base = Path(near).parent
        for _ in range(node.level - 1):
            base = base.parent
        tail = (base / (node.module or "").replace(".", "/")).as_posix() if node.module else base.as_posix()
        return next((f for f in (f"{tail}.py", f"{tail}/__init__.py") if f in self.files), None)


# ---------------------------------------------------------------- the failing tests


def find_test(repo: Repo, t: TestId, cwd: Path, hint: str = "") -> tuple[str, int, int] | None:
    """(file, first line, last line) of a failing test."""
    given = repo.inside(t.file, cwd) if t.file else None
    if t.module:  # unittest names a module, which may start at any folder
        tail = t.module.replace(".", "/")
        files = [f for name in (f"{tail}.py", f"{tail}/__init__.py") for f in repo.ending(name)]
        if not files and "/" in tail:  # the last part can be the class
            files = repo.ending(tail.rsplit("/", 1)[0] + ".py")
    else:
        files = [given] if given else []
    if not files:
        tests = [f for f in repo.files if is_test_file(f) or f.endswith("_test.go") or language(f) == "rust"]
        files = sorted(tests, key=lambda f: (f not in hint, os.path.basename(f) not in hint, len(f)))[:400]
    for f in files:
        text = repo.read(f)
        if not text or t.name not in text:
            continue
        if language(f) == "js":
            if hit := _js_test(text, t.name):
                return (f, *hit)
            continue
        found = [s for s in repo.symbols(f) if s.short == t.name and s.kind != "class"]
        found = [s for s in found if t.cls and s.name.endswith(f"{t.cls}.{t.name}")] or found
        if found:
            return f, found[0].line, found[0].end
    return None


def _js_test(text: str, name: str) -> tuple[int, int] | None:
    code = blank(text, "js")
    for m in re.finditer(r"\b(?:it|test)(?:\.\w+)*\s*(\()\s*([\"'`])", code):
        if text.startswith(name + m[2], m.end()):
            return code.count("\n", 0, m.start()) + 1, code.count("\n", 0, _close(code, m.start(1)) - 1) + 1
    return None


def _python_helpers(tree: ast.Module, lo: int, hi: int) -> list[tuple[int, int]]:
    """Fixtures the test asks for, and its class's setUp: without them the test's source says too little."""
    out = []
    for scope in ast.walk(tree):
        if not isinstance(scope, ast.Module | ast.ClassDef):
            continue
        funcs = [n for n in scope.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
        test = next((n for n in funcs if lo <= n.lineno <= hi), None)
        if test is None:
            continue
        wanted = {a.arg for a in [*test.args.args, *test.args.kwonlyargs]} - {"self"}
        every = [n for n in tree.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)] + funcs
        for n in dict.fromkeys(every):
            fixture = n.name in wanted and any("fixture" in ast.unparse(d) for d in n.decorator_list)
            if fixture or (n in funcs and n.name in ("setUp", "setup_method", "setUpTestData")):
                first = min([n.lineno, *(d.lineno for d in n.decorator_list)])
                out.append((first, min(n.end_lineno or first, first + 24)))
    return sorted(set(out))


def _imports(repo: Repo, rel: str, used: set[str]) -> list[tuple[str, str, Symbol]]:
    """(name, file, definition) for each name in `used` that the file imports from this repository."""
    tree = parse_python(repo.read(rel) or "") if language(rel) == "python" else None
    out = []
    for node in ast.walk(tree) if tree else ():
        if isinstance(node, ast.ImportFrom) and (module := repo.imported(node, rel)):
            for a in node.names:
                if (a.asname or a.name) in used and (hit := repo.defined(module, a.name)):
                    out.append((a.asname or a.name, *hit))
        elif isinstance(node, ast.Import):
            for a in node.names:
                if (a.asname or a.name.split(".")[0]) in used and (module := repo.module(a.name, rel)):
                    out += [(s.name, module, s) for s in repo.symbols(module) if s.name in used and s.kind != "method"]
    return list(dict.fromkeys(out))


# ---------------------------------------------------------------- the packet


def _numbered(lines: list[str], lo: int, hi: int) -> str:
    return "\n".join(lines[lo - 1:hi])


def _rank(syms: list[Symbol], strong: set[str], weak: set[str], hot: set[int], words: list[set[str]]) -> list[Symbol]:
    """The symbols that matter here: hit by the traceback, named by the task, used by the test, or named in passing.
    `words` are those of each test's name: test_presentation_symbol is about PresentationPrinter._print_Symbol."""
    def score(s: Symbol) -> int:
        here = any(s.line <= n <= s.end for n in hot) and s.kind != "class"
        same = max((sum(w in s.name.lower() for w in ws) for ws in words), default=0)
        return 5 * here + 3 * (s.short in strong) + (s.short in weak) + (2 * same if same > 1 else 0)
    best = sorted((s for s in syms if score(s)), key=lambda s: (-score(s), s.line))[:MAX_SYMBOLS]
    return sorted(best, key=lambda s: s.line)


def pack(root: Path, intent: str, files: list[str] | None = None, verify: str | None = None, output: str = "",
         failing: list[TestId] | None = None, targets: list[TestId] | None = None, request: str | None = None,
         cwd: Path | None = None, limit: int = PACKET_CHARS) -> Packet:
    """The prompt for a worker. `failing` is every test that fails before the work starts, and `targets` the ones the
    task names; `output` is what the check printed."""
    repo, cwd = Repo(root), Path(cwd or root)
    failing, targets = failing or [], targets or []
    parts = [f"# Task\n{intent.strip()}"]
    if request and request.strip() and request.strip() not in intent:
        text = request.strip()
        if len(text) > REQUEST_CHARS:
            text = text[:REQUEST_CHARS] + "\n… (cut)"
        parts.append(f"# The user's request it comes from\nBackground. Do only the task above.\n<request>\n{text}\n"
                     "</request>")
    if verify:
        parts.append(_done_when(verify, failing, targets, bool(output)))

    packet = Packet("")
    seen_names: set[str] = set()
    todo = targets or failing
    if output and not failing:  # it failed, but the runner's list can't be read: go by the names in the task
        todo = [TestId(n, n) for text in (intent, request or "") for n in re.findall(r"\btest_\w+", text)]
        todo = [t for t in dict.fromkeys(todo) if not repo.ending(f"{t.name}.py")]
    evidence = ""
    for t in todo[:MAX_TESTS]:
        tail = failure_excerpt(output, t).replace(f"{repo.root}/", "").replace(f"{root}/", "")
        evidence += tail + "\n"
        block = [f"# Failing test: {t}"]
        if hit := find_test(repo, t, cwd, f"{verify or ''} {request or ''}"):
            f, lo, hi = hit
            text = repo.read(f) or ""
            lines = text.splitlines()
            at = [int(n) for n in re.findall(rf"{re.escape(f)}(?:\", line |:)(\d+)", tail) if lo <= int(n) <= hi]
            skip = max(lo, at[-1] - MAX_TEST_LINES + 10) if at and at[-1] > lo + MAX_TEST_LINES - 5 else lo
            cut = min(hi, skip + MAX_TEST_LINES - 1)
            tree = parse_python(text) if language(f) == "python" else None
            helpers = _python_helpers(tree, lo, hi) if tree else []
            spans = [*helpers, *([(lo, lo)] if skip > lo else []), (skip, cut)]
            body = "\n\n".join(_numbered(lines, a, b) for a, b in spans)
            more = f"\n… ({hi - cut} more lines)" if hi > cut else ""
            block.append(f"{f}:{lo}\n```{language(f)}\n{body}{more}\n```")
            used = set(_IDENT.findall(body)) - _COMMON
            seen_names |= used
            packet.tests.append(str(t))
            rows = [f"- `{name}`: {where}:{s.line}  {s.signature}" for name, where, s in _imports(repo, f, used)]
            if rows:
                block.append("It imports:\n" + "\n".join(rows[:MAX_IMPORTS]))
        if tail:
            block.append(f"How it fails:\n```\n{tail}\n```")
        parts.append("\n".join(block))
    if len(todo) > MAX_TESTS:
        parts.append("Also failing: " + ", ".join(map(str, todo[MAX_TESTS:MAX_TESTS + 20])))
    if output and not failing:
        parts.append(f"# What the check prints now\n```\n{output.strip()[-1500:]}\n```")

    frames: dict[str, set[int]] = {}
    for a, n, b, k in _FRAME.findall(f"{evidence}\n{request or ''}\n{intent}"):
        if (rel := repo.inside(a or b, cwd)) and not is_test_file(rel):
            frames.setdefault(rel, set()).add(int(n or k))
    chosen = [r for f in files or [] if (r := repo.inside(f, cwd))]
    outside = [f for f in files or [] if not repo.inside(f, cwd)]
    guessed = _guess(repo, todo, frames, seen_names, cwd, verify or "", intent, request) if not chosen else []
    words = [{w for w in re.findall(r"[a-z]{4,}", t.name.lower()) if w != "test"} for t in todo[:MAX_TESTS]]
    strong = (set(_IDENT.findall(intent)) | seen_names) - _COMMON
    weak = set(_IDENT.findall(request or "")) - _COMMON
    head = "# Where to work\n" + ("Files expected to change:" if chosen else "Likely files, from the failing tests and "
                                  "the traceback. Check before you rely on them:")
    blocks = []
    for f in (chosen or guessed)[:MAX_TARGETS]:
        syms = [] if is_test_file(f) else repo.symbols(f)
        lines_n = len((repo.read(f) or "").splitlines())
        best = _rank(syms, strong, weak, frames.get(f, set()), words)
        rest = len([s for s in syms if s not in best])
        body = "\n".join("  " + s.row() for s in best)
        if syms and not best and len(syms) <= MAX_SYMBOLS:
            body, rest = "\n".join("  " + s.row() for s in syms), 0
        note = f" ({lines_n} lines" + (f", {rest} more definitions)" if rest else ")") if lines_n else ""
        blocks.append(f"## {f}{note}" + (f"\n{body}" if body else ""))
        packet.files.append(f)
    if outside:
        blocks.append("Not there yet, or outside the repository: " + ", ".join(outside))
    if blocks:
        parts.append(head + "\n" + "\n".join(blocks))

    packet.text, packet.left_out = _fit(parts, limit)
    return packet


def _done_when(verify: str, failing: list[TestId], targets: list[TestId], ran: bool) -> str:
    said = f"# Done when\nThis passes: `{verify}`"
    named = {str(t) for t in targets}
    others = [str(t) for t in failing if str(t) not in named]
    if targets:
        said += "\nIt must fix: " + ", ".join(map(str, targets[:20]))
        if others:
            said += ("\nThese failed before you started and aren't part of the task. Leave them alone: "
                     + ", ".join(others[:20]) + (f" and {len(others) - 20} more" if len(others) > 20 else ""))
    elif failing:
        said += "\nFailing now: " + ", ".join(others[:20])
    elif ran is False:
        said += "\nIt passes now, and has to go on passing."
    return said


def _definers(repo: Repo, names: set[str]) -> dict[str, set[str]]:
    """{name: the source files that define it}"""
    if not names:
        return {}
    # no \b or \s: the regex library behind `git grep` on macOS doesn't know them
    pattern = ("(def|class|function|func|fn|type|struct|interface)[ \t]+([(][^)]*[)][ \t]*)?"
               f"({'|'.join(sorted(names)[:60])})[^[:alnum:]_]")
    try:
        p = subprocess.run(["git", "grep", "-I", "-E", "--untracked", "-e", pattern], cwd=repo.root,
                           capture_output=True, text=True, errors="replace", timeout=20)
    except (OSError, subprocess.SubprocessError):
        return {}
    out: dict[str, set[str]] = {}
    for line in p.stdout.splitlines()[:2000]:
        f, _, text = line.partition(":")
        if f in repo.files and not is_test_file(f):
            for n in names & set(_IDENT.findall(re.sub(r"\bfunc\s*\([^)]*\)", "", text).split("(")[0])):
                out.setdefault(n, set()).add(f)
    return out


def _guess(repo: Repo, failing: list[TestId], frames: dict[str, set[int]], used: set[str], cwd: Path,
           verify: str, intent: str, request: str | None) -> list[str]:
    """Source files the evidence points to, best first."""
    from .router import mentioned_files

    votes: dict[str, int] = {f: 3 for f in frames}
    for name in mentioned_files(f"{intent}\n{request or ''}"):
        for f in [r] if (r := repo.inside(name, cwd)) else repo.ending(name)[:1]:
            votes[f] = votes.get(f, 0) + 4
    for t in failing[:MAX_TESTS]:
        if hit := find_test(repo, t, cwd, verify):
            for _, f, _ in _imports(repo, hit[0], used):
                votes[f] = votes.get(f, 0) + 1
            # tests/test_cart.py is about cart.py
            stem = re.sub(r"^test_|_test$|\.(?:test|spec)$|^tests?$", "", os.path.splitext(os.path.basename(hit[0]))[0])
            near = [f for ext in _LANG for f in repo.ending(f"{stem}{ext}")] if stem else []
            near.sort(key=lambda f: -len(os.path.commonprefix([f, hit[0]])))
            for f in near[:1]:
                votes[f] = votes.get(f, 0) + 3
    for fs in _definers(repo, used).values():
        if len(fs) <= 3:  # a name that many files define says nothing
            for f in fs:
                votes[f] = votes.get(f, 0) + 1
    return sorted((f for f in votes if not is_test_file(f)), key=lambda f: (-votes[f], f))


def _fit(parts: list[str], limit: int) -> tuple[str, list[str]]:
    """The first parts matter most. One that doesn't fit is cut at a line; those after it are named, not shown."""
    out, left, used = [], [], 0
    for p in parts:
        title = p.split("\n", 1)[0].lstrip("# ")[:120]
        room = limit - used
        if len(p) <= room:
            out.append(p)
        elif room > 600 and not left:
            kept = p[:room - 80].rsplit("\n", 1)[0]
            out.append(kept + ("\n```" if kept.count("```") % 2 else "") + "\n… (cut to fit)")
            left.append(title)
        else:
            left.append(title)
        used += len(out[-1]) + 2 if out else 0
    if left:
        out.append("Cut to keep this short: " + "; ".join(left[:8]) + ". Read the files for the rest.")
    return "\n\n".join(out), left


# ---------------------------------------------------------------- the way back


_GENERATED = re.compile(r"(?:^|/)(?:package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|uv\.lock|Cargo\.lock"
                        r"|go\.sum|Gemfile\.lock|composer\.lock)$|\.(?:min\.(?:js|css)|map|snap)$")
_HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)")
_KEEP = re.compile(r"(?:new file|deleted file|old mode|new mode|rename from|rename to|Binary files|GIT binary"
                   r"|\(generated file)")


def semantic_diff(patch: str, context: int = 1) -> str:
    """The patch with every changed line kept, and git's blob ids, repeated file names and spare context removed.
    Lock files and other generated files are counted, not shown. Doing it twice changes nothing."""
    out: list[str] = []
    for part in re.split(r"(?m)^(?=diff --git )", patch):
        if not part.startswith("diff --git "):
            continue
        lines = part.split("\n")
        name = lines[0].rsplit(" b/", 1)[-1]
        head, body, i = [lines[0]], [], 1
        while i < len(lines):
            if m := _HUNK.match(lines[i]):
                a, b = int(m[1]), int(m[3])
                left, right = int(m[2] or 1), int(m[4] or 1)
                i += 1
                rows = []
                while i < len(lines) and (left > 0 or right > 0 or lines[i].startswith("\\")):
                    mark = lines[i][:1]
                    rows.append(lines[i])
                    left -= mark in ("", " ", "-")
                    right -= mark in ("", " ", "+")
                    i += 1
                body += _trim(rows, a, b, m[5], context)
                continue
            if _KEEP.match(lines[i]):
                head.append(lines[i])
            i += 1
        if _GENERATED.search(name) and len(body) > 6:
            plus, minus = (sum(x.startswith(s) for x in body) for s in "+-")
            body = [f"(generated file, not shown: +{plus} -{minus})"]
        out += head + body
    return "\n".join(out) + ("\n" if out else "")


def _trim(rows: list[str], a: int, b: int, where: str, context: int) -> list[str]:
    changed = [i for i, r in enumerate(rows) if r[:1] in ("+", "-")]
    keep = sorted({k for i in changed for k in range(max(0, i - context), min(len(rows), i + context + 1))}
                  | {i for i, r in enumerate(rows) if r.startswith("\\") and i - 1 in changed})
    out: list[str] = []
    groups: list[list[int]] = []
    for k in keep:
        if groups and k == groups[-1][-1] + 1:
            groups[-1].append(k)
        else:
            groups.append([k])
    old_at, new_at = [a], [b]  # line numbers before each row
    for r in rows:
        old_at.append(old_at[-1] + (r[:1] in ("", " ", "-")))
        new_at.append(new_at[-1] + (r[:1] in ("", " ", "+")))
    for n, g in enumerate(groups):
        lo, hi = g[0], g[-1] + 1
        olds, news = old_at[hi] - old_at[lo], new_at[hi] - new_at[lo]
        out.append(f"@@ -{old_at[lo]},{olds} +{new_at[lo]},{news} @@{where if n == 0 else ''}")
        out += rows[lo:hi]
    return out


def changes(repo: Repo, patch: str) -> list[str]:
    """One line per file: how much changed, and in which functions or classes."""
    out = []
    for part in re.split(r"(?m)^(?=diff --git )", patch):
        if not part.startswith("diff --git "):
            continue
        name = part.split("\n", 1)[0].rsplit(" b/", 1)[-1]
        lines, plus, minus = set(), 0, 0
        n = left = right = 0
        for line in part.split("\n"):
            if left > 0 or right > 0:
                mark = line[:1]
                if mark == "+":
                    lines.add(n)
                    plus += 1
                elif mark == "-":
                    lines.add(n)
                    minus += 1
                left -= mark in ("", " ", "-")
                right -= mark in ("", " ", "+")
                n += mark in ("", " ", "+")
            elif m := _HUNK.match(line):
                n, left, right = int(m[3]), int(m[2] or 1), int(m[4] or 1)
        syms = [s for s in repo.symbols(name) if any(s.line <= k <= s.end for k in lines)]
        inner = [s.name for s in syms if not any(o is not s and s.line <= o.line and o.end <= s.end for o in syms)]
        out.append(f"{name} +{plus} -{minus}" + (f": {', '.join(inner[:8])}" if inner else ""))
    return out
