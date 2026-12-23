"""Does Opus delegate with only the server's instructions, and only what it should?
(evals/registrations/2026-12-22_delegation_probe2.md)

    python evals/delegation_probe.py lock ROWS.json                       free: writes the code lock
    python evals/delegation_probe.py check ROWS.json                      free: is everything still as locked?
    python evals/delegation_probe.py run ROWS.json MIRRORS OUT.jsonl --paid    38 runs, at most $25
    python evals/delegation_probe.py status OUT.jsonl                     faults and total spend, no results
    python evals/delegation_probe.py report OUT.jsonl                     once every run is in or can't be paid for

ROWS.json holds the SWE-bench rows. The running, resuming, stopping and spend counting are stretcher_ab.py's; this
file adds the arms, the tasks, the $25 stop and the report. `--stop-after N` pauses after N runs, and the same command
carries on. Give OUT a folder of its own: transcript paths and diffs are written beside it and stay on this machine.
The first probe ran an earlier version of this file, at commit e8b3381, which put the skill's text in the system prompt.
"""

from __future__ import annotations

import json
import random
import re
import shutil
import signal
import sqlite3
import sys
from collections import Counter
from functools import partial
from importlib.metadata import version
from itertools import product
from math import comb
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import stretcher_ab as ab  # noqa: E402
import swe_gate as gate  # noqa: E402

import reckon_mcp  # noqa: E402
from reckon_mcp import stretcher  # noqa: E402
from reckon_mcp.context_packer import semantic_diff  # noqa: E402
from reckon_mcp.healer import full_suite  # noqa: E402
from reckon_mcp.ledger import _is_test, _runs_tests, parse_transcript  # noqa: E402

TASKS = ab.REG / "2026-12-22_delegation_probe2_tasks.json"
LOCK = ab.REG / "2026-12-22_delegation_probe2_lock.json"
LOCKED = [*(f for f in ab.LOCKED if not f.startswith("evals/registrations/")), "evals/delegation_probe.py",
          "evals/registrations/2026-12-22_delegation_probe2.md",
          "evals/registrations/2026-12-22_delegation_probe2_tasks.json",
          "evals/registrations/2026-12-22_delegation_probe_tasks.json"]
SEED = 20261225
TOOL = "mcp__reckon__stretch_delegate"
LIMITS = stretcher.Limits(100, 3.0, 3600)
WORKERS_USD = 0.5  # no new worker once this is spent, so at most one more worker's cap on top
# The most one run can cost: its caps, plus what one last reply may add ($1.50 on Opus, $0.75 on a cheaper model).
WORST = {"arm_a_opus": LIMITS.usd + 1.5,
         **dict.fromkeys(("probe", "keep"), LIMITS.usd + 1.5 + WORKERS_USD + ab.PRODUCT.usd + 0.75)}
BUDGET = 25.0
MIN_DELEGATED = {"new": 4, "old": 7}
MAX_SHORTFALL, MAX_WRONG, MAX_DROPPED, MAX_BLOCKED = 1, 1, 1, 2
WHOLE_SUITE = 1000  # a command that reports this many tests counts as a full-suite run, however it was written


# ---- tasks ------------------------------------------------------------------------------------------


def chosen() -> tuple[dict[str, str], list[dict]]:
    """({id: set} of the tasks both arms run, the keep tasks)"""
    t = json.loads(TASKS.read_text())
    keep = json.loads((ab.REG / t["keep_from"]).read_text())["keep"]
    return {i: s for s in ("new", "flagged", "old") for i in t[s]}, keep


def load(rows: Path) -> dict[str, dict]:
    """The rows this test uses, and the ones made for it: another row's checkout with a prompt and tests of its own."""
    have = {t["instance_id"]: t for t in json.loads(rows.read_text())}
    out = {i: have[i] for i in chosen()[0]}
    for k in chosen()[1]:
        out[k["id"]] = have[k["id"]] if "base" not in k else {
            **have[k["base"]], "instance_id": k["id"], "prompt": k["prompt"], "test_patch": k["test_patch"],
            "patch": "", "FAIL_TO_PASS": "[]", "PASS_TO_PASS": "[]"}
    return out


def schedule() -> list[tuple[str, str, str]]:
    """(id, set, arm): both arms of a task next to each other in random order. New tasks first and the first probe's
    last, so that if the money runs out the weakest evidence is what's missing."""
    rng = random.Random(SEED)
    good, keep = chosen()

    def pairs(*sets: str) -> list[tuple[str, str, str]]:
        ids = sorted(i for i, s in good.items() if s in sets)
        rng.shuffle(ids)
        return [(i, good[i], arm) for i in ids for arm in rng.sample(("arm_a_opus", "probe"), 2)]

    first, last = pairs("new", "flagged"), sorted(k["id"] for k in keep)
    rng.shuffle(last)
    return [*first, *((i, "keep", "keep") for i in last), *pairs("old")]


# ---- lock -------------------------------------------------------------------------------------------


def make_lock(tasks: dict[str, dict]) -> dict:
    return {"files": {f: ab.sha(ab.REPO / f) for f in LOCKED}, "task_rows": ab.rows_sha(tasks, list(tasks)),
            "claude_code": ab.claude_version(), "mcp": version("mcp"), "models": ab.MODEL, "limits": vars(LIMITS),
            "budget_usd": BUDGET}


def check_lock(tasks: dict[str, dict]) -> None:
    if not Path(reckon_mcp.__file__).is_relative_to(ab.REPO):  # the server would be another checkout's
        raise SystemExit(f"this Python runs reckon_mcp from {reckon_mcp.__file__}, not from {ab.REPO}")
    if not LOCK.is_file():
        raise SystemExit("there is no code lock yet")
    lock, now = json.loads(LOCK.read_text()), json.loads(json.dumps(make_lock(tasks)))
    wrong = [f for f in sorted({*lock["files"], *now["files"]}) if lock["files"].get(f) != now["files"].get(f)]
    wrong += [f"{k}: {now[k]}, locked at {lock.get(k)}" for k in now if k != "files" and lock.get(k) != now[k]]
    if wrong:
        raise SystemExit(f"not what was locked: {wrong}. A change needs a dated amendment and a new lock.")


# ---- run --------------------------------------------------------------------------------------------


def allowed(box: Path) -> list[str]:
    """The Stretcher test's list, and the sandbox's own interpreter however the path to it is written."""
    folders = ["", "./", *(f"{p}/" for p in dict.fromkeys((str(box), str(box.resolve()))))]
    return [*gate.ALLOWED, *(f"Bash({d}.venv/bin/{exe}:*)" for d in folders for exe in ("python", "python3", "pytest"))]


def opus(task: dict, box: Path, extra: list[str], also: list[str]) -> stretcher.WorkerRun:
    return stretcher.run_worker(task.get("prompt") or gate.prompt(task), box, ab.OPUS, LIMITS,
                                allowed=[*allowed(box), *also], denied=gate.DENIED, env=ab.box_env(box), cancel=ab.STOP,
                                extra_args=["--strict-mcp-config", *extra])


def is_whole_suite(cmd: str, counts: list[int] | None) -> bool:
    return bool(full_suite(cmd) or re.search(r"\s--split[\s=]", cmd) or (counts and counts[1] >= WHOLE_SUITE))


def test_runs(calls: list) -> dict[str, int]:
    bash = [(c, str(c.input.get("command", ""))) for c in calls if c.name == "Bash"]
    ran = [(c, cmd) for c, cmd in bash if not c.refused and _runs_tests(cmd)]
    return {"test_commands": len(ran), "refused_test_commands": sum(c.refused and _is_test(cmd) for c, cmd in bash),
            "full_suite_runs": sum(is_whole_suite(cmd, c.test_counts) for c, cmd in ran)}


def session(session_id: str):
    paths = stretcher.transcripts_of(session_id)
    return parse_transcript(paths[0]) if paths else None


def run_alone(task: dict, box: Path) -> tuple[list[stretcher.WorkerRun], dict]:
    run = opus(task, box, [], [])
    tr = session(run.session_id)
    return [run], {"outcome": "opus_only", "tests": test_runs(tr.calls if tr else [])}


def answers(session_id: str) -> tuple[list[tuple[str, dict]], int | None]:
    """([(call id, what the tool came back with)], how many other tools Opus had used before the first call)"""
    used: dict[str, str] = {}
    came_back: dict[str, dict] = {}
    for p in stretcher.transcripts_of(session_id)[:1]:
        for line in p.read_text(errors="replace").splitlines():
            try:
                content = (json.loads(line).get("message") or {}).get("content")
            except (json.JSONDecodeError, AttributeError):
                continue  # a killed session can cut its last line short
            for b in content if isinstance(content, list) else []:
                if b.get("type") == "tool_use":
                    used.setdefault(b["id"], b["name"])
                elif b.get("type") == "tool_result" and used.get(b.get("tool_use_id")) == TOOL:
                    c = b.get("content")
                    text = c if isinstance(c, str) else "".join(x.get("text", "") for x in c or [])
                    try:
                        got = json.loads(text)
                        came_back[b["tool_use_id"]] = {**got, "status": str(got["status"])}
                    except (ValueError, KeyError, TypeError):
                        came_back[b["tool_use_id"]] = {"status": "error"}
    names = list(used.values())
    return ([(i, came_back.get(i, {"status": "no answer"})) for i, n in used.items() if n == TOOL],
            names.index(TOOL) if TOOL in names else None)


def by_file(diff: str) -> dict[str, str]:
    """{header: the file's part of the diff}, without git's blob ids"""
    parts = re.split(r"(?m)^(?=diff --git )", diff)
    return {p.splitlines()[0]: re.sub(r"(?m)^index .*\n", "", p) for p in parts if p.startswith("diff --git ")}


def changed_since(box: Path, got: dict) -> dict[str, list[str]]:
    """The files that aren't as the worker left them, compared with the diff the tool returned. The tool cuts a long
    diff short, so its last file is compared only as far as it goes."""
    worker = by_file(semantic_diff(got["diff"]))  # what the tool returns since 0.6.0; a full diff becomes the same
    now = by_file(semantic_diff(stretcher.diff(box, got["restore_tree"], stretcher.snapshot(box, None))))
    cut = list(worker)[-1:] if len(got["diff"]) >= stretcher.DIFF_CHARS else []

    def edits(text: str) -> str:  # a hunk that was cut counts its lines differently
        return "\n".join(x for x in text.splitlines() if x[:1] in ("+", "-"))

    same = {f for f, text in worker.items()
            if now.get(f) == text or (f in cut and edits(now.get(f, "")).startswith(edits(text)))}

    def name(header: str) -> str:
        return header.rsplit(" b/", 1)[-1]

    return {"rewritten": sorted(name(f) for f in worker if f not in same),
            "also_changed": sorted(name(f) for f in now if f not in worker and f not in cut)}


def after_solved(session_id: str, box: Path, got: list[tuple[str, dict]]) -> dict | None:
    """What Opus did once a worker's fix had passed the check. None if none did."""
    first = next(((i, g) for i, g in got if g["status"] == "solved"), None)
    tr = session(session_id)
    if first is None or tr is None:
        return None
    ids = [c.id for c in tr.calls]
    turn = next(k for k, t in enumerate(tr.turns) if first[0] in t.tool_ids)
    return {**changed_since(box, first[1]), **test_runs(tr.calls[ids.index(first[0]) + 1:]),
            "opus_usd": round(sum(t.cost_usd or 0.0 for t in tr.turns[turn + 1:]), 6)}


def run_parent(task: dict, box: Path) -> tuple[list[stretcher.WorkerRun], dict]:
    """Opus with the server connected and nothing said about it, on a task to delegate or one to keep."""
    state = gate.ROOT / "probe-state" / task["instance_id"]
    shutil.rmtree(state, ignore_errors=True)
    state.mkdir(parents=True)
    config = {"mcpServers": {"reckon": {"command": str(Path(sys.executable).with_name("reckon-mcp")), "env": {
        "RECKON_STATE_DIR": str(state), "RECKON_PRICES": "builtin", "RECKON_STRETCH_MAX_USD": f"{WORKERS_USD}"}}}}
    parent = opus(task, box, ["--mcp-config", json.dumps(config)], [TOOL])
    rows: list[tuple] = []
    if (state / "state.sqlite3").is_file():
        con = sqlite3.connect(state / "state.sqlite3")
        rows = con.execute("SELECT status, reason, model, worker_usd, est_baseline_usd, worker_session_id "
                           "FROM stretches ORDER BY started_at").fetchall()
        con.close()
    # a worker cut off with its parent has no cost on record: take it from its transcript
    paid = [r[3] or sum(t.cost_usd or 0.0 for p in stretcher.transcripts_of(r[5]) for t in parse_transcript(p).turns)
            for r in rows]
    got, before = answers(parent.session_id)
    tr = session(parent.session_id)
    return [parent], {
        "outcome": "delegated" if rows else "not_delegated", "calls": [g["status"] for _, g in got],
        "tools_before_first_call": before,
        "workers": [{"status": s, "reason": why, "model": m, "usd": round(usd, 6), "est_baseline_usd": est}
                    for (s, why, m, _, est, _), usd in zip(rows, paid, strict=True)],
        "tests": test_runs(tr.calls if tr else []), "after_solved": after_solved(parent.session_id, box, got),
        "parent_usd": parent.cost_usd, "worker_usd": round(sum(paid), 6)}


RUNNERS = {"arm_a_opus": run_alone, "probe": run_parent, "keep": run_parent}


def run_all(tasks: dict[str, dict], mirrors: Path, out: Path, stop_after: int | None = None,
            guard=lambda: None) -> None:
    jobs = schedule()
    known = {(i, arm) for i, _, arm in jobs}
    if any((r["instance_id"], r["arm"]) not in known for r in ab.read_rows(out)):
        raise SystemExit(f"{out} holds runs of another test")
    ab.run_all(tasks, mirrors, out, {}, stop_after, guard, all_jobs=jobs, worst=WORST, budget=BUDGET,
               one=partial(ab.run_one, runners=RUNNERS))


# ---- report -----------------------------------------------------------------------------------------


def per_solved(rs: list[dict]) -> float:
    n = sum(r["green"] for r in rs)
    return sum(r["cost_usd"] for r in rs) / n if n else float("inf")


def swap_p(probe: list[dict], alone: list[dict]) -> float | None:
    """Two-sided exact p for cost per solved task: every way of swapping the two arms within tasks."""
    seen = per_solved(probe) - per_solved(alone) if any(r["green"] for r in probe) else float("nan")
    if not abs(seen) < float("inf"):
        return None
    hits = 0
    for flips in product((False, True), repeat=len(probe)):
        x = [b if f else a for a, b, f in zip(probe, alone, flips, strict=True)]
        y = [a if f else b for a, b, f in zip(probe, alone, flips, strict=True)]
        a, b = per_solved(x), per_solved(y)
        hits += float("inf") in (a, b) or abs(a - b) >= abs(seen) - 1e-12
    return round(hits / 2 ** len(probe), 4)


def fisher(a: int, b: int, n: int) -> float:
    """Two-sided exact p for a of n against b of n."""
    p = [comb(n, x) * comb(n, a + b - x) / comb(2 * n, a + b) for x in range(max(0, a + b - n), min(n, a + b) + 1)]
    seen = comb(n, a) * comb(n, b) / comb(2 * n, a + b)
    return round(min(1.0, sum(x for x in p if x <= seen * (1 + 1e-9))), 4)


def receipt_error(probe: dict[str, dict], alone: dict[str, dict]) -> dict:
    """The receipt's estimate against what Opus alone cost, on tasks a worker solved."""
    est = {i: sum(w["est_baseline_usd"] or 0 for w in r["workers"] if w["status"] == "solved")
           for i, r in probe.items() if any(w["status"] == "solved" for w in r["workers"])}
    real = sum(alone[i]["cost_usd"] for i in est)
    off = round(sum(est.values()) / real - 1, 4) if real else None
    return {"factor": stretcher.CALIBRATION, "tasks": len(est), "est_usd": round(sum(est.values()), 4),
            "opus_alone_usd": round(real, 4), "off_by": off,
            "off_by_per_task": {i: round(x / alone[i]["cost_usd"] - 1, 3) for i, x in est.items()}}


def behaviour(probe: dict[str, dict]) -> dict:
    after = {i: r["after_solved"] for i, r in probe.items() if r["after_solved"]}
    held = {i: [w["reason"] for w in r["workers"] if w["status"] == "needs_review"] for i, r in probe.items()}
    return {
        "after_solved": {
            "runs": len(after), "rewritten": {i: x["rewritten"] for i, x in after.items() if x["rewritten"]},
            "also_changed": {i: x["also_changed"] for i, x in after.items() if x["also_changed"]},
            **{k: {i: x[k] for i, x in after.items() if x[k]} for k in ("full_suite_runs", "test_commands")},
            "opus_usd": round(sum(x["opus_usd"] for x in after.values()), 4)},
        "needs_review": {"count": sum(map(len, held.values())), "rules": {i: x for i, x in held.items() if x}},
        "worker_outcomes": dict(Counter(w["status"] for r in probe.values() for w in r["workers"])),
        "called_but_no_worker": {i: r["calls"] for i, r in probe.items() if r["calls"] and r["outcome"] != "delegated"},
        "tools_before_first_call": {i: r["tools_before_first_call"] for i, r in probe.items()}}


def blocked(r: dict) -> bool:
    t = r["tests"]
    return bool(t["refused_test_commands"] and not t["test_commands"]
                and not any(w["status"] == "solved" for w in r.get("workers", [])))


def compare(name: str, runs: dict, dropped: set) -> dict:
    """One set of tasks, with the tool and without."""
    every = [i for i, s in chosen()[0].items() if s == name]
    gone = [i for i in every if (i, "probe") in dropped or (i, "arm_a_opus") in dropped]
    ids = [i for i in every if i not in gone]
    probe, alone = ({i: runs[i, arm] for i in ids} for arm in ("probe", "arm_a_opus"))
    arms = {"probe": list(probe.values()), "opus_alone": list(alone.values())}
    n = sum(r["outcome"] == "delegated" for r in arms["probe"])
    solved = {k: sum(r["green"] for r in x) for k, x in arms.items()}
    each = {k: per_solved(x) for k, x in arms.items()}
    out = {
        "delegated": f"{n} of {len(every)}", "solved": solved,
        "cost_usd": {k: round(sum(r["cost_usd"] for r in x), 4) for k, x in arms.items()},
        "cost_per_solved_usd": {k: round(v, 4) if v < float("inf") else None for k, v in each.items()},
        "parent_usd": round(sum(r["parent_usd"] for r in arms["probe"]), 4),
        "worker_usd": round(sum(r["worker_usd"] for r in arms["probe"]), 4), "dropped": gone, **behaviour(probe),
        "receipt_error": receipt_error(probe, alone),
        "refused_test_commands": {k: sum(r["tests"]["refused_test_commands"] for r in x) for k, x in arms.items()}}
    if name not in MIN_DELEGATED:
        return {"scored": False, **out}
    stuck = [f"{i} {arm}" for arm, x in (("probe", probe), ("arm_a_opus", alone)) for i, r in x.items() if blocked(r)]
    void = len(gone) > MAX_DROPPED or len(stuck) > MAX_BLOCKED
    rules = {"1_delegates": n >= MIN_DELEGATED[name],
             "2_solves_as_many": solved["opus_alone"] - solved["probe"] <= MAX_SHORTFALL,
             "3_costs_less_per_solved": each["probe"] < each["opus_alone"]}
    return {"pass": not void and all(rules.values()), "void": void, **rules, **out, "blocked": stuck,
            "decides_nothing": {"solved_fisher_p": fisher(solved["probe"], solved["opus_alone"], len(ids)),
                                "cost_per_solved_swap_p": swap_p(arms["probe"], arms["opus_alone"])}}


def kept(runs: dict, dropped: set) -> dict:
    keep = {i: r for (i, arm), r in runs.items() if arm == "keep"}
    gone = sorted(i for i, arm in dropped if arm == "keep")
    wrong = {i: r["calls"] for i, r in sorted(keep.items()) if r["calls"] or r["outcome"] == "delegated"}
    return {"pass": not gone and len(wrong) <= MAX_WRONG, "void": bool(gone), "dropped": gone, "wrong_calls": wrong,
            "kept": sorted(set(keep) - set(wrong)), "cost_usd": round(sum(r["cost_usd"] for r in keep.values()), 4)}


def report(rows: list[dict]) -> dict:
    """The three results, never combined, and the task that is only described."""
    runs = {(r["instance_id"], r["arm"]): r for r in rows if r["kind"] == "run"}
    dropped = {(r["instance_id"], r["arm"]) for r in rows if r["kind"] == "dropped"}
    jobs, spent = schedule(), sum(r["cost_usd"] for r in rows)
    missing = [j for j in jobs if (j[0], j[2]) not in runs and (j[0], j[2]) not in dropped]
    if any(spent + WORST[arm] <= BUDGET for _, _, arm in missing):
        raise SystemExit(f"INCOMPLETE: {len(jobs) - len(missing)} of {len(jobs)} runs are in, ${spent:.2f} spent. "
                         "No results until they all are.")
    out: dict = {}
    for name in ("new", "old", "keep", "flagged"):
        if short := sum(s == name for _, s, _ in missing):
            out[name] = {"incomplete": f"{short} runs never started: the money ran out"}
        else:
            out[name] = kept(runs, dropped) if name == "keep" else compare(name, runs, dropped)
    return {**out, "total_usd": round(spent, 2)}


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "--paid"]
    stop_after = None
    if "--stop-after" in args:
        k = args.index("--stop-after")
        stop_after = int(args[k + 1])
        del args[k:k + 2]
        if stop_after < 1:
            raise SystemExit("--stop-after needs a number above 0")
    mode, n_args = (args[0] if args else ""), {"lock": 2, "check": 2, "run": 4, "status": 2, "report": 2}
    if len(args) != n_args.get(mode):
        raise SystemExit(__doc__)
    if mode in ("status", "report"):
        rows = ab.read_rows(Path(args[1]))
        show = report(rows) if mode == "report" else ab.status(rows, WORST, BUDGET, len(schedule()))
        print(json.dumps(show, indent=1))
        return 0
    if mode == "run" and "--paid" not in sys.argv:
        raise SystemExit(f"this uses real money or plan limits (about $13-18 at list prices, at most ${BUDGET:.0f}). "
                         "Add --paid to go ahead.")
    tasks = load(Path(args[1]))
    if mode == "lock":
        LOCK.write_text(json.dumps(make_lock(tasks), indent=1) + "\n")
        print(LOCK.read_text())
        return 0
    check_lock(tasks)
    if mode == "check":
        print("as locked")
        return 0
    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, ab.on_signal)
    run_all(tasks, Path(args[2]), Path(args[3]).resolve(), stop_after, lambda: check_lock(tasks))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
