"""The real A/B runner over two tiny tasks, for test_real_cli.py. Only building a sandbox is replaced.

    python ab_child.py WORKDIR ARM[,ARM]
"""
import signal
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))

import stretcher_ab as ab  # noqa: E402

work, arms = Path(sys.argv[1]), sys.argv[2].split(",")
ab.gate.ROOT, ab.gate.TMP, ab.WORKERS = work / "box", work / "tmp", 2


def build(task, box, _mirrors):
    (box / ".venv/bin").mkdir(parents=True)
    exe = box / ".venv/bin/python"
    exe.write_text(f'#!/bin/sh\nexec {sys.executable} "$@"\n')  # not a link: that would lose this venv's packages
    exe.chmod(0o755)
    (box / "test_slow.py").write_text("import time\n\n\ndef test_slow():\n    time.sleep(60)\n")
    (box / "test_a.py").write_text("def test_x():\n    assert 0\n")
    (box / ".reckon-dogfood").write_text("")
    for c in (["init", "-q"], ["add", "test_a.py", "test_slow.py"],
              ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
        subprocess.run(["git", *c], cwd=box, check=True)
    (box / ".git/info/exclude").write_text(".venv/\n.reckon-dogfood\n")
    return "HEAD"


ab.gate.build = build
ab.schedule = lambda chosen: [("s1", "single_file", a) for a in arms]
task = {"instance_id": "s1", "repo": "x/sphinx", "problem_statement": "bug", "patch": "", "version": "1.0",
        "test_patch": "diff --git a/test_a.py b/test_a.py\n", "FAIL_TO_PASS": '["test_a.py::test_x"]',
        "PASS_TO_PASS": "[]"}
for s in (signal.SIGINT, signal.SIGTERM):
    signal.signal(s, ab.on_signal)
ab.run_all({"s1": task}, work, work / "out.jsonl", {})
