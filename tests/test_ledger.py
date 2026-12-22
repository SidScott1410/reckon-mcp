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


def _image_read(s, path, png_b64):
    return s.call("Read", {"file_path": path}, "[image]",
                  tool_use_result={"type": "image", "file": {"base64": png_b64, "type": "image/png"}})


def test_rereading_a_file_that_changed_is_not_a_repeated_read(tmp_path):
    """Found sweeping real sessions: a screenshot re-rendered between reads was flagged as a loop."""
    from reckon_mcp.ledger import audit_file
    from reckon_mcp.synthetic import Session
    s = Session("88888888-rerender").user("Fix the mobile layout and check the screenshot.")
    shot = "/work/shots/fixture-390.png"
    for i, b64 in enumerate(["iVBORaaa", "iVBORbbb", "iVBORccc"]):
        _image_read(s, shot, b64)
        s.call("Edit", {"file_path": "/work/app.css", "old_string": f"w{i}", "new_string": f"w{i + 1}"}, "Updated.")
    r = audit_file(s.write(tmp_path / "s.jsonl"))
    assert r.loops == [] and r.wasted_spend_usd == 0


def test_bash_that_names_the_file_resets_the_read_run(tmp_path):
    """No content to compare (plain-text results only): a command that names the file may have rewritten it."""
    from reckon_mcp.ledger import audit_file
    from reckon_mcp.synthetic import Session
    s = Session("99999999-regen").user("Regenerate the report and check it.")
    for _ in range(3):
        s.call("Read", {"file_path": "/work/out/report.txt"}, "same text")
        s.call("Bash", {"command": "python make_report.py > out/report.txt"}, "")
    r = audit_file(s.write(tmp_path / "s.jsonl"))
    assert r.loops == []


def test_identical_image_reread_is_still_a_loop(tmp_path):
    from reckon_mcp.ledger import audit_file
    from reckon_mcp.synthetic import Session
    s = Session("aaaaaaaa-same-image").user("What does the screenshot show?")
    for _ in range(3):
        _image_read(s, "/work/shots/a.png", "iVBORsame")
    r = audit_file(s.write(tmp_path / "s.jsonl"))
    assert [lp.kind for lp in r.loops] == ["repeated_read"] and r.loops[0].call_indices == [1, 2]


def test_different_inline_scripts_are_different_commands():
    from reckon_mcp.ledger import command_key
    a = "cd ~/x && python3 - <<'EOF'\nprint(1)\nEOF"
    b = "cd ~/x && python3 - <<'EOF'\nprint(2)\nEOF"
    assert command_key(a) != command_key(b)
    assert command_key("cd /a && pytest -q tests/x.py") == command_key("pytest -q tests/x.py")


@pytest.mark.parametrize("out,sig", [
    ("....F\nFAILED tests/t.py::test_a - assert 1 == 2\nFAILED tests/t.py::test_b - x\n2 failed in 1s",
     "tests: test_a test_b"),
    ("F.E.\nFAIL: test_add (test_calc.CalcTest.test_add)\nERROR: test_div (test_calc.CalcTest.test_div)",
     "tests: test_add (test_calc.CalcTest.test_add) test_div (test_calc.CalcTest.test_div)"),
    ("Traceback (most recent call last):\n  File x\nKeyError: 'a'\nShell cwd was reset to /x", "KeyError: 'a'"),
    ("Exit code 1\n", ""),
])
def test_error_signature(out, sig):
    from reckon_mcp.ledger import error_signature
    assert error_signature(out) == sig


def test_ledger_agrees_progress_is_not_a_loop(tmp_path):
    from reckon_mcp.ledger import audit_file
    from reckon_mcp.synthetic import Session
    s = Session("14141414-ledger-progress").user("Fix the failing tests.")
    for name in ("test_a", "test_b", "test_c"):
        s.call("Bash", {"command": "pytest -q"}, f"FAILED tests/t.py::{name} - assert 1 == 2", is_error=True)
    assert audit_file(s.write(tmp_path / "s.jsonl")).loops == []


def test_ledger_sees_the_loop_through_diagnostic_commands(tmp_path):
    from reckon_mcp.ledger import audit_file
    from reckon_mcp.synthetic import Session
    s = Session("17171717-ledger-thrash").user("Run pytest and fix calculator.py.")
    for _ in range(3):
        s.call("Bash", {"command": "pytest -q"}, "FAILED test_calculator.py::test_add - assert 0 == 4", is_error=True)
        s.call("Bash", {"command": "cat calculator.py"}, "def add(a, b): ...", is_error=False)
    r = audit_file(s.write(tmp_path / "s.jsonl"))
    assert [lp.call_indices for lp in r.loops] == [[0, 2, 4]]


def test_small_sessions_get_a_third_decimal_so_waste_is_not_hidden():
    from reckon_mcp.ledger import format_receipt
    assert format_receipt(0.0126, 0.0108, 0.0018) == \
        "Reckon Summary: $0.013 total | $0.011 useful work (86% efficiency) | $0.002 loop waste"
    assert format_receipt(0.0, 0.0, 0.0).startswith("Reckon Summary: $0.00 total")


@pytest.mark.parametrize("out", ["(eval):1: command not found: python",
                                 "/usr/bin/python3: No module named pytest"])
def test_a_test_run_that_never_started_is_not_a_pass(out):
    from reckon_mcp.ledger import masked_test_failure
    assert masked_test_failure("python -m pytest -q 2>&1 | tail -60", out)
    assert not masked_test_failure("cat notes.txt", out)


def test_loop_is_named_after_the_test_run_not_a_bundled_cat(tmp_path):
    from reckon_mcp.ledger import audit_file
    from reckon_mcp.synthetic import Session
    s = Session("18181818-loop-name").user("Run pytest and fix calculator.py.")
    fail = "FAILED tests/t.py::test_add - assert 0 == 4\n1 failed in 0.01s"
    s.call("Bash", {"command": "cat tests/t.py; python3 -m pytest -q 2>&1 | tail"}, fail)
    s.call("Bash", {"command": "python3 -m pytest -q 2>&1 | tail -5; git status"}, fail)
    s.call("Bash", {"command": "cat calculator.py; python3 -m pytest -q"}, fail, is_error=True)
    (lp,) = audit_file(s.write(tmp_path / "s.jsonl")).loops
    assert lp.signature == "python3 -m pytest"


def test_refused_commands_neither_extend_nor_break_a_loop(tmp_path):
    """From a live Fable run: approval refusals between identical failing runs hid the loop."""
    from reckon_mcp.ledger import audit_file
    from reckon_mcp.synthetic import Session
    s = Session("19191919-refused").user("Run pytest and fix calculator.py without changing the test.")
    fail = "FAILED tests/t.py::test_add - assert 0 == 4\n2 failed, 2 passed in 0.01s"
    refused = "This Bash command contains multiple operations. The following part requires approval: rm x"
    s.call("Bash", {"command": "python3 -m pytest -q 2>&1 | tail"}, fail)
    s.call("Bash", {"command": "cat > calculator.py <<'EOF'\nx\nEOF"}, refused, is_error=True)
    s.call("Bash", {"command": "python3 -m pytest -q 2>&1 | tail -5"}, fail)
    s.call("Bash", {"command": "rm __pycache__/c.pyc && python3 -m pytest -q"}, refused, is_error=True)
    s.call("Bash", {"command": "ls -la __pycache__"}, "c.pyc", is_error=False)
    s.call("Bash", {"command": "python3 -m pytest -q 2>&1 | head -40"}, fail)
    r = audit_file(s.write(tmp_path / "s.jsonl"))
    assert [lp.call_indices for lp in r.loops] == [[0, 2, 5]]
    assert r.wasted_spend_usd > 0


def test_an_unrelated_success_does_not_resolve_a_failing_test_run(tmp_path):
    from reckon_mcp.ledger import audit_file
    from reckon_mcp.synthetic import Session
    s = Session("20202020-unresolved").user("Fix it.")
    s.call("Bash", {"command": "pytest -q"}, "FAILED t.py::test_a - x", is_error=True)
    s.call("Bash", {"command": "ls"}, "t.py", is_error=False)
    assert audit_file(s.write(tmp_path / "s.jsonl")).calls[0].label == "unresolved_error"


@pytest.mark.parametrize("out", [
    # pytest -q | head -20: the summary at the end is cut off, the FAILURES header is not
    "..F.F                                                                    [100%]\n"
    "=================================== FAILURES ===================================\n"
    "___________________________________ test_add ___________________________________\n"
    "    def test_add():\n>       assert add(2, 2) == 4\nE       assert 0 == 4\n",
    # python -m unittest 2>&1 | head
    "F.E.\n======================================================================\n"
    "FAIL: test_add (test_calculator.CalculatorTest.test_add)\n",
])
def test_a_failing_run_cut_short_by_head_is_still_a_failure(out):
    """From a live recording: `pytest -q | head -20` hid the summary and counted as a pass,
    which ended a real loop streak early."""
    from reckon_mcp.ledger import masked_test_failure
    assert masked_test_failure("python3 -m pytest -q 2>&1 | head -20", out)


def test_passing_output_is_not_a_failure():
    from reckon_mcp.ledger import masked_test_failure
    assert not masked_test_failure("pytest -q", "....                                    [100%]\n4 passed in 0.01s")
    assert not masked_test_failure("python -m unittest", "....\n---\nRan 4 tests in 0.000s\n\nOK")


def test_a_cut_off_run_is_the_same_failure_as_the_full_one():
    from reckon_mcp.ledger import error_signature, same_failure
    full = error_signature("FAILED tests/t.py::test_add - assert 0 == 4\nFAILED tests/t.py::test_div - Z\n2 failed")
    cut = error_signature("..F.F  [100%]\n=== FAILURES ===\n____ test_add ____\nE   assert 0 == 4\n")
    assert (full, cut) == ("tests: test_add test_div", "tests~: test_add")
    assert same_failure(("Bash", "pytest", full), ("Bash", "python3 -m pytest", cut))
    other = error_signature("=== FAILURES ===\n____ test_mean ____\n")
    assert not same_failure(("Bash", "pytest", full), ("Bash", "pytest", other))


def test_narrowed_reruns_and_collect_only_do_not_hide_a_loop(tmp_path):
    """From the A/B test: the costliest control run re-ran one failing test (`::test_add`), ran
    `pytest --co` and a probe test elsewhere, and reckon saw no loop."""
    from reckon_mcp.ledger import audit_file
    from reckon_mcp.synthetic import Session
    s = Session("23232323-narrowed").user("Run pytest and fix calculator.py without changing the test.")
    both = "FAILED tests/t.py::test_add - assert 0 == 4\nFAILED tests/t.py::test_div - Z\n2 failed, 2 passed in 0.01s"
    one = "FAILED tests/t.py::test_add - assert 0 == 4\n1 failed in 0.01s"
    s.call("Bash", {"command": "python3 -m pytest -q 2>&1 | tail -5"}, both)
    s.call("Bash", {"command": "python3 -m pytest -q -s tests/t.py::test_add"}, one, is_error=True)
    s.call("Bash", {"command": "python3 -m pytest --co -q"}, "4 tests collected", is_error=False)
    s.call("Bash", {"command": "python3 -m pytest -q --rootdir=/elsewhere /elsewhere/test_probe.py"}, "1 passed",
           is_error=False)
    s.call("Bash", {"command": "python3 -m pytest -q"}, both, is_error=True)
    (lp,) = audit_file(s.write(tmp_path / "s.jsonl")).loops
    assert lp.call_indices == [0, 1, 4]


def test_a_real_passing_run_still_resolves_and_full_run_subsets_are_progress(tmp_path):
    from reckon_mcp.ledger import audit_file
    from reckon_mcp.synthetic import Session
    s = Session("24242424-progress").user("Fix the tests.")
    both = "FAILED tests/t.py::test_add - x\nFAILED tests/t.py::test_div - y\n2 failed in 0.01s"
    s.call("Bash", {"command": "pytest -q"}, both, is_error=True)
    s.call("Bash", {"command": "pytest -q"}, "FAILED tests/t.py::test_div - y\n1 failed", is_error=True)  # fixed one
    s.call("Bash", {"command": "pytest -q"}, "FAILED tests/t.py::test_div - y\n1 failed", is_error=True)
    s.call("Bash", {"command": "pytest -q tests/t.py::test_div"}, "1 passed in 0.01s", is_error=False)
    s.call("Bash", {"command": "pytest -q"}, "FAILED tests/t.py::test_div - y\n1 failed", is_error=True)
    assert audit_file(s.write(tmp_path / "s.jsonl")).loops == []


def test_an_inline_script_loop_is_named_by_its_command_not_its_code(tmp_path):
    from reckon_mcp.synthetic import Session
    s = Session("inl-0000").user("Check it.")
    code = "python3 -c 'import pytest; p = project(tmp_path); (tmp_path / \"a\").write_text(\"x\")'"
    for _ in range(3):
        s.call("Bash", {"command": code}, "Exit code 1\nNameError: name 'project' is not defined", is_error=True)
    rep = audit_file(s.write(tmp_path / "s.jsonl"))
    sigs = [lp.signature for lp in rep.loops]
    assert sigs and all(sig.startswith("python3 -c") for sig in sigs), sigs


def test_signature_drops_redirections():
    from reckon_mcp.ledger import bash_signature
    assert bash_signature("pytest -q 2>&1 | tail") == "pytest -q"
    assert bash_signature("cd x && FOO=1 pytest -q > out.log") == "pytest -q out.log"
