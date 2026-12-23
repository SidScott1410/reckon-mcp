"""Net savings: the worker, plus what the main session itself spent on each delegation."""
import json
import sqlite3
import subprocess
import sys

import pytest
from test_stretcher import FIX, TASK, VERIFY, git, plan, repo  # noqa: F401  fixtures

from reckon_mcp import delegations, hooks, server, stretcher
from reckon_mcp.ledger import parse_records

SID = "11111111-2222-3333-4444-555555555555"
OPUS = "claude-opus-5-6"
TOOL = "mcp__reckon__stretch_delegate"


class Session:
    """A main session's transcript. Each reply writes `cents` worth of output tokens ($20 a million on Opus)."""

    def __init__(self, model=OPUS):
        self.recs, self.model, self.n = [], model, 0

    def prompt(self, text="Fix the bug."):
        self.recs.append({"type": "user", "sessionId": SID, "cwd": "/w", "message": {"role": "user", "content": text}})
        return self

    def reply(self, cents, *uses):
        """uses: (tool name, input, result text). A result of None is a call that hasn't come back."""
        self.n += 1
        ids = [f"t{self.n}_{k}" for k in range(len(uses))]
        content = [{"type": "tool_use", "id": i, "name": u[0], "input": u[1]} for i, u in zip(ids, uses, strict=True)]
        self.recs.append({"type": "assistant", "sessionId": SID, "message": {
            "id": f"m{self.n}", "role": "assistant", "model": self.model, "content": content or [
                {"type": "text", "text": "ok"}], "usage": {"input_tokens": 0, "output_tokens": cents * 500}}})
        self.recs += [{"type": "user", "sessionId": SID, "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": i, "content": u[2]}]}} for i, u in zip(ids, uses, strict=True)
            if u[2] is not None]
        return self

    def write(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in self.recs))
        return path

    def found(self):
        return delegations.attribute(parse_records(self.recs))


def call(worker="w1", status="solved", usd=0.02, est=0.72, files=("src/a.py",)):
    diff = "".join(f"diff --git a/{f} b/{f}\n+x\n" for f in files)
    return TOOL, {"task": "t"}, json.dumps({"status": status, "worker_usd": usd, "est_baseline_usd": est,
                                            "worker_session_id": worker, "pad": "x" * 5000, "diff": diff})


def edit(path):
    return "Edit", {"file_path": path}, "ok"


READ, DIFF = ("Read", {"file_path": "/w/src/a.py"}, "x"), ("Bash", {"command": "git diff"}, "x")


def cents(ds):
    return [(round(d.handover_usd * 100), round(d.review_usd * 100)) for d in ds]


def test_handover_and_review_are_counted():
    s = Session().prompt().reply(3, READ).reply(14, call()).reply(4, DIFF).reply(5)
    assert cents(s.found()) == [(17, 9)] and s.found()[0].files == ["src/a.py"]
    assert delegations.net("solved", 0.02, 0.72, 0.26) == {
        "worker_usd": 0.02, "orchestrator_overhead_usd": 0.26, "net_total_usd": 0.28, "net_saved_usd": 0.44}


def test_a_rewrite_counts_as_review_also_in_a_neighbouring_file():
    s = Session().prompt().reply(14, call()).reply(6, edit("/w/src/a.py")).reply(7, edit("/w/src/b.py")).reply(1)
    assert cents(s.found()) == [(14, 14)]


def test_other_work_before_and_after_a_delegation_isnt_charged_to_it():
    s = (Session().prompt().reply(50, READ).reply(60, edit("/w/docs/x.md")).reply(2, READ).reply(10, call())
         .reply(3, DIFF).reply(70, edit("/w/web/page.ts")).reply(80, DIFF).prompt("Now something else.")
         .reply(90, READ).reply(95))
    assert cents(s.found()) == [(12, 3)]


def test_several_delegations_never_share_a_turn():
    s = (Session().prompt().reply(1, READ).reply(10, call("w1")).reply(2, DIFF)
         .reply(11, call("w2", files=["lib/b.py"])).reply(3, DIFF).reply(40, edit("/w/web/x.ts")).reply(4, READ)
         .reply(12, call("w3")).reply(5).prompt("One more.").reply(13, call("w4")).reply(6))
    assert [d.worker_session_id for d in s.found()] == ["w1", "w2", "w3", "w4"]
    assert cents(s.found()) == [(11, 2), (11, 3), (16, 5), (13, 6)]
    spent = sum(t.cost_usd for t in parse_records(s.recs).turns)
    assert sum(d.orchestrator_overhead_usd for d in s.found()) == pytest.approx(spent - 0.40)


def test_two_calls_in_one_reply_split_it():
    s = Session().prompt().reply(10, call("w1"), call("w2")).reply(4)
    assert cents(s.found()) == [(5, 0), (5, 4)]


def test_after_a_hand_back_doing_the_task_isnt_overhead():
    s = Session().prompt().reply(14, call(status="escalated")).reply(30, edit("/w/src/a.py")).reply(9)
    assert cents(s.found()) == [(14, 0)]
    assert delegations.net("escalated", 0.02, 0.72, 0.14)["net_saved_usd"] == -0.16


@pytest.mark.parametrize("answer", ['{"status": "keep", "reason": "x"}', '{"status": "refused"}', "denied"])
def test_a_call_that_started_no_worker_isnt_a_delegation(answer):
    assert Session().prompt().reply(14, (TOOL, {}, answer)).reply(3).found() == []


def test_edits_at_the_top_of_the_project():
    near = Session().prompt().reply(14, call(files=["calc.py"])).reply(3, edit("/w/other.py"))
    far = Session().prompt().reply(14, call(files=["calc.py"])).reply(3, edit("/w/sub/other.py"))
    assert (cents(near.found()), cents(far.found())) == ([(14, 3)], [(14, 0)])


def test_the_running_call_is_only_the_latest_reply():
    s = Session().prompt().reply(2, READ).reply(14, (TOOL, {}, None))
    assert delegations.running_handover(parse_records(s.recs)) == pytest.approx(0.16)
    s.reply(1)  # that call was cancelled, and the session went on
    assert delegations.running_handover(parse_records(s.recs)) is None
    assert delegations.running_handover(parse_records([])) is None


def stop_line(s, tmp_path):
    return hooks.stop_receipt({"transcript_path": str(s.write(tmp_path / "s.jsonl"))})


def test_the_stop_receipt_shows_the_net_saving(tmp_path):
    s = Session().prompt().reply(14, call()).reply(9)
    assert stop_line(s, tmp_path).endswith("loop waste | Stretcher (1 delegated): $0.020 worker + $0.23 handover and "
                                           "review, ~$0.47 net saved (est.)")


@pytest.mark.parametrize("est,review,said", [(0.20, 9, "~$0.050 net overhead"), (0.23, 7, "about even")])
def test_when_reviewing_costs_more_than_was_saved_the_receipt_says_so(tmp_path, est, review, said):
    line = stop_line(Session().prompt().reply(14, call(est=est)).reply(review), tmp_path)
    assert line.endswith(f"no saving: {said} (est.)") and "net saved" not in line


def test_a_session_without_delegations_keeps_its_old_receipt(tmp_path):
    line = stop_line(Session().prompt().reply(5, READ).reply(2), tmp_path)
    assert line.startswith("Reckon Summary: ") and "Stretcher" not in line


def test_an_unpriced_main_session_claims_nothing(tmp_path):
    line = stop_line(Session(model="mystery-1").prompt().reply(5, call()).reply(2), tmp_path)
    assert line.endswith("saving unknown, the main session's model has no price")


def test_the_tools_receipt_counts_the_handover(repo, plan):  # noqa: F811
    plan(FIX)
    r = stretcher.stretch(TASK, repo, VERIFY, handover=lambda: 0.01)
    assert (r["orchestrator_overhead_usd"], r["net_covers"]) == (0.01, "worker and handover, before review")
    assert r["net_total_usd"] == pytest.approx(r["worker_usd"] + 0.01)
    assert r["net_saved_usd"] == pytest.approx(r["est_baseline_usd"] - r["net_total_usd"]) and r["net_saved_usd"] > 0
    assert "+ $0.010 handover = " in r["receipt"] and r["receipt"].endswith("net saved (est.) before review")
    git(repo, "checkout", "-q", "calc.py")
    r = stretcher.stretch(TASK, repo, VERIFY, handover=lambda: 0.50)
    assert r["net_saved_usd"] < 0 and "no saving: ~$0.4" in r["receipt"] and "net saved" not in r["receipt"]


def test_the_server_reads_the_handover_from_the_session_and_survives_a_bad_one(tmp_path):
    p = Session().prompt().reply(14, (TOOL, {}, None)).write(tmp_path / "s.jsonl")
    assert server._handover(p) == pytest.approx(0.14)
    assert server._handover(None) is None and server._handover(tmp_path / "gone.jsonl") is None


def test_totals_use_the_sessions_transcript_and_follow_it_as_it_grows(repo, plan, tmp_path):  # noqa: F811
    plan(FIX)
    r = stretcher.stretch(TASK, repo, VERIFY, parent=SID)
    assert stretcher.totals()["overhead_unknown"] == 1 and stretcher.totals()["net_saved_usd"] == -r["worker_usd"]
    back = call(r["worker_session_id"], usd=r["worker_usd"], est=r["est_baseline_usd"])
    s = Session().prompt().reply(1, back)
    path = s.write(tmp_path / "projects/p" / f"{SID}.jsonl")
    t = stretcher.totals()  # filled in the first time all sessions are asked for
    assert t["overhead_unknown"] == 0 and t["orchestrator_overhead_usd"] == pytest.approx(0.01)
    assert t["net_saved_usd"] == pytest.approx(r["est_baseline_usd"] - r["worker_usd"] - 0.01)
    assert t["net_saved_usd"] > 0
    s.reply(9).write(path)
    t = stretcher.totals(SID)
    assert t["orchestrator_overhead_usd"] == pytest.approx(0.10) and t["net_saved_usd"] < 0
    s.reply(1).write(path)
    hooks.stop_receipt({"transcript_path": str(path)})
    assert stretcher.totals()["orchestrator_overhead_usd"] == pytest.approx(0.11)


def test_a_state_file_from_an_older_version_gets_the_new_column(tmp_path, monkeypatch):
    monkeypatch.setenv("RECKON_STATE_DIR", str(tmp_path))
    con = sqlite3.connect(tmp_path / "state.sqlite3")
    con.executescript(hooks.SCHEMA.replace("finished_at REAL,\n  overhead_usd REAL", "finished_at REAL"))
    con.execute("INSERT INTO stretches (worker_session_id, tier, model, baseline_model, status, worker_usd, "
                f"est_baseline_usd, est_saved_usd) VALUES ('w', 'haiku', 'h', '{OPUS}', 'solved', 0.1, 0.5, 0.4)")
    con.commit()
    con.close()
    t = stretcher.totals()  # its old saving left out what the main session spent, so it isn't carried over
    assert (t["overhead_unknown"], t["net_saved_usd"]) == (1, -0.1)


def test_the_hook_command_prints_it(tmp_path):
    p = Session().prompt().reply(14, call()).reply(9).write(tmp_path / "s.jsonl")
    out = subprocess.run([sys.executable, "-m", "reckon_mcp.hooks", "stop"], text=True, capture_output=True,
                         input=json.dumps({"transcript_path": str(p), "session_id": SID}), check=True).stdout
    assert "~$0.47 net saved (est.)" in out
