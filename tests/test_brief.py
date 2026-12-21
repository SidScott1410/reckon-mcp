"""The Fresh-Eyes brief, built from a real project on disk."""
import json
import py_compile
import subprocess
import time

from reckon_mcp.brief import assertion_lines, build_brief, failing_tests, find_test_source, stale_bytecode
from reckon_mcp.server import fresh_eyes
from reckon_mcp.synthetic import Session, _shop_run

PYTEST_OUT = """\
..F.
=================================== FAILURES ===================================
___________________________________ test_tax ___________________________________

    def test_tax():
>       assert with_tax(100) == 110
E       assert 105.0 == 110
E        +  where 105.0 = with_tax(100)

tests/test_shop.py:6: AssertionError
=========================== short test summary info ============================
FAILED tests/test_shop.py::test_tax - assert 105.0 == 110
1 failed, 3 passed in 0.02s
"""


def project(tmp_path, stale: bool = True):
    (tmp_path / "shop").mkdir(parents=True)
    (tmp_path / "tests").mkdir()
    pricing = tmp_path / "shop" / "pricing.py"
    pricing.write_text("TAX_RATE = 0.05\n\ndef with_tax(x):\n    return x * (1 + TAX_RATE)\n")
    (tmp_path / "shop" / "__init__.py").write_text("")
    (tmp_path / "tests" / "test_shop.py").write_text(
        "from shop.pricing import with_tax\n\n\nclass TestShop:\n    def test_total(self):\n        assert 1\n\n\n"
        "def test_tax():\n    assert with_tax(100) == 110\n")
    if stale:
        py_compile.compile(str(pricing), cfile=str(tmp_path / "shop" / "__pycache__" / "pricing.cpython-312.pyc"),
                           invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        time.sleep(0.01)
        pricing.write_text("TAX_RATE = 0.10\n\ndef with_tax(x):\n    return x * (1 + TAX_RATE)\n")
    return tmp_path


def test_failing_tests_from_pytest_and_unittest():
    assert failing_tests(PYTEST_OUT) == [("tests/test_shop.py", "test_tax")]
    assert failing_tests("___ TestShop.test_total ___\n") == [(None, "TestShop.test_total")]
    ut = "FAIL: test_add (tests.test_calc.TestCalc.test_add)\n----\nAssertionError: 3 != 4\n"
    assert failing_tests(ut) == [("tests/test_calc.py", "test_add")]
    assert failing_tests("FAILED t.py::test_x[1] - e\nFAILED t.py::test_x[2] - e\n") == [("t.py", "test_x")]


def test_assertion_lines():
    assert assertion_lines(PYTEST_OUT)[:2] == ["E       assert 105.0 == 110", "E        +  where 105.0 = with_tax(100)"]


def test_find_test_source_finds_functions_and_methods(tmp_path):
    root = project(tmp_path)
    rel, src = find_test_source(root, "tests/test_shop.py", "test_tax")
    assert rel == "tests/test_shop.py" and src == "def test_tax():\n    assert with_tax(100) == 110"
    rel, src = find_test_source(root, None, "TestShop.test_total")  # searched for
    assert "def test_total(self)" in src
    assert find_test_source(root, None, "test_missing") is None


def test_stale_bytecode_flags_only_unchecked_hash(tmp_path):
    root = project(tmp_path)
    (msg,) = stale_bytecode(root)
    assert "shop/__pycache__/pricing.cpython-312.pyc" in msg and "unchecked-hash" in msg
    assert "edited since" in msg
    clean = project(tmp_path / "clean", stale=False)
    subprocess.run(["python3", "-c", "import shop.pricing"], cwd=clean, check=True)  # an ordinary .pyc
    assert stale_bytecode(clean) == []


def test_plateau_brief(tmp_path):
    root = project(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    b = build_brief(root, PYTEST_OUT, files=[str(root / "shop" / "pricing.py")], passed=3, total=4, cycles=3)
    assert b["instruction"] == ("Stop patching `shop/pricing.py`. Your last 3 edits did not move the passing "
                                "tests (3/4). Here is the failing test assertion and the environment state, read "
                                "fresh from disk: diagnose the mismatch before editing again.")
    text = b["text"]
    assert text.startswith(b["instruction"])
    assert "Stale bytecode:" in text and "def test_tax():" in text
    assert "test_tax: assert 105.0 == 110 | +  where 105.0 = with_tax(100)" in text
    assert "`python3` -> " in text and "`pytest` -> " in text
    assert len(text) <= 4000
    json.dumps(b)  # serialisable for MCP


def test_retry_brief_and_no_git(tmp_path):
    b = build_brief(project(tmp_path, stale=False), PYTEST_OUT, command="python -m pytest -q", repeats=3)
    assert b["text"].startswith("Stop retrying `python -m pytest -q`: it failed the same way 3 times.")
    assert "(nothing, or not a git repo)" in b["text"] and "Stale bytecode" not in b["text"]


def test_brief_never_raises_on_odd_input(tmp_path):
    for out in ("", "FAILED nowhere.py::ghost - x", "\x00\x01 binary"):
        assert build_brief(tmp_path / "missing", out)["text"]


def test_mcp_tool_reads_the_latest_transcript(tmp_path):
    root = project(tmp_path / "repo")
    s = Session("99999999-fresh").user("Fix it.")
    s.cwd = str(root)
    s.records.clear()
    s.user("Fix it.")
    s.call("Bash", {"command": "python -m pytest -q"}, f"Exit code 1\n{PYTEST_OUT}", is_error=True)
    path = s.write(tmp_path / "projects" / "repo" / "s.jsonl")
    b = fresh_eyes(transcript_path=str(path))
    assert b["project_dir"] == str(root.resolve())
    assert b["failing_tests"][0]["test"] == "test_tax" and b["stale_bytecode"]
    assert b["last_failure_command"] == "python -m pytest -q"
    assert b["text"].startswith("Fresh-eyes brief")


def test_mcp_tool_reports_a_plateau(tmp_path):
    s = Session("aaaaaaaa-fresh", cwd="/w").user("Fix it.")
    s.call("Bash", {"command": "pytest -q"}, _shop_run("ab"), is_error=True)
    for k, f in enumerate(["ac", "bc", "abc"]):
        s.call("Edit", {"file_path": "/w/shop/pricing.py", "old_string": f"#{k}", "new_string": "x"}, "Updated.")
        s.call("Bash", {"command": "pytest -q"}, _shop_run(f), is_error=True)
    b = fresh_eyes(project_dir=str(tmp_path), transcript_path=str(s.write(tmp_path / "s.jsonl")))
    assert b["instruction"].startswith("Stop patching `/w/shop/pricing.py`. Your last 3 edits")


def test_failing_tests_with_classes_and_spaced_params():
    out = "FAILED tests/test_x.py::TestB::test_c[a b] - assert 1\nFAILED tests/test_x.py::TestB::test_c[c] - x\n"
    assert failing_tests(out) == [("tests/test_x.py", "TestB::test_c")]


def test_find_test_source_honours_the_class(tmp_path):
    (tmp_path / "test_x.py").write_text("class TestA:\n    def test_c(self):\n        assert 'a'\n\n\n"
                                        "class TestB:\n    def test_c(self):\n        assert 'b'\n")
    assert "'b'" in find_test_source(tmp_path, "test_x.py", "TestB::test_c")[1]
    assert "'a'" in find_test_source(tmp_path, "test_x.py", "TestA.test_c")[1]


def test_broken_symlink_does_not_break_the_brief(tmp_path):
    root = project(tmp_path)
    (root / "shop" / "ghost.py").symlink_to(root / "nowhere.py")
    pyc = root / "shop" / "__pycache__" / "ghost.cpython-312.pyc"
    py_compile.compile(str(root / "shop" / "pricing.py"), cfile=str(pyc),
                       invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
    assert build_brief(root, PYTEST_OUT)["text"]


def test_venv_on_path_through_a_symlinked_tmp(tmp_path, monkeypatch):
    import venv
    root = project(tmp_path)
    venv.create(root / ".venv", symlinks=True, with_pip=False)
    monkeypatch.setenv("PATH", f"{root / '.venv' / 'bin'}:/usr/bin:/bin")
    assert "it is the `python` on PATH" in build_brief(root, PYTEST_OUT)["text"]


def test_mcp_tool_skips_a_failing_grep(tmp_path):
    s = Session("bbbbbbbb-fresh").user("Fix it.")
    s.call("Bash", {"command": "python -m pytest -q"}, f"Exit code 1\n{PYTEST_OUT}", is_error=True)
    s.call("Bash", {"command": "grep -rn nothing ."}, "Exit code 1", is_error=True)
    b = fresh_eyes(project_dir=str(project(tmp_path / "r")), transcript_path=str(s.write(tmp_path / "s.jsonl")))
    assert b["last_failure_command"] == "python -m pytest -q" and b["failing_tests"]


SPEC_OUT = """\
FF.
=================================== FAILURES ===================================
_____________________ test_order_total[case0] _____________________
>       assert order_total(case["lines"]) == case["total"]
E       assert 10.85 == 10.25
E        +  where 10.85 = order_total([('food', 3.35, 3)])
_____________________ test_order_total[case1] _____________________
E       assert 54.0 == 51.3
E        +  where 54.0 = order_total([('book', 25.0, 2)])
_____________________ test_order_total[case2] _____________________
E       assert 102.6 == 97.2
=========================== short test summary info ============================
FAILED tests/test_orders.py::test_order_total[case0] - assert 10.85 == 10.25
FAILED tests/test_orders.py::test_order_total[case1] - assert 54.0 == 51.3
FAILED tests/test_orders.py::test_order_total[case2] - assert 102.6 == 97.2
3 failed, 1 passed in 0.02s
"""


def spec_project(tmp_path):
    (tmp_path / "tests").mkdir(parents=True)
    (tmp_path / "tests" / "cases.json").write_text('[{"id": 1}, {"id": 2}, {"id": 3}, {"id": 4}]')
    (tmp_path / "tests" / "test_orders.py").write_text(
        "import json\nfrom pathlib import Path\n\nCASES = json.loads((Path(__file__).parent / 'cases.json')"
        ".read_text())\n\n\ndef test_order_total(case):\n    assert order_total(case) == case\n")
    return tmp_path


def test_failing_cases_side_by_side():
    from reckon_mcp.brief import failing_cases
    cases = failing_cases(SPEC_OUT)
    assert cases == ["test_order_total[case0]: assert 10.85 == 10.25 | "
                     "+  where 10.85 = order_total([('food', 3.35, 3)])",
                     "test_order_total[case1]: assert 54.0 == 51.3 | +  where 54.0 = order_total([('book', 25.0, 2)])",
                     "test_order_total[case2]: assert 102.6 == 97.2"]
    assert failing_cases(SPEC_OUT, limit=1)[-1] == "... and 2 more"


def test_data_driven_brief_names_the_data_and_asks_for_one_rule(tmp_path):
    root = spec_project(tmp_path)
    b = build_brief(root, SPEC_OUT, files=[str(root / "shop" / "orders.py")], passed=1, total=4, cycles=3)
    assert b["data_files"] == ["`tests/cases.json`, 4 entries: the failing test reads it, so its expected "
                               "values come from there"]
    assert "work out the one rule that explains every expected value" in b["instruction"]
    assert b["text"].count("def test_order_total") == 1  # one source, not one per parametrized case
    assert "Failing cases (got vs expected):" in b["text"]
