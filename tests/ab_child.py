"""The real A/B runner over tiny tasks, for test_real_cli.py. Only building a sandbox is replaced.

    python ab_child.py WORKDIR ARM[,ARM]           stretcher_ab.py
    python ab_child.py WORKDIR delegation[:TASK]   delegation_probe.py: d1 in both arms, k1 and k2 to keep
"""
import signal
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))

import delegation_probe as dp  # noqa: E402
import stretcher_ab as ab  # noqa: E402

work, arms = Path(sys.argv[1]), sys.argv[2].split(",")
ab.gate.ROOT, ab.gate.TMP, ab.WORKERS = work / "box", work / "tmp", 2


def build(task, box, _mirrors):
    (box / ".venv/bin").mkdir(parents=True)
    exe = box / ".venv/bin/python"
    exe.write_text(f'#!/bin/sh\nexec {sys.executable} "$@"\n')  # not a link: that would lose this venv's packages
    exe.chmod(0o755)
    (box / "test_slow.py").write_text("import time\n\n\ndef test_slow():\n    time.sleep(60)\n")
    (box / "a.py").write_text("X = 0\n")
    (box / "test_a.py").write_text("from a import X\n\n\ndef test_x():\n    assert X\n")
    (box / ".reckon-dogfood").write_text("")
    for c in (["init", "-q"], ["add", "a.py", "test_a.py", "test_slow.py"],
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
if arms[0].startswith("delegation"):
    ab.WORKERS = 1  # one at a time, so the scripted replies can't mix
    keep = {**task, "FAIL_TO_PASS": "[]", "test_patch": "", "prompt": "Decide on a design."}
    tasks = {"d1": {**task, "instance_id": "d1"}, "k1": {**keep, "instance_id": "k1"},
             "k2": {**keep, "instance_id": "k2", "prompt": "Make it nicer. OVERDELEGATE"}}
    jobs = [("d1", "single_file", "arm_a_opus"), ("d1", "single_file", "probe"), ("k1", "keep", "keep"),
            ("k2", "keep", "keep")]
    only = arms[0].partition(":")[2]
    dp.schedule = lambda: [j for j in jobs if only in ("", j[0] + "/" + j[2])]
    dp.run_all(tasks, work, work / "out.jsonl")
else:
    ab.run_all({"s1": task}, work, work / "out.jsonl", {})
