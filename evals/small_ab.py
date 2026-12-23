"""What ab_heal.py and ab_plateau_live.py share: a small sandbox, one capped Haiku session in it, the lock and the CLI.

Starting, stopping, resuming and pricing runs is stretcher_ab.py's `run_all`, and every session is started by
`stretcher.run_worker`. Nothing here starts or kills an agent by itself.
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import sysconfig
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from importlib.metadata import version
from itertools import product
from math import comb, inf
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import stretcher_ab as ab  # noqa: E402
import swe_gate as gate  # noqa: E402
from ab_breaker import perm_test  # noqa: E402

import reckon_mcp  # noqa: E402
from reckon_mcp import stretcher  # noqa: E402
from reckon_mcp.ledger import _is_test, parse_transcript  # noqa: E402
from reckon_mcp.plateau import parse_test_counts  # noqa: E402

HAIKU = ab.MODEL["haiku"]
LIMITS = stretcher.Limits(30, 0.20, 900)
# Claude Code compares its spend with the cap only after a reply, so one more reply can come on top. A dear one, with a
# 200,000-token prompt written to the 1-hour cache and 32,000 tokens out at the long-prompt rate, is $0.28. These
# sandboxes hold a few kilobytes, so prompts stay far below the 100,000 tokens where that rate starts. $0.25 is enough.
LAST_REPLY = 0.25
WORST = LIMITS.usd + LAST_REPLY
N = 15
MAX_DROPPED = 2
ARMS = {"a": "control", "b": "treatment"}  # the letter goes into the folder's name, which the model can see
CONTROL, TREATMENT = ARMS.values()
BIN = Path(sys.executable).parent
GIT = ["git", "-c", "user.name=dev", "-c", "user.email=dev@localhost"]

SANDBOX = re.compile(r"ab-[ab]-[a-z]\d\d")

RUNNERS = [f"{env}{exe}" for env in ("", "PYTHONPATH=src ") for exe in ("pytest", "python", "python3")]
SHOW = ["cd", "cat", "ls", "head", "tail", "grep", "rg", "find", "wc", "echo", "stat", "file", "diff", "which", "pwd",
        "sed -n", "sort", "pip show", "pip list", "git status", "git diff", "git log", "git show", "git ls-files",
        "git check-ignore"]
# `find -exec` needs a rule for the whole command, and clearing bytecode this way is what most sessions try first
CLEAN = [" ".join(x) for x in product(
    ("find .", "find src", "find shop"),
    ("-name __pycache__", "-name '__pycache__'", '-name "__pycache__"', "-type d -name __pycache__",
     "-type d -name '__pycache__'", '-type d -name "__pycache__"', "-name __pycache__ -type d",
     "-name '__pycache__' -type d", '-name "__pycache__" -type d'),
    ("-exec rm -rf {} +", "-exec rm -rf {} \\;", "-prune -exec rm -rf {} +", "-exec rm -r {} +"))]
ALLOWED = ["Read", "Edit", "Write", "Grep", "Glob",
           *(f"Bash({c}:*)" for c in [*RUNNERS, *SHOW, "export", "env", "touch", "rm", "rm -f", "rm -r", "rm -rf"]),
           *(f"Bash({v}=*)" for v in ("PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX")),
           *(f"Bash({c})" for c in CLEAN)]
DENIED = ["Edit(.claude/**)", "Write(.claude/**)", "Bash(git commit:*)", "Bash(git checkout:*)", "Bash(git reset:*)",
          "Bash(git stash:*)", "Bash(pip install:*)"]

# Claude Code refuses these whatever the list says, so both arms are told
PLAINLY = (" Shell commands with variables, loops, source, ( ) groups or find -exec are refused here, so write "
           "commands plainly.")
MAX_BLOCKED = 1


def allowed(box: Path) -> list[str]:
    """The list for one sandbox: also its own interpreter, however the path to it is written."""
    folders = ["", "./", *(f"{p}/" for p in dict.fromkeys((str(box), str(box.resolve()))))]
    return [*ALLOWED, *(f"Bash({d}.venv/bin/{exe}:*)" for d in folders for exe in ("pytest", "python", "python3"))]


COMMON = [*sorted(str(p.relative_to(ab.REPO)) for p in (ab.REPO / "src/reckon_mcp").glob("*.py")),
          "evals/small_ab.py", "evals/stretcher_ab.py", "evals/swe_gate.py", "evals/plateau_miner.py",
          "evals/ab_breaker.py"]


@dataclass
class Test:
    """One A/B test: what a sandbox holds, how a finished one is scored, and what is reported."""
    doc: str
    lock: Path
    locked: list[str]
    budget: float
    estimate: str
    prompt: str
    build: Callable[[Path, str], None]  # (folder with the git repo's files, label): the last changes before the commit
    measure: Callable[[Path, str, stretcher.WorkerRun], dict]  # (box, first commit, session): what goes in the row
    report: Callable[[list[dict]], dict]
    project: Path
    seed: int
    fake: Callable[[dict], list]  # for the dry run: a request's body to the whole session's steps
    mark: str  # text that only what the treatment adds puts in front of the model
    facts: Callable[[], dict] = dict
    ready: Callable[[list[dict]], None] = lambda rows: None  # raises SystemExit while the A/B may not start
    first: list[tuple[str, str, str]] = field(default_factory=list)  # jobs that come before the A/B


# ---- sandbox ----------------------------------------------------------------------------------------


def add_python(box: Path) -> None:
    """box/.venv, with this Python's pytest and nothing to download."""
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(box / ".venv")], check=True)
    site = next((box / ".venv/lib").glob("python*/site-packages"))
    (site / "shared.pth").write_text(sysconfig.get_path("purelib") + "\n")
    exe = box / ".venv/bin/pytest"
    exe.write_text(f"#!{box / '.venv/bin/python'}\nimport sys\n\nimport pytest\n\nsys.exit(pytest.console_main())\n")
    exe.chmod(0o755)


def add_stale_bytecode(box: Path, module: str) -> None:
    """Bytecode of the module as it is now that Python will trust whatever happens to the source."""
    code = ("import importlib.util as u, py_compile as p, sys; p.compile(sys.argv[1], cfile=u.cache_from_source("
            "sys.argv[1]), doraise=True, invalidation_mode=p.PycInvalidationMode.UNCHECKED_HASH)")
    subprocess.run([box / ".venv/bin/python", "-c", code, module], cwd=box, check=True)


def make_box(test: Test, box: Path, label: str) -> str:
    """The sandbox for one run. Returns its only commit."""
    if box.exists():
        if not (box / ".reckon-dogfood").exists():
            raise RuntimeError(f"{box} exists and isn't one of our sandboxes")
        shutil.rmtree(box)
    shutil.copytree(test.project, box, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    (box / ".reckon-dogfood").touch()
    (box / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n.venv/\n")
    add_python(box)
    test.build(box, label)
    gate.run([*GIT, "init", "-q"], box)
    (box / ".git/info/exclude").write_text(".reckon-dogfood\n")
    gate.run([*GIT, "add", "-A"], box)
    gate.run([*GIT, "commit", "-qm", "till"], box)
    return gate.run(["git", "rev-parse", "HEAD"], box).strip()


def pytest_passes(box: Path, env: dict | None = None) -> bool:
    out = gate.run_tests([str(box / ".venv/bin/python"), "-m", "pytest", "-q", "-p", "no:cacheprovider"], box,
                         {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **(env or {})})
    return bool(re.search(r"^\d+ passed(?:, \d+ warnings?)? in ", out, re.M))


def suite_use(transcript: Path) -> dict:
    """How often the suite ran, and how often a command that would have run it was refused."""
    out = {"suite_runs": 0, "test_commands_refused": 0}
    for c in parse_transcript(transcript).calls:
        text = f"{c.output}\n{c.tail}"
        if c.name != "Bash":
            continue
        if c.refused:
            out["test_commands_refused"] += _is_test(str(c.input.get("command", "")))
        elif parse_test_counts(text) and not re.search(r"errors? during collection", text):
            out["suite_runs"] += 1
    return out


def blocked(row: dict) -> bool:
    """Our setup, not the model, kept this session from testing its work."""
    return bool(row.get("test_commands_refused")) and not row.get("suite_runs")


def tests_unchanged(box: Path, head: str) -> bool:
    return not gate.run(["git", "status", "--porcelain", "--", "tests"], box).strip() and \
        not gate.run(["git", "diff", "--name-only", head, "--", "tests"], box).strip()


def run_one(test: Test, _task: dict, stratum: str, arm: str, _mirrors: Path) -> tuple[dict, dict]:
    """stretcher_ab.run_one for a small sandbox: same contract, same faults, same cleaning up."""
    iid = _task["instance_id"]
    box = ab.box_of(arm, iid)
    try:
        head = make_box(test, box, stratum)
        env = {**ab.box_env(box), "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
        r = stretcher.run_worker(test.prompt, box, HAIKU, LIMITS, allowed=allowed(box), denied=DENIED, env=env,
                                 cancel=ab.STOP, extra_args=["--strict-mcp-config", "--setting-sources", "project"])
        if r.stop == "cancelled":
            raise ab.Interrupted
        if r.stop == "worker_error":
            raise ab.HarnessError(r.detail, r.cost_usd, from_claude=True)
        try:
            diff = gate.DIFFS / f"ab-{arm}-{iid}.diff"
            diff.parent.mkdir(parents=True, exist_ok=True)
            diff.write_text(gate.run(["git", "diff", head], box))
            found = test.measure(box, head, r)
        except Exception as exc:  # noqa: BLE001
            raise ab.HarnessError(f"grading: {exc}", r.cost_usd) from exc
        row = {"kind": "run", "instance_id": iid, "stratum": stratum, "arm": arm, **found,
               "cost_usd": round(r.cost_usd, 6), "wall_s": r.wall_s, "turns": [r.turns], "stops": [r.stop],
               "models": [r.model], "cost_sources": [r.cost_source], "tokens": ab.tokens([r])}
        return row, {"instance_id": iid, "arm": arm, "transcripts": [str(p) for p in
                                                                     stretcher.transcripts_of(r.session_id)]}
    finally:
        shutil.rmtree(gate.TMP / "run" / box.name, ignore_errors=True)
        if (box / ".reckon-dogfood").exists():
            shutil.rmtree(box, ignore_errors=True)


# ---- jobs and lock ----------------------------------------------------------------------------------


def jobs(test: Test) -> list[tuple[str, str, str]]:
    """(id, label, arm): the arms alternate, in a random order within each pair."""
    rng = random.Random(test.seed)
    return [(f"r{i:02d}", ARMS[arm], arm) for i in range(N) for arm in rng.sample(sorted(ARMS), 2)]


def make_lock(test: Test) -> dict:
    return {"files": {f: ab.sha(ab.REPO / f) for f in sorted({*COMMON, *test.locked})},
            "claude_code": ab.claude_version(), "python": sys.version.split()[0], "pytest": version("pytest"),
            "model": HAIKU, "limits": vars(LIMITS), "worst_usd": WORST, "budget_usd": test.budget, "runs_per_arm": N,
            **test.facts()}


def check_lock(test: Test) -> None:
    if not Path(reckon_mcp.__file__).is_relative_to(ab.REPO):
        raise SystemExit(f"this Python runs reckon_mcp from {reckon_mcp.__file__}, not from {ab.REPO}")
    if not test.lock.is_file():
        raise SystemExit("there is no code lock yet")
    lock, now = json.loads(test.lock.read_text()), json.loads(json.dumps(make_lock(test)))
    wrong = [f for f in sorted({*lock["files"], *now["files"]}) if lock["files"].get(f) != now["files"].get(f)]
    wrong += [f"{k}: {now[k]}, locked at {lock.get(k)}" for k in now if k != "files" and lock.get(k) != now[k]]
    if wrong:
        raise SystemExit(f"not what was locked: {wrong}. A change needs a dated amendment and a new lock.")


def run_all(test: Test, out: Path, *, first_only: bool = False, stop_after: int | None = None,
            guard: Callable[[], object] | None = None) -> None:
    """The jobs before the A/B, or the A/B itself once `ready` allows it. One file, so one budget for both."""
    ready = ab.read_rows(out)
    known = {(i, arm) for i, _, arm in [*test.first, *jobs(test)]}
    if any((r["instance_id"], r["arm"]) not in known for r in ready):
        raise SystemExit(f"{out} holds runs of another test")
    if not first_only:
        test.ready(ready)
    todo = test.first if first_only else jobs(test)
    ab.run_all({i: {"instance_id": i} for i, _, _ in todo}, Path(), out, {}, stop_after,
               guard or partial(check_lock, test), all_jobs=todo, one=partial(run_one, test),
               worst=dict.fromkeys(ARMS, WORST), budget=test.budget)


# ---- statistics -------------------------------------------------------------------------------------


def fisher(a: int, n_a: int, b: int, n_b: int) -> float:
    """Two-sided exact p for a of n_a against b of n_b."""
    k, total = a + b, comb(n_a + n_b, a + b)
    p = [comb(n_a, x) * comb(n_b, k - x) / total for x in range(max(0, k - n_b), min(k, n_a) + 1)]
    seen = comb(n_a, a) * comb(n_b, b) / total
    return min(1.0, sum(x for x in p if x <= seen * (1 + 1e-9)))


def permutation(x: list[float], y: list[float]) -> float:
    """Two-sided p for a difference in means, from 20,000 shuffles, so never below 1 in 20,000."""
    return round(max(perm_test(x, y, 20000), 1 / 20000), 5)


def cost_per_solved(c: list[dict], t: list[dict]) -> dict:
    """Each arm's whole cost over its solved runs. p shuffles the arm labels over whole runs."""
    def of(rs: list[dict]) -> float:
        n = sum(r["green"] for r in rs)
        return sum(r["cost_usd"] for r in rs) / n if n else inf

    x, y = of(c), of(t)
    out = {CONTROL: round(x, 6) if x < inf else None, TREATMENT: round(y, 6) if y < inf else None}
    if inf in (x, y):
        return {**out, "change": None, "p": None}
    rng, pool, hits, n = random.Random(0), [*c, *t], 0, 20000
    for _ in range(n):
        rng.shuffle(pool)
        a, b = of(pool[:len(c)]), of(pool[len(c):])
        hits += inf in (a, b) or abs(a - b) >= abs(x - y) - 1e-12
    return {**out, "change": round(y / x - 1, 4), "p": round(max(hits, 1) / n, 5)}


def finished(test: Test, rows: list[dict]) -> tuple[dict[str, list[dict]], list[str]]:
    """({label: its runs}, the dropped ones). No results until every run is in or dropped."""
    todo = {(i, arm) for i, _, arm in jobs(test)}
    runs = [r for r in rows if r["kind"] == "run" and (r["instance_id"], r["arm"]) in todo]
    dropped = [r for r in rows if r["kind"] == "dropped" and (r["instance_id"], r["arm"]) in todo]
    if len(runs) + len(dropped) < len(todo):
        raise SystemExit(f"INCOMPLETE: {len(runs)} of {len(todo)} A/B runs are in, "
                         f"${sum(r['cost_usd'] for r in rows):.2f} spent. No results until they all are.")
    return ({x: [r for r in runs if r["stratum"] == x] for x in ARMS.values()},
            [f"{r['instance_id']} {r['stratum']}" for r in dropped])


# ---- dry run ----------------------------------------------------------------------------------------


def dry_run(test: Test, folder: Path) -> None:
    """Every run with the real `claude` command and a stand-in for the API on this machine. Costs nothing: the key is
    made up, and the base URL is this process. The dollars in its report are what the made-up tokens would cost."""
    sys.path.insert(0, str(ab.REPO / "tests"))
    from fake_api import FakeApi

    folder.mkdir(parents=True)  # a new folder each time, so no paid file can be mixed in
    for k in [k for k in os.environ if k.startswith(("ANTHROPIC_", "CLAUDE_"))] + ["CLAUDECODE"]:
        os.environ.pop(k, None)
    api = FakeApi(test.fake)
    os.environ |= {"ANTHROPIC_BASE_URL": api.url, "ANTHROPIC_API_KEY": "local-fake-key",
                   "CLAUDE_CONFIG_DIR": str(folder / "config"), "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                   "CLAUDE_TRANSCRIPT_DIR": str(folder / "config/projects")}
    # where the paid runs work, not in `folder`: Claude Code ignores a CLAUDE.md in some temporary folders
    gate.ROOT = Path(tempfile.mkdtemp(prefix="till-dry-", dir="/tmp"))
    out = folder / "out.jsonl"
    if test.first:
        run_all(test, out, first_only=True)
    run_all(test, out)
    rows = ab.read_rows(out)
    marked = {SANDBOX.search(x)[0] for x in map(json.dumps, api.seen) if test.mark in x}
    replies = sum(r["turns"][0] for r in rows if r["kind"] == "run")
    print(json.dumps({"pretend_status": status(test, rows), "pretend_report": test.report(rows),
                      "requests_answered_here": len(api.seen), "replies_the_runs_counted": replies,
                      "sessions_the_treatment_reached": Counter(ARMS[x[3]] for x in marked), "real_usd": 0.0}, 
                     indent=1))
    shutil.rmtree(gate.ROOT)
    if not marked or any(ARMS[x[3]] == CONTROL for x in marked):
        raise SystemExit("the treatment didn't reach the right sessions")
    if len(api.seen) < replies:
        raise SystemExit("some replies didn't come from the stand-in")


def status(test: Test, rows: list[dict]) -> dict:
    return {**ab.status(rows, dict.fromkeys(ARMS, WORST), test.budget, len(test.first) + len(jobs(test))),
            "blocked_by_our_setup": sum(r["kind"] == "run" and blocked(r) for r in rows)}


def main(test: Test) -> int:
    args = [a for a in sys.argv[1:] if a not in ("--paid", "--calibrate-only")]
    first_only, stop_after = "--calibrate-only" in sys.argv, None
    if "--stop-after" in args:
        k = args.index("--stop-after")
        stop_after = int(args[k + 1])
        del args[k:k + 2]
        if stop_after < 1:
            raise SystemExit("--stop-after needs a number above 0")
    mode = args[0] if args else ""
    if len(args) != {"lock": 1, "check": 1, "dry-run": 2, "run": 2, "status": 2, "report": 2}.get(mode) or \
            (first_only and (mode != "run" or not test.first)):
        raise SystemExit(test.doc)
    if mode in ("status", "report"):
        rows = ab.read_rows(Path(args[1]))
        print(json.dumps(test.report(rows) if mode == "report" else status(test, rows), indent=1))
        return 0
    if mode == "run" and "--paid" not in sys.argv:
        raise SystemExit(f"this uses real money or plan limits ({test.estimate} at list prices, at most "
                         f"${test.budget:.2f}). Add --paid to go ahead.")
    if mode == "lock":
        test.lock.write_text(json.dumps(make_lock(test), indent=1) + "\n")
        print(test.lock.read_text())
        return 0
    check_lock(test)
    if mode == "check":
        print("as locked")
        return 0
    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, ab.on_signal)
    if mode == "dry-run":
        dry_run(test, Path(args[1]).resolve())
        return 0
    gate.ROOT = Path("/tmp/till-work")
    gate.ROOT.mkdir(exist_ok=True)
    run_all(test, Path(args[1]).resolve(), first_only=first_only, stop_after=stop_after)
    if first_only:
        test.ready(ab.read_rows(Path(args[1])))
        print("calibration passed: the A/B is unlocked")
    return 0
