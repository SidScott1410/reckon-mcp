"""The real runner over the first runs of one of these tests, for test_ab_heal.py. No lock, no paid API.

    python small_ab_child.py ab_heal|ab_plateau_live|ab_budget_autonomy WORKDIR N
"""
import importlib
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))

import small_ab as small  # noqa: E402
import stretcher_ab as ab  # noqa: E402

module, work = importlib.import_module(sys.argv[1]), Path(sys.argv[2])
ab.gate.ROOT, ab.gate.TMP, ab.WORKERS = work / "box", work / "tmp", 2
ab.gate.ROOT.mkdir(exist_ok=True)
for s in (signal.SIGINT, signal.SIGTERM):
    signal.signal(s, ab.on_signal)
if hasattr(module, "TEST"):
    small.run_all(module.TEST, work / "out.jsonl", first_only=bool(module.TEST.first), stop_after=int(sys.argv[3]),
                  guard=lambda: None)
else:
    module.run_all(work / "out.jsonl", int(sys.argv[3]), lambda: None)
