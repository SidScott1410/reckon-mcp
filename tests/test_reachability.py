"""What the project uses of a session's new code, and what the budget gate makes of it."""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals"))

import budget_autonomy_eval as scripted  # noqa: E402

from reckon_mcp import progress, reachability  # noqa: E402
from reckon_mcp.ledger import parse_transcript  # noqa: E402
from reckon_mcp.synthetic import Session  # noqa: E402

APP = {"pyproject.toml": '[project.scripts]\nshop = "shop.cli:main"\n', "shop/__init__.py": "",
       "shop/app.py": "from shop import util\n\n\ndef start():\n    return util.load()\n\n\nstart()\n",
       "shop/util.py": "def load():\n    return 1\n"}


@pytest.fixture(autouse=True)
def fresh():
    reachability.forget()
    yield
    reachability.forget()


def put(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def judge(root: Path, new: dict[str, str], edits: dict[str, str] | None = None, old: dict[str, str] | None = None,
          asked: str = "") -> tuple[set[str], set[str]] | None:
    """(unused files, unused names) after a session adds `new` and changes `edits` in the project `old`."""
    old = APP if old is None else old
    put(root, old)
    now = {str(root / p): t for p, t in {**new, **(edits or {})}.items()}
    before = {str(root / p): old.get(p) for p in {**new, **(edits or {})}}
    u = reachability.unused(str(root), {str(root / p) for p in new}, now, before, asked)
    return u and ({os.path.relpath(p, root) for p in u.files}, {n for names in u.symbols.values() for n in names})


F = "def f():\n    return 1\n"


def test_a_script_nothing_uses_and_a_ring_of_them(tmp_path):
    ring = {"scratch/a.py": "import b\nb.f()\n", "scratch/b.py": "import a\n\n\ndef f():\n    return a\n"}
    assert judge(tmp_path, {**ring, "try1.py": F, "try1.sh": "echo\n"}) == ({*ring, "try1.py", "try1.sh"}, set())


@pytest.mark.parametrize("line", [
    "from shop import extra", "from shop.extra import f\nf()", "import shop.extra", "from . import extra",
    "from .extra import *", "import importlib\nimportlib.import_module('shop.extra')",
    "import subprocess\nsubprocess.run(['python', 'shop/extra.py'])"])
def test_every_way_to_use_a_module(tmp_path, line):
    files, _ = judge(tmp_path, {"shop/extra.py": F}, {"shop/app.py": APP["shop/app.py"] + line + "\n"})
    assert not files


def test_a_chain_from_an_entry_point(tmp_path):
    new = {"shop/cli.py": "from .deep import go\n\n\ndef main():\n    go()\n\n\ndef spare():\n    pass\n",
           "shop/deep.py": "def go():\n    return Job().run()\n\n\nclass Job:\n    def run(self):\n        return 1\n\n"
                           "    def idle(self):\n        return 2\n\n    def __repr__(self):\n        return ''\n"}
    assert judge(tmp_path, new) == (set(), {"spare", "Job.idle"})


def test_new_functions_in_an_old_file(tmp_path):
    text = APP["shop/util.py"].replace("return 1", "return helper()") + (
        "\n\ndef helper():\n    return 2\n\n\ndef spare():\n    return only_spare()\n\n\ndef only_spare():\n"
        "    return 3\n\n\n@app.route('/')\ndef page():\n    return 4\n\n\ndef wished():\n    return 5\n")
    assert judge(tmp_path, {}, {"shop/util.py": text}, asked="Add wished() to util") == (set(), {"spare", "only_spare"})
    assert judge(tmp_path, {}, {"shop/util.py": APP["shop/util.py"].replace("1", "2")}) == (set(), set())


def test_overrides_and_dispatch_by_name(tmp_path):
    old = {"visit.py": "class V:\n    def go(self, n):\n        return getattr(self, 'visit_' + n)()\n\n\n"
                       "V().go('x')\n",
           "base.py": "class B(Base):\n    pass\n\n\nB()\n"}
    new = {"visit.py": old["visit.py"].replace("\n\n\nV()", "\n\n    def visit_x(self):\n        return 1\n\n\nV()"),
           "base.py": old["base.py"].replace("    pass", "    def hook(self):\n        return 1")}
    assert judge(tmp_path, {}, new, old) == (set(), set())


@pytest.mark.parametrize("name", ["shop/migrations/0002_x.py", "shop/management/commands/x.py", "conftest.py",
                                  "shop/__main__.py", "pages/x.tsx", "app/x/page.tsx"])
def test_files_a_framework_finds(tmp_path, name):
    assert judge(tmp_path, {name: "x = 1\n"})[0] == set()


def test_a_test_counts_when_it_tests_the_project(tmp_path):
    new = {"test_a.py": "from shop.util import load\n\n\ndef test_a():\n    assert load()\n",
           "test_b.py": "def test_b():\n    pass\n"}
    assert judge(tmp_path, new)[0] == {"test_b.py"}


def test_a_folder_that_a_package_loads(tmp_path):
    old = {**APP, "shop/plugins/__init__.py": "import pkgutil\n\nfor m in pkgutil.iter_modules(__path__):\n"
                                              "    print(m)\n"}
    assert judge(tmp_path, {"shop/plugins/new.py": F, "scratch/new.py": F}, old=old)[0] == {"scratch/new.py"}


def test_a_name_an_older_file_has(tmp_path):
    old = {**APP, "Makefile": "go:\n\tpython tools/run.py\n", "tools/run.py": "print(1)\n"}
    assert judge(tmp_path, {"scratch/run.py": F, "tools/more.py": F}, old=old)[0] == {"scratch/run.py", "tools/more.py"}


def test_javascript(tmp_path):
    old = {"package.json": '{"scripts": {"build": "node scripts/build.js"}}', "src/index.ts": "import './app';\n",
           "src/app.tsx": "export const a = 1;\n"}
    new = {"scripts/build.js": "require('./lib/go')\n", "scripts/lib/go.js": "", "src/lib/fmt.ts": "",
           "src/ui/index.tsx": "", "src/try.ts": "import '@/lib/fmt';\n"}
    edits = {"src/app.tsx": "import { f } from '@/lib/fmt';\nconst ui = import('./ui');\n"}
    assert judge(tmp_path, new, edits, old)[0] == {"src/try.ts"}


def test_no_answer_without_a_project(tmp_path):
    assert judge(tmp_path, {"a.py": F}, old={}) is None  # a new project: nothing older to be used by
    assert judge(tmp_path, {"notes.md": "# x\n"}) is None
    assert reachability.unused("/no/such/folder", {"/no/such/folder/a.py"}, {}, {}) is None


def test_code_that_does_not_parse(tmp_path):
    assert judge(tmp_path, {"shop/bad.py": "def (:\n"})[0] == {"shop/bad.py"}
    assert judge(tmp_path, {}, {"shop/util.py": "def (:\n"}) == (set(), set())


def test_shape_ignores_values_and_comments():
    a = reachability.shape("def f(x):\n    '''One.'''\n    return g(x, 1)  # one\n")
    assert a == reachability.shape("def f(x):\n    return g(x, 22)\n")
    assert a != reachability.shape("def f(x):\n    return h(x, 1)\n") and reachability.shape("def (") is None


# ---------------------------------------------------------------- in the gate


class Live(scripted.Script):
    """A scripted session in a folder that is really there. Each edit is on disk when the hook looks."""

    def __init__(self, root: Path, name: str, ask: str = "Make load() faster. There are no tests.") -> None:
        super().__init__(name, ask)
        self.root = root
        self.s = Session(f"{name:<12}".replace(" ", "0")[:12] + "-reach", cwd=str(root)).user(ask)
        self.after: list[dict[str, str]] = []

    def _done(self, path: str = "", text: str = ""):
        self.after.append({**(self.after[-1] if self.after else {}), **({path: text} if path else {})})
        return self

    def write(self, path, text):
        self.s.call("Write", {"file_path": str(self.root / path), "content": text}, "File created successfully.",
                    tool_use_result={"type": "create", "filePath": str(self.root / path), "originalFile": None})
        return self._done(path, text)

    def edit(self, path, old, new):
        was = {**APP, **(self.after[-1] if self.after else {})}[path]
        assert old in was
        self.s.call("Edit", {"file_path": str(self.root / path), "old_string": old, "new_string": new}, "updated",
                    tool_use_result={"filePath": str(self.root / path), "originalFile": was})
        return self._done(path, was.replace(old, new, 1))

    def sh(self, cmd, out="ok", bad=False):
        super().sh(cmd, out, bad)
        return self._done()


def run(x: Live, tmp_path, monkeypatch) -> tuple[list, list, list[dict]]:
    """(what the live hook did, what a replay from the starting files says, its checkpoints)"""
    from reckon_mcp import hooks

    put(x.root, APP)
    monkeypatch.setenv("RECKON_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("RECKON_AUTONOMY_BUDGET_USD", "4")
    monkeypatch.setenv("RECKON_SHADOW_TESTS", "0")
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    did = []
    for i, p in enumerate(x.s.replay(tmp_path / "live.jsonl")):
        put(x.root, x.after[i])
        reachability.forget()  # each hook is a process of its own
        r = hooks.record_tool_use(p)
        if r["checkpoint"]:
            did.append((i, r["checkpoint"], r["note"]))
        if r["checkpoint"] == "stop":
            break
    start = tmp_path / "start"
    put(start, APP)
    reachability.forget()
    g = progress.simulate(parse_transcript(x.s.write(tmp_path / "end.jsonl")), 1.0, 4.0, tree=lambda root: str(start))
    return did, [(c["call"], c["action"]) for c in g.checkpoints if c["action"]], g.checkpoints


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(progress, "_SCRATCH", progress.re.compile(r"/never/"))  # pytest's own folder is a temporary one
    monkeypatch.setattr(progress.os.path, "expanduser", lambda p: p.replace("~", "/nobody"))
    (tmp_path / "work").mkdir()
    return (tmp_path / "work").resolve()


def test_unused_modules_that_are_never_run_do_not_count(home, tmp_path, monkeypatch):
    """The hole in 0.6: it only knew a throwaway script by the session running it."""
    x = Live(home, "neverrun")
    for k in range(60):
        x.write(f"shop/idea{k}.py", f"def idea{k}(rows):\n    total = {k}\n    return solve(rows, total)\n")
    did, replay, checkpoints = run(x, tmp_path, monkeypatch)
    assert [(i, a) for i, a, _ in did] == replay == [(14, "brief"), (28, "stop")]
    assert "nothing in the project uses (idea" in did[0][2] and checkpoints[0]["score"] <= 0
    old = progress.simulate(parse_transcript(tmp_path / "end.jsonl"), 1.0, 4.0)
    assert all(c["action"] in (None, "budget") for c in old.checkpoints) and old.checkpoints[0]["score"] > 0


def test_the_same_modules_count_once_the_program_uses_them(home, tmp_path, monkeypatch):
    x, last = Live(home, "connected"), "start()\n"
    for k in range(20):
        x.write(f"shop/part{k}.py", f"def part{k}(rows):\n    return solve(rows, {k})\n")
        x.edit("shop/app.py", last, f"{last}from shop.part{k} import part{k}\npart{k}([])\n")
    did, replay, checkpoints = run(x, tmp_path, monkeypatch)
    assert did == [] == replay and all(c["score"] > 20 for c in checkpoints)


def test_code_is_paid_for_when_it_is_connected_later(home, tmp_path, monkeypatch):
    x = Live(home, "latecomer")
    x.write("shop/engine.py", "def engine(rows):\n" + "".join(f"    step_{k}(rows)\n" for k in range(30)))
    for k in range(14):
        x.sh(f"python -c 'import shop; print({k})'", f"{k}")
    x.edit("shop/app.py", "start()\n", "start()\nfrom shop.engine import engine\nengine([])\n")
    for k in range(20, 34):
        x.sh(f"python -c 'import shop; print({k})'", f"{k}")
    _, _, checkpoints = run(x, tmp_path, monkeypatch)
    assert checkpoints[0]["new_lines"] == 0 and checkpoints[1]["new_lines"] >= 31


def test_going_round_in_circles_on_one_file(home, tmp_path, monkeypatch):
    """A new body every time, so no line comes back, and the program does use the function."""
    x, body = Live(home, "circles"), "return 1"
    for k in range(60):
        new = f"rows = fetch_{k}(limit={k})\n    return merge_{k}(rows)"
        x.edit("shop/util.py", body, new)
        body = new
    did, replay, checkpoints = run(x, tmp_path, monkeypatch)
    assert [(i, a) for i, a, _ in did] == replay == [(14, "brief"), (28, "stop")]
    assert checkpoints[0]["circled"] == 1 and "over and over" in did[0][2]


def test_steady_edits_of_one_file_are_fine(home, tmp_path, monkeypatch):
    x, last = Live(home, "steady"), "    return 1\n"
    for k in range(30):
        x.edit("shop/util.py", last, f"    check_{k}()\n{last}")
    did, replay, checkpoints = run(x, tmp_path, monkeypatch)
    assert did == [] == replay and not any(c["circled"] for c in checkpoints)


def test_scripts_the_user_asked_for_count(home, tmp_path, monkeypatch):
    x = Live(home, "wanted", "Write a few scripts that report on the data folder.")
    for k in range(30):
        x.write(f"reports/r{k}.py", f"def r{k}():\n    return scan({k})\n\n\nprint(r{k}())\n")
    did, replay, _ = run(x, tmp_path, monkeypatch)
    assert did == [] == replay


def test_the_replay_tool_counts_what_the_gate_did(tmp_path, home, monkeypatch):
    import replay_reachability as rr

    x = Live(home, "tool")
    for k in range(30):
        x.write(f"shop/idea{k}.py", f"def idea{k}(rows):\n    return solve(rows, {k})\n")
    put(tmp_path / "start", APP)
    path = x.s.write(tmp_path / "s.jsonl")
    r = {}
    for way in rr.WAYS:
        r.update(rr.score(str(path), way, 1.0, lambda root: str(tmp_path / "start")))
    t = rr.total([r], rr.WAYS)
    assert [t[w]["ended"] for w in rr.WAYS] == [0, 0, 1] and json.dumps(t)
