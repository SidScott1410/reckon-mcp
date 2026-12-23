"""How often would the budget gate interrupt sessions that were getting somewhere? Free: it only reads transcripts.

    python evals/replay_autonomy.py PRIVATE.jsonl [PRIVATE.jsonl ...] [--tranche 0.25]

PRIVATE.jsonl is a finished experiment's list of its transcripts on this machine. Only Opus sessions that did the work
themselves are used. These sessions ran tests, which would switch the gate off, so test runs are ignored here and the
score has to manage without them. Prints totals only, and writes nothing.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ.setdefault("RECKON_PRICES", "builtin")

from reckon_mcp import progress  # noqa: E402
from reckon_mcp.ledger import parse_transcript  # noqa: E402


def main() -> int:
    args, tranche = sys.argv[1:], 0.25
    if "--tranche" in args:
        k = args.index("--tranche")
        tranche = float(args[k + 1])
        del args[k:k + 2]
    if not args:
        raise SystemExit(__doc__)
    out = {"tranche_usd": tranche, "sessions": 0, "reached_a_checkpoint": 0, "checkpoints": 0,
           "checked_in": 0, "ended": 0}
    for row in (json.loads(x) for f in args for x in Path(f).read_text().splitlines()):
        for path in (row.get("transcripts") or [])[:1]:
            tr = parse_transcript(path)
            if not tr.turns or "opus" not in (tr.turns[0].model or "") or any(
                    c.name.endswith("stretch_delegate") for c in tr.calls):
                continue
            g = progress.simulate(tr, tranche, ignore_tests=True)
            out["sessions"] += 1
            out["reached_a_checkpoint"] += bool(g.checkpoints)
            out["checkpoints"] += len(g.checkpoints)
            out["checked_in"] += any(c["action"] for c in g.checkpoints)
            out["ended"] += g.stopped
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
