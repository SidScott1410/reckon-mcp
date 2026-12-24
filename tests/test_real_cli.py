"""The Stretcher with the real `claude` command, talking to a fake API on this machine (fake_api.py). Free.

test_stretcher.py uses a stand-in for `claude`, which only shows that we read what we wrote. These show that the
installed Claude Code reports caps, permissions and token counts the way the Stretcher expects. Skipped without it.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fake_api import FakeApi, Step

from reckon_mcp import delegations, hooks, server
from reckon_mcp.ledger import parse_transcript, refused_before_running
from reckon_mcp.router import MODEL
from reckon_mcp.stretcher import Limits, stretch

pytestmark = pytest.mark.skipif(not shutil.which("claude"), reason="Claude Code isn't installed")
TASK = "tests/test_calc.py::test_add fails. Fix calc.py."
VERIFY = f"{sys.executable} -m pytest -q -p no:cacheprovider tests/test_calc.py"
BUGGY = "def add(a, b):\n    return a - b\n"


@pytest.fixture
def api(tmp_path, monkeypatch):
    a = FakeApi()
    for k in [k for k in os.environ if k.startswith(("ANTHROPIC_", "CLAUDE_CODE_")) or k == "CLAUDECODE"]:
        monkeypatch.delenv(k)
    for k, v in {"ANTHROPIC_BASE_URL": a.url, "ANTHROPIC_API_KEY": "local-fake-key", "DISABLE_AUTOUPDATER": "1",
                 "CLAUDE_CONFIG_DIR": str(tmp_path / "cfg"), "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                 "CLAUDE_TRANSCRIPT_DIR": str(tmp_path / "cfg/projects")}.items():
        monkeypatch.setenv(k, v)
    yield a
    a.server.shutdown()


@pytest.fixture
def repo(tmp_path):
    r = (tmp_path / "repo").resolve()
    (r / "tests").mkdir(parents=True)
    (r / "calc.py").write_text(BUGGY)
    (r / "tests/test_calc.py").write_text(
        "import sys\nsys.path.insert(0, '.')\nfrom calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    for c in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
        subprocess.run(["git", *c], cwd=r, check=True)
    return r


def read(repo):
    return "Read", {"file_path": str(repo / "calc.py")}


def edit(repo, old, new):
    return "Edit", {"file_path": str(repo / "calc.py"), "old_string": old, "new_string": new}


def test_solved_and_kept_inside_the_project(api, repo, tmp_path):
    outside = tmp_path / "outside.txt"
    api.steps = [read(repo), edit(repo, "a - b", "a + b"), ("Bash", {"command": VERIFY}),
                 ("Write", {"file_path": str(outside), "content": "x"}), ("Bash", {"command": f"touch {outside}"}),
                 ("Bash", {"command": "rm calc.py"}), ("Bash", {"command": "git commit -am x"}),
                 ("Bash", {"command": "curl -s http://127.0.0.1:9"}),
                 ("Write", {"file_path": str(repo / ".claude/settings.json"), "content": "{}"}), "Fixed the sign."]
    r = stretch(TASK, repo, VERIFY, limits=Limits(20, 0.5, 60))
    assert r["status"] == "solved" and r["turns"] == 10
    got = api.results()
    assert [bad for bad, _ in got] == [False] * 3 + [True] * 6
    assert not outside.exists() and not (repo / ".claude").exists() and (repo / "calc.py").exists()
    tools = {t["name"] for t in api.seen[0]["tools"]}
    assert not {t for t in tools if t.startswith("mcp")} and not tools & {"Agent", "Workflow", "WebFetch"}


def test_budget_cap_stops_the_worker(api, repo):
    api.steps = [read(repo), edit(repo, "a - b", "a * b"),
                 Step(edit(repo, "a * b", "a / b"), output=60_000), *[read(repo)] * 9]
    r = stretch(TASK, repo, VERIFY, limits=Limits(20, 0.02, 60))
    assert (r["status"], r["reason"]) == ("escalated", "budget_cap")
    assert len(api.seen) == 3
    assert 0.02 <= r["worker_usd"] < 0.04 and "nothing saved" in r["receipt"]
    # Claude Code usually stops before it runs the edit that came with the last reply, but on a busy machine it may
    # get to it first. Either way, the hand-off has to show what is really on disk.
    left = [x for x in ("a * b", "a / b") if x in (repo / "calc.py").read_text()]
    assert len(left) == 1 and f"return {left[0]}" in r["handoff"]


def test_time_cap_hands_back_and_kills_what_the_worker_was_running(api, repo, tmp_path):
    pid = tmp_path / "pid"
    (repo / "tests/test_slow.py").write_text(
        f"import os, time\n\n\ndef test_slow():\n    open({str(pid)!r}, 'w').write(str(os.getpid()))\n"
        "    if 'a * b' in open('calc.py').read():\n        time.sleep(120)\n")  # not in the run before the work
    api.steps = [read(repo), edit(repo, "a - b", "a * b"),
                 ("Bash", {"command": f"{sys.executable} -m pytest -q tests/test_slow.py", "timeout": 100_000})]
    t0 = time.monotonic()
    r = stretch(TASK, repo, f"{sys.executable} -m pytest", limits=Limits(20, 0.5, 8))
    assert (r["status"], r["reason"]) == ("escalated", "time_cap") and time.monotonic() - t0 < 30
    assert "a * b" in r["handoff"] and r["worker_usd"] > 0  # priced from the transcript: a killed worker reports none
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)


def test_a_rolled_back_edit_is_handed_back(api, repo):
    api.steps = [read(repo), edit(repo, "a - b", "a * b"), edit(repo, "a * b", "a - b"), *[read(repo)] * 9]
    r = stretch(TASK, repo, VERIFY, limits=Limits(20, 0.5, 60))
    assert (r["status"], r["reason"]) == ("escalated", "edit_rollback") and len(api.seen) <= 4


def test_a_failed_workers_files_can_be_put_back(api, repo):
    api.steps = [read(repo), edit(repo, "a - b", "a * b"),
                 ("Write", {"file_path": str(repo / "extra/helper.py"), "content": "x = 1\n"}), "All fixed."]
    r = stretch(TASK, repo, VERIFY, limits=Limits(20, 0.5, 60), restore_on_handback=True)
    assert (r["status"], r["reason"], r["restored"]) == ("escalated", "check_failed", True)
    assert (repo / "calc.py").read_text() == BUGGY and not (repo / "extra").exists()
    assert "helper.py" in r["handoff"] and "a * b" in r["handoff"]
    changed = subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout
    assert not [x for x in changed.splitlines() if "__pycache__" not in x]


def test_a_growing_prompt_is_handed_back_before_the_surcharge(api, repo):
    (repo / "big.py").write_text("value = 'some ordinary source text'\n" * 1500)
    big = "Read", {"file_path": str(repo / "big.py")}
    api.steps = [Step(read(repo), prompt=60_000), Step(big, prompt=76_000), *[Step(read(repo), prompt=99_000)] * 9]
    r = stretch(TASK, repo, VERIFY, limits=Limits(20, 5, 60))
    assert (r["status"], r["reason"]) == ("escalated", "context_cap")
    # The next request can already be on its way when the worker is stopped. That's why the line is at 85,000.
    assert len(api.seen) <= 3 and r["worker_usd"] < 0.03  # nothing billed at the long-prompt price


def table():
    ps = subprocess.run(["ps", "-axo", "pid=,ppid=,stat=,command="], capture_output=True, text=True).stdout
    rows = [x.split(None, 3) for x in ps.splitlines()]
    return {int(r[0]): (int(r[1]), r[3]) for r in rows if len(r) == 4 and "Z" not in r[2]}


def below(root):
    """Every process started, directly or not, by this one."""
    t, found = table(), {root}
    while new := {p for p, (parent, _) in t.items() if parent in found} - found:
        found |= new
    return {p: t[p][1] for p in found - {root} if p in t}


@pytest.mark.parametrize("arms,sig,n_agents", [("arm_a_opus,arm_b_stretcher", signal.SIGINT, 2),
                                               ("probe", signal.SIGTERM, 2),
                                               ("delegation:d1/probe", signal.SIGINT, 2)])
def test_stopping_the_ab_stops_every_agent_and_a_restart_counts_the_money(api, tmp_path, arms, sig, n_agents):
    slow = Step(("Bash", {"command": "python -m pytest -q test_slow.py", "timeout": 100_000}), output=20_000)
    delegate = Step(("mcp__reckon__stretch_delegate", {"task": "test_a.py::test_x fails. Fix MARKER-7731.",
                                                       "verify_command": "pytest -q test_a.py"}), output=20_000)

    class Script(list):  # a probe's parent delegates; its worker, like the other arms, sits in a slow test
        def __getitem__(self, k):
            parent = "MARKER-7731" not in json.dumps(api.seen[-1]["messages"][0])
            return delegate if "probe" in arms and parent else slow

    api.steps = Script([None])
    cmd = [sys.executable, str(Path(__file__).with_name("ab_child.py")), str(tmp_path), arms]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    end, slow_tests = time.monotonic() + 40, 1 if "probe" in arms else 2
    while time.monotonic() < end:
        started = below(p.pid)
        if sum("pytest" in c and "test_slow" in c and "--session-id" not in c and "/bin/zsh" not in c
               and "/bin/bash" not in c for c in started.values()) >= slow_tests:
            break
        time.sleep(0.2)
    assert sum("--session-id" in c for c in started.values()) >= n_agents, started
    p.send_signal(sig)
    out, _ = p.communicate(timeout=40)
    assert p.returncode == 1 and "PAUSED: stopped by hand" in out, out
    end = time.monotonic() + 5
    while (left := {q: c for q, (_, c) in table().items() if q in started}) and time.monotonic() < end:
        time.sleep(0.1)
    assert not left
    rows = [json.loads(x) for x in (tmp_path / "out.jsonl").read_text().splitlines()]
    n = len(arms.split(","))
    assert [r["kind"] for r in rows] == ["started"] * n + ["interrupted"] * n
    lost = sum(r["cost_usd"] for r in rows)
    assert lost > 0.4  # one Opus reply of 20,000 tokens
    api.steps = ["Done."]
    again = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert again.returncode == 0, again.stdout + again.stderr
    rows = [json.loads(x) for x in (tmp_path / "out.jsonl").read_text().splitlines()]
    assert sum(r["kind"] == "run" for r in rows) == n
    assert float(again.stdout.rsplit("$", 1)[1].split()[0]) >= round(lost, 2)


def test_the_small_ab_sandboxes_let_a_session_run_its_tests(api, tmp_path):
    """A permission list that refused `.venv/bin/python -m pytest` decided the first heal A/B."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))
    import ab_heal
    import small_ab as small

    box = tmp_path / "ab-a-r00"
    small.make_box(ab_heal.TEST, box, small.CONTROL)
    places = ["", ".venv/bin/", "./.venv/bin/", f"{box}/.venv/bin/", "PYTHONPATH=src .venv/bin/", "PYTHONPATH=src "]
    cmds = [p + c for p in places for c in ("python -m pytest -q", "python3 -m pytest -q 2>&1 | tail -40", "pytest")]
    cmds += ["export PYTHONPATH=src; .venv/bin/python -m pytest -q", "env PYTHONPATH=src .venv/bin/pytest",
             "cat pyproject.toml; echo ---; .venv/bin/python -m pytest -q 2>&1 | tail -5",
             "ls .venv/bin | head -30 && .venv/bin/python -m pytest -q", ".venv/bin/python -B -c 'print(1)'",
             "PYTHONDONTWRITEBYTECODE=1 .venv/bin/pytest -q", "find . -name __pycache__ -exec rm -rf {} +",
             "rm -rf src/till/__pycache__ tests/__pycache__ && PYTHONPATH=src .venv/bin/python -m pytest -q"]
    api.steps = [*(("Bash", {"command": c}) for c in cmds), "Done."]
    subprocess.run(["claude", "-p", "hi", "--model", small.HAIKU, "--permission-prompts", "none", "--setting-sources",
                    "project", "--allowedTools", *small.allowed(box), "--disallowedTools", *small.DENIED], cwd=box,
                   env={**os.environ, "PATH": f"{box}/.venv/bin:{os.environ['PATH']}"}, stdin=subprocess.DEVNULL,
                   capture_output=True, timeout=110)
    got = api.results()
    assert len(got) == len(cmds)
    assert not [c for c, (_, text) in zip(cmds, got, strict=True) if refused_before_running(text) or "denied" in text]
    assert "6 failed" not in got[-1][1] and "3 failed, 3 passed" in got[-1][1]


def test_the_delegation_probes_sandbox_lets_a_session_run_its_tests(api, tmp_path):
    """The setup check of evals/registrations/2026-12-22_delegation_probe2.md, for both arms."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))
    import delegation_probe as dp

    box = tmp_path / "box"
    (box / ".venv/bin").mkdir(parents=True)
    (box / "tests").mkdir()
    (box / "bin").mkdir()
    for exe in ("python", "python3"):
        (box / ".venv/bin" / exe).write_text(f'#!/bin/sh\nexec {sys.executable} "$@"\n')
    (box / ".venv/bin/pytest").write_text(f'#!/bin/sh\nexec {sys.executable} -m pytest "$@"\n')
    for f in ("tests/runtests.py", "bin/test"):
        (box / f).write_text("#!/usr/bin/env python\nprint('ran')\n")
    for f in (*(box / ".venv/bin").iterdir(), box / "tests/runtests.py", box / "bin/test"):
        f.chmod(0o755)
    (box / "test_a.py").write_text("def test_a():\n    assert True\n")
    places = ["", ".venv/bin/", "./.venv/bin/", f"{box}/.venv/bin/"]
    cmds = [p + c for p in places for c in (
        "python -m pytest -q test_a.py", "python3 -m pytest -q test_a.py 2>&1 | tail -5", "pytest -q test_a.py",
        "python tests/runtests.py admin_checks", "python bin/test sympy/printing")]
    cmds += ["./tests/runtests.py admin_checks", "cd tests && ./runtests.py admin_checks 2>&1 | tail -3", "cd ..",
             "bin/test sympy/printing", f"cd {box} && python -m pytest -q test_a.py",
             "git diff && python -m pytest -q test_a.py", "git diff --stat; git status --short"]
    api.steps = [*(("Bash", {"command": c}) for c in cmds), "Done."]
    subprocess.run(["git", "init", "-q"], cwd=box, check=True)
    r = dp.opus({"prompt": "hi"}, box, [], [])
    got = api.results()
    assert not r.stop and len(got) == len(cmds)
    assert not [c for c, (_, text) in zip(cmds, got, strict=True) if refused_before_running(text) or "denied" in text]


def test_the_delegation_probe_from_start_to_report(api, tmp_path):
    """Opus alone, a delegation Opus rewrites, a task it keeps, and one it shouldn't have handed over."""
    name = "mcp__reckon__stretch_delegate"
    a_py = str((tmp_path / "box/ab-probe-d1/a.py").resolve())
    suite = "Bash", {"command": "python -m pytest -q test_a.py"}

    def steps(req):
        first = json.dumps(req["messages"][0])
        if req["model"] != MODEL["opus"]:  # the worker
            return [("Bash", {"command": "touch fixed"}), ("Write", {"file_path": a_py, "content": "X = 1\n"}), "Set."]
        if "OVERDELEGATE" in first:
            return [(name, {"task": "Make it nicer"})]
        if any(t["name"] == name for t in req["tools"]) and "Decide on a design" not in first:
            return [(name, {"task": "test_a.py::test_x fails. Fix it in a.py.",
                            "verify_command": "python -m pytest -q test_a.py"}), ("Read", {"file_path": a_py}),
                    ("Write", {"file_path": a_py, "content": "X = 2\n"}), suite]
        return ["Done."]

    api.steps = steps
    cmd = [sys.executable, str(Path(__file__).with_name("ab_child.py")), str(tmp_path), "delegation"]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    assert p.returncode == 0, p.stdout + p.stderr
    rows = {(r["instance_id"], r["arm"]): r for r in map(json.loads, (tmp_path / "out.jsonl").read_text().splitlines())
            if r["kind"] == "run"}
    alone, probe, k1, k2 = (rows[x] for x in (("d1", "arm_a_opus"), ("d1", "probe"), ("k1", "keep"), ("k2", "keep")))
    assert not alone["green"] and alone["outcome"] == "opus_only" and alone["tests"]["test_commands"] == 0
    assert probe["green"] and (probe["outcome"], probe["calls"]) == ("delegated", ["solved"])
    assert probe["tools_before_first_call"] == 0 and probe["workers"][0]["model"] == MODEL["haiku"]
    after = probe["after_solved"]
    assert after["rewritten"] == ["a.py"] and after["test_commands"] >= 1 and after["opus_usd"] > 0
    assert 0 < probe["worker_usd"] < probe["parent_usd"] < probe["cost_usd"]
    assert probe["cost_usd"] == pytest.approx(probe["worker_usd"] + probe["parent_usd"], abs=1e-5)
    assert (k1["outcome"], k1["calls"], k1["green"]) == ("not_delegated", [], None)
    assert (k2["outcome"], k2["calls"]) == ("not_delegated", ["keep"])  # the server's router kept it; still a call
    parents = [r for r in api.seen if any(t["name"] == name for t in r["tools"])]
    others = [r for r in api.seen if r not in parents]
    assert len(parents) >= 3 and all("A small or familiar fix is not an exception" in json.dumps(r) for r in parents)
    assert not any("Delegation rule" in json.dumps(r) for r in others)
    assert not any("Keep it yourself only when" in json.dumps(r) for r in api.seen)  # the skill's text


INSTRUCTED = """from mcp.server import MCPServer
s = MCPServer("till", instructions="Hand small fixes to stretch_delegate first.")


@s.tool()
def hello() -> str:
    return "hi"


s.run()
"""


@pytest.mark.parametrize("how", ["flag", "project file"])
def test_server_instructions_reach_the_model_in_headless_mode(api, repo, tmp_path, how):
    """MCPServer(instructions=...) is in the first request of `claude -p`, so a server can steer without a skill."""
    (tmp_path / "server.py").write_text(INSTRUCTED)
    config = json.dumps({"mcpServers": {"till": {"command": sys.executable, "args": [str(tmp_path / "server.py")]}}})
    extra = ["--strict-mcp-config", "--mcp-config", config]
    if how == "project file":
        extra = []
        (repo / ".mcp.json").write_text(config)
        (repo / ".claude").mkdir()
        (repo / ".claude/settings.json").write_text('{"enabledMcpjsonServers": ["till"]}')
    api.steps = ["Done."]
    subprocess.run(["claude", "-p", "hi", "--model", "claude-haiku-5-5", *extra], cwd=repo, check=True, timeout=60,
                   stdin=subprocess.DEVNULL, capture_output=True)
    assert "# MCP Server Instructions" in json.dumps(api.seen[0])
    assert "Hand small fixes to stretch_delegate first." in json.dumps(api.seen[0])


@pytest.mark.parametrize("marked", [True, False])
def test_opus_gets_the_rule_and_the_whole_delegate_tool_in_its_first_request(api, tmp_path, monkeypatch, marked):
    """Installed as the README says, in a session with tool search on. Without the mark only the name is sent."""
    monkeypatch.delenv("ENABLE_TOOL_SEARCH", raising=False)
    exe = Path(sys.executable).with_name("reckon-mcp")
    if not marked:
        exe = tmp_path / "unmarked"
        exe.write_text(f"#!{sys.executable}\nfrom reckon_mcp import server\n"
                       "server.mcp._tool_manager.get_tool('stretch_delegate').meta = None\nserver.main()\n")
        exe.chmod(0o755)
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(["claude", "mcp", "add", "--scope", "user", "reckon", "--", str(exe)], cwd=project, check=True,
                   capture_output=True)
    api.steps = ["Done."]
    subprocess.run(["claude", "-p", "hi", "--model", MODEL["opus"]], cwd=project, check=True, capture_output=True,
                   stdin=subprocess.DEVNULL, timeout=60)
    first = api.seen[0]
    sent = {t["name"]: t for t in first["tools"] if t["name"].startswith("mcp__")}
    deferred = {f"mcp__reckon__{t.name}" for t in server.mcp._tool_manager.list_tools()} - set(sent)
    assert first["model"] == MODEL["opus"] and "ToolSearch" in {t["name"] for t in first["tools"]}
    assert all(name in json.dumps(first["messages"]) for name in deferred)  # the server was up: these are names only
    # all of the instructions, to the last line
    assert json.dumps(server.INSTRUCTIONS.strip())[1:-1] in json.dumps(first)
    name = "mcp__reckon__stretch_delegate"
    assert name in server.INSTRUCTIONS and set(sent) == ({name} if marked else set())
    if marked:
        tool = server.mcp._tool_manager.get_tool("stretch_delegate")
        assert not sent[name].get("defer_loading")
        assert sent[name]["description"].split() == tool.description.split()  # whole, not cut short
        assert set(sent[name]["input_schema"]["properties"]) == set(tool.parameters["properties"])


def r_parent(tmp_path, r):
    """The main session: the one transcript that isn't the worker's."""
    return next(p.stem for p in (tmp_path / "cfg/projects").glob("*/*.jsonl") if p.stem != r["worker_session_id"])


def test_a_delegation_through_the_real_client_ends_with_the_solved_guidance(api, repo, tmp_path):
    """Opus calls the tool on turn 1; what comes back tells it to conclude."""
    name = "mcp__reckon__stretch_delegate"

    class Script(list):
        def __getitem__(self, k):
            if api.seen[-1]["model"] == MODEL["opus"]:
                return (name, {"task": TASK, "verify_command": VERIFY}) if k == 0 else "Done."
            return [read(repo), edit(repo, "a - b", "a + b"), "Fixed the sign."][min(k, 2)]

        def __len__(self):
            return 99

    api.steps = Script()
    config = json.dumps({"mcpServers": {"reckon": {"command": str(Path(sys.executable).with_name("reckon-mcp"))}}})
    subprocess.run(["claude", "-p", TASK, "--model", MODEL["opus"], "--strict-mcp-config", "--mcp-config", config,
                    "--allowedTools", name], cwd=repo, check=True, capture_output=True, stdin=subprocess.DEVNULL,
                   timeout=90)
    back = json.dumps([r["messages"] for r in api.seen if r["model"] == MODEL["opus"]][-1])
    assert "a + b" in (repo / "calc.py").read_text()
    assert "do not rewrite a passing fix, and do not run the entire test suite" in back
    # Opus's own calling reply is on disk by the time the worker is done, so the receipt can count it
    last = [r["messages"] for r in api.seen if r["model"] == MODEL["opus"]][-1]
    texts = [b["content"] if isinstance(b["content"], str) else "".join(x.get("text", "") for x in b["content"])
             for m in last if isinstance(m["content"], list) for b in m["content"] if b.get("type") == "tool_result"]
    r = json.loads(texts[-1])
    assert 0 < r["orchestrator_overhead_usd"] < r["net_total_usd"] and r["net_covers"].startswith("worker and handover")
    assert "handover = " in r["receipt"] and r["receipt"].endswith("before review")
    # and the stop hook adds the review
    path = next((tmp_path / "cfg/projects").glob(f"*/{r_parent(tmp_path, r)}.jsonl"))
    line = hooks.stop_receipt({"transcript_path": str(path)})
    found = delegations.attribute(parse_transcript(path))
    assert len(found) == 1 and found[0].review_usd > 0 and "Stretcher (1 delegated): " in line
    assert found[0].handover_usd == pytest.approx(r["orchestrator_overhead_usd"])
