"""evals/plateau_miner.py: the blind spots that hid test runs and edits in the first SWE-bench gate."""
import sys
from pathlib import Path

from reckon_mcp.synthetic import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals"))
from plateau_miner import measure  # noqa: E402

SUMMARY = "\n tests finished: 3 passed, 1 failed, 2 skipped, \n1 expected to fail, in 1.2 seconds \n"
RED = "x" * 5000 + SUMMARY + "y" * 5000


def test_script_edits_and_summaries_deep_in_long_output_are_seen(tmp_path):
    s = Session("mine-0000").user("Fix it.")
    s.call("Bash", {"command": "python bin/test sympy/sets"}, RED)
    for i in range(3):
        s.call("Bash", {"command": f"python - <<'E'\nopen('a.py','w').write('{i}')\nE"}, "")
        s.call("Bash", {"command": "python bin/test sympy/sets"}, RED)
    m = measure(str(s.write(tmp_path / "s.jsonl")))
    assert (m["longest"], m["red"], m["red_chain"], m["unread"]) == (3, 4, 4, 0)


def test_unreadable_test_runs_are_counted(tmp_path):
    s = Session("mine-0001").user("Fix it.")
    s.call("Bash", {"command": "pytest -q | head -1"}, "....")
    m = measure(str(s.write(tmp_path / "s.jsonl")))
    assert (m["tests"], m["unread"], m["longest"]) == (1, 1, 0)
