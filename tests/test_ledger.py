import json

import pytest

from reckon_mcp.ledger import (
    audit_file,
    bash_signature,
    format_receipt,
    latest_transcript,
    parse_records,
    parse_transcript,
)
from reckon_mcp.pricing import BUILTIN, lookup, normalize, usage_cost_usd
from reckon_mcp.synthetic import ALL, TURN_COST_USD, bash_retry_loop, clean_feature


def write(tmp_path, session):
    return session.write(tmp_path / "projects" / "p" / f"{session.session_id}.jsonl")


def test_turn_cost_matches_hand_arithmetic():
    usage = {"input_tokens": 10, "output_tokens": 800, "cache_read_input_tokens": 120_000,
             "cache_creation_input_tokens": 6_000,
             "cache_creation": {"ephemeral_5m_input_tokens": 6_000, "ephemeral_1h_input_tokens": 0}}
    assert usage_cost_usd("claude-opus-5-5", usage) == pytest.approx(0.07004)
    assert TURN_COST_USD == pytest.approx(0.07004)


def test_one_hour_cache_write_priced_at_2x():
    u = {"cache_creation_input_tokens": 1_000_000,
         "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 1_000_000}}
    assert usage_cost_usd("claude-sonnet-5-5", u) == pytest.approx(2.0 * 2.0)
    # no split recorded: whole write at the 5-minute rate (lower bound)
    assert usage_cost_usd("claude-sonnet-5-5", {"cache_creation_input_tokens": 1_000_000}) == pytest.approx(2.5)


def test_unknown_model_is_unpriced_not_guessed():
    assert lookup("some-model-nobody-sells") is None
    assert usage_cost_usd("some-model-nobody-sells", {"output_tokens": 100}) is None


def test_normalize_matches_feed_keys():
    assert normalize("anthropic/claude-sonnet-4.5") == "claude-sonnet-4-5"
    assert normalize("claude-opus-5-5") in BUILTIN


def test_message_id_merge_counts_usage_once(tmp_path):
    s = clean_feature()
    traj = parse_transcript(write(tmp_path, s))
    assert len(traj.turns) == len(s.payloads) + 1
    assert sum(t.cost_usd for t in traj.turns) == pytest.approx((len(s.payloads) + 1) * TURN_COST_USD)


def test_clean_session_has_no_waste(tmp_path):
    r = audit_file(write(tmp_path, clean_feature()))
    assert r.wasted_spend_usd == 0 and r.loops == [] and r.efficiency_ratio == 1.0
    labels = [c.label for c in r.calls]
    assert labels == ["ok", "clean_edit", "clean_write", "test_pass", "ok"]
    assert r.verified_useful_spend_usd == pytest.approx(3 * TURN_COST_USD)


def test_bash_retry_loop_detected(tmp_path):
    r = audit_file(write(tmp_path, bash_retry_loop()))
    assert [lp.kind for lp in r.loops] == ["bash_retry"]
    lp = r.loops[0]
    assert lp.call_indices == [1, 3, 5, 7, 9] and lp.trip_index == 5
    assert lp.signature == "python -m pytest"
    assert "Stop re-running" in lp.advice
    assert r.efficiency_ratio == pytest.approx(r.useful_spend_usd / r.total_spend_usd, abs=1e-4)


@pytest.mark.parametrize("name", list(ALL))
def test_useful_plus_waste_is_total(tmp_path, name):
    r = audit_file(write(tmp_path, ALL[name]()))
    assert r.useful_spend_usd + r.wasted_spend_usd == pytest.approx(r.total_spend_usd)


def test_dissimilar_failures_are_not_one_loop():
    recs = []
    for i, cmd in enumerate(["npm run build", "cargo fmt --check", "terraform plan"]):
        recs.append({"type": "assistant", "message": {"id": f"m{i}", "model": "claude-opus-5-5", "usage": {},
                     "content": [{"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {"command": cmd}}]}})
        recs.append({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "is_error": True, "content": f"Exit code 1\nerr {cmd}"}]}})
    from reckon_mcp.ledger import build_report
    assert build_report(parse_records(recs)).loops == []


def test_bash_signature_strips_cd_and_env():
    assert bash_signature("cd /a/b && FOO=1 pytest -q tests/x.py") == "pytest -q tests/x.py"
    assert bash_signature("python3 run.py --seed 42") == "python3 run.py --seed"


def test_window_filters_old_turns(tmp_path):
    s = bash_retry_loop()  # calls 20 s apart; whole session spans a few minutes
    r_all = audit_file(write(tmp_path, s))
    r_win = audit_file(write(tmp_path, s), window_minutes=1)
    assert r_win.turns < r_all.turns
    assert r_win.total_spend_usd < r_all.total_spend_usd


def test_bad_lines_are_skipped_and_counted(tmp_path):
    p = write(tmp_path, clean_feature())
    p.write_text(p.read_text() + "{not json\n" + json.dumps({"no_type": 1}) + "\n")
    r = audit_file(p)
    assert r.skipped_lines == 2
    assert r.total_spend_usd > 0


def test_cost_state_is_carried_for_reconciliation(tmp_path):
    p = write(tmp_path, clean_feature())
    p.write_text(p.read_text() + json.dumps({"type": "cost-state", "totalCostUSD": 0.5}) + "\n")
    assert audit_file(p).claude_code_reported_cost_usd == 0.5


def test_latest_transcript_honours_env(tmp_path):
    write(tmp_path, clean_feature())
    assert latest_transcript().name.startswith("11111111")


def test_receipt_format():
    assert format_receipt(2.0, 1.5, 0.5) == \
        "Reckon Summary: $2.00 total | $1.50 useful work (75% efficiency) | $0.50 loop waste"
    assert format_receipt(0, 0, 0).endswith("(100% efficiency) | $0.00 loop waste")


def test_ledger_counts_piped_test_failures_as_a_bash_retry_loop(tmp_path):
    from reckon_mcp.ledger import audit_file
    from reckon_mcp.synthetic import piped_test_loop
    path = piped_test_loop().write(tmp_path / "s.jsonl")
    r = audit_file(path)
    assert [c.is_error for c in r.calls] == [True, True, True]
    assert [lp.kind for lp in r.loops] == ["bash_retry"] and r.loops[0].trip_index == 2


def test_user_requested_repeats_are_not_waste(tmp_path):
    from reckon_mcp.ledger import audit_file
    from reckon_mcp.synthetic import requested_repeats
    r = audit_file(requested_repeats().write(tmp_path / "s.jsonl"))
    assert r.loops == [] and r.wasted_spend_usd == 0
    assert [c.label for c in r.calls] == ["requested_repeat"] * 3


def test_repeats_beyond_the_request_are_still_a_loop(tmp_path):
    from reckon_mcp.ledger import audit_file
    from reckon_mcp.synthetic import requested_then_thrash
    r = audit_file(requested_then_thrash().write(tmp_path / "s.jsonl"))
    assert [c.label for c in r.calls[:3]] == ["requested_repeat"] * 3
    assert [lp.kind for lp in r.loops] == ["bash_retry"]
    assert r.loops[0].call_indices == [3, 4, 5] and r.loops[0].trip_index == 5


def test_a_new_prompt_replaces_the_allowance(tmp_path):
    from reckon_mcp.ledger import audit_file
    from reckon_mcp.synthetic import REQUESTED_PROMPT, Session, _piped_fail
    s = Session("77777777-new-prompt").user(REQUESTED_PROMPT)
    _piped_fail(s)
    s.user("Forget that. Make the tests pass.")
    for _ in range(3):
        _piped_fail(s)
    r = audit_file(s.write(tmp_path / "s.jsonl"))
    assert r.calls[0].label == "requested_repeat"
    assert [lp.call_indices for lp in r.loops] == [[1, 2, 3]]


@pytest.mark.parametrize("prompt,count,commands", [
    ("run `pytest -q` 5 times", 5, ["pytest -q"]),
    ("Run the build twice please", 2, []),
    ("is test_login flaky? check it", 3, []),
    ("re-run it 3x", 3, []),
    ("Make the tests pass", None, None),
    ("run it once", None, None),
    ("fix the 2 failing tests", None, None),
])
def test_requested_repeats_parsing(prompt, count, commands):
    from reckon_mcp.ledger import requested_repeats
    a = requested_repeats(prompt)
    assert (a.count if a else None) == count
    if a:
        assert a.commands == commands


@pytest.mark.parametrize("rec,expected", [
    ({"type": "user", "message": {"content": "run it 3 times"}}, "run it 3 times"),
    ({"type": "user", "isMeta": True, "message": {"content": "meta"}}, None),
    ({"type": "user", "message": {"content": "<task-notification>x</task-notification>"}}, None),
    ({"type": "user", "message": {"content": [{"type": "tool_result", "content": "x"}]}}, None),
    ({"type": "user", "message": {"content": [{"type": "text", "text": "hi"}]}}, "hi"),
])
def test_user_prompt_text(rec, expected):
    from reckon_mcp.ledger import user_prompt_text
    assert user_prompt_text(rec) == expected
