"""Pick the held-out tasks for the Stretcher A/B (evals/registrations/2026-12-22_stretcher_protocol.md).

    python -I evals/stretcher_pool.py VERIFIED.parquet GATE1.valid.json GATE2.valid.json OUT.json   (needs pyarrow)

Every task either gate looked at is excluded, including ones that failed validation and the smoke run.
Each stratum is sorted by id, then shuffled with SEED. The first 10 are the primary tasks and the rest are
reserves, used in order when a primary fails validation. OUT.json holds ids only.
"""

from __future__ import annotations

import json
import random
import re
import sys

SEED = 20261223
BUILT = ("django", "sympy", "pytest", "pylint")  # repos the gates' harness already builds
HARD = ("1-4 hours", ">4 hours")
MEDIUM = "15 min - 1 hour"
SMOKE = {"django__django-11885"}


def changed(patch: str) -> tuple[int, int]:
    files = len(re.findall(r"^diff --git ", patch, re.M))
    lines = sum(1 for ln in patch.splitlines() if ln[:1] in "+-" and not ln.startswith(("+++", "---")))
    return files, lines


def main() -> int:
    import pyarrow.parquet as pq

    rows = pq.read_table(sys.argv[1]).to_pylist()
    seen = set(SMOKE)
    for p in sys.argv[2:4]:
        seen |= set(json.load(open(p, encoding="utf-8")))
    fresh = [r for r in rows if r["instance_id"] not in seen]
    medium = [r for r in fresh if r["difficulty"] == MEDIUM and r["repo"].split("/")[1] in BUILT]
    rng = random.Random(SEED)

    def order(rs: list[dict]) -> list[str]:
        ids = sorted(r["instance_id"] for r in rs)
        rng.shuffle(ids)
        return ids

    out = {
        "single_file": order([r for r in medium if changed(r["patch"])[0] == 1])[:20],
        "multi_file": order([r for r in medium if changed(r["patch"])[0] >= 2]),
        "hard": order([r for r in fresh if r["difficulty"] in HARD]),
    }
    # only 11 hard-rated tasks are left: if they run out, the largest single-file medium patches stand in
    taken = {i for ids in out.values() for i in ids}
    big = sorted((r for r in medium if r["instance_id"] not in taken),
                 key=lambda r: (-changed(r["patch"])[1], r["instance_id"]))
    out["hard_fallback"] = [r["instance_id"] for r in big[:10]]
    with open(sys.argv[4], "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1)
        fh.write("\n")
    for k, v in out.items():
        print(k, len(v), v[:10], "| reserves", v[10:] if k != "single_file" else len(v) - 10)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
