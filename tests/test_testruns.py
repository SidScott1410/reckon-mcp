"""Reading a check's failures, and judging a run against the one before the work."""
import pytest

from reckon_mcp.testruns import TestRun, delta, failure_excerpt


def run(output, argv=("pytest",), ok=False):
    return TestRun.read(list(argv), ok, output)


def pyt(*failed, passed=5):
    n = f"{len(failed)} failed, " if failed else ""
    return "\n".join([*(f"FAILED {f} - assert 1 == 2" for f in failed), f"{n}{passed} passed in 0.10s"])


@pytest.mark.parametrize("argv,output,ids", [
    (["pytest"], pyt("t/a.py::test_x", "t/a.py::C::test_y[a b-1]"), ["t/a.py::test_x", "t/a.py::C::test_y[a b-1]"]),
    (["pytest"], "ERROR t/a.py - ImportError: no\n!!!!! Interrupted: 1 error during collection !!!!!\n1 error in 0.1s",
     ["t/a.py"]),
    (["python", "manage.py", "test"], "FAIL: test_x (app.tests.C)\nDoc.\n---\nERROR: test_y (app.tests.C.test_y)\n"
     "Ran 9 tests in 0.1s\n\nFAILED (failures=1, errors=1, skipped=2)",
     ["test_x (app.tests.C)", "test_y (app.tests.C.test_y)"]),
    (["bin/test"], "____ sympy/a/tests/test_a.py:test_x ____\nAssertionError\n"
     " tests finished: 7 passed, 1 failed, in 1.20 seconds ", ["sympy/a/tests/test_a.py:test_x"]),
    (["go", "test"], "--- FAIL: TestA (0.00s)\n    --- FAIL: TestA/sub (0.00s)\nFAIL\n"
     "FAIL\tex.com/m/a\t0.1s\nok  \tex.com/m/b\t0.1s",
     ["ex.com/m/a.TestA/sub"]),
    (["cargo", "test", "--no-fail-fast"], "test m::tests::a ... FAILED\ntest m::tests::b ... ok\n"
     "test result: FAILED. 1 passed; 1 failed; 0 ignored", ["m::tests::a"]),
    (["jest"], "  ● cart › adds tax\n\n    expect(1)\n\nTests:       1 failed, 3 passed, 4 total", ["cart › adds tax"]),
    (["vitest"], " FAIL  src/a.test.ts > cart > adds tax\n\n      Tests  1 failed | 3 passed (4)",
     ["src/a.test.ts > cart > adds tax"]),
])
def test_failures_are_read_from_each_runner(argv, output, ids):
    assert [str(t) for t in run(output, argv).failed] == ids


@pytest.mark.parametrize("argv,output", [
    (["pytest"], "FAILED t/a.py::test_x - no\n2 failed, 1 passed in 0.1s"),  # one is missing from the list
    (["pytest", "-x"], pyt("t/a.py::test_x")),
    (["pytest"], "!!!!! stopping after 1 failures !!!!!\n" + pyt("t/a.py::test_x")),
    (["pytest"], "INTERNALERROR> boom\n" + pyt("t/a.py::test_x")),
    (["cargo", "test"], "test a ... FAILED\ntest result: FAILED. 0 passed; 1 failed; 0 ignored"),  # stops at one binary
    (["go", "test"], "FAIL\tex.com/m [build failed]\nFAIL"),
    (["go", "test"], "--- FAIL: TestA (0.00s)\npanic: boom\nFAIL\tex.com/m\t0.1s"),
    (["ruff", "check"], "a.py:1:1: F401 unused\nFound 1 error."),
    (["pytest"], ""),
])
def test_a_list_that_may_be_incomplete_is_not_used(argv, output):
    assert run(output, argv).failed is None


A, B, C = "t/a.py::test_a", "t/a.py::test_b", "t/a.py::test_c"


@pytest.mark.parametrize("before,after,text,verdict", [
    (pyt(A, B), pyt(B, passed=6), "Fix test_a", "passed_except_known"),
    (pyt(A, B), pyt(B, passed=6), "Fix the cart", "undecided"),  # nobody said that test_b isn't part of it
    (pyt(A, B), pyt(B, passed=6), "Fix test_a and test_b", "failed"),
    (pyt(A, B), pyt(B, C), "Fix test_a", "failed"),  # it broke another
    (pyt(A, B), pyt(A, B), "Fix test_a", "failed"),
    (pyt(A, B), pyt(B, passed=1), "Fix test_a", "failed"),  # fewer tests ran
    (pyt(A), pyt(passed=6), "Fix test_a", "passed"),
    (pyt(A), pyt(passed=1), "Fix test_a", "undecided"),
    (pyt(), pyt(A), "Fix it", "failed"),
    ("Segmentation fault", pyt(A), "Fix test_b", "failed"),
    (pyt(A, "t/test_a.py::test_a"), pyt("t/test_a.py::test_a", passed=6), "see t/test_a.py", "undecided"),
])
def test_only_what_changed_is_held_against_the_worker(before, after, text, verdict):
    d = delta(run(before, ok="failed" not in before and "passed" in before), run(after, ok="failed" not in after), text)
    assert d.verdict == verdict


def test_the_report_has_the_exact_delta_and_says_when_a_pass_proves_little():
    r = delta(run(pyt(A, B)), run(pyt(B, passed=6)), "Fix test_a").report()
    assert (r["baseline_failed"], r["post_worker_failed"], r["new_failures"]) == (2, 1, 0)
    assert (r["fixed"], r["failed_before_too"]) == ([A], [B])
    green = run(pyt(), ok=True)
    assert "nothing broke, not that the task is done" in delta(green, green, "x").report()["detail"]
    assert delta(None, run("", ok=True), "x").verdict == "passed" and delta(None, run(""), "x").verdict == "failed"


def test_the_excerpt_is_the_named_tests_own_failure():
    out = ("=== FAILURES ===\n____ test_a ____\n\n    def test_a():\n>       assert 1 == 2\nE       assert 1 == 2\n\n"
           "t/a.py:4: AssertionError\n____ C.test_b[1] ____\nE   boom\n=== short test summary info ===\n"
           + pyt(A, "t/a.py::C::test_b[1]"))
    a, b = run(out).failed
    assert "assert 1 == 2" in failure_excerpt(out, a) and "boom" not in failure_excerpt(out, a)
    assert failure_excerpt(out, b) == "E   boom"
