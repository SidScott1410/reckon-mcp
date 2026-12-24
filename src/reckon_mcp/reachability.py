"""Does anything in the project use the code this session has just added?

`unused` builds a graph of imports and references and walks it from what was there before the session: every module that
already existed, and the project's entry points (pyproject.toml, package.json, Makefile, CI files and the like). New
files, functions, classes and methods that the walk doesn't get to are unused. Scripts that only use each other are too.

Python is read with `ast`: files, functions, classes and methods. JavaScript and TypeScript have no parser in the
standard library, so their import statements are read with patterns, and whole files are judged. For shell and Perl
scripts it is enough that something names them. Other languages aren't judged, because their files are often joined
without an import (a Go package, Rails autoloading).

Names are matched, not types, and every doubt is settled in favour of "used": a decorated function is registered
somewhere, a method of a class with a base class may be an override, a string that spells a name may be a getattr, and
a folder that some module loads at run time uses all of its files. So it misses some unused code, and it can be fooled
by an import that nothing needs. It never runs or imports the project.

The answer is None when there is nothing to compare with: no project on disk, no code in it from before the session, or
too much to read in MAX_SECONDS.
"""
from __future__ import annotations

import ast
import os
import re
import sys
import time
import warnings
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field

PY = (".py", ".pyi", ".pyw")
JS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte")
SCRIPT = (".sh", ".bash", ".zsh", ".pl")
CODE = PY + JS + SCRIPT
_CONFIG = (".toml", ".json", ".cfg", ".ini", ".yml", ".yaml", ".html", ".htm", ".service", ".mk", ".gradle", ".xml")
_MANIFEST = re.compile(r"(?:pyproject\.toml|package\.json|setup\.(?:py|cfg)|(?:GNU)?[Mm]akefile|justfile|Procfile"
                       r"|tox\.ini|(?:.*\.)?Dockerfile(?:\..*)?|(?:docker-)?compose(?:\..*)?\.ya?ml)$")
_ROOTS = (".git", "pyproject.toml", "package.json", "setup.py", "setup.cfg")
_SKIP = {"node_modules", "__pycache__", "site-packages", "dist", "build", "venv", "env", "target", "vendor", "coverage"}
MAX_FILES, MAX_BYTES, MAX_SECONDS = 12_000, 1_000_000, 4.0

# found by a tool or framework because of where they are or what they are called
_BY_PLACE = re.compile(r"(?:^|/)(?:migrations|management/commands|templatetags|alembic/versions|versions)/[^/]+\.py$"
                       r"|(?:^|/)(?:conftest|noxfile|setup|manage|wsgi|asgi|sitecustomize|gunicorn[.\w]*|dodo|fabfile)\.py$"
                       r"|(?:^|/)pages/.+\.[jt]sx?$|\.d\.ts$|\.config\.[cm]?[jt]s$|\.stories\.[jt]sx?$"
                       r"|(?:^|/)app/(?:.+/)?(?:page|layout|route|loading|error|not-found|template|default)\.[jt]sx?$"
                       r"|(?:^|/)(?:middleware|instrumentation)\.[jt]s$|(?:^|/)routes/.+\.[jt]sx?$")
_TEST = re.compile(r"(?:^|/)(?:test_[^/]*|[^/]*_test)\.py$|\.(?:test|spec)\.[cm]?[jt]sx?$")
_LOADS = re.compile(r"\b(?:iter_modules|walk_packages|import_module|__import__|spec_from_file_location|entry_points"
                    r"|autodiscover\w*|runpy|require\.context|import\.meta\.glob)\b")
_LISTS = re.compile(r"\b(?:glob|rglob|iterdir|listdir|scandir|readdir(?:Sync)?)\s*\(")
_PLAIN_DECORATORS = {"staticmethod", "classmethod", "property", "cached_property", "cache", "lru_cache", "wraps",
                     "dataclass", "contextmanager", "asynccontextmanager", "total_ordering", "override", "final",
                     "overload", "abstractmethod", "njit", "jit", "no_type_check", "runtime_checkable"}
_JS_IMPORT = re.compile(r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*(?:\.\s*resolve\s*)?\(\s*"""
                        r"""|\bnew\s+(?:Worker|URL)\s*\(\s*)(['"`])([^'"`\n]+)\1""")
_WORD = re.compile(r"[A-Za-z_]\w*")
Def = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef


def judged(path: str) -> bool:
    return path.lower().endswith(CODE)


@dataclass
class Unused:
    files: set[str] = field(default_factory=set)
    symbols: dict[str, set[str]] = field(default_factory=dict)  # file -> names, `Class.method` for a method
    lines: dict[str, Counter] = field(default_factory=dict)  # file -> the raw lines only they have
    used: dict[str, int] = field(default_factory=dict)  # file -> how many of its new definitions are used
    checked: set[str] = field(default_factory=set)  # new files that it could give an answer for

    @property
    def names(self) -> list[str]:
        return [os.path.basename(p) for p in sorted(self.files)] + [n for p in sorted(self.symbols)
                                                                    for n in sorted(self.symbols[p])]


# ---------------------------------------------------------------- reading Python


@dataclass
class Part:
    """A piece of a file that is used, or not, as a whole: its top level, a function, a class or a method."""
    names: set[str] = field(default_factory=set)  # every name, attribute and name-like string in it
    texts: list[str] = field(default_factory=list)  # its other strings
    imports: list[tuple[int, str, tuple[str, ...]]] = field(default_factory=list)  # (level, module, names)


@dataclass
class Definition:
    name: str  # `Class.method` for a method
    first: int
    last: int
    inherits: bool = False  # the class, or the method's class, has a base class
    registered: bool = False  # a decorator hands it to something else
    part: Part = field(default_factory=Part)

    @property
    def method(self) -> bool:
        return "." in self.name


def parse(text: str) -> ast.Module | None:
    try:
        with warnings.catch_warnings():  # about the project's own code, not ours to report
            warnings.simplefilter("ignore")
            return ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


def _decorated(node: Def) -> bool:
    for d in node.decorator_list:
        d = d.func if isinstance(d, ast.Call) else d
        name = d.attr if isinstance(d, ast.Attribute) else getattr(d, "id", "")
        if name not in _PLAIN_DECORATORS and name not in ("setter", "getter", "deleter"):
            return True
    return False


def _own(body: Iterable[ast.stmt]) -> Iterator[ast.stmt]:
    """Statements at this level, also inside `if`, `try` and `with`, where definitions often are."""
    for s in body:
        yield s
        if isinstance(s, (ast.If, ast.Try, ast.With)):
            for name in ("body", "orelse", "finalbody"):
                yield from _own(getattr(s, name, []))
            for h in getattr(s, "handlers", []):
                yield from _own(h.body)


def definitions(tree: ast.Module) -> dict[str, tuple[Def, bool]]:
    """Top-level functions and classes, and the methods of those classes: name -> (node, has a base class)."""
    out: dict[str, tuple[Def, bool]] = {}
    for s in _own(tree.body):
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            base = isinstance(s, ast.ClassDef) and (bool(s.keywords) or any(
                getattr(b, "id", "") != "object" for b in s.bases))
            out[s.name] = (s, base)
            if isinstance(s, ast.ClassDef):
                out.update({f"{s.name}.{m.name}": (m, base) for m in _own(s.body)
                            if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))})
    return out


def _collect(node: ast.AST, part: Part, leave: set[int]) -> None:
    stack = [node]
    while stack:
        n = stack.pop()
        if id(n) in leave and n is not node:
            continue
        if isinstance(n, ast.Name):
            part.names.add(n.id)
        elif isinstance(n, ast.Attribute):
            part.names.add(n.attr)
        elif isinstance(n, ast.keyword) and n.arg:
            part.names.add(n.arg)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) < 5000:
            (part.names.add if n.value.isidentifier() else part.texts.append)(n.value)
        elif isinstance(n, ast.Import):
            part.imports += [(0, a.name, ()) for a in n.names]
            part.names.update(x for a in n.names for x in a.name.split("."))
        elif isinstance(n, ast.ImportFrom):
            part.imports.append((n.level, n.module or "", tuple(a.name for a in n.names)))
            part.names.update(a.name for a in n.names)
        stack.extend(ast.iter_child_nodes(n))


def _parts(tree: ast.Module, new: set[str]) -> tuple[Part, list[Definition]]:
    """(everything that isn't one of the new definitions, those definitions)"""
    defs = {name: d for name, d in definitions(tree).items() if name in new}
    leave = {id(node) for node, _ in defs.values()}
    rest, out = Part(), []
    _collect(tree, rest, leave)
    for name, (node, base) in defs.items():
        first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
        d = Definition(name, first, node.end_lineno or node.lineno, base, _decorated(node))
        _collect(node, d.part, leave)
        out.append(d)
    return rest, out


class _Shape(ast.NodeTransformer):
    def visit_Constant(self, node: ast.Constant) -> ast.AST:
        return ast.copy_location(ast.Constant(type(node.value).__name__), node)


def shape(text: str) -> Counter | None:
    """What a Python file's statements do, with the values taken out. Comments, docstrings, spacing and constants don't
    change it, so a file that is rewritten to try another number keeps its shape. None if it doesn't parse."""
    tree = parse(text)
    if tree is None:
        return None
    for n in ast.walk(tree):
        body = getattr(n, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) and isinstance(
                body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
            n.body = body[1:]  # type: ignore[attr-defined]
    out: Counter = Counter()
    for n in ast.walk(_Shape().visit(tree)):
        if isinstance(n, ast.stmt):
            for name in ("body", "orelse", "finalbody", "handlers"):  # those are counted by themselves
                if isinstance(getattr(n, name, None), list):
                    setattr(n, name, [])
            out[ast.dump(n)] += 1
    return out


# ---------------------------------------------------------------- the project


class Project:
    """The code and configuration under `root`, read once."""

    def __init__(self, root: str, seconds: float = MAX_SECONDS) -> None:
        self.root = root.rstrip("/") or "/"
        self.files: dict[str, str] = {}  # path from the root -> text
        self.complete = os.path.isdir(self.root)
        self._loaders: list[str] | None = None
        self.parts: dict[str, Part | None] = {}  # Python files that were read, as they are on disk
        end = time.monotonic() + seconds
        for folder, dirs, names in os.walk(self.root):
            dirs[:] = [d for d in dirs if d not in _SKIP and (not d.startswith(".") or d in (".github", ".circleci"))]
            for n in names:
                if not (n.lower().endswith(CODE + _CONFIG) or _MANIFEST.match(n)):
                    continue
                p = os.path.join(folder, n)
                try:
                    if os.path.getsize(p) <= MAX_BYTES:
                        with open(p, encoding="utf-8", errors="replace") as f:
                            self.files[os.path.relpath(p, self.root)] = f.read()
                except OSError:
                    continue
            if len(self.files) > MAX_FILES or time.monotonic() > end:
                self.complete = False
                return


    @property
    def loaders(self) -> list[str]:
        """Files that load or list others at run time."""
        if self._loaders is None:
            self._loaders = [p for p, t in self.files.items() if _LOADS.search(t) or _LISTS.search(t)]
        return self._loaders


_projects: dict[str, Project] = {}
_answers: dict[tuple, Unused | None] = {}  # a checkpoint scores the earlier ones again


def project(root: str) -> Project:
    """The project on disk. A hook is one short process, so what is read once stays right; `forget` is for tests."""
    if root not in _projects:
        _projects[root] = Project(root)
    return _projects[root]


def forget() -> None:
    _projects.clear()
    _answers.clear()


def project_root(path: str, session_root: str, created: Iterable[str]) -> str | None:
    """The folder whose code could use `path`: the session's own. Or the one with a manifest that the session made,
    which is a new project, or, for a path outside the session's folder, the repository it is in."""
    made = {os.path.dirname(p) for p in created if os.path.basename(p) in _ROOTS}
    root, d = session_root.rstrip("/"), os.path.dirname(path)
    inside = bool(root) and path.startswith(root + "/")
    while len(d) > 1:
        if inside and d == root:
            return root
        if d in made or (not inside and any(os.path.exists(os.path.join(d, m)) for m in _ROOTS)):
            return d
        d = os.path.dirname(d)
    return None


# ---------------------------------------------------------------- the graph


def _stem(rel: str) -> str:
    """`pkg/mod` for pkg/mod.py, and `pkg` for pkg/__init__.py or pkg/index.ts."""
    s = os.path.splitext(rel)[0]
    if os.path.splitext(s)[1] == ".d":
        s = s[:-2]
    folder, name = os.path.split(s)
    return folder if name in ("__init__", "index") and folder else s


def _python_target(level: int, module: str, importer: str) -> list[str]:
    """Where an import may point, as path stems from the project's root. Absolute ones may start in any folder above the
    file, or in a source folder."""
    here = os.path.dirname(importer)
    name = module.replace(".", "/")
    if level:
        base = here
        for _ in range(level - 1):
            base = os.path.dirname(base)
        return [os.path.normpath(os.path.join(base, name)) if name else base or "."]
    out, d = [], here
    while True:
        out += [os.path.join(d, name), *(os.path.join(d, s, name) for s in ("src", "lib", "app", "python"))]
        if not d:
            return out
        d = os.path.dirname(d)


class _Graph:
    def __init__(self, files: Mapping[str, str], created: set[str], base: Mapping[str, str | None], asked: str,
                 disk: Project) -> None:
        self.files, self.created, self.asked, self.disk = files, created, asked, disk
        self.taken = {os.path.basename(p) for p in files if p not in created}
        self.stems = {_stem(p): p for p in created}
        self.tops = {_stem(p).split("/")[0] for p in files if p not in created and p.endswith(PY)}
        self.needles: dict[str, tuple[str, list[str]]] = {}
        self.live_files: set[str] = set()
        self.live: set[tuple[str, str]] = set()
        self.words: set[str] = set()  # names in live code, wherever it is
        self.prefixes: set[str] = set()  # f"visit_{x}"
        self.said: dict[str, set[str]] = {}  # file -> names in its live parts
        self.imports: dict[str, set[str]] = {}  # file -> stems its live parts import
        self.new: dict[str, list[Definition]] = {}
        self.rest: dict[str, Part] = {}
        for p in {*created, *base}:
            text = files.get(p)
            if text is None or not p.endswith(PY):
                continue
            tree = parse(text)
            if tree is None:
                continue
            before = parse(base.get(p) or "") if p not in created else None
            old = set(definitions(before)) if before else set()
            if p not in created and before is None:
                continue  # it didn't parse before, so what is new in it can't be told
            self.rest[p], self.new[p] = _parts(tree, set(definitions(tree)) - old)

    # -- is a new file used?

    def _names_it(self, text: str, rel: str) -> bool:
        """Does this text name the file, by path, file name or dotted name?"""
        if rel not in self.needles:
            name, stem = os.path.basename(rel), _stem(rel)
            if name in self.taken:  # an older file has the same name, so this one has to be named with its folder
                name = "/".join(rel.split("/")[-2:])
            stems = {stem, stem.split("/", 1)[-1] if stem.startswith(("src/", "lib/", "app/")) else stem}
            self.needles[rel] = name, [x for s in stems if "/" in s for x in (s, s.replace("/", "."))]
        name, longer = self.needles[rel]
        return any(x in text for x in longer) or (name in text and bool(
            re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", text)))

    def _reads_folder(self, text: str, folder: str, user: str) -> bool:
        """Does this module load whatever is in that folder?"""
        near = os.path.dirname(user) in {folder, os.path.dirname(folder)} - {""}
        name = os.path.basename(folder)
        named = name in text and bool(re.search(rf"['\"/]{re.escape(name)}['\"/]", text))
        if near and _LOADS.search(text):
            return True  # a package that imports its own modules
        return named and bool(_LOADS.search(text) or _LISTS.search(text))

    def _use_file(self, rel: str) -> bool:
        if rel in self.live_files:
            return False
        self.live_files.add(rel)
        d = os.path.dirname(rel)
        while d:  # importing a module runs the packages it is in
            for init in ("__init__.py",):
                p = os.path.join(d, init)
                if p in self.created and p not in self.live_files:
                    self._use_file(p)
            d = os.path.dirname(d)
        if rel in self.rest:
            self._read(rel, self.rest[rel])
        elif rel.endswith(CODE):
            self._scan(rel, self.files.get(rel, ""))
        return True

    # -- what live code says

    def _read(self, rel: str, part: Part) -> None:
        self.words |= part.names
        self.said.setdefault(rel, set()).update(part.names)
        self.prefixes |= {n for n in part.names if n.endswith("_") and len(n) > 2 and not n.startswith("__")}
        seen = self.imports.setdefault(rel, set())
        for level, module, names in part.imports:
            for t in _python_target(level, module, rel):
                seen.add(t)
                seen |= {os.path.normpath(os.path.join(t, n)) for n in names if n != "*"}
            top = module.split(".")[0]
            if not level and top not in sys.stdlib_module_names and top not in self.tops:
                seen |= {s for s in self.stems if s.endswith("/" + module.replace(".", "/"))}  # by way of sys.path
        said = "\n".join(t for t in part.texts if "." in t or "/" in t)
        for stem, p in self.stems.items():
            if p != rel and p not in self.live_files and (stem in seen or self._names_it(said, p)):
                self._use_file(p)

    def _scan(self, rel: str, text: str) -> None:
        """JavaScript, shell, and configuration."""
        here = os.path.dirname(rel)
        if not rel.endswith(CODE):  # `x = "pkg.cli:main"` names a function too
            stems = {_stem(p) for p in {*self.created, *self.rest} if self._names_it(text, p)}
            if stems:
                self.said[rel], self.imports[rel] = set(_WORD.findall(text)), stems
        targets = [m[1] for m in _JS_IMPORT.findall(text)] if rel.endswith((*JS, ".html", ".htm")) else []
        for p in self.created - self.live_files:
            if p == rel:
                continue
            stem = _stem(p)
            for t in targets:
                bare = os.path.splitext(t)[0] if t.endswith(JS) else t
                if t.startswith("."):
                    hit = os.path.normpath(os.path.join(here, bare)) in (stem, os.path.splitext(p)[0])
                else:  # an alias (`@/x/y`, `~/x`) or a workspace package
                    tail = bare.split("/", 1)[-1]
                    hit = "/" in bare and ("/" + stem).endswith("/" + tail)
                if hit:
                    self._use_file(p)
                    break
            else:
                if self._names_it(text, p):
                    self._use_file(p)

    def _uses_symbol(self, p: str, d: Definition) -> bool:
        short = d.name.rsplit(".", 1)[-1]
        if d.method:
            owner = d.name.split(".")[0]
            if any(x.name == owner for x in self.new[p]) and (p, owner) not in self.live:
                return False
            if d.inherits:
                return True
        if d.registered or (short.startswith("__") and short.endswith("__")):
            return True
        if re.search(rf"(?<!\w){re.escape(short)}(?!\w)", self.asked):
            return True
        if _TEST.search(p) and short.lower().startswith("test"):
            return True
        if d.method:
            return short in self.words or any(short.startswith(x) for x in self.prefixes)
        if short in self.said.get(p, ()):
            return True
        stem = _stem(p)
        above = {stem}
        while stem := os.path.dirname(stem):
            above.add(stem)
        return any(short in names and above & self.imports.get(q, set()) for q, names in self.said.items() if q != p)

    # -- the walk

    def walk(self) -> None:
        old = [p for p in self.files if p not in self.created]
        stdlib = sys.stdlib_module_names
        keys = {w for p in self.created for w in (os.path.basename(_stem(p)), os.path.basename(p), os.path.basename(
            os.path.dirname(p))) if w and w not in stdlib}
        keys |= {d.name.rsplit(".", 1)[-1] for ds in self.new.values() for d in ds}
        keys |= {os.path.basename(_stem(p)) for p in self.created}
        tests = {os.path.dirname(p) for p in old if _TEST.search(p)}
        for p in old:
            text = self.files[p]
            if p in self.rest:
                self.live_files.add(p)
                self._read(p, self.rest[p])
            elif any(k in text for k in keys):
                self._old(p, text)
        for p in {*self.disk.loaders, *self.new} - self.created:
            for folder in {os.path.dirname(q) for q in self.created - self.live_files} - {""}:
                if self._reads_folder(self.files.get(p, ""), folder, p):
                    for q in [q for q in self.created - self.live_files if os.path.dirname(q) == folder]:
                        self._use_file(q)
        for p in sorted(self.created):
            if _BY_PLACE.search(p) or _MANIFEST.match(os.path.basename(p)) or p.startswith(".github/"):
                self._use_file(p)
            elif _TEST.search(p) and (os.path.dirname(p) in tests or self._imports_old(p)):
                self._use_file(p)
            elif os.path.basename(p) in ("__init__.py", "__main__.py") and any(
                    os.path.dirname(q) == os.path.dirname(p) and q.endswith(PY) for q in old):
                self._use_file(p)
        changed = True
        while changed:
            changed = False
            for p, ds in self.new.items():
                if p not in self.live_files:
                    continue
                for d in ds:
                    if (p, d.name) not in self.live and self._uses_symbol(p, d):
                        self.live.add((p, d.name))
                        self._read(p, d.part)
                        changed = True

    def _old(self, p: str, text: str) -> None:
        if p.endswith(PY):
            known = self.disk.files.get(p) is text
            part = self.disk.parts.get(p) if known else None
            if part is None and (tree := parse(text)):
                part = _parts(tree, set())[0]
                if known:
                    self.disk.parts[p] = part
            if part is not None:
                return self._read(p, part)
            self.words |= (w := set(_WORD.findall(text)))
            self.said[p] = w
        elif p.endswith(JS):
            self.words |= set(_WORD.findall(text))
        return self._scan(p, text)

    def _imports_old(self, p: str) -> bool:
        part = self.rest.get(p)
        if part is None:
            return any(t.startswith(".") for _, t in _JS_IMPORT.findall(self.files.get(p, "")))
        old = {_stem(q) for q in self.files if q not in self.created and q.endswith(PY)}
        old |= {os.path.dirname(q) for q in self.files if q not in self.created and q.endswith(PY)} - {""}
        return any({t, *(os.path.normpath(os.path.join(t, n)) for n in names)} & old
                   for level, module, names in part.imports for t in _python_target(level, module, p))


def unused(root: str, created: set[str], now: Mapping[str, str | None], before: Mapping[str, str | None],
           asked: str = "", disk: str | None = None) -> Unused | None:
    """What this session added that nothing uses, in the project at `root`.

    created: files the session made. now: the text of the files it edited, as they are at the time in question; None for
    one that isn't there. before: the same files as it found them. asked: what the user wrote, where a name counts as a
    use. disk: where a copy of the project is, for a replay. Paths are absolute, under `root`."""
    key = (root, disk, asked, frozenset(created), frozenset(now.items()), frozenset(before.items()))
    if key not in _answers:
        _answers[key] = _unused(root.rstrip("/"), created, now, before, asked, disk)
    return _answers[key]


def _unused(root: str, created: set[str], now: Mapping[str, str | None], before: Mapping[str, str | None], asked: str,
            disk: str | None) -> Unused | None:
    def rel(paths: Iterable[str]) -> dict[str, str]:
        return {p[len(root) + 1:]: p for p in paths if p.startswith(root + "/")}

    full = {p for p in rel(created) if judged(p) or _MANIFEST.match(os.path.basename(p))}
    edited = rel(before)
    if not any(judged(p) for p in [*full, *edited]):
        return None
    on_disk = project(disk or root)
    if not on_disk.complete:
        return None
    files = dict(on_disk.files)
    for p, q in rel(now).items():
        text = now[q]
        if text is not None:
            files[p] = text
        elif p in files:
            del files[p]
    if not any(judged(p) and p not in full for p in files):
        return None
    changed = {p: before[q] for p, q in edited.items() if p not in full and before[q] is not None}
    g = _Graph(files, full, changed, asked, on_disk)
    g.walk()
    out = Unused(checked={os.path.join(root, p) for p in full if judged(p)})
    out.files = {os.path.join(root, p) for p in full if judged(p) and p not in g.live_files}
    for p, ds in g.new.items():
        out.used[os.path.join(root, p)] = sum((p, d.name) in g.live for d in ds)
        dead = [d for d in ds if (p, d.name) not in g.live] if p in g.live_files else []
        if not dead:
            continue
        q, lines, used = os.path.join(root, p), files[p].splitlines(), set()
        gone = {n for d in dead for n in range(d.first, d.last + 1)}
        for d in ds:  # a used method keeps its lines
            if d not in dead and d.method:
                used |= set(range(d.first, d.last + 1))
        out.symbols[q] = {d.name for d in dead if not (d.method and any(x.name == d.name.split(".")[0] for x in dead))}
        out.lines[q] = Counter(lines[n - 1] for n in gone - used if n <= len(lines))
    return out
