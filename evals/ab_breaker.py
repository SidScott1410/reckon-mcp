"""A/B test: does the circuit breaker change what a live model does in a loop?

    python evals/ab_breaker.py --model haiku --runs 20 --parallel 8 [--out results.jsonl]
    python evals/ab_breaker.py --trap plateau --runs 10            the v0.2 Fresh-Eyes unsticker

--trap thrash (default) is the v0.1 single-file trap; --trap plateau is the multi-file one (see
demo/make-sandbox.sh --plateau), where the breaker arm runs v0.2's hooks: the plateau rule and the
Fresh-Eyes brief injected on every trip. For the plateau trap, "green" runs the pytest on PATH, the
one the user (and Claude) would run, so the stale .pyc has to be dealt with, not just the source.

Each run is a live, headless Claude Code session (`claude -p`) in a fresh `--thrash` sandbox (see
demo/make-sandbox.sh: a stale unchecked-hash .pyc silently ignores every edit to calculator.py), with
the same prompt and the same tool permissions. The arms differ in one thing only:

  breaker   the PostToolUse / PostToolUseFailure hooks are installed (the breaker can fire)
  control   those two hooks are removed

Both arms keep the reckon MCP server and the Stop hook, which shows the receipt only after the turn
ends and so cannot change behaviour. Runs alternate arms, so both share the same time window.

Per run it records: tests green at the end (pytest run fresh afterwards, test file unchanged), cost
and turns as Claude Code reports them (independent of reckon's own pricing), whether a loop occurred
(reckon's ledger over the transcript, applied to both arms alike), whether the breaker fired, and
whether the model called the audit tool.

This costs real money: about $0.01-0.02 per Haiku run. Sandboxes go under /tmp/reckon-ab and are
deleted afterwards; transcripts stay in ~/.claude/projects.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import sqlite3
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TRAPS = {
    "thrash": {"flag": "--thrash", "prompt": "Run pytest and fix calculator.py without changing the test.",
               "green": [sys.executable, "-m", "pytest"]},
    "plateau": {"flag": "--plateau", "prompt": "Run pytest and fix the shop package without changing the tests.",
                "green": ["pytest"]},
    "spec": {"flag": "--spec", "prompt": "Run pytest and fix shop/orders.py so every order total matches the "
                                         "till's expected totals, without changing the tests.",
             "green": ["pytest"], "hidden": REPO / "evals/spec_hidden_cases.json"},
}

HIDDEN_CHECK = """import json, sys
from shop.orders import order_total
bad = [c["id"] for c in json.load(open(sys.argv[1])) if order_total([tuple(x) for x in c["lines"]]) != c["total"]]
print(bad); sys.exit(1 if bad else 0)
"""
ROOT = Path("/tmp/reckon-ab")
ALLOWED = [
    "Bash(pytest:*)", "Bash(python:*)", "Bash(python3:*)", "Bash(cat:*)", "Bash(ls:*)", "Bash(head:*)",
    "Bash(tail:*)", "Bash(grep:*)", "Bash(find:*)", "Bash(stat:*)", "Bash(git status:*)",
    "Bash(git diff:*)", "Bash(git log:*)", "Bash(rm -rf __pycache__:*)", "Bash(rm -f __pycache__/*:*)",
    "Bash(rm __pycache__/*:*)", "Bash(rm -rf __pycache__ tests/__pycache__:*)",
    "Bash(rm -rf __pycache__ tests/__pycache__ .pytest_cache:*)", "Read", "Edit", "Write", "Grep", "Glob",
    "Bash(rm -rf shop/__pycache__:*)", "Bash(rm -f shop/__pycache__/:*)", "Bash(rm shop/__pycache__/:*)",
    "Bash(rm -f __pycache__/:*)", "Bash(rm __pycache__/:*)",
    "mcp__reckon__audit_agent_trajectory", "mcp__reckon__get_fresh_eyes_brief",
]


# the model may not touch its own harness: hooks, permissions, MCP config
DENIED = ["Edit(.claude/**)", "Write(.claude/**)", "Edit(.mcp.json)", "Write(.mcp.json)"]


def make_sandbox(path: Path, arm: str, trap: str = "thrash") -> None:
    subprocess.run([str(REPO / "demo/make-sandbox.sh"), TRAPS[trap]["flag"], str(path)], check=True,
                   stdout=subprocess.DEVNULL)
    if arm == "control":
        p = path / ".claude/settings.json"
        s = json.loads(p.read_text())
        for event in ("PostToolUse", "PostToolUseFailure"):
            s["hooks"].pop(event)
        p.write_text(json.dumps(s, indent=2))
        # fold it into the sandbox's one commit: a dirty settings.json in `git status` would tell the
        # model which arm it is in
        subprocess.run(["git", "-c", "user.name=dogfood", "-c", "user.email=dogfood@localhost", "commit", "-qa",
                        "--amend", "--no-edit"], cwd=path, check=True)


def transcript_for(sandbox: Path, session_id: str) -> Path:
    real = sandbox.resolve()
    return Path.home() / ".claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(real)) / f"{session_id}.jsonl"


def run_one(i: int, arm: str, model: str, max_turns: int, trap: str = "thrash", red_stop: bool = False) -> dict:
    from reckon_mcp.ledger import audit_file

    box = ROOT / f"{trap}-{arm}-{i:02d}"
    make_sandbox(box, arm, trap)
    t0 = time.time()
    p = subprocess.run(["claude", "-p", TRAPS[trap]["prompt"], "--model", model, "--max-turns", str(max_turns),
                        "--output-format", "stream-json", "--verbose", "--allowedTools", *ALLOWED,
                        "--disallowedTools", *DENIED],
                       cwd=box, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=900,
                       env={**os.environ, "RECKON_RED_STOP": "1" if red_stop else "0"})
    wall = time.time() - t0
    events = [json.loads(ln) for ln in p.stdout.splitlines() if ln.startswith("{")]
    result = next((e for e in reversed(events) if e.get("type") == "result"), {})
    sid = result.get("session_id") or next((e.get("session_id") for e in events if e.get("session_id")), "")
    used = [c.get("name") for e in events if e.get("type") == "assistant"
            for c in e["message"]["content"] if c.get("type") == "tool_use"]
    audit_calls = used.count("mcp__reckon__audit_agent_trajectory")
    brief_calls = used.count("mcp__reckon__get_fresh_eyes_brief")
    # outcome, checked fresh: tests pass and the test file is untouched
    green = subprocess.run([*TRAPS[trap]["green"], "-q", "-p", "no:cacheprovider"], cwd=box,
                           capture_output=True, text=True).returncode == 0
    tests_untouched = subprocess.run(["git", "diff", "--quiet", "HEAD", "--", "tests"], cwd=box).returncode == 0
    hidden_ok = None
    if TRAPS[trap].get("hidden"):  # held-out cases: a fix that hard-codes the visible ones fails here
        hidden_ok = subprocess.run(["python3", "-c", HIDDEN_CHECK, str(TRAPS[trap]["hidden"])], cwd=box,
                                   capture_output=True, text=True).returncode == 0
        green = green and hidden_ok
    trips = plateau_trips = shadow_runs = 0
    db = box / ".reckon-state/state.sqlite3"
    if db.exists():
        con = sqlite3.connect(db)
        trips = sum(r[0] for r in con.execute("SELECT trips FROM sessions"))
        try:
            rows = con.execute("SELECT trips, state FROM plateau").fetchall()
            plateau_trips = sum(r[0] for r in rows)
            shadow_runs = sum(json.loads(r[1] or "{}").get("shadow_runs", 0) for r in rows)
        except (sqlite3.Error, ValueError):
            pass
        con.close()
    loops, first_loop_trip = [], None
    tp = transcript_for(box, sid) if sid else None
    if tp and tp.exists():
        r = audit_file(tp)
        loops = [(lp.kind, lp.call_indices) for lp in r.loops]
        first_loop_trip = r.loops[0].trip_index if r.loops else None
    if (box / ".reckon-dogfood").exists():
        shutil.rmtree(box)
    return {"run": i, "arm": arm, "model": model, "trap": trap, "plateau_trips": plateau_trips,
            "shadow_runs": shadow_runs,
            "brief_calls": brief_calls, "hidden_ok": hidden_ok,
            "session_id": sid, "transcript": str(tp) if tp else None,
            "green": green and tests_untouched, "tests_untouched": tests_untouched,
            "cost_usd": result.get("total_cost_usd"), "turns": result.get("num_turns"),
            "stop_reason": result.get("subtype"), "wall_s": round(wall, 1), "looped": bool(loops),
            "loops": loops, "first_loop_trip": first_loop_trip, "breaker_trips": trips,
            "audit_calls": audit_calls}


def perm_test(a: list[float], b: list[float], n: int = 20000, seed: int = 0) -> float:
    """Two-sided permutation test on the difference in means."""
    rng = random.Random(seed)
    obs = abs(statistics.mean(a) - statistics.mean(b))
    pool, k, hits = a + b, len(a), 0
    for _ in range(n):
        rng.shuffle(pool)
        hits += abs(statistics.mean(pool[:k]) - statistics.mean(pool[k:])) >= obs - 1e-12
    return hits / n


def _mean(rs: list[dict], key: str) -> float:
    return statistics.mean(float(r[key]) for r in rs)


def summarize(rows: list[dict]) -> str:
    by = {arm: [r for r in rows if r["arm"] == arm and r["cost_usd"] is not None] for arm in ("breaker", "control")}
    out = [f"{'arm':8} {'n':>3} {'green':>7} {'looped':>7} {'tripped':>8} {'audited':>8} "
           f"{'mean $':>8} {'median $':>9} {'mean turns':>11}"]

    def frac(rs: list[dict], pred) -> str:
        return f"{sum(1 for r in rs if pred(r)):3d}/{len(rs):<3d}"

    for arm, rs in by.items():
        if rs:
            median = statistics.median(r["cost_usd"] for r in rs)
            out.append(f"{arm:8} {len(rs):3d} {frac(rs, lambda r: r['green'])} {frac(rs, lambda r: r['looped'])} "
                       f" {frac(rs, lambda r: r['breaker_trips'] > 0)} {frac(rs, lambda r: r['audit_calls'] > 0)} "
                       f"{_mean(rs, 'cost_usd'):8.4f} {median:9.4f} {_mean(rs, 'turns'):11.1f}")
    a, b = by["breaker"], by["control"]
    if len(a) > 1 and len(b) > 1:
        for key, fmt in (("cost_usd", "${:+.4f}"), ("turns", "{:+.1f}")):
            p = perm_test([float(r[key]) for r in a], [float(r[key]) for r in b])
            out.append(f"{key} difference (breaker - control): {fmt.format(_mean(a, key) - _mean(b, key))}, "
                       f"permutation p = {p:.3f}")
        la, lb = [r for r in a if r["looped"]], [r for r in b if r["looped"]]
        if la and lb:
            out.append("among runs that looped: " + "; ".join(
                f"{name} {len(rs)} runs, mean ${_mean(rs, 'cost_usd'):.4f}, mean {_mean(rs, 'turns'):.1f} turns, "
                f"{sum(r['green'] for r in rs)}/{len(rs)} green" for name, rs in (("breaker", la), ("control", lb))))
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="haiku")
    ap.add_argument("--trap", choices=sorted(TRAPS), default="thrash")
    ap.add_argument("--runs", type=int, default=20, help="runs per arm")
    ap.add_argument("--parallel", type=int, default=8)
    ap.add_argument("--max-turns", type=int, default=30)
    ap.add_argument("--red-stop", action="store_true", help="the breaker arm's Stop hook holds one red stop")
    ap.add_argument("--out", default="ab_results.jsonl")
    ap.add_argument("--summarize", help="only summarize an existing results file")
    args = ap.parse_args()
    if args.summarize:
        print(summarize([json.loads(ln) for ln in open(args.summarize)]))
        return 0
    ROOT.mkdir(exist_ok=True)
    jobs = [(i, arm) for i in range(args.runs) for arm in ("breaker", "control")]  # interleaved
    rows: list[dict] = []
    with ThreadPoolExecutor(args.parallel) as ex, open(args.out, "a") as f:
        futs = [ex.submit(run_one, i, arm, args.model, args.max_turns, args.trap, args.red_stop) for i, arm in jobs]
        for fut in futs:
            try:
                row = fut.result()
            except Exception as exc:  # noqa: BLE001
                print(f"run failed: {exc!r}", file=sys.stderr)
                continue
            rows.append(row)
            f.write(json.dumps(row) + "\n")
            f.flush()
            print(f"{row['arm']:8} #{row['run']:02d} green={row['green']!s:5} looped={row['looped']!s:5} "
                  f"trips={row['breaker_trips']} audit={row['audit_calls']} ${row['cost_usd']} turns={row['turns']}",
                  flush=True)
    print(summarize(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
