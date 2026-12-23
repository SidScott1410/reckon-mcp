"""The real runner over the first runs of ab_heal or ab_plateau_live, for test_ab_heal.py. No lock, no paid API.

    python small_ab_child.py ab_heal|ab_plateau_live WORKDIR N
"""
import importlib
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))

import small_ab as small  # noqa: E402
import stretcher_ab as ab  # noqa: E402

test, work = importlib.import_module(sys.argv[1]).TEST, Path(sys.argv[2])
ab.gate.ROOT, ab.gate.TMP, ab.WORKERS = work / "box", work / "tmp", 2
ab.gate.ROOT.mkdir(exist_ok=True)
for s in (signal.SIGINT, signal.SIGTERM):
    signal.signal(s, ab.on_signal)
small.run_all(test, work / "out.jsonl", first_only=bool(test.first), stop_after=int(sys.argv[3]), guard=lambda: None)
