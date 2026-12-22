"""Build the filtered pool for the second SWE-bench gate (amendment 2 of 2026-12-21_recovery_protocol.md).

    python -I evals/swe_pool.py VERIFIED.parquet PREVIOUS_VALID.json OUT.json     (needs pyarrow)

Candidates are SWE-bench Verified tasks from django, sympy, pytest and pylint that weren't in the first
gate or its smoke run. Hard tasks ("1-4 hours", ">4 hours") come first, then "15 min - 1 hour" tasks whose
gold patch touches 2+ files or changes 40+ lines. Each group is shuffled with the protocol's seed. Slow
tasks are dropped later, in `swe_gate.py validate --max-grade-s`, once their gold patch has been timed.
"""

from __future__ import annotations

import json
import random
import re
import sys

SEED = 20261222
REPOS = ("django", "sympy", "pytest", "pylint")
HARD = ("1-4 hours", ">4 hours")
SEEN = {"django__django-11885"}  # the first gate's smoke run: already attempted, so not a fresh task


def changed(patch: str) -> tuple[int, int]:
    files = len(re.findall(r"^diff --git ", patch, re.M))
    lines = sum(1 for ln in patch.splitlines() if ln[:1] in "+-" and not ln.startswith(("+++", "---")))
    return files, lines


def main() -> int:
    import pyarrow.parquet as pq

    rows = pq.read_table(sys.argv[1]).to_pylist()
    prev = {k for k, v in json.load(open(sys.argv[2], encoding="utf-8")).items() if v.get("ok")}
    cand = [r for r in rows if r["repo"].split("/")[1] in REPOS and r["instance_id"] not in prev | SEEN]
    hard = sorted((r for r in cand if r["difficulty"] in HARD), key=lambda r: r["instance_id"])
    multi = sorted((r for r in cand if r["difficulty"] == "15 min - 1 hour"
                    and (changed(r["patch"])[0] >= 2 or changed(r["patch"])[1] >= 40)),
                   key=lambda r: r["instance_id"])
    rng = random.Random(SEED)
    rng.shuffle(hard)
    rng.shuffle(multi)
    pool = hard + multi
    with open(sys.argv[3], "w", encoding="utf-8") as fh:
        json.dump(pool, fh)
    print(f"{len(hard)} hard + {len(multi)} multi-file medium = {len(pool)} candidates")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
