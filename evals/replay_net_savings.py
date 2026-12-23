"""Do the receipts' net savings match what delegating really saved? Free: it only reads recorded transcripts.

    python evals/replay_net_savings.py RUN_DIR [RUN_DIR ...]

RUN_DIR is a delegation probe's own folder: out.jsonl, and out.private.jsonl, which names the transcripts here.
For each task Opus delegated: what the old receipt claimed, what the new one says from Opus's transcript alone, and the
real saving, which is Opus alone on the same task minus the run with the tool. Nothing is written.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ.setdefault("RECKON_PRICES", "builtin")

from reckon_mcp import delegations  # noqa: E402
from reckon_mcp.ledger import parse_transcript  # noqa: E402


def replay(folder: Path) -> list[dict]:
    rows = [json.loads(x) for x in (folder / "out.jsonl").read_text().splitlines()]
    runs = {(r["instance_id"], r["arm"]): r for r in rows if r["kind"] == "run"}
    out = []
    for p in map(json.loads, (folder / "out.private.jsonl").read_text().splitlines()):
        run = runs.get((p["instance_id"], p["arm"]))
        if p["arm"] != "probe" or not run or not run["workers"] or not p.get("transcripts"):
            continue
        found = delegations.attribute(parse_transcript(p["transcripts"][0]))
        if len(found) != len(run["workers"]) or any(d.orchestrator_overhead_usd is None for d in found):
            raise SystemExit(f"{p['instance_id']}: the transcript doesn't show the delegations on record")
        nets = [delegations.net(d.status, d.worker_usd, d.est_baseline_usd, d.orchestrator_overhead_usd)
                for d in found]
        worker = sum(n["worker_usd"] for n in nets)
        credit = sum(d.est_baseline_usd for d in found if d.status == "solved")
        out.append({"task": p["instance_id"].split("__")[-1], "status": found[-1].status, "worker": worker,
                    "overhead": sum(n["orchestrator_overhead_usd"] for n in nets), "parent": run["parent_usd"],
                    "old": credit - worker, "new": sum(n["net_saved_usd"] for n in nets),
                    "real": runs[p["instance_id"], "arm_a_opus"]["cost_usd"] - run["cost_usd"]})
    return out


def main() -> int:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    cols = ("worker", "overhead", "parent", "old", "new", "real")
    for folder in map(Path, sys.argv[1:]):
        rows = replay(folder)
        print(f"{folder.name}\n{'task':16}{'status':11}" + "".join(f"{c:>10}" for c in cols))
        for name, some in [(None, rows), ("solved", [r for r in rows if r["status"] == "solved"]),
                           ("handed back", [r for r in rows if r["status"] != "solved"]), ("all", rows)]:
            for r in some if name is None else [{c: sum(x[c] for x in some) for c in cols}]:
                label = f"{r['task']:16}{r['status']:11}" if name is None else f"{f'{name} ({len(some)})':27}"
                print(label + "".join(f"{r[c]:10.3f}" for c in cols))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
