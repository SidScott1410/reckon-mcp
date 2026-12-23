"""`reckon report`: the totals are right, and nothing but totals gets out."""
import json
import os
import re
import socket
import subprocess
import webbrowser

import pytest

from reckon_mcp import hooks, report
from reckon_mcp.healer import main
from reckon_mcp.ledger import audit_file
from reckon_mcp.pricing import BUILTIN
from reckon_mcp.synthetic import bash_retry_loop, clean_feature

SECRET = "zebra-secret"


def records(built, session, cwd="/work/app", tag=""):
    """A synthetic session as records, with its own session id, folder and reply ids."""
    recs = json.loads(json.dumps(built.records))
    for r in recs:
        r["sessionId"], r["cwd"] = session, cwd
        if tag and isinstance(r.get("message"), dict) and r["message"].get("id"):
            r["message"]["id"] += tag
    return recs


def write(root, name, recs):
    p = root / "proj" / f"{name}.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r) + "\n" for r in recs))
    return p


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(report, "_in_temp", lambda cwd: bool(cwd) and cwd.startswith("/tmp/"))
    return tmp_path / "projects"


def totals(root, **kw):
    return report.collect(root, **kw).as_dict()


def test_totals_match_the_ledger(root):
    a = audit_file(write(root, "a", records(bash_retry_loop(), "a", tag="-a")))
    b = audit_file(write(root, "b", records(clean_feature(), "b", tag="-b")))
    d = totals(root)
    assert d["sessions"] == 2 and d["sessions_with_a_loop"] == 1
    assert d["tool_calls"] == a.tool_calls + b.tool_calls
    assert d["spend_usd"] == round(a.total_spend_usd + b.total_spend_usd, 2)
    assert d["loop_spend_usd"] == round(a.wasted_spend_usd, 2)
    assert d["loops"] == len(a.loops) == d["loops_by_kind"]["bash_retry"]["count"]
    assert d["longest_loop_calls"] == max(len(lp.call_indices) for lp in a.loops)


def test_a_resumed_copy_is_counted_once(root):
    recs = records(bash_retry_loop(), "a")
    write(root, "a", recs)
    once = totals(root)
    copy = json.loads(json.dumps(recs))
    for r in copy:
        r["sessionId"] = "resumed"
    write(root, "resumed", copy + records(clean_feature(), "resumed", tag="-new"))
    both = totals(root)
    assert both["loops"] == once["loops"] and both["loop_spend_usd"] == once["loop_spend_usd"]
    fresh = audit_file(write(root.parent / "elsewhere", "x", records(clean_feature(), "x")))
    assert both["tool_calls"] == once["tool_calls"] + fresh.tool_calls


@pytest.mark.parametrize("copy_is_older", [True, False])
def test_a_copy_with_zeroed_usage_never_replaces_the_original(root, copy_is_older):
    recs = records(bash_retry_loop(), "a")
    original = write(root, "a", recs)
    once = totals(root)
    copy = json.loads(json.dumps(recs))
    for r in copy:
        r["sessionId"] = "copy"
        if (r.get("message") or {}).get("usage"):
            r["message"]["usage"] = {"input_tokens": 0, "output_tokens": 0}
    copied = write(root, "copy", copy)
    os.utime(copied, (1_000, 1_000) if copy_is_older else (3_000, 3_000))
    os.utime(original, (2_000, 2_000))
    assert once["spend_usd"] > 0 and totals(root) == once


def test_subagent_spend_belongs_to_its_session(root):
    write(root, "a", records(clean_feature(), "a", tag="-a"))
    alone = totals(root)
    sub = root / "proj" / "a" / "subagents" / "agent-1.jsonl"
    sub.parent.mkdir(parents=True)
    sub.write_text("".join(json.dumps(r) + "\n" for r in records(bash_retry_loop(), "a", tag="-s")))
    d = totals(root)
    assert d["sessions"] == 1 and d["sessions_with_a_loop"] == 1 and d["tool_calls"] > alone["tool_calls"]


def test_temp_folder_sessions_are_left_out_and_counted(root):
    write(root, "real", records(clean_feature(), "real", tag="-r"))
    write(root, "box", records(bash_retry_loop(), "box", cwd="/tmp/box", tag="-b"))
    d = totals(root)
    assert (d["sessions"], d["loops"], d["temp_folder_sessions_left_out"]) == (1, 0, 1)
    d = totals(root, include_temp=True)
    assert d["sessions"] == 2 and d["loops"] >= 1 and d["temp_folder_sessions_left_out"] == 0


def test_temp_folders_are_recognised(tmp_path):
    assert report._in_temp("/tmp/x")
    assert report._in_temp(str(tmp_path))
    assert not report._in_temp("/work/app") and not report._in_temp("/tmpfoo/app") and not report._in_temp(None)


def test_days_leaves_out_older_replies(root):
    old = records(clean_feature(), "a")
    write(root, "a", old)
    assert totals(root)["sessions"] == 1
    for r in old:
        r["timestamp"] = "2020-01-01T00:00:00Z"
    write(root, "a", old)  # the file is new, its replies aren't
    d = totals(root, days=7)
    assert d["sessions"] == 0 and d["spend_usd"] == 0 and d["tool_calls"] == 0


def test_a_broken_transcript_is_counted_not_fatal(root, monkeypatch):
    write(root, "ok", records(clean_feature(), "ok", tag="-o"))
    write(root, "bad", records(clean_feature(), "bad", tag="-b"))
    real = report.parse_transcript

    def parse(path):
        if "bad" in str(path):
            raise ValueError("odd")
        return real(path)

    monkeypatch.setattr(report, "parse_transcript", parse)
    d = totals(root)
    assert d["sessions"] == 1 and d["unreadable_files"] == 1


def test_sessions_with_reckon_hooks_are_counted_without_creating_state(root, tmp_path):
    write(root, "a", records(clean_feature(), "a"))
    assert totals(root)["sessions_with_reckon_hooks"] == 0
    assert not (tmp_path / "state").exists()
    con = hooks.connect()
    with con:
        con.execute("INSERT INTO sessions (session_id) VALUES ('a')")
    con.close()
    assert totals(root)["sessions_with_reckon_hooks"] == 1


def poison(recs):
    """Put a marker in every string a session holds, and a private deployment's name in the model."""
    def walk(o, key=None):
        if isinstance(o, dict):
            return {k: walk(v, k) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v, key) for v in o]
        if isinstance(o, str) and key not in ("type", "role", "timestamp", "name", "id", "tool_use_id", "model"):
            return f"{o} {SECRET}"
        return o
    out = [walk(r) for r in recs]
    for r in out:
        if r.get("type") == "assistant":
            r["message"]["model"] = f"arn:aws:bedrock:us-east-1:123456789012:{SECRET}"
    return out


@pytest.mark.parametrize("flags", [[], ["--json"], ["--days", "9999"], ["--json", "--include-temp"]])
def test_nothing_but_totals_gets_out(root, capsys, flags):
    write(root, SECRET, poison(records(bash_retry_loop(), SECRET, cwd=f"/work/{SECRET}")))
    assert main(["report", "--transcripts", str(root), *flags]) == 0
    got = capsys.readouterr()
    text = got.out + got.err
    assert '"loops": 0' not in text and SECRET not in text
    assert "arn:" not in text and "123456789012" not in text and str(root) not in text and "/work" not in text


def test_json_holds_only_numbers_and_known_names(root, capsys):
    write(root, "a", records(bash_retry_loop(), "a"))
    main(["report", "--json", "--transcripts", str(root)])
    d = json.loads(capsys.readouterr().out)
    assert re.fullmatch(r"\d+\.\d+\.\d+", d.pop("reckon_version"))
    assert set(d.pop("spend_by_model_usd")) <= {*BUILTIN, "other"}
    kinds = d.pop("loops_by_kind")
    assert set(kinds) == set(report.KINDS) and all(set(v) == {"count", "usd"} for v in kinds.values())
    assert all(isinstance(v, int | float) for v in d.values())


def test_it_never_opens_a_connection_or_writes_a_file(root, tmp_path, monkeypatch, capsys):
    write(root, "a", records(bash_retry_loop(), "a"))
    before = {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")}
    monkeypatch.setattr(socket, "socket", lambda *a, **k: pytest.fail("it opened a connection"))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("it started a program"))
    monkeypatch.setattr(webbrowser, "open", lambda *a, **k: pytest.fail("it opened a browser or mail"))
    assert main(["report", "--transcripts", str(root)]) == 0
    assert "Nothing was sent or saved" in capsys.readouterr().out
    assert {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")} == before


def test_sharing_is_optional_and_asks_you_to_read_first(root, capsys):
    root.mkdir(parents=True)
    main(["report", "--transcripts", str(root)])
    assert report.SHARE_WITH not in capsys.readouterr().out  # no sessions, nothing to share
    write(root, "a", records(clean_feature(), "a"))
    main(["report", "--transcripts", str(root)])
    out = capsys.readouterr().out
    assert "Optional" in out and "never sends" in out
    assert out.index("read all of what it prints first") < out.index(report.SHARE_WITH)
    main(["report", "--json", "--transcripts", str(root)])
    assert report.SHARE_WITH not in capsys.readouterr().out  # the JSON stays totals only


def test_no_history(root, tmp_path, capsys):
    assert main(["report", "--transcripts", str(tmp_path / "missing")]) == 1
    assert str(tmp_path) not in capsys.readouterr().err
    root.mkdir(parents=True)
    assert main(["report", "--transcripts", str(root)]) == 0
    assert "0 sessions" in capsys.readouterr().out


@pytest.mark.parametrize("days", ["0", "-3", "soon"])
def test_days_must_be_a_positive_number(days):
    with pytest.raises(SystemExit):
        main(["report", "--days", days])
