"""Stage 1 again, with the permission fault fixed. (evals/registrations/2026-12-22_heal_ab_rerun.md)

    python evals/ab_heal_rerun.py lock                      free: writes the code lock
    python evals/ab_heal_rerun.py check                     free: is everything still as locked?
    python evals/ab_heal_rerun.py dry-run NEW_FOLDER        free: all 30 runs against a stand-in for the API
    python evals/ab_heal_rerun.py run OUT.jsonl --paid      30 Haiku runs, at most $3
    python evals/ab_heal_rerun.py status OUT.jsonl          faults and total spend, no results
    python evals/ab_heal_rerun.py report OUT.jsonl          only once every run is in

The sandbox, history and guardrails are ab_heal.py's. `--stop-after N` pauses after N runs. After a pause, Ctrl-C or a
crash, the same command carries on. Give OUT a folder of its own: transcript paths and diffs stay beside it.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ab_heal  # noqa: E402
import small_ab as small  # noqa: E402
import stretcher_ab as ab  # noqa: E402

ALPHA = 0.025  # for each of the two primary outcomes


def report(rows: list[dict]) -> dict:
    old = ab_heal.report(rows)
    arms, dropped = small.finished(TEST, rows)
    c, t = arms.values()
    stopped = [f"{r['instance_id']} {r['stratum']}" for r in [*c, *t] if small.blocked(r)]
    void = len(dropped) > small.MAX_DROPPED or len(stopped) > small.MAX_BLOCKED
    n_c, n_t, cost = sum(r["green"] for r in c), sum(r["green"] for r in t), small.cost_per_solved(c, t)
    return {
        "void": void, "dropped": dropped, "blocked": stopped,
        "A_verified_completion": {"pass": not void and n_t > n_c and small.fisher(n_c, len(c), n_t, len(t)) < ALPHA,
                                  **old["solved"]},
        "B_cost_per_solved_usd": {"pass": bool(not void and cost["p"] and cost["p"] < ALPHA and cost["change"] < 0
                                               and n_c - n_t <= ab_heal.MAX_FEWER_SOLVED), **cost},
        "diagnostics": {"repeat_failures_per_run": old["primary_repeat_failures_per_run"],
                        **{k: old[k] for k in ("runs_that_ran_the_suite", "turns", "cost_usd", "any_repeat_failure",
                                               "hit_the_import_trap", "only_the_source_is_right", "stopped_by_a_cap")}},
        "total_usd": old["total_usd"],
    }


TEST = replace(
    ab_heal.TEST, doc=__doc__, lock=ab.REG / "2026-12-22_heal_ab_rerun_lock.json", estimate="about $0.20-0.40",
    prompt=ab_heal.PROMPT + small.PLAINLY, report=report, seed=20261227,
    locked=[*ab_heal.TEST.locked, "evals/ab_heal_rerun.py", "evals/registrations/2026-12-22_heal_ab_rerun.md"])


if __name__ == "__main__":
    raise SystemExit(small.main(TEST))
