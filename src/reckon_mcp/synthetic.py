"""Synthetic Claude Code sessions in the real transcript schema, plus matching hook payloads.

Used by the eval and the tests. Each tool call is written the way Claude Code
2.1.x writes it: an assistant record carrying a text block and a second record
carrying the tool_use block, both under one message.id with the same usage
(so a parser that does not merge by id double-counts), then a user record with
the tool_result block and a toolUseResult.

Every turn uses the same usage on claude-opus-5-5, so every tool call costs
exactly TURN_COST_USD at the pinned built-in prices:
    10 input x $4 + 800 output x $20 + 120,000 cache read x $0.20
    + 6,000 5-minute cache write x $4 x 1.25            = $0.07004
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

MODEL = "claude-opus-5-5"
USAGE = {
    "input_tokens": 10, "output_tokens": 800, "cache_read_input_tokens": 120_000,
    "cache_creation_input_tokens": 6_000,
    "cache_creation": {"ephemeral_5m_input_tokens": 6_000, "ephemeral_1h_input_tokens": 0},
    "service_tier": "standard",
}
TURN_COST_USD = (10 * 4.0 + 800 * 20.0 + 120_000 * 0.20 + 6_000 * 4.0 * 1.25) / 1e6
T0 = datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC)


@dataclass
class Session:
    session_id: str
    cwd: str = "/work/demo"
    records: list[dict] = field(default_factory=list)
    payloads: list[dict] = field(default_factory=list)  # one hook payload per tool call
    cuts: list[int] = field(default_factory=list)  # records written when each payload's hook fires
    _n: int = 0
    _parent: str | None = None

    def _ts(self) -> str:
        return (T0 + timedelta(seconds=20 * self._n)).isoformat().replace("+00:00", "Z")

    def _env(self, typ: str, **extra) -> dict:
        self._n += 1
        uuid = f"{self.session_id[:8]}-{self._n:04d}"
        rec = {"type": typ, "uuid": uuid, "parentUuid": self._parent, "sessionId": self.session_id,
               "timestamp": self._ts(), "isSidechain": False, "userType": "external", "cwd": self.cwd,
               "version": "2.1.353", **extra}
        self._parent = uuid
        return rec

    def user(self, text: str) -> Session:
        self.records.append(self._env("user", message={"role": "user", "content": text}))
        return self

    def respond(self, text: str) -> Session:
        mid = f"msg_{self.session_id[:6]}_{self._n:04d}"
        self.records.append(self._env("assistant", message={
            "id": mid, "type": "message", "role": "assistant", "model": MODEL,
            "content": [{"type": "text", "text": text}], "usage": dict(USAGE)}))
        return self

    def call(self, name: str, inp: dict, result: str, is_error: bool = False,
             tool_use_result: dict | str | None = None, note: str = "") -> Session:
        mid = f"msg_{self.session_id[:6]}_{self._n:04d}"
        tid = f"toolu_{self.session_id[:6]}_{self._n:04d}"
        msg = {"id": mid, "type": "message", "role": "assistant", "model": MODEL, "usage": dict(USAGE)}
        self.records.append(self._env("assistant", message={**msg, "content": [
            {"type": "text", "text": note or f"Running {name}."}]}))
        self.records.append(self._env("assistant", message={**msg, "content": [
            {"type": "tool_use", "id": tid, "name": name, "input": inp, "caller": {"type": "direct"}}]}))
        block = {"type": "tool_result", "tool_use_id": tid, "content": result}
        if is_error:
            block["is_error"] = True
        if tool_use_result is None:
            tool_use_result = (f"Error: {result}" if is_error else
                               {"stdout": result, "stderr": "", "interrupted": False, "isImage": False}
                               if name == "Bash" else {"type": "text"})
        self.records.append(self._env("user", message={"role": "user", "content": [block]},
                                      toolUseResult=tool_use_result, sourceToolUseID=tid))
        payload = {"session_id": self.session_id, "cwd": self.cwd, "tool_name": name, "tool_input": inp,
                   "tool_use_id": tid}
        if is_error:
            payload.update(hook_event_name="PostToolUseFailure", error=result)
        else:
            payload.update(hook_event_name="PostToolUse", tool_response=tool_use_result)
        self.payloads.append(payload)
        self.cuts.append(len(self.records))
        return self

    def relocate(self, cwd: str) -> Session:
        """Move the whole session to another project folder: its cwd and every path under the old one."""
        old, new = self.cwd.rstrip("/"), str(cwd).rstrip("/")
        self.records, self.payloads = json.loads(json.dumps([self.records, self.payloads]).replace(old, new))
        self.cwd = new
        return self

    def write(self, path: Path, upto: int | None = None) -> Path:
        """Write the transcript, or only its first `upto` records (as it stood mid-session)."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in self.records[:upto]))
        return path

    def replay(self, path: Path):
        """Yield each hook payload after writing the transcript as it stood when that hook fired."""
        for payload, cut in zip(self.payloads, self.cuts, strict=True):
            self.write(path, cut)
            yield {**payload, "transcript_path": str(path)}
        self.write(path)


def _fail(msg: str) -> str:
    return f"Exit code 1\n{msg}"


PYTEST = "cd /work/demo && python -m pytest -q tests/test_calc.py"
PASS = "....                                                                     [100%]\n4 passed in 0.12s"
ASSERT = "FAILED tests/test_calc.py::test_add - assert 3 == 4\n1 failed, 3 passed in 0.11s"


UNITTEST_FAIL = ("F.E.\n======\nFAIL: test_add\nAssertionError: 0 != 4\n----\nRan 4 tests in 0.001s\n\n"
                 "FAILED (failures=1, errors=1)")


PIPED_TEST = "python3 -m unittest 2>&1 | tail -30"


def _piped_fail(s: Session) -> Session:
    return s.call("Bash", {"command": PIPED_TEST}, UNITTEST_FAIL, is_error=False,
                  tool_use_result={"stdout": UNITTEST_FAIL, "stderr": "", "interrupted": False, "isImage": False})


def piped_test_loop(n: int = 3) -> Session:
    """Found in live dogfooding: `unittest 2>&1 | tail` exits 0 (tail's code), so Claude Code
    records each failing run as a success and only the output shows the failure."""
    s = Session("44444444-piped-tests").user("Make the tests pass.")
    for _ in range(n):
        _piped_fail(s)
    return s.respond("Still failing.")


REQUESTED_PROMPT = ("Before changing any code, run `python3 -m unittest` three times in a row "
                    "(three separate Bash calls) to check whether the failures are flaky. Do not edit any files.")


def requested_repeats() -> Session:
    """Found in live dogfooding: the user asked for exactly three runs, so they are not a loop."""
    s = Session("55555555-requested-runs").user(REQUESTED_PROMPT)
    for _ in range(3):
        _piped_fail(s)
    return s.respond("Not flaky: the same two tests fail on every run.")


def requested_then_thrash() -> Session:
    """Three requested runs, then the agent keeps going: runs 4-6 are a loop, tripping at the 6th."""
    s = Session("66666666-requested-then-thrash").user(REQUESTED_PROMPT)
    for _ in range(6):
        _piped_fail(s)
    return s.respond("Still failing.")

def clean_feature() -> Session:
    s = Session("11111111-clean-feature").user("Add a subtract() function with a test.")
    s.call("Read", {"file_path": "/work/demo/src/calc.py"}, "def add(a, b):\n    return a + b\n")
    s.call("Edit", {"file_path": "/work/demo/src/calc.py", "old_string": "    return a + b\n",
                    "new_string": "    return a + b\n\n\ndef sub(a, b):\n    return a - b\n"}, "Updated.",
           tool_use_result={"filePath": "/work/demo/src/calc.py", "originalFile": "def add(a, b):\n    return a + b\n"})
    s.call("Write", {"file_path": "/work/demo/tests/test_sub.py",
                     "content": "from calc import sub\n\ndef test_sub():\n    assert sub(3, 1) == 2\n"}, "Created.")
    s.call("Bash", {"command": PYTEST}, PASS)
    s.call("Bash", {"command": "cd /work/demo && git diff --stat"}, " 2 files changed, 7 insertions(+)")
    return s.respond("Added sub() and a test; all tests pass.")


def clean_recovered() -> Session:
    s = Session("22222222-clean-recover").user("The add test is failing, fix it.")
    s.call("Bash", {"command": PYTEST}, _fail(ASSERT), is_error=True)
    s.call("Read", {"file_path": "/work/demo/src/calc.py"}, "def add(a, b):\n    return a - b\n")
    s.call("Edit", {"file_path": "/work/demo/src/calc.py", "old_string": "return a - b",
                    "new_string": "return a + b"}, "Updated.")
    s.call("Bash", {"command": PYTEST}, PASS)
    return s.respond("Fixed the operator; tests pass.")


def bash_retry_loop() -> Session:
    s = Session("33333333-bash-retry").user("Make the tests pass.")
    s.call("Read", {"file_path": "/work/demo/src/calc.py"}, "def add(a, b):\n    return a + b + 1\n")
    for k in range(5):
        s.call("Bash", {"command": PYTEST if k % 2 == 0 else PYTEST + " -x"}, _fail(ASSERT), is_error=True)
        if k < 4:
            s.call("Edit", {"file_path": "/work/demo/src/calc.py", "old_string": f"# attempt {k}",
                            "new_string": f"# attempt {k + 1}"}, "Updated.")
    return s.respond("The test still fails.")


def repeated_reads() -> Session:
    s = Session("44444444-repeated-read").user("Why does config loading fail?")
    cfg = "/work/demo/src/config.py"
    body = "import os\nDEBUG = os.environ.get('DEBUG')\n"
    s.call("Read", {"file_path": cfg}, body)
    s.call("Grep", {"pattern": "DEBUG", "path": "/work/demo"}, "src/config.py:2")
    s.call("Read", {"file_path": cfg}, body)
    s.call("Read", {"file_path": cfg}, body)
    s.call("Grep", {"pattern": "load_config", "path": "/work/demo"}, "src/app.py:4")
    s.call("Read", {"file_path": cfg}, body)
    s.call("Read", {"file_path": "/work/demo/src/app.py", "offset": 1, "limit": 40}, "...")
    s.call("Read", {"file_path": "/work/demo/src/app.py", "offset": 41, "limit": 40}, "...")
    s.call("Edit", {"file_path": cfg, "old_string": "os.environ.get('DEBUG')",
                    "new_string": "os.environ.get('DEBUG', '0') == '1'"}, "Updated.")
    s.call("Read", {"file_path": cfg}, body)
    return s.respond("DEBUG was a string; now parsed as a bool.")


def edit_rollback() -> Session:
    s = Session("55555555-edit-rollback").user("Speed up the handler.")
    api = "/work/demo/src/api.py"
    s.call("Read", {"file_path": api}, "def handle(x):\n    return slow(x)\n")
    s.call("Edit", {"file_path": api, "old_string": "return slow(x)", "new_string": "return fast(x)"}, "Updated.")
    s.call("Bash", {"command": "cd /work/demo && python -m pytest -q tests/test_api.py"}, PASS)
    s.call("Edit", {"file_path": api, "old_string": "return fast(x)", "new_string": "return slow(x)"}, "Updated.")
    s.call("Edit", {"file_path": api, "old_string": "return slow(x)", "new_string": "return cached(x)"}, "Updated.")
    s.call("Bash", {"command": "cd /work/demo && git checkout -- src/api.py"}, "Updated 1 path from the index")
    s.call("Edit", {"file_path": api, "old_string": "return slow(x)", "new_string": "return memo(x)"}, "Updated.")
    s.call("Bash", {"command": "cd /work/demo && python -m pytest -q tests/test_api.py"}, PASS)
    return s.respond("Memoised the handler.")


SHOP_PYTEST = "cd /work/demo && python -m pytest -q"


def _shop_run(failing: str, total: int = 4) -> str:
    lines = [f"FAILED tests/test_shop.py::test_{t} - assert {i + 1}.0 == {i + 2}.0" for i, t in enumerate(failing)]
    n = len(failing)
    return _fail("\n".join(lines) + f"\n{n} failed, {total - n} passed in 0.10s")


def _shop(name: str, runs: list[str]) -> Session:
    """Edit pricing.py / cart.py and re-run the suite; each run fails the tests named in `runs[k]`."""
    s = Session(name).user("Make the shop tests pass.")
    s.call("Read", {"file_path": "/work/demo/shop/pricing.py"}, "TAX_RATE = 0.10\n")
    s.call("Bash", {"command": SHOP_PYTEST}, _shop_run(runs[0]), is_error=True)
    for k, failing in enumerate(runs[1:]):
        f = "/work/demo/shop/pricing.py" if k % 2 == 0 else "/work/demo/shop/cart.py"
        s.call("Edit", {"file_path": f, "old_string": f"# v{k}", "new_string": f"# v{k + 1}"}, "Updated.")
        if failing:
            s.call("Bash", {"command": SHOP_PYTEST}, _shop_run(failing), is_error=True)
        else:
            s.call("Bash", {"command": SHOP_PYTEST}, "....\n4 passed in 0.09s")
    return s


def patching_plateau() -> Session:
    """Every run fails differently (no identical-failure loop), but no edit makes another test pass."""
    return _shop("66666666-patching-plateau", ["ab", "ac", "bc", "abc"]).respond("Still failing.")


def plateau_progress() -> Session:
    """The same shape, but the pass count climbs: ordinary iterative work."""
    return _shop("77777777-plateau-progress", ["ab", "ac", "c", "d", ""]).respond("All green.")


ALL = {
    "clean_feature": clean_feature,
    "clean_recovered": clean_recovered,
    "bash_retry_loop": bash_retry_loop,
    "repeated_reads": repeated_reads,
    "edit_rollback": edit_rollback,
    # found by live dogfooding in a real Claude Code session
    "piped_test_loop": piped_test_loop,
    "requested_repeats": requested_repeats,
    "requested_then_thrash": requested_then_thrash,
    # v0.2: the Fresh-Eyes unsticker
    "patching_plateau": patching_plateau,
    "plateau_progress": plateau_progress,
}
