"""The Rate-Limit Stretcher A/B (evals/registrations/2026-12-22_stretcher_protocol.md).

    python evals/stretcher_ab.py validate TASKS.json MIRRORS VALID.json     free: gold patches only, no model
    python evals/stretcher_ab.py lock TASKS.json VALID.json                 free: writes the code lock
    python evals/stretcher_ab.py run TASKS.json MIRRORS OUT.jsonl --paid    30 tasks x 2 arms, then the probe
    python evals/stretcher_ab.py status OUT.jsonl                           faults and total spend, no results
    python evals/stretcher_ab.py report OUT.jsonl                           only once every run is in

TASKS.json holds the SWE-bench rows for the ids in 2026-12-22_stretcher_tasks.json. `run` refuses to start if any
locked file, a task's content or the Claude Code version differs from the lock. `--stop-after N` pauses after N runs.
After a pause, Ctrl-C or a crash, the same command carries on. While it runs it prints progress and total spend,
never results. OUT.jsonl holds counts and outcomes; transcript paths and free text go to OUT.private.jsonl, which
stays on this machine.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import random
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from math import comb
from pathlib import Path

os.environ.setdefault("RECKON_PRICES", "builtin")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import swe_gate as gate  # noqa: E402

from reckon_mcp import stretcher  # noqa: E402
from reckon_mcp.ledger import default_transcript_dir, parse_transcript  # noqa: E402
from reckon_mcp.router import MODEL, classify_task_tier  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
REG = REPO / "evals/registrations"
IDS, LOCK = REG / "2026-12-22_stretcher_tasks.json", REG / "2026-12-22_stretcher_lock.json"
LOCKED = [*sorted(str(p.relative_to(REPO)) for p in (REPO / "src/reckon_mcp").glob("*.py")),
          "src/reckon_mcp/skills/rate-limit-stretcher/SKILL.md", "evals/stretcher_ab.py", "evals/swe_gate.py",
          "evals/plateau_miner.py", "evals/registrations/2026-12-22_stretcher_tasks.json"]
SEED = 20261223
STRATA = {"single_file": 10, "multi_file": 10, "hard": 10}
PROBE = {"single_file": 4, "multi_file": 3, "hard": 3}
MAX_GRADE_S = 120
NAMED = 10  # the prompt names at most this many failing tests, and the Stretcher's own check sees only those
OPUS = MODEL["opus"]
LIMITS = {"haiku": stretcher.Limits(100, 2.0, 3600), "sonnet": stretcher.Limits(100, 4.0, 3600),
          "opus": stretcher.Limits(100, 6.0, 3600)}
PRODUCT = stretcher.Limits()  # what stretch_delegate uses; the caps above are the gates'
PROBE_WORKERS_USD = 1.5  # no new worker once this is spent, so at most $0.50 more
# The most one run can cost: its caps, plus what one last reply may add ($1.50 on Opus, $0.75 on a cheaper model),
# since Claude Code compares its spend with the cap only after a reply.
WORST = {"arm_a_opus": 6 + 1.5, "arm_b_stretcher": 4 + 0.75 + 6 + 1.5,
         "probe": 6 + 1.5 + PROBE_WORKERS_USD + 0.5 + 0.75}
BUDGET = 60.0
WORKERS = 4
MAX_DROPPED = 3
ARMS = ("arm_a_opus", "arm_b_stretcher")
PARENTS = ("probe", "keep")  # an Opus session that can start workers, whose cost is added to its own
STOP = threading.Event()  # set by Ctrl-C or a terminate signal


# ---- validate ---------------------------------------------------------------------------------------


def check_task(task: dict, mirrors: Path) -> dict:
    """Gate 2's rule: FAIL_TO_PASS red and PASS_TO_PASS green before the gold patch, all green after, in time."""
    box = gate.ROOT / "validate" / task["instance_id"]
    try:
        head = gate.build(task, box, mirrors)
        before = gate.statuses(task, box)
        gate.run([*gate.GIT, "apply", "-"], box, stdin=task["patch"])
        t0 = time.time()
        after = gate.statuses(task, box)
        took = round(time.time() - t0, 1)
        named, _ = named_check(task, box)  # else every worker on this task would be escalated, whatever it did
        f2p, p2p = gate.ids(task, "FAIL_TO_PASS"), gate.ids(task, "PASS_TO_PASS")
        ok = (not all(before[t] for t in f2p) and all(before[t] for t in p2p) and all(after.values())
              and named and took <= MAX_GRADE_S)
        return {"ok": ok, "head": head, "f2p_red_before": sum(not before[t] for t in f2p), "f2p": len(f2p),
                "p2p_green_before": sum(before[t] for t in p2p), "p2p": len(p2p), "green_after": sum(after.values()),
                "graded": len(after), "named_check": named, "grade_s": took}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[-300:]}
    finally:
        shutil.rmtree(box, ignore_errors=True)


def pick(order: dict[str, list[str]], done: dict[str, dict]) -> tuple[dict[str, list[str]], list[str]]:
    """The tasks chosen so far, by stratum, and the ones that still have to be validated to settle the choice."""
    chosen: dict[str, list[str]] = {}
    todo: list[str] = []
    for name, need in STRATA.items():
        lists = [(name, order[name])] + ([("large_medium", order["hard_fallback"])] if name == "hard" else [])
        for label, ids in lists:
            for iid in ids:
                have = sum(map(len, (chosen.get(n, []) for n, _ in lists)))
                pending = sum(i in todo for _, x in lists for i in x)
                if have + pending >= need:
                    break
                if iid not in done:
                    todo.append(iid)
                elif done[iid]["ok"]:
                    chosen.setdefault(label, []).append(iid)
    return chosen, todo


def validate(tasks: dict[str, dict], mirrors: Path, cache: Path) -> dict[str, list[str]]:
    order = json.loads(IDS.read_text())
    done = json.loads(cache.read_text()) if cache.exists() else {}
    while True:
        chosen, todo = pick(order, done)
        if not todo:
            break
        with ThreadPoolExecutor(WORKERS) as pool:
            for iid, r in zip(todo, pool.map(lambda i: check_task(tasks[i], mirrors), todo), strict=True):
                done[iid] = r
                cache.write_text(json.dumps(done, indent=1))
                print(iid, json.dumps(r), flush=True)
    print({k: len(v) for k, v in chosen.items()}, chosen)
    return chosen


# ---- lock -------------------------------------------------------------------------------------------


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def claude_version() -> str:
    return subprocess.run(["claude", "--version"], capture_output=True, text=True).stdout.split()[0]


def rows_sha(tasks: dict[str, dict], ids: list[str]) -> str:
    """Of the SWE-bench rows themselves: the prompts, tests and patches of the chosen tasks."""
    return hashlib.sha256(json.dumps([tasks[i] for i in sorted(ids)], sort_keys=True).encode()).hexdigest()


def make_lock(valid: Path, tasks: dict[str, dict]) -> dict:
    chosen, todo = pick(json.loads(IDS.read_text()), json.loads(valid.read_text()))
    if todo or sum(map(len, chosen.values())) != sum(STRATA.values()):
        raise SystemExit("validation isn't finished: there aren't 30 valid tasks")
    return {"files": {f: sha(REPO / f) for f in LOCKED}, "claude_code": claude_version(), "models": MODEL,
            "limits": {k: vars(v) for k, v in LIMITS.items()}, "flat_cycles": stretcher.FLAT_CYCLES,
            "haiku_context_limit": stretcher.context_limit(MODEL["haiku"]), "calibration": stretcher.CALIBRATION,
            "task_rows": rows_sha(tasks, [i for x in chosen.values() for i in x]), "tasks": chosen}


def check_lock(tasks: dict[str, dict]) -> dict:
    lock = json.loads(LOCK.read_text())
    wrong = [f for f, h in lock["files"].items() if sha(REPO / f) != h]
    if lock["claude_code"] != claude_version():
        wrong.append(f"Claude Code is {claude_version()}, locked at {lock['claude_code']}")
    chosen = [i for x in lock["tasks"].values() for i in x]
    if not set(chosen) <= set(tasks) or rows_sha(tasks, chosen) != lock["task_rows"]:
        wrong.append("the task rows")
    if new := sorted(set(LOCKED) - set(lock["files"])):
        wrong.append(f"files that aren't in the lock: {new}")
    if wrong:
        raise SystemExit(f"not what was locked: {wrong}. A change needs a dated amendment and a new lock.")
    return lock


# ---- run --------------------------------------------------------------------------------------------


class HarnessError(RuntimeError):
    """The run died for a reason outside the model."""

    def __init__(self, msg: str, cost: float = 0.0, from_claude: bool = False) -> None:
        super().__init__(msg)
        self.cost, self.from_claude = cost, from_claude


# A usage limit, billing or sign-in problem: every other run would fail too, so none should be started.
ACCOUNT = re.compile(r"(?:usage|session|weekly|5-hour|rate|spend\w*|opus) limit|limit reached|hit your .{0,20}limit"
                     r"|credit balance|billing|invalid api key|authenticat\w+|/login"
                     r"|not logged in|\b(?:401|403|429)\b", re.I)


class Interrupted(RuntimeError):
    """The runner was told to stop while this run was going."""


def spent(box: Path, since: float) -> float:
    """What every session started in this folder has cost since then, priced from the transcripts. For runs that can't
    report it themselves: Claude Code writes each reply to disk as it arrives."""
    folder = default_transcript_dir() / re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(box))
    total = 0.0
    for p in folder.glob("**/*.jsonl"):
        if p.stat().st_mtime >= since:
            total += sum(t.cost_usd or 0.0 for t in parse_transcript(p).turns)
    return total


def box_of(arm: str, iid: str) -> Path:
    return gate.ROOT / f"ab-{arm}-{iid}"


def tokens(runs: list[stretcher.WorkerRun]) -> dict[str, dict[str, int]]:
    out: dict[str, Counter] = {}
    for r in runs:
        for model, u in r.usage:
            c = out.setdefault(model or "?", Counter())
            for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
                c[k] += int(u.get(k) or 0)
    return {m: dict(c) for m, c in out.items()}


def named_check(task: dict, box: Path) -> tuple[bool, str]:
    """The Stretcher's own check: only the failing tests that the prompt names. PASS_TO_PASS stays hidden."""
    st = gate.statuses(task, box, gate.ids(task, "FAIL_TO_PASS")[:NAMED])
    bad = [t for t, ok in st.items() if not ok]
    return not bad, "Still failing: " + ", ".join(bad) if bad else ""


def box_env(box: Path) -> dict:
    tmp = gate.TMP / "run" / box.name  # one per run, so no arm can see another's leftovers
    tmp.mkdir(parents=True, exist_ok=True)
    return {"PATH": f"{box / '.venv/bin'}:{os.environ['PATH']}", "VIRTUAL_ENV": str(box / ".venv"),
            "DISABLE_AUTOUPDATER": "1", "TMPDIR": str(tmp)}


def opus(prompt: str, box: Path, extra: list[str] | None = None, allowed: list[str] | None = None,
         env: dict | None = None) -> stretcher.WorkerRun:
    return stretcher.run_worker(prompt, box, OPUS, LIMITS["opus"], allowed=allowed or gate.ALLOWED,
                                denied=gate.DENIED, env={**box_env(box), **(env or {})}, cancel=STOP,
                                extra_args=["--strict-mcp-config", *(extra or [])])


def run_a(task: dict, box: Path) -> tuple[list[stretcher.WorkerRun], dict]:
    return [opus(gate.prompt(task), box)], {"tier": "opus", "outcome": "opus_only"}


def run_b(task: dict, box: Path) -> tuple[list[stretcher.WorkerRun], dict]:
    text = gate.prompt(task)
    d = classify_task_tier(text)
    info = {"tier": d.tier, "routing_reason": d.reason}
    if d.tier == "opus":
        return [opus(text, box)], {**info, "outcome": "routed_to_opus"}
    broken: list[str] = []

    def check() -> tuple[bool, str]:
        try:
            return named_check(task, box)
        except Exception as exc:  # noqa: BLE001  a fault of the harness, reported below with what was spent
            broken.append(str(exc))
            return False, ""

    a = stretcher.attempt(text, box, d.model, LIMITS[d.tier], check, allowed=gate.ALLOWED, denied=gate.DENIED,
                          env=box_env(box), cancel=STOP)
    info |= {"worker_usd": a.run.cost_usd, "worker_turns": a.run.turns, "worker_wall_s": a.run.wall_s,
             "est_baseline_usd": round(stretcher.estimate(a.run, OPUS), 6),
             "est_uncorrected_usd": round(a.run.priced_at(OPUS), 6),
             "over_product_caps": a.run.turns > PRODUCT.turns or a.run.cost_usd > PRODUCT.usd
             or a.run.wall_s > PRODUCT.wall_s}
    if STOP.is_set():
        raise Interrupted
    if a.reason == "worker_error" or broken:
        raise HarnessError(a.detail if not broken else f"the check: {broken[0]}", a.run.cost_usd,
                           from_claude=not broken)
    if a.status == "solved":
        return [a.run], {**info, "outcome": f"kept_on_{d.tier}"}
    b = opus(f"{text}\n\n{stretcher.handoff(a)}", box)
    return [a.run, b], {**info, "outcome": "escalated", "escalation": a.reason, "detail": a.detail}


def run_probe(task: dict, box: Path) -> tuple[list[stretcher.WorkerRun], dict]:
    """An Opus parent that has the skill's text and the tool. Its cost includes the workers it starts."""
    state = gate.ROOT / "probe-state" / task["instance_id"]
    shutil.rmtree(state, ignore_errors=True)
    state.mkdir(parents=True)
    exe = shutil.which("reckon-mcp", path=str(Path(sys.executable).parent))
    config = {"mcpServers": {"reckon": {"command": exe, "env": {"RECKON_STATE_DIR": str(state),
                                                                "RECKON_PRICES": "builtin",
                                                                "RECKON_STRETCH_MAX_USD": f"{PROBE_WORKERS_USD}"}}}}
    skill = (REPO / "src/reckon_mcp/skills/rate-limit-stretcher/SKILL.md").read_text().split("---", 2)[2]
    parent = opus(gate.prompt(task), box, ["--mcp-config", json.dumps(config), "--append-system-prompt", skill],
                  [*gate.ALLOWED, "mcp__reckon__stretch_delegate"])
    rows: list[tuple] = []
    if (state / "state.sqlite3").is_file():
        con = sqlite3.connect(state / "state.sqlite3")
        rows = con.execute("SELECT status, reason, worker_usd FROM stretches").fetchall()
        con.close()
    return [parent], {"outcome": "delegated" if rows else "not_delegated", "delegations": [r[:2] for r in rows],
                      "worker_usd": round(sum(r[2] for r in rows), 6)}


RUNNERS = {"arm_a_opus": run_a, "arm_b_stretcher": run_b, "probe": run_probe}


def run_one(task: dict, stratum: str, arm: str, mirrors: Path, runners: dict | None = None) -> tuple[dict, dict]:
    iid = task["instance_id"]
    box = box_of(arm, iid)
    try:
        head = gate.build(task, box, mirrors)
        runs, info = (runners or RUNNERS)[arm](task, box)
        if any(r.stop == "cancelled" for r in runs):
            raise Interrupted
        cost = sum(r.cost_usd for r in runs) + (info["worker_usd"] if arm in PARENTS else 0.0)
        if dead := next((r for r in runs if r.stop == "worker_error"), None):
            raise HarnessError(dead.detail, cost, from_claude=True)
        try:
            diff = gate.DIFFS / f"ab-{arm}-{iid}.diff"
            if arm == "keep":  # scored on whether Opus kept it, not on the result
                diff.parent.mkdir(parents=True, exist_ok=True)
                diff.write_text(gate.run(["git", "diff", head], box))
                g = {"green": None, "test_edits": False}
            else:
                g = gate.grade(task, box, head, diff)
        except Exception as exc:  # noqa: BLE001
            raise HarnessError(f"grading: {exc}", cost) from exc
        detail = info.pop("detail", "")
        row = {"kind": "run", "instance_id": iid, "stratum": stratum, "arm": arm, **g, "cost_usd": round(cost, 6),
               "wall_s": round(sum(r.wall_s for r in runs), 1), "turns": [r.turns for r in runs],
               "stops": [r.stop for r in runs], "models": [r.model for r in runs],
               "cost_sources": [r.cost_source for r in runs], "tokens": tokens(runs), **info}
        private = {"instance_id": iid, "arm": arm, "detail": detail,
                   "transcripts": [str(p) for r in runs for p in stretcher.transcripts_of(r.session_id)]}
        return row, private
    finally:
        shutil.rmtree(gate.TMP / "run" / box.name, ignore_errors=True)
        if (box / ".reckon-dogfood").exists():
            shutil.rmtree(box, ignore_errors=True)


class Purse:
    """Never start a run that could take the total past the budget, even if it hits every cap."""

    def __init__(self, spent: float, budget: float = BUDGET) -> None:
        self.spent, self.held, self.budget, self.cond = spent, 0.0, budget, threading.Condition()

    def take(self, worst: float) -> bool:
        with self.cond:
            while self.spent + self.held + worst > self.budget:
                if self.held == 0:
                    return False
                self.cond.wait()
            self.held += worst
            return True

    def settle(self, worst: float, cost: float) -> None:
        with self.cond:
            self.held = round(self.held - worst, 9)
            self.spent += cost
            self.cond.notify_all()


def schedule(chosen: dict[str, list[str]]) -> list[tuple[str, str, str]]:
    """(id, stratum, arm): tasks shuffled, both arms of a task next to each other in random order, the probe last."""
    rng = random.Random(SEED)
    pairs = [(i, s) for s, ids in sorted(chosen.items()) for i in ids]
    rng.shuffle(pairs)
    jobs = [(i, s, arm) for i, s in pairs for arm in rng.sample(ARMS, 2)]
    hard = [(i, s) for s in ("hard", "large_medium") for i in chosen.get(s, [])]
    first = {"single_file": [(i, "single_file") for i in chosen["single_file"]],
             "multi_file": [(i, "multi_file") for i in chosen["multi_file"]], "hard": hard}
    return jobs + [(i, s, "probe") for name, n in PROBE.items() for i, s in first[name][:n]]


def read_rows(out: Path) -> list[dict]:
    """A crash can cut the last line short. That run's "started" row is still there, so skipping it loses nothing."""
    rows = []
    for line in out.read_text().splitlines() if out.exists() else []:
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            print("skipped a line that was cut short", flush=True)
    return rows


def run_all(tasks: dict[str, dict], mirrors: Path, out: Path, chosen: dict[str, list[str]],
            stop_after: int | None = None, guard: Callable[[], object] = lambda: None, *,
            all_jobs: list[tuple[str, str, str]] | None = None, one: Callable[..., tuple[dict, dict]] | None = None,
            worst: dict[str, float] = WORST, budget: float = BUDGET) -> None:
    """Every job that isn't in OUT yet. Each start and each end is on disk before anything else happens.
    The keyword arguments are for another test that uses this runner (delegation_probe.py)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    gate.DIFFS = out.parent / "diffs"
    owner = out.with_suffix(".lock").open("w")
    try:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit(f"another runner is already writing to {out}") from None
    lock = threading.Lock()

    def save(row: dict, private: dict | None = None) -> None:
        with lock:
            for path, x in ((out, row), (out.with_suffix(".private.jsonl"), private)):
                if x:
                    cut = path.exists() and path.stat().st_size and not path.read_bytes().endswith(b"\n")
                    with path.open("a") as f:
                        f.write(("\n" if cut else "") + json.dumps(x) + "\n")
                        f.flush()
                        os.fsync(f.fileno())

    rows = read_rows(out)
    ended = {r.get("run") for r in rows if r["kind"] != "started"}
    for r in [r for r in rows if r["kind"] == "started" and r["run"] not in ended]:  # the last runner died here
        row = {**r, "kind": "interrupted", "cost_usd": round(spent(box_of(r["arm"], r["instance_id"]), r["at"]), 6)}
        save(row)
        rows.append(row)
        print(f"cut off last time, will run again: {r['instance_id']} {r['arm']}", flush=True)
    have = {(r["instance_id"], r["arm"]) for r in rows if r["kind"] in ("run", "dropped")}
    failed = Counter((r["instance_id"], r["arm"]) for r in rows if r["kind"] == "harness_failure")
    purse = Purse(sum(r["cost_usd"] for r in rows), budget)
    jobs = [j for j in (all_jobs or schedule(chosen)) if (j[0], j[2]) not in have][:stop_after]
    paused: list[str] = []

    def attempt(iid: str, stratum: str, arm: str) -> tuple[bool, float]:
        """(try it again, what it cost)"""
        base = {"run": uuid.uuid4().hex, "instance_id": iid, "stratum": stratum, "arm": arm}
        t0 = time.time()
        save({"kind": "started", **base, "at": t0, "cost_usd": 0.0})
        try:
            row, private = (one or run_one)(tasks[iid], stratum, arm, mirrors)
            save({**row, **base}, {**private, "run": base["run"]})
            print(f"done: {iid} {arm}", flush=True)
            return False, row["cost_usd"]
        except Exception as exc:  # noqa: BLE001
            cost = round(max(getattr(exc, "cost", 0.0), spent(box_of(arm, iid), t0)), 6)
            note = {**base, "error": f"{type(exc).__name__}: {exc}"[:600]}
            if STOP.is_set():
                save({"kind": "interrupted", **base, "cost_usd": cost}, note)
                print(f"stopped: {iid} {arm}", flush=True)
                return False, cost
            if isinstance(exc, HarnessError) and exc.from_claude and ACCOUNT.search(str(exc)):
                paused.append(f"an account limit or sign-in problem: {str(exc)[:200]}")
                save({"kind": "paused", **base, "cost_usd": cost}, note)
                return False, cost
            failed[iid, arm] += 1
            save({"kind": "harness_failure", **base, "cost_usd": cost}, note)
            print(f"harness failure {failed[iid, arm]}: {iid} {arm}", flush=True)
            if failed[iid, arm] >= 2:
                save({"kind": "dropped", **base, "cost_usd": 0.0})
            return failed[iid, arm] < 2, cost

    def job(j: tuple[str, str, str]) -> None:
        iid, stratum, arm = j
        again = True
        while again:
            if not purse.take(worst[arm]):
                print(f"budget: {iid} {arm} not started", flush=True)
                return
            cost = 0.0
            try:
                if paused or STOP.is_set():
                    return
                try:
                    guard()
                except SystemExit as exc:
                    paused.append(str(exc))
                    return
                again, cost = attempt(iid, stratum, arm)
            finally:
                purse.settle(worst[arm], cost)
                print(f"spent so far, all runs: ${purse.spent:.2f}", flush=True)

    with ThreadPoolExecutor(WORKERS) as pool:
        list(pool.map(job, jobs))
    owner.close()
    if STOP.is_set() or paused:
        raise SystemExit(f"PAUSED: {paused[0] if paused else 'stopped by hand'}. ${purse.spent:.2f} spent. The same "
                         "command carries on; finished runs are kept.")
    print(f"finished {'this part' if stop_after else 'every run that fits the budget'}. ${purse.spent:.2f} spent.")


def on_signal(_signum: int, _frame: object) -> None:
    if STOP.is_set():
        stretcher.stop_all()
        os._exit(130)
    STOP.set()
    print("stopping every agent; again to quit at once", flush=True)


def status(rows: list[dict], worst: dict[str, float] = WORST, budget: float = BUDGET,
           of: int = 2 * sum(STRATA.values()) + sum(PROBE.values())) -> dict:
    """What can be looked at while the test is going: faults and total spend. Nothing by arm, no pass counts."""
    runs = [r for r in rows if r["kind"] == "run"]
    ended = {r["run"] for r in rows if r["kind"] != "started"}
    known = set(MODEL.values())
    odd = []
    for r in runs:
        used = [k for k in r["tokens"] if k != "<synthetic>"]
        why = [w for w, bad in (
            ("cost nothing", r["cost_usd"] <= 0), ("no tokens recorded", not used),
            ("a session with no turns", 0 in r["turns"]), ("another model answered", bool(set(used) - known)),
            ("cost over its caps", r["cost_usd"] > worst[r["arm"]]), ("cost over $3", r["cost_usd"] > 3),
            ("took over 45 minutes", r["wall_s"] > 2700), ("edited the tests", r["test_edits"])) if bad]
        if why:
            odd.append(f"{r['instance_id']}: {', '.join(why)}")
    return {"runs_done": len(runs), "of": of,
            "total_usd": round(sum(r["cost_usd"] for r in rows), 2), "budget_usd": budget,
            "going_or_cut_off": sum(r["kind"] == "started" and r["run"] not in ended for r in rows),
            **{k: sum(r["kind"] == k for r in rows) for k in ("harness_failure", "dropped", "paused", "interrupted")},
            "every_run_so_far_failed": bool(runs) and not any(r["green"] for r in runs), "look_at": odd}


# ---- report -----------------------------------------------------------------------------------------


def mcnemar(b: int, c: int) -> float:
    """Two-sided exact p for b and c discordant pairs."""
    n = b + c
    return min(1.0, 2 * sum(comb(n, k) for k in range(min(b, c) + 1)) / 2 ** n) if n else 1.0


def report(rows: list[dict], n_tasks: int = 30) -> dict:
    runs = {(r["instance_id"], r["arm"]): r for r in rows if r["kind"] == "run"}
    gone = sorted({r["instance_id"] for r in rows if r["kind"] == "dropped" and r["arm"] in ARMS})
    ids = {i for i, arm in runs if arm in ARMS} - set(gone)
    if len(ids) + len(gone) < n_tasks or any((i, arm) not in runs for i in ids for arm in ARMS):
        n, usd = sum((r["kind"] == "run" and r["arm"] in ARMS) for r in rows), sum(r["cost_usd"] for r in rows)
        raise SystemExit(f"INCOMPLETE: {n} of {2 * n_tasks} runs are in, ${usd:.2f} spent. "
                         "No results until they all are (protocol: no peeking).")
    a, b = ({i: runs[i, arm] for i in sorted(ids)} for arm in ARMS)
    cost = {n: round(sum(r["cost_usd"] for r in x.values()), 4) for n, x in zip(ARMS, (a, b), strict=True)}
    solved = {n: sum(r["green"] for r in x.values()) for n, x in zip(ARMS, (a, b), strict=True)}
    only_a = [i for i in a if a[i]["green"] and not b[i]["green"]]
    only_b = [i for i in a if b[i]["green"] and not a[i]["green"]]
    saving = 1 - cost[ARMS[1]] / cost[ARMS[0]]
    shortfall = solved[ARMS[0]] - solved[ARMS[1]]
    void = len(gone) > MAX_DROPPED
    kept = [i for i in b if b[i]["outcome"].startswith("kept_on")]
    est, real = sum(b[i]["est_baseline_usd"] for i in kept), sum(a[i]["cost_usd"] for i in kept)
    raw = sum(b[i]["est_uncorrected_usd"] for i in kept)
    now = raw * stretcher.CALIBRATION  # what today's receipt would say; the rows hold what it said during the run

    def opus_tokens(x: dict) -> dict:
        c: Counter = Counter()
        for r in x.values():
            for m, u in r["tokens"].items():
                if "opus" in m:
                    c.update(u)
        return dict(c)

    probe = [r for r in rows if r["kind"] == "run" and r["arm"] == "probe" and r["instance_id"] in ids]
    p_ids = [r["instance_id"] for r in probe]
    return {
        "void": void, "dropped": gone, "tasks": len(ids), "solved": solved, "cost_usd": cost,
        "threshold_1_pass_rate": not void and shortfall <= 1, "shortfall": shortfall,
        "threshold_2_savings": not void and saving >= 0.70, "saving": round(saving, 4),
        "success": not void and shortfall <= 1 and saving >= 0.70,
        "outcomes": dict(Counter((r["outcome"] + (":solved" if r["green"] else ":failed")) for r in b.values())),
        "escalations": dict(Counter(r["escalation"] for r in b.values() if "escalation" in r)),
        "tiers": {s: dict(Counter(r["tier"] for r in b.values() if r["stratum"] == s))
                  for s in sorted({r["stratum"] for r in b.values()})},
        "solved_by_stratum": {s: [sum(r["green"] for r in x.values() if r["stratum"] == s) for x in (a, b)]
                              for s in sorted({r["stratum"] for r in b.values()})},
        "opus_tokens": {n: opus_tokens(x) for n, x in zip(ARMS, (a, b), strict=True)},
        "wall_s": {n: round(sum(r["wall_s"] for r in x.values())) for n, x in zip(ARMS, (a, b), strict=True)},
        "mcnemar_p": round(mcnemar(len(only_a), len(only_b)), 4), "only_opus_arm": only_a, "only_stretcher_arm": only_b,
        "estimate_check": {"tasks": len(kept), "est_usd": round(est, 4), "arm_a_usd": round(real, 4),
                           "off_by": round(est / real - 1, 4) if real else None,
                           "receipt_must_change": bool(real) and abs(est / real - 1) > 0.25,
                           "uncorrected_usd": round(raw, 4),
                           "uncorrected_off_by": round(raw / real - 1, 4) if real else None,
                           "now": {"calibration": stretcher.CALIBRATION, "est_usd": round(now, 4),
                                   "off_by": round(now / real - 1, 4) if real else None,
                                   "receipt_must_change": bool(real) and abs(now / real - 1) > 0.25},
                           "per_task": {i: round(b[i]["est_baseline_usd"] / a[i]["cost_usd"], 3) for i in kept}},
        "kept_but_over_product_caps": [i for i in kept if b[i]["over_product_caps"]],
        "probe": {"tasks": len(probe), "solved": sum(r["green"] for r in probe),
                  "delegated": sum(r["outcome"] == "delegated" for r in probe),
                  "cost_usd": round(sum(r["cost_usd"] for r in probe), 4),
                  "arm_a_usd": round(sum(a[i]["cost_usd"] for i in p_ids), 4),
                  "arm_b_usd": round(sum(b[i]["cost_usd"] for i in p_ids), 4)},
        "harness_failures": dict(Counter(r["arm"] for r in rows if r["kind"] == "harness_failure")),
        "harness_failure_usd": round(sum(r["cost_usd"] for r in rows if r["kind"] == "harness_failure"), 4),
    }


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "--paid"]
    stop_after = None
    if "--stop-after" in args:
        k = args.index("--stop-after")
        stop_after = int(args[k + 1])
        del args[k:k + 2]
        if stop_after < 1:
            raise SystemExit("--stop-after needs a number above 0")
    mode = args[0] if args else ""
    if mode in ("report", "status"):
        print(json.dumps((report if mode == "report" else status)(read_rows(Path(args[1]))), indent=1))
        return 0
    if mode not in ("validate", "lock", "run"):
        raise SystemExit(__doc__)
    tasks = {t["instance_id"]: t for t in json.loads(Path(args[1]).read_text())}
    if mode == "lock":
        LOCK.write_text(json.dumps(make_lock(Path(args[2]), tasks), indent=1) + "\n")
        print(LOCK.read_text())
        return 0
    if mode == "validate":
        validate(tasks, Path(args[2]), Path(args[3]))
        return 0
    if "--paid" not in sys.argv:
        raise SystemExit("this uses real money or plan limits (about $25-45 at list prices, at most $60). Add --paid "
                         "to go ahead.")
    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, on_signal)
    run_all(tasks, Path(args[2]), Path(args[3]).resolve(), check_lock(tasks)["tasks"], stop_after,
            lambda: check_lock(tasks))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
