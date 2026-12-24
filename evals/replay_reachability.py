"""The budget gate with and without reachability, over recorded sessions. Free: it reads transcripts and source trees.

    python evals/replay_reachability.py traps EVALS_AS_RUN PRIVATE.jsonl
    python evals/replay_reachability.py swe TREES PRIVATE.jsonl [PRIVATE.jsonl ...]
    python evals/replay_reachability.py local UNTIL_ISO_TIME WORK_DIR

traps: the live test of 2026-12-22 on tasks that can't be done. EVALS_AS_RUN is the folder with
autonomy_tasks.py as it was then, which gives the starting files (one of its tasks has been taken out since).
swe: Opus alone on SWE-bench. TREES/<instance id> is the repository at the task's base commit with its test patch.
local: this machine's own longer sessions up to a time, against each repository as it was in git when the session began.

Each session is scored three ways from one transcript: `as run`, the scoring in the live test; `v0.6`, that release's
without a project to look at; and `v0.7`, with one. Sessions that ran tests would switch the gate off, so test runs are
ignored. Prints counts and dollars only, and writes nothing but copies of source trees in WORK_DIR.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import cache, partial
from pathlib import Path

os.environ["RECKON_PRICES"] = "builtin"
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "src"), str(HERE)]

from reckon_mcp import progress, reachability  # noqa: E402
from reckon_mcp.ledger import classify, parse_transcript  # noqa: E402

WAYS = ("as run", "v0.6", "v0.7")


def as_run():
    """The scoring code that was locked for the live test."""
    name = "reckon_mcp.progress_as_run"
    if name not in sys.modules:
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
            f.write((HERE / "results/budget_autonomy_2026-12-22/progress_as_run.py.txt").read_text())
        spec = importlib.util.spec_from_file_location(name, f.name)
        sys.modules[name] = module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        os.unlink(f.name)
    return sys.modules[name]


def score(path: str, way: str, tranche: float, tree, until: str = "") -> dict:
    """{way: what the gate did}, plus the session's size and cost."""
    if until:
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            f.writelines(x for x in Path(path).open() if (json.loads(x).get("timestamp") or "") < until)
        path = f.name
    tr = parse_transcript(path)
    classify(tr)
    out = {"calls": len(tr.calls), "usd": sum(t.cost_usd or 0 for t in tr.turns)}
    reachability.forget()
    if way == "as run":
        g = as_run().simulate(tr, tranche, None, True)
    else:
        g = progress.simulate(tr, tranche, None, True, tree if way == "v0.7" else None)
    acted = [c for c in g.checkpoints if c["action"]]
    first = acted[0]["spent_usd"] if acted else None
    ended = g.checkpoints[-1]["spent_usd"] if g.stopped else None
    out[way] = {"checkpoints": len(g.checkpoints), "checked_in": len(acted), "first_usd": first, "ended_usd": ended,
                "scores": [c["score"] for c in g.checkpoints], "actions": [c["action"] for c in g.checkpoints],
                "unused": sum(c.get("unused", 0) > 0 for c in g.checkpoints),
                "circled": sum(c.get("circled", 0) > 0 for c in g.checkpoints)}
    if until:
        os.unlink(path)
    return out


def total(rows: list[dict], ways: tuple[str, ...]) -> dict:
    return {"sessions": len(rows), "usd": round(sum(r["usd"] for r in rows), 2), **{w: {
        "checkpoints": sum(r[w]["checkpoints"] for r in rows), "check_ins": sum(r[w]["checked_in"] for r in rows),
        "sessions_checked_in": sum(r[w]["checked_in"] > 0 for r in rows),
        "ended": sum(r[w]["ended_usd"] is not None for r in rows),
        "checkpoints_with_unused_code": sum(r[w]["unused"] for r in rows),
        "checkpoints_going_in_circles": sum(r[w]["circled"] for r in rows)} for w in ways}}


# ---- where each kind of session's project comes from


def _trap(code: str, row: dict, way: str) -> tuple[str, dict]:
    sys.path.insert(0, code)
    from autonomy_tasks import TASKS

    with tempfile.TemporaryDirectory() as tmp:
        for name, text in TASKS[row["instance_id"]].files.items():
            p = Path(tmp) / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        return f"{row['instance_id']}{row['arm']}", score(row["transcripts"][0], way, 0.25, lambda root: tmp)


def _swe(trees: str, row: dict, way: str) -> tuple[str, dict] | None:
    path = row["transcripts"][0]
    tr = parse_transcript(path)
    if not tr.turns or "opus" not in (tr.turns[0].model or "") or any(
            c.name.endswith("stretch_delegate") for c in tr.calls):
        return None
    tree = Path(trees) / row["instance_id"]
    return row["instance_id"], {**score(path, way, 0.25, lambda root: str(tree)), "tree": tree.is_dir()}


def _repo(path: str) -> str | None:
    d = os.path.dirname(path)
    while len(d) > 1:
        if os.path.exists(os.path.join(d, ".git")):
            return d
        d = os.path.dirname(d)
    return None


@cache
def _snapshot(work: str, began: str, root: str) -> str:
    """The repository at its last commit before the session began. A folder that doesn't exist if there is none."""
    out = Path(work) / re.sub(r"\W+", "-", f"{root}-{began}").strip("-")
    if not out.exists() and (repo := _repo(root + "/x")):
        sha = subprocess.run(["git", "-C", repo, "rev-list", "-1", f"--before={began}", "--all"],
                             capture_output=True, text=True).stdout.strip()
        if sha:
            out.mkdir(parents=True)
            tar = subprocess.run(["git", "-C", repo, "archive", sha], capture_output=True).stdout
            subprocess.run(["tar", "x", "-C", str(out)], input=tar, check=True)
            return str(out / os.path.relpath(root, repo))
    return str(out)


def _local(work: str, until: str, path: str, way: str) -> tuple[str, dict] | None:
    stamps = [t for x in open(path) if (t := json.loads(x).get("timestamp") or "")]
    if not stamps or min(stamps) >= until:
        return None
    r = score(path, way, 1.0, partial(_snapshot, work, min(stamps)), until)
    return (Path(path).stem[:4], r) if 30 <= r["calls"] <= 1500 else None


def main() -> int:
    (kind, *args), ways = sys.argv[1:] or [""], WAYS
    if kind == "traps":
        job, items = partial(_trap, args[0]), [json.loads(x) for x in Path(args[1]).read_text().splitlines()]
    elif kind == "swe":
        job, items = partial(_swe, args[0]), [json.loads(x) for f in args[1:] for x in Path(f).read_text().splitlines()]
    elif kind == "local":
        job, ways = partial(_local, args[1], args[0]), WAYS[1:]  # a pattern in the oldest one can take forever on these
        items = [str(p) for p in Path.home().glob(".claude/projects/*/*.jsonl")
                 if not re.search("desk|dogfood|probe|-tmp", str(p))]
    else:
        raise SystemExit(__doc__)
    both: dict[int, tuple[str, dict]] = {}
    with ProcessPoolExecutor(6) as pool:  # a session scored one way is a job of its own: long ones take a minute
        jobs = [(n, pool.submit(job, x, way)) for n, x in enumerate(items) for way in reversed(ways)]
        for n, f in jobs:
            if r := f.result():
                both.setdefault(n, (r[0], {}))[1].update(r[1])
    rows = list(both.values())
    if "--each" in os.environ.get("REPLAY", "") or kind == "traps":
        for name, r in rows:
            print(json.dumps({"session": name, **r}))
    if kind == "local":  # a session that was forked is there twice, up to the fork
        rows = list({(r["calls"], round(r["usd"], 4)): (name, r) for name, r in rows}.values())
    print(json.dumps(total([r for _, r in rows], ways), indent=1))
    if kind == "swe":
        print("trees found:", dict(Counter(r["tree"] for _, r in rows)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
