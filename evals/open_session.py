"""The open-session test (evals/open_session_protocol.md, with its addenda).

    python evals/open_session.py rows ROWS.json                               free: downloads the SWE-bench rows
    python evals/open_session.py validate ROWS.json MIRRORS VALID.json        free: reference fixes only, no model
    python evals/open_session.py lock                                         free: writes the runner's lock
    python evals/open_session.py check ROWS.json                              free: is everything still as locked?
    python evals/open_session.py run ROWS.json MIRRORS VALID.json OUT.jsonl --paid    13 sessions, at most $35
    python evals/open_session.py status OUT.jsonl                             faults and total spend, no results
    python evals/open_session.py report OUT.jsonl                             only once every session is in
    python evals/open_session.py publish OUT.jsonl FOLDER                     sanitized transcripts and numbers

One session is one Claude Code process that is given five tasks in turn, with /clear between them. Its folder never
changes, so each task's checkout is moved into that folder before the task and out of it afterwards. Every model call,
the workers' included, goes through `reckon-proxy gateway`, whose state database holds the $35 cap and is the meter:
a task costs what the database gained while it ran. `run` carries on where it stopped. A session that was cut off is
run again from its first task, and what it had cost stays on the meter. `--stop-after N` pauses after N sessions.
OUT.jsonl holds counts and outcomes. Transcripts, diffs and checkouts stay beside it, on this machine.
"""

from __future__ import annotations

import fcntl
import getpass
import json
import os
import queue
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import delegation_probe as dp  # noqa: E402
import stretcher_ab as ab  # noqa: E402
import swe_gate as gate  # noqa: E402

import reckon_mcp  # noqa: E402
from reckon_mcp import stretcher  # noqa: E402
from reckon_mcp.ledger import parse_transcript  # noqa: E402
from reckon_mcp.pricing import usage_cost_usd  # noqa: E402

PROTOCOL = ab.REPO / "evals/open_session_protocol.md"
TASKS = ab.REG / "2026-12-23_open_session_tasks.json"
FIRST_LOCK = ab.REG / "2026-12-23_open_session_lock.json"  # v0.7.0, the tasks, the models, the versions
LOCK = ab.REG / "2026-12-24_open_session_runner_lock.json"  # this file and what it uses (addendum 3)
LOCKED = ["evals/open_session.py", "evals/delegation_probe.py", "evals/stretcher_ab.py", "evals/swe_gate.py",
          "evals/plateau_miner.py", "evals/open_session_pool.py", str(TASKS.relative_to(ab.REPO)),
          str(FIRST_LOCK.relative_to(ab.REPO))]
ARMS = ("control", "treatment")
BUDGET = 35.0
LIMITS = stretcher.Limits(100, 3.0, 3600)  # for one task: turns, dollars of Opus, seconds
SETTLE_S, INTERRUPT_S, TRIES = 60, 60, 2
ROOT = gate.ROOT / "open"
AUTH = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR")
# Settings of the shell that starts the test must not reach it: they could change a prompt, a limit or a tool.
STRIPPED = ("CLAUDE", "ANTHROPIC", "RECKON", "OTEL", "ENABLE_", "DISABLE_", "MAX_", "MCP_", "BASH_", "PYTHON")
UPSTREAM: list[str] = []  # the tests put a local fake API here


class BudgetStop(RuntimeError):
    """The gateway refused a call because the $35 is used up."""


# ---- environments and grading (addendum 3) -----------------------------------------------------------

# The benchmark's environments, where this machine or this harness needed more (addendum 3). matplotlib's pins are
# SWE-bench's own (v4.1.0, constants/python.py). Current Apple compilers reject some old C code: these flags bring back
# what they used to accept, and change no source file.
MATPLOTLIB_PINS = ("contourpy==1.1.0 cycler==0.11.0 fonttools==4.42.1 kiwisolver==1.4.5 numpy==1.25.2 packaging==23.1 "
                   "pillow==10.0.0 pyparsing==3.0.9 python-dateutil==2.8.2 six==1.16.0 setuptools==68.1.2 "
                   "setuptools-scm==7.1.0 typing-extensions==4.7.1 certifi wheel pybind11 pytest==7.4.0 "
                   "pandas psutil pytz tornado").split()
MATPLOTLIB_OLD = ["numpy<1.24", "setuptools<60", "wheel", "pytest<7", "pillow<10", "certifi", "pyparsing<3",
                  "setuptools-scm<8", "cycler", "kiwisolver", "python-dateutil", "pandas<2", "pytz"]
SKLEARN_PINS = ["numpy==1.23.5", "scipy==1.9.3", "cython==0.29.33", "setuptools==59.8.0", "wheel", "pytest==7.4.0",
                "pandas<2.0.0", "matplotlib<3.9.0", "joblib", "threadpoolctl"]
OLD_C = "-Wno-error=incompatible-function-pointer-types -Wno-error=implicit-function-declaration"
NOT_NEEDED = ("pylibmc", "pywatchman", "python-memcached", "selenium", "geoip2")  # services and browsers
_python_for, _install, _statuses = gate.python_for, gate.install, gate.statuses


def release(task: dict) -> tuple[int, ...]:
    return tuple(int(x) for x in task["version"].lstrip("v").split(".")[:2])


def python_for(task: dict) -> str:
    if gate.kind(task) != "matplotlib":
        return _python_for(task)
    return "3.11" if release(task) >= (3, 5) else "3.8"


def install(task: dict, box: Path) -> None:
    k, python = gate.kind(task), str(box / ".venv/bin/python")
    pip = ["uv", "pip", "install", "-q", "-p", python, "--exclude-newer", gate.CUTOFF]
    if k == "matplotlib":
        # its bundled FreeType leaves out a type on Macs, and its reference images come from x86, where the compiler
        # doesn't fuse a multiplication and an addition into one rounding
        header = box / ".git/byte.h"
        header.write_text("typedef unsigned char Byte;\n")
        env = {**os.environ, "CFLAGS": f"-include {header} -ffp-contract=off", "MPLLOCALFREETYPE": "1"}
        if python_for(task) == "3.11":
            gate.run([*pip, *MATPLOTLIB_PINS], box)
            gate.run([*pip, "--no-build-isolation", "-e", "."], box, env=env)
        else:
            gate.run([*pip, *MATPLOTLIB_OLD], box)
            gate.run([python, "setup.py", "develop", "--no-deps"], box, env=env)
    elif k == "astropy" and release(task) < (5, 2):
        # its bundled zlib redefines fdopen on Macs
        (box / ".git/build-constraints.txt").write_text("setuptools==68.0.0\n")
        env = {**os.environ, "CFLAGS": f"{OLD_C} -Dfdopen=fdopen",
               "UV_BUILD_CONSTRAINT": str(box / ".git/build-constraints.txt")}
        gate.run([*pip, *gate.ASTROPY_PINS], box)
        if (box / "pyproject.toml").exists():
            gate.run([*pip, "-e", ".[test]"], box, env=env)
        else:  # it names what it needs to build only in setup.py
            gate.run([*pip, "cython==0.29.30", "jinja2", "wheel"], box)
            gate.run([*pip, "--no-build-isolation", "-e", ".[test]"], box, env=env)
    elif k == "scikit-learn" and release(task) < (0, 21):
        gate.run([*pip, *SKLEARN_PINS], box)
        gate.run([python, "setup.py", "develop"], box, env={**os.environ, "SKLEARN_NO_OPENMP": "1",
                                                            "SKLEARN_BUILD_PARALLEL": "4", "CFLAGS": OLD_C})
    else:
        _install(task, box)
        if k == "django" and (listed := box / "tests/requirements/py3.txt").is_file():
            # Django's own list for its tests. Without these, some tests are skipped.
            names = [x for line in listed.read_text().splitlines() if (x := line.split("#")[0].strip())]
            gate.run([*pip, *(x for x in names if not x.lower().startswith(NOT_NEEDED))], box)


DJANGO_TEST = re.compile(r"(\w+) \(([\w.]+\.[\w.]+)\)(?= \.\.\. |$)")
DJANGO_STATUS = re.compile(r" \.\.\. (ok|FAIL|ERROR|skipped|expected failure|unexpected success)")
DJANGO_FAILED = re.compile(r"^(?:FAIL|ERROR): (\w+) \(([\w.]+)\)", re.M)


def django_name(name: str, where: str) -> str:
    return f"{name} ({where.removesuffix('.' + name)})"


def read_django(text: str) -> dict[str, set[str]]:
    """{test, or its docstring: every status it got}. swe_gate.py's reader takes the first status on a test's line. A
    test that fails in a subTest prints none, so the next test's lands on its line, and a failure was read as `ok`.
    Here a status belongs to the last test named before it, and a test under a FAIL or ERROR heading has failed."""
    out: dict[str, set[str]] = {}
    said: dict[str, set[str]] = {}  # docstring: tests
    now = None
    for line in text.split("\n" + "=" * 70)[0].splitlines():
        named = [django_name(*m.groups()) for m in DJANGO_TEST.finditer(line)]
        for now in named:
            out.setdefault(now, set())
        if (got := DJANGO_STATUS.findall(line)) and now:
            out[now].add(got[-1])
            if not named:
                said.setdefault(line.split(" ... ")[0].strip(), set()).add(now)
            now = None
    for m in DJANGO_FAILED.finditer(text):
        out.setdefault(django_name(*m.groups()), set()).add("FAIL")
    return {**out, **{doc: set().union(*(out[t] for t in tests)) for doc, tests in said.items()}}


def statuses(task: dict, box: Path, want: list[str] | None = None) -> dict[str, bool]:
    """Pass or fail for each listed test. A skipped test hasn't passed."""
    if gate.kind(task) != "django":
        return _statuses(task, box, want)
    want = gate.ids(task, "FAIL_TO_PASS") + gate.ids(task, "PASS_TO_PASS") if want is None else want
    env = {**os.environ, "PATH": f"{box / '.venv/bin'}:{os.environ['PATH']}", "PYTHONDONTWRITEBYTECODE": "1"}
    labels = sorted({lab.rsplit(".", 2)[0] for t in want if (lab := gate.django_label(t))}) or \
        [f[len("tests/"):-len(".py")].replace("/", ".") for f in gate.test_files(task) if f.endswith(".py")]
    got = read_django(gate.run_tests(["python", "tests/runtests.py", "--verbosity", "2", "--parallel", "1", *labels],
                                     box, env))

    def passed(test: str) -> bool:
        m = re.match(r"(\w+) \(([\w.]+)\)", test)
        found = got.get(django_name(*m.groups()) if m else test, set())
        return bool(found) and found <= {"ok", "expected failure"}

    return {t: passed(t) for t in want}


gate.python_for, gate.install, gate.statuses = python_for, install, statuses
gate.HOW.setdefault("matplotlib", gate.HOW["scikit-learn"])


# ---- tasks ------------------------------------------------------------------------------------------


def spec() -> dict:
    return json.loads(TASKS.read_text())


def every_id() -> list[str]:
    s = spec()
    return sorted([*(i for x in s["sessions"] for i in x["tasks"]), *s["reserve"], *s["fallback"],
                   *(b["id"] for b in s["boundary"])])


def load(path: Path) -> dict[str, dict]:
    have = {t["instance_id"]: t for t in json.loads(path.read_text())}
    if missing := set(every_id()) - set(have):
        raise SystemExit(f"{path} lacks {sorted(missing)}")
    return {i: have[i] for i in every_id()}


def check_task(task: dict, mirrors: Path) -> dict:
    """Addendum 1, A5: the named tests fail before the reference fix and pass after it, the others pass both times."""
    box = ROOT / "validate" / task["instance_id"]
    try:
        gate.build(task, box, mirrors)
        before = gate.statuses(task, box)
        gate.run([*gate.GIT, "apply", "-"], box, stdin=task["patch"])
        after = gate.statuses(task, box)
        f2p, p2p = gate.ids(task, "FAIL_TO_PASS"), gate.ids(task, "PASS_TO_PASS")
        ok = bool(f2p) and not any(before[t] for t in f2p) and all(before[t] for t in p2p) and all(after.values())
        return {"builds": True, "ok": ok, "named_failing_before": sum(not before[t] for t in f2p), "named": len(f2p),
                "others_passing_before": sum(before[t] for t in p2p), "others": len(p2p),
                "passing_after": sum(after.values())}
    except Exception as exc:  # noqa: BLE001
        return {"builds": False, "ok": False, "error": str(exc)[-300:].replace(str(Path.home()), "~")}
    finally:
        shutil.rmtree(box, ignore_errors=True)


def pick(done: dict[str, dict]) -> tuple[list[dict], list[str]]:
    """(the sessions, with each task that failed its check replaced by the next reserve; what must still be checked)"""
    s = spec()
    spare = iter([*s["reserve"], *s["fallback"]])
    todo = [i for x in s["sessions"] for i in x["tasks"] if i not in done]
    todo += [b["id"] for b in s["boundary"] if b["id"] not in done]
    out = []
    for x in s["sessions"]:
        ids = []
        for i in x["tasks"]:
            while i in done and not done[i]["ok"]:
                i = next(spare, None)
                if i is None:
                    raise SystemExit("the reserves have run out")
                if i not in done:
                    todo.append(i)
            ids.append(i)
        out.append({**x, "tasks": ids})
    if broken := [b["id"] for b in s["boundary"] if b["id"] in done and not done[b["id"]]["builds"]]:
        raise SystemExit(f"boundary tasks that can't be built: {broken}. They have no reserve: a dated addendum has to "
                         "say what happens.")
    return out, todo


def validate(tasks: dict[str, dict], mirrors: Path, cache: Path) -> list[dict]:
    done = json.loads(cache.read_text()) if cache.exists() else {}
    while (picked := pick(done))[1]:
        with ThreadPoolExecutor(ab.WORKERS) as pool:
            for i, r in zip(picked[1], pool.map(lambda i: check_task(tasks[i], mirrors), picked[1]), strict=True):
                done[i] = r
                cache.write_text(json.dumps(done, indent=1) + "\n")
                print(i, json.dumps(r), flush=True)
    return picked[0]


def schedule(sessions: list[dict]) -> list[tuple[str, str, list[str]]]:
    """(session, arm, tasks): both arms of a block one after the other, the boundary tasks last."""
    jobs = []
    for x in sessions:
        first = x["first_arm"]
        jobs += [(str(x["session"]), arm, x["tasks"]) for arm in (first, ARMS[first == ARMS[0]])]
    return [*jobs, ("boundary", "treatment", [b["id"] for b in spec()["boundary"]])]


# ---- lock -------------------------------------------------------------------------------------------


def proxy() -> str:
    exe = os.environ.get("RECKON_PROXY_BIN") or shutil.which("reckon-proxy")
    if not exe:
        raise SystemExit("reckon-proxy isn't on PATH. It holds the $35 cap, so nothing runs without it. "
                         "RECKON_PROXY_BIN can name it.")
    return exe


def proxy_source() -> dict:
    """The version, and one hash over its source files in name order."""
    python = Path(proxy()).read_text(errors="replace").splitlines()[0].removeprefix("#!").strip()
    code = ("import hashlib, pathlib, reckon_proxy as r; h = hashlib.sha256(); "
            "[h.update(p.name.encode() + b'\\0' + p.read_bytes()) for p in "
            "sorted(pathlib.Path(r.__file__).parent.glob('*.py'))]; print(r.__version__, h.hexdigest())")
    v, h = subprocess.run([python, "-c", code], capture_output=True, text=True, check=True).stdout.split()
    return {"version": v, "source": h}


def make_lock() -> dict:
    return {"files": {f: ab.sha(ab.REPO / f) for f in LOCKED}, "reckon_proxy": proxy_source(),
            "limits_per_task": vars(LIMITS), "budget_usd": BUDGET}


def check_lock(tasks: dict[str, dict]) -> None:
    if not Path(reckon_mcp.__file__).is_relative_to(ab.REPO):
        raise SystemExit(f"this Python runs reckon_mcp from {reckon_mcp.__file__}, not from {ab.REPO}")
    first, lock = json.loads(FIRST_LOCK.read_text()), json.loads(LOCK.read_text())
    now = json.loads(json.dumps(make_lock()))
    wrong = [f for f, h in first["files"].items() if not (ab.REPO / f).is_file() or ab.sha(ab.REPO / f) != h]
    wrong += [f for f in sorted({*lock["files"], *now["files"]}) if lock["files"].get(f) != now["files"].get(f)]
    wrong += [f"{k}: {now[k]}, locked at {lock.get(k)}" for k in now if k != "files" and lock.get(k) != now[k]]
    extra = {str(p.relative_to(ab.REPO)) for p in (ab.REPO / "src/reckon_mcp").rglob("*.py")} - set(first["files"])
    wrong += sorted(extra)
    here = {"claude_code": ab.claude_version(), "mcp": version("mcp"), "models": ab.MODEL, "budget_usd": BUDGET,
            "tasks": ab.sha(TASKS), "task_rows": ab.rows_sha(tasks, list(tasks))}
    wrong += [f"{k}: {v}, locked at {first[k]}" for k, v in here.items() if first[k] != v]
    needed = {"Ghostscript": shutil.which("gs"), "libpng": Path("/opt/homebrew/include/png.h").exists()}
    wrong += [f"{what} isn't installed, and matplotlib's tasks need it" for what, there in needed.items() if not there]
    if wrong:
        raise SystemExit(f"not what was locked: {wrong}. A change needs a dated addendum and a new lock.")


# ---- the gateway: cap and meter ---------------------------------------------------------------------


def clean_env(**more: str) -> dict[str, str]:
    kept = {k: v for k, v in os.environ.items() if not k.startswith(STRIPPED) or k in AUTH}
    return {**kept, **more}


class Gateway:
    """`reckon-proxy gateway`. It only counts and refuses: no loop warnings and no routing, which would change what the
    model sees. `--reserve-output` holds the longest reply a call allows, so not even the last one can pass the cap."""

    def __init__(self, db: Path, budget: float) -> None:
        self.db, self.log = db, db.with_suffix(".log")
        with self.log.open("a") as log:
            start = log.tell()
            self.proc = subprocess.Popen(
                [proxy(), "gateway", "--port", "0", "--budget-usd", f"{budget:.2f}", "--state-db", str(db),
                 "--max-repeats", "0", "--reserve-output", *UPSTREAM],
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=clean_env(), start_new_session=True)
        end = time.monotonic() + 15
        while not (m := re.search(r"listening on (http://\S+)", self.log.read_text()[start:])):
            if self.proc.poll() is not None or time.monotonic() > end:
                self.close()
                raise SystemExit(f"reckon-proxy didn't start: {self.log.read_text()[start:][-400:]}")
            time.sleep(0.05)
        self.url = m[1]

    def read(self) -> dict:
        p = subprocess.run([proxy(), "status", "--state-db", str(self.db), "--json"], capture_output=True, text=True)
        if p.returncode or self.proc.poll() is not None:
            raise ab.HarnessError(f"the gateway stopped: {p.stderr[-300:]}")
        return json.loads(p.stdout)

    def settled(self) -> dict:
        """The meter, once no call is open. Two equal readings, since a call can start just after another ends."""
        end, last = time.monotonic() + SETTLE_S, None
        while True:
            now = self.read()
            if now["reserved_usd"] == 0 and last == now["last_event"]:
                return now
            if time.monotonic() > end:
                raise ab.HarnessError("a model call was still open a minute after the task ended")
            last = now["last_event"] if now["reserved_usd"] == 0 else None
            time.sleep(0.2)

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGINT)
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()


# ---- checkouts --------------------------------------------------------------------------------------


def work() -> Path:
    """The one folder every session works in. Environments hold absolute paths, so they are built here too."""
    return ROOT / "work"


def move_all(a: Path, b: Path) -> None:
    """What the folder holds, not the folder: the running process keeps its working directory."""
    b.mkdir(parents=True, exist_ok=True)
    for p in list(a.iterdir()):
        p.rename(b / p.name)


def prepare(task: dict, mirrors: Path) -> str:
    """Build the task's checkout once for both arms. Returns the commit it starts from."""
    ready = ROOT / "ready" / task["instance_id"]
    if (ready / "head").is_file():
        return (ready / "head").read_text()
    shutil.rmtree(ready, ignore_errors=True)
    try:
        head = gate.build(task, work(), mirrors)
        move_all(work(), ready / "tree")
    except Exception as exc:  # noqa: BLE001
        raise ab.HarnessError(f"building {task['instance_id']}: {exc}") from exc
    (ready / "head").write_text(head)
    return head


def put_in(iid: str) -> None:
    """A fresh copy, by clone where the file system can."""
    if any(work().iterdir()):
        raise ab.HarnessError("the work folder isn't empty")
    how = ["-ca"] if sys.platform == "darwin" else ["-a", "--reflink=auto"]
    gate.run(["cp", *how, f"{ROOT / 'ready' / iid / 'tree'}/.", str(work())])


# ---- one session ------------------------------------------------------------------------------------


@contextmanager
def transcripts(folder: Path):
    """Claude Code writes this session's transcripts into `folder`, and the MCP server looks nowhere else. The server
    takes the newest transcript it finds for the current session, so without this, any other Claude Code open on this
    machine could be mistaken for it."""
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    name = re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(work()))
    link = home / name
    if link.is_symlink():  # a runner that was killed
        link.unlink()
    if link.exists():
        raise SystemExit(f"{link} exists and isn't this test's. Move it away first.")
    (folder / name).mkdir(parents=True)
    home.mkdir(parents=True, exist_ok=True)
    link.symlink_to(folder / name)
    before = os.environ.get("CLAUDE_TRANSCRIPT_DIR")
    os.environ["CLAUDE_TRANSCRIPT_DIR"] = str(folder)
    try:
        yield
    finally:
        link.unlink(missing_ok=True)
        os.environ.pop("CLAUDE_TRANSCRIPT_DIR")
        if before is not None:
            os.environ["CLAUDE_TRANSCRIPT_DIR"] = before


class Claude:
    """One Claude Code process that takes prompts on stdin until it is closed."""

    def __init__(self, arm: str, url: str, folder: Path, state: Path) -> None:
        exe = os.environ.get("RECKON_CLAUDE_BIN") or shutil.which("claude")
        tmp = gate.TMP / "run" / folder.parent.name
        tmp.mkdir(parents=True, exist_ok=True)
        # Without background tasks, a task is over when its result arrives.
        env = clean_env(**{**ab.box_env(work()), "TMPDIR": str(tmp)}, ANTHROPIC_BASE_URL=url,
                        CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", CLAUDE_CODE_DISABLE_BACKGROUND_TASKS="1",
                        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
        extra, also = [], []
        if arm == "treatment":
            also = [dp.TOOL]
            server = {"RECKON_STATE_DIR": str(state), "RECKON_PRICES": "builtin", "ANTHROPIC_BASE_URL": url,
                      "CLAUDE_TRANSCRIPT_DIR": str(folder), "CLAUDE_PROJECT_DIR": str(work().resolve()),
                      **{k: os.environ[k] for k in ("RECKON_CLAUDE_BIN",) if k in os.environ}}
            extra = ["--mcp-config", json.dumps({"mcpServers": {"reckon": {
                "command": str(Path(sys.executable).with_name("reckon-mcp")), "env": server}}})]
        self.err = (folder / "stderr.txt").open("w+")
        self.proc = subprocess.Popen(
            [exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
             "--model", ab.OPUS, "--max-turns", str(LIMITS.turns), "--max-budget-usd", f"{LIMITS.usd:g}",
             "--permission-prompts", "none", "--setting-sources", "", "--strict-mcp-config", *extra,
             "--allowedTools", *dp.allowed(work()), *also, "--disallowedTools", *gate.DENIED],
            cwd=work(), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err, text=True,
            errors="replace", start_new_session=True)
        self.tmp, self.events = tmp, queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict):
                self.events.put(ev)
        self.events.put(None)

    def _send(self, x: dict) -> None:
        try:
            self.proc.stdin.write(json.dumps(x) + "\n")
            self.proc.stdin.flush()
        except OSError as exc:
            raise ab.HarnessError(f"Claude Code is gone: {self._stderr()}", from_claude=True) from exc

    def _stderr(self) -> str:
        self.err.flush()
        return Path(self.err.name).read_text(errors="replace")[-400:]

    def say(self, text: str, wall_s: float) -> tuple[dict, list[dict], bool]:
        """(the result, every event before it, whether it had to be interrupted)"""
        self._send({"type": "user", "message": {"role": "user", "content": text}})
        end, late, seen = time.monotonic() + wall_s, False, []
        while True:
            if ab.STOP.is_set():
                raise ab.Interrupted
            try:
                ev = self.events.get(timeout=0.25)
            except queue.Empty:
                if time.monotonic() > end:
                    if late:
                        raise ab.HarnessError("Claude Code didn't answer an interrupt") from None
                    late, end = True, time.monotonic() + INTERRUPT_S
                    self._send({"type": "control_request", "request_id": uuid.uuid4().hex,
                                "request": {"subtype": "interrupt"}})
                continue
            if ev is None:
                raise ab.HarnessError(f"Claude Code ended early: {self._stderr()}", from_claude=True)
            if ev.get("type") == "result":
                return ev, seen, late
            seen.append(ev)

    def clear(self) -> None:
        got, seen, _ = self.say("/clear", 60)
        if got.get("num_turns") or not any(e.get("type") == "conversation_reset" for e in seen):
            raise ab.HarnessError("/clear didn't start an empty conversation")

    def close(self, wait: bool = True) -> None:
        try:
            self.proc.stdin.close()
            if wait:
                self.proc.wait(30)
        except (OSError, subprocess.TimeoutExpired):
            pass
        if self.proc.poll() is None:
            stretcher._stop(self.proc)
        stretcher._end_group(self.proc)
        self.err.close()
        shutil.rmtree(self.tmp, ignore_errors=True)


def why_stopped(result: dict, late: bool) -> str:
    """"" or the cap that ended the task. Anything else that isn't a success is no outcome of the model's."""
    if late:
        return "time_cap"
    if cap := stretcher._CAPS.get(str(result.get("subtype"))):
        return cap[0]
    if result.get("is_error") or result.get("subtype") != "success":
        text = str(result.get("result") or "") or "; ".join(map(str, result.get("errors") or []))
        raise ab.HarnessError(text[:400] or "Claude Code failed without saying why", from_claude=True)
    return ""


def delegations(state: Path) -> list[dict]:
    if not (state / "state.sqlite3").is_file():
        return []
    con = sqlite3.connect(state / "state.sqlite3")
    try:
        got = con.execute("SELECT worker_session_id, parent_session_id, status, reason, model, worker_usd "
                          "FROM stretches ORDER BY started_at").fetchall()
    finally:
        con.close()
    return [dict(zip(("sid", "parent", "status", "reason", "model", "usd"), r, strict=True)) for r in got]


def split(sid: str, first_task: bool, workers: list[dict], total: float) -> dict:
    """Where one task's dollars went. `total` is the meter's; the parts are priced from the transcripts, and `other_usd`
    is what they don't account for (side calls, subagents). start-up is the first reply's input, as in the replays."""
    tr = parse_transcript(stretcher.transcripts_of(sid)[0])
    cost = [t.cost_usd or 0.0 for t in tr.turns]
    first = tr.turns[0]
    load = usage_cost_usd(first.model, {**first.usage, "output_tokens": 0}) or 0.0
    at = next((k for k, c in enumerate(tr.calls) if c.name == dp.TOOL), None)
    turn = next(k for k, t in enumerate(tr.turns) if tr.calls[at].id in t.tool_ids) if at is not None else None
    startup = load if first_task else 0.0
    before = sum(cost if turn is None else cost[:turn + 1]) - startup
    parts = {"startup_usd": startup, "handover_usd": before if turn is not None else 0.0,
             "worker_usd": sum(w["usd"] for w in workers),
             "review_usd": sum(cost[turn + 1:]) if turn is not None else 0.0,
             "own_work_usd": before if turn is None else 0.0}
    usage = {k: int(first.usage.get(k) or 0) for k in
             ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")}
    return {**{k: round(v, 6) for k, v in parts.items()}, "other_usd": round(total - sum(parts.values()), 6),
            "load_usd": round(load, 6), "load_tokens": usage}


def behaviour(sid: str, workers: list[dict]) -> dict:
    """What Opus did with the tool, and which tests it ran once a worker's fix had passed the check."""
    tr = parse_transcript(stretcher.transcripts_of(sid)[0])
    came_back, before = dp.answers(sid)
    after = None
    if any(w["status"] == "solved" for w in workers):
        # an answer that can't be read back still counts: then everything after the last call is what followed
        mine = next((i for i, g in came_back if g["status"] == "solved"), came_back[-1][0] if came_back else None)
        ids = [c.id for c in tr.calls]
        after = dp.test_runs(tr.calls[ids.index(mine) + 1:] if mine else tr.calls)
    return {"calls": [g["status"] for _, g in came_back], "tools_before_first_call": before,
            "delegated": bool(workers), "tests": dp.test_runs(tr.calls), "after_solved": after,
            "workers": [{**{k: w[k] for k in ("status", "reason", "model", "usd")},
                         "had_the_request": had_the_request(w["sid"])} for w in workers]}


def had_the_request(sid: str) -> bool:
    """The server reads the user's request from the transcript on disk. If Claude Code hadn't written it yet, the worker
    went without, and nothing else would show it."""
    return any("# The user's request it comes from" in p.text for f in stretcher.transcripts_of(sid)[:1]
               for p in parse_transcript(f).prompts)


def tokens(paths: list[Path]) -> dict[str, dict[str, int]]:
    out: dict[str, Counter] = {}
    for p in paths:
        for t in parse_transcript(p).turns:
            c = out.setdefault(t.model or "?", Counter())
            for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
                c[k] += int(t.usage.get(k) or 0)
    return {m: dict(c) for m, c in out.items()}


def run_session(arm: str, ids: list[str], tasks: dict[str, dict], meter: Gateway, folder: Path) -> dict:
    """All of one session's tasks. Nothing is graded here: the checkouts are moved to folder/trees for that."""
    state = folder / "state"
    state.mkdir(parents=True)
    shutil.rmtree(work(), ignore_errors=True)
    work().mkdir(parents=True)
    start = mark = meter.settled()
    out: list[dict] = []
    known: set[str] = set()
    t0, claude = time.monotonic(), None
    with transcripts(folder / "transcripts"):
        try:
            put_in(ids[0])
            claude = Claude(arm, meter.url, folder / "transcripts", state)
            for n, iid in enumerate(ids):
                if n:
                    put_in(iid)
                    claude.clear()
                began = time.monotonic()
                got, _, late = claude.say(gate.prompt(tasks[iid]), LIMITS.wall_s)
                wall, now = round(time.monotonic() - began, 1), meter.settled()
                if now["events"].get("budget_block", 0) > mark["events"].get("budget_block", 0):
                    raise BudgetStop(f"the ${BUDGET:.2f} is used up")
                stop, sid = why_stopped(got, late), str(got["session_id"])
                if any(r["sid"] == sid for r in out) or not stretcher.transcripts_of(sid):
                    raise ab.HarnessError("this task's transcript can't be told apart")
                workers = [w for w in delegations(state) if w["sid"] not in known]
                known |= {w["sid"] for w in workers}
                if any(w["parent"] != sid for w in workers):
                    raise ab.HarnessError("a delegation was booked to another conversation")
                for w in workers:  # one that was cut off has no cost on record
                    w["usd"] = w["usd"] or sum(t.cost_usd or 0.0 for p in stretcher.transcripts_of(w["sid"])
                                               for t in parse_transcript(p).turns)
                total = now["spent_usd"] - mark["spent_usd"]
                paths = [p for s in (sid, *(w["sid"] for w in workers)) for p in stretcher.transcripts_of(s)]
                out.append({"sid": sid, "paths": [str(p) for p in paths], "row": {
                    "instance_id": iid, "position": n + 1, "model": ab.OPUS, "stop": stop, "wall_s": wall,
                    "turns": int(got.get("num_turns") or 0), "total_usd": round(total, 6),
                    **split(sid, n == 0, workers, total), "claude_code_usd": round(float(got["total_cost_usd"]), 6),
                    **behaviour(sid, workers), "tokens": tokens(paths)}})
                mark = now
                move_all(work(), folder / "trees" / iid)
            claude.close()
            claude, end = None, meter.settled()
            tail = round(end["spent_usd"] - mark["spent_usd"], 6)  # anything it did on its way out is the last task's
            out[-1]["row"]["total_usd"] = round(out[-1]["row"]["total_usd"] + tail, 6)
            out[-1]["row"]["other_usd"] = round(out[-1]["row"]["other_usd"] + tail, 6)
        finally:
            if claude:
                claude.close(wait=False)
    return {"tasks": out, "total_usd": round(end["spent_usd"] - start["spent_usd"], 6),
            "wall_s": round(time.monotonic() - t0, 1)}


def grade(task: dict, tree: Path, head: str, diff: Path) -> dict:
    """In the work folder, where its environment was built."""
    shutil.rmtree(work(), ignore_errors=True)
    move_all(tree, work())
    try:
        return gate.grade(task, work(), head, diff)
    finally:
        move_all(work(), tree)


# ---- run --------------------------------------------------------------------------------------------


class Log:
    """OUT.jsonl, one writer at a time, on disk before anything else happens."""

    def __init__(self, out: Path) -> None:
        out.parent.mkdir(parents=True, exist_ok=True)
        self.out, self.owner = out, out.with_suffix(".lock").open("w")
        try:
            fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit(f"another runner is already writing to {out}") from None

    def save(self, row: dict, private: bool = False) -> None:
        path = self.out.with_suffix(".private.jsonl") if private else self.out
        cut = path.exists() and path.stat().st_size and not path.read_bytes().endswith(b"\n")
        with path.open("a") as f:
            f.write(("\n" if cut else "") + json.dumps(row) + "\n")
            f.flush()
            os.fsync(f.fileno())


def grade_all(log: Log, tasks: dict[str, dict]) -> None:
    """Every finished task that has no grade yet. A failed grading costs nothing and is tried again by the next run."""
    rows = ab.read_rows(log.out)
    have = {(r["run"], r["instance_id"]) for r in rows if r["kind"] == "grade"}
    for r in rows:
        if r["kind"] != "task" or (r["run"], r["instance_id"]) in have or ab.STOP.is_set():
            continue
        iid, folder = r["instance_id"], log.out.parent / "sessions" / r["run"]
        g = grade(tasks[iid], folder / "trees" / iid, r["head"], folder / "diffs" / f"{iid}.diff")
        log.save({"kind": "grade", "run": r["run"], "instance_id": iid, **g})
        shutil.rmtree(folder / "trees" / iid, ignore_errors=True)


def run_all(tasks: dict[str, dict], jobs: list[tuple[str, str, list[str]]], mirrors: Path, out: Path,
            stop_after: int | None = None, guard=lambda: None, budget: float = BUDGET) -> None:
    log = Log(out)
    rows = ab.read_rows(out)
    ended = {r["run"] for r in rows if r["kind"] in ("session", "failed")}
    cut = [r for r in rows if r["kind"] == "started" and r["run"] not in ended]
    if any(r.get("why") == "budget" for r in rows):
        raise SystemExit("the money has run out, so this test is over and incomplete")
    done = {(r["session"], r["arm"]) for r in rows if r["kind"] == "session"}
    faults = Counter((r["session"], r["arm"]) for r in rows if r.get("why") == "harness_failure")
    grade_all(log, tasks)
    meter = Gateway(out.with_suffix(".state.db"), budget)
    try:
        for r in cut:  # the last runner died here. It was the only spender, so all that came after its start is its own
            cost = round(meter.settled()["spent_usd"] - r["meter_usd"], 6)
            log.save({"kind": "failed", "run": r["run"], "session": r["session"], "arm": r["arm"], "why": "cut_off",
                      "cost_usd": cost})
        for session, arm, ids in [j for j in jobs if (j[0], j[1]) not in done][:stop_after]:
            while (session, arm) not in done:
                if faults[session, arm] >= TRIES:
                    raise SystemExit(f"session {session} {arm} failed {TRIES} times. OUT.private.jsonl says why.")
                guard()
                heads = {i: prepare(tasks[i], mirrors) for i in ids}
                if ab.STOP.is_set():
                    raise SystemExit("PAUSED: stopped by hand. The same command carries on.")
                base = {"run": uuid.uuid4().hex, "session": session, "arm": arm}
                folder, before = out.parent / "sessions" / base["run"], meter.settled()["spent_usd"]
                log.save({"kind": "started", **base, "at": time.time(), "meter_usd": before})
                try:
                    got = run_session(arm, ids, tasks, meter, folder)
                except Exception as exc:  # noqa: BLE001
                    why = ("interrupted" if ab.STOP.is_set() else "budget" if isinstance(exc, BudgetStop) else
                           "account" if getattr(exc, "from_claude", False) and ab.ACCOUNT.search(str(exc)) else
                           "harness_failure")
                    cost = round(meter.settled()["spent_usd"] - before, 6)
                    log.save({"kind": "failed", **base, "why": why, "cost_usd": cost})
                    log.save({**base, "error": f"{type(exc).__name__}: {exc}"[:600]}, private=True)
                    shutil.rmtree(folder / "trees", ignore_errors=True)
                    if why != "harness_failure":
                        raise SystemExit(f"PAUSED: {why}. The same command carries on, unless the money ran out."
                                         ) from exc
                    faults[session, arm] += 1
                    print(f"harness failure {faults[session, arm]}: session {session} {arm}", flush=True)
                    continue
                for t in got["tasks"]:
                    log.save({"kind": "task", **base, **t["row"], "head": heads[t["row"]["instance_id"]]})
                    log.save({**base, "instance_id": t["row"]["instance_id"], "transcripts": t["paths"]}, private=True)
                log.save({"kind": "session", **base, "tasks": ids, "total_usd": got["total_usd"],
                          "wall_s": got["wall_s"]})
                done.add((session, arm))
                grade_all(log, tasks)
                print(f"done: session {session} {arm}. Spent so far: ${meter.read()['spent_usd']:.2f}", flush=True)
            if session == "boundary" or all((session, a) in done for a in ARMS):
                for i in ids:
                    shutil.rmtree(ROOT / "ready" / i, ignore_errors=True)
    finally:
        meter.close()


def status(rows: list[dict]) -> dict:
    """What can be looked at while the test is going. Nothing by arm, no pass counts."""
    kinds = Counter(r["kind"] for r in rows)
    spent = sum(r["total_usd"] for r in rows if r["kind"] == "session")
    lost = sum(r.get("cost_usd", 0.0) for r in rows if r["kind"] == "failed")
    return {"sessions_done": kinds["session"], "of": 13, "tasks_done": kinds["task"], "graded": kinds["grade"],
            "total_usd": round(spent + lost, 2), "of_which_lost_usd": round(lost, 2), "budget_usd": BUDGET,
            "faults": dict(Counter(r["why"] for r in rows if r["kind"] == "failed"))}


# ---- report -----------------------------------------------------------------------------------------


def wilcoxon(pairs: list[tuple[float, float]]) -> float:
    """Exact two-sided p of the paired signed-rank test. Ties share their mean rank; pairs without a difference go."""
    d = sorted((a - b for a, b in pairs if a != b), key=abs)
    if not d:
        return 1.0
    ranks: list[int] = []  # doubled, so that a mean rank is a whole number
    k = 0
    while k < len(d):
        j = k
        while j < len(d) and abs(abs(d[j]) - abs(d[k])) < 1e-12:
            j += 1
        ranks += [k + 1 + j] * (j - k)
        k = j
    ways = Counter({0: 1})
    for r in ranks:
        ways += Counter({s + r: n for s, n in ways.items()})
    w = sum(r for r, x in zip(ranks, d, strict=True) if x > 0)
    low, high = (sum(n for s, n in ways.items() if keep(s)) for keep in (lambda s: s <= w, lambda s: s >= w))
    return min(1.0, 2 * min(low, high) / 2 ** len(d))


def level(value: float, first: float, second: float, lower_is_better: bool = False) -> str:
    if lower_is_better:
        value, first, second = -value, -first, -second
    return "pass" if value >= first else "secondary" if value >= second else "fail"


def report(rows: list[dict]) -> dict:
    """The protocol's five criteria, and beside them the numbers that decide nothing."""
    sessions = {(r["session"], r["arm"]): r for r in rows if r["kind"] == "session"}
    grades = {(r["run"], r["instance_id"]): r for r in rows if r["kind"] == "grade"}
    want = [*((str(n), a) for n in range(1, 7) for a in ARMS), ("boundary", "treatment")]
    runs = {r["run"] for r in sessions.values()}
    ran = [r for r in rows if r["kind"] == "task" and r["run"] in runs]
    missing = [w for w in want if w not in sessions]
    if missing or any((r["run"], r["instance_id"]) not in grades for r in ran):
        raise SystemExit(f"INCOMPLETE: {len(sessions)} of {len(want)} sessions are in. No results until all of them "
                         "are in and graded.")
    by: dict[str, dict[str, dict]] = {a: {} for a in ARMS}
    boundary = {r["instance_id"]: r for r in ran if r["session"] == "boundary"}
    for r in ran:
        if r["session"] == "boundary":
            continue
        s = [x for x in ran if x["run"] == r["run"]]
        startup = sum(x["startup_usd"] for x in s)
        by[r["arm"]][r["instance_id"]] = {**r, "green": grades[r["run"], r["instance_id"]]["green"],
                                          "even_usd": r["total_usd"] - r["startup_usd"] + startup / len(s)}
    c, t = by["control"], by["treatment"]
    if set(c) != set(t) or len(c) != 30 or len(boundary) != 6:
        raise SystemExit("the two arms don't hold the same 30 tasks")
    cost = {a: sum(sessions[str(n), a]["total_usd"] for n in range(1, 7)) for a in ARMS}
    start = {a: sum(r["startup_usd"] for r in x.values()) for a, x in by.items()}
    solved = {a: sum(r["green"] for r in x.values()) for a, x in by.items()}
    saving = 1 - cost["treatment"] / cost["control"]
    open_only = 1 - (cost["treatment"] - start["treatment"]) / (cost["control"] - start["control"])
    p = wilcoxon([(c[i]["even_usd"], t[i]["even_usd"]) for i in sorted(c)])
    delegated = sum(r["delegated"] for r in t.values())
    crossed = {i: r["calls"] for i, r in boundary.items() if r["delegated"] or r["calls"]}
    after = {i: r["after_solved"] for i, r in t.items() if r["after_solved"]}
    redo = [i for i, x in after.items() if x["full_suite_runs"]]
    criteria = {
        "net_saving": "secondary" if saving >= 0.5 and p >= 0.01 else level(saving, 0.5, 0.2),
        "solve_parity": "pass" if solved["treatment"] >= solved["control"] - 1 else "fail",
        "delegation": level(delegated, 25, 20), "boundary": level(len(crossed), 0, 1, True),
        "post_pass_redo": level(len(redo), 2, 5, True)}
    parts = ("startup_usd", "handover_usd", "worker_usd", "review_usd", "own_work_usd", "other_usd", "total_usd")
    return {
        "criteria": criteria,
        "overall": next((x for x in ("fail", "secondary") if x in criteria.values()), "pass"),
        "net_saving": round(saving, 4), "wilcoxon_p": round(p, 6), "solved": solved, "delegated": f"{delegated} of 30",
        "boundary_calls": crossed, "full_suite_after_a_pass": redo,
        "decides_nothing": {
            "saving_with_startup_left_out": round(open_only, 4), "compare_with": {"recorded": 0.38, "projected": 0.68},
            "any_test_after_a_pass": f"{sum(bool(x['test_commands']) for x in after.values())} of {len(after)}",
            "solved_by_a_worker": len(after),
            "usd": {a: {k: round(sum(r[k] for r in x.values()), 4) for k in parts} for a, x in by.items()},
            "startup_usd_by_session": {a: [round(sum(r["startup_usd"] for r in x.values() if r["session"] == str(n)), 4)
                                           for n in range(1, 7)] for a, x in by.items()},
            "boundary_usd": sessions["boundary", "treatment"]["total_usd"],
            "claude_code_over_meter": {a: round(sum(r["claude_code_usd"] + r["worker_usd"] for r in x.values())
                                                / cost[a], 4) for a, x in by.items()},
            "workers_without_the_request": sum(not w["had_the_request"] for r in t.values() for w in r["workers"]),
            "stopped_by_a_cap": {a: {i: r["stop"] for i, r in x.items() if r["stop"]} for a, x in by.items()},
            "edited_the_tests": sorted(i for x in by.values() for i, r in x.items()
                                       if grades[r["run"], i]["test_edits"])},
        "all_spend": status(rows)}


# ---- publish ----------------------------------------------------------------------------------------

SECRET = (r"sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_\w{16,}|xox[a-z]-[\w-]{8,}|hf_[A-Za-z0-9]{16,}|"
          r"pypi-[\w-]{16,}|AKIA[0-9A-Z]{16}|AIza[\w-]{30,}|eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]*|"
          r"(?i:bearer) [\w.~+/-]{12,}|"
          r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)")
UUID = r"\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b"
IDS = r"\b(?:req|msg|toolu|org|user|acct|session)_[A-Za-z0-9]{8,}\b"
EMAIL = r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"
ENV_LINE = r"(?m)^(?:export |declare -x )?([A-Z][A-Z0-9_]{2,})=.*$"
SETTINGS = re.compile(r"\.claude(?:\.json|/)|\.mcp\.json|\.netrc|\.npmrc|\.pypirc|\.ssh/|\.aws/|(?:^|[/\s])\.env\b")


def names() -> list[str]:
    host = socket.gethostname()
    git = [subprocess.run(["git", "config", k], cwd=ab.REPO, capture_output=True, text=True).stdout.strip()
           for k in ("user.name", "user.email")]
    found = {getpass.getuser(), Path.home().name, host, host.split(".")[0], *git}
    return sorted((x for x in found if len(x) > 2 and x not in ("root", "runner", "localhost")), key=len, reverse=True)


def scrub(text: str) -> str:
    for path, put in ((str(work().resolve()), "<work>"), (str(work()), "<work>"), (str(Path.home()), "<home>")):
        text = text.replace(path, put)
    text = re.sub(SECRET, "<secret>", text)
    text = re.sub(r"(?:/private)?/(?:var/folders|tmp)/[^\s\"'`:,)\]}]*", "<tmp>", text)
    text = re.sub(r"/(?:Users|home)/[^/\s\"'`]+", "<home>", text)
    text = re.sub(EMAIL, "<email>", re.sub(IDS, "<id>", re.sub(UUID, "<id>", text)))
    text = re.sub(ENV_LINE, r"\1=<env>", text)
    for n in names():
        text = re.sub(re.escape(n), "<name>", text, flags=re.I)
    return text


def leaks(text: str) -> list[str]:
    """What the scan after the cleaning still finds."""
    rules = {"secret": SECRET, "id": f"{UUID}|{IDS}", "email": EMAIL,
             "path": r"/Users/|/home/\w|/var/folders/|/private/",
             "name": "|".join(re.escape(n) for n in names()) or r"(?!)"}
    return [k for k, r in rules.items() if re.search(r, text, re.I if k == "name" else 0)]


def clean(value):
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, list):
        return [clean(x) for x in value]
    return {scrub(k): clean(v) for k, v in value.items()} if isinstance(value, dict) else value


def sanitize(path: Path) -> list[dict]:
    """The order of messages and tool calls, with their text. Built up from the few fields named here, never by taking
    things away from the record, so a field that Claude Code adds one day can't slip through."""
    out: list[dict] = []
    calls: dict[str, int] = {}
    private: set[int] = set()
    seen: set[str] = set()
    for line in path.read_text(errors="replace").splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        msg = rec.get("message") if isinstance(rec, dict) else None
        if rec.get("type") not in ("user", "assistant") or not isinstance(msg, dict):
            continue
        content = msg.get("content")
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content or []
        for b in blocks:
            kind = b.get("type")
            if kind == "text":
                out.append({"role": rec["type"], "text": scrub(b.get("text", ""))})
            elif kind == "tool_use" and b["id"] not in seen:
                seen.add(b["id"])
                calls[b["id"]] = n = len(calls) + 1
                if SETTINGS.search(json.dumps(b.get("input"))):
                    private.add(n)
                out.append({"role": "assistant", "call": n, "tool": b.get("name"), "input": clean(b.get("input"))})
            elif kind == "tool_result":
                n, c = calls.get(b.get("tool_use_id"), 0), b.get("content")
                text = c if isinstance(c, str) else "\n".join(x.get("text", "") for x in c or [] if isinstance(x, dict))
                out.append({"role": "tool", "call": n, "error": bool(b.get("is_error")),
                            "text": "<withheld: a settings file>" if n in private else scrub(text)})
    return out


def publish(out: Path, folder: Path, finished: bool) -> dict:
    rows = ab.read_rows(out)
    result = report(rows) if finished else {"incomplete": status(rows)}  # report() refuses while sessions are missing
    if folder.exists() and any(folder.iterdir()):
        raise SystemExit(f"{folder} isn't empty")
    (folder / "transcripts").mkdir(parents=True)
    private = {(r["run"], r["instance_id"]): r["transcripts"]
               for r in ab.read_rows(out.with_suffix(".private.jsonl")) if "transcripts" in r}
    number = {r: n for n, r in enumerate(dict.fromkeys(r["run"] for r in rows), 1)}
    index, withheld = [], []
    for r in [r for r in rows if r["kind"] == "task"]:
        short = r["instance_id"].split("__")[-1]
        for n, p in enumerate(map(Path, private[r["run"], r["instance_id"]])):
            name = f"{r['session']}-{r['arm']}-{short}-{'opus' if n == 0 else f'other{n}'}.jsonl"
            text = "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in sanitize(p))
            entry = {"file": name, "raw_sha256": ab.sha(p), "raw_bytes": p.stat().st_size}
            if found := leaks(text):
                withheld.append({**entry, "why": found})
            else:
                (folder / "transcripts" / name).write_text(text)
                index.append(entry)
    public = "".join(json.dumps({**r, "run": number[r["run"]]}) + "\n" for r in rows)
    texts = {"runs.jsonl": public, "report.json": json.dumps(result, indent=1) + "\n",
             "transcripts.json": json.dumps({"published": index, "withheld": withheld}, indent=1) + "\n"}
    for name, text in texts.items():
        if found := leaks(text):
            raise SystemExit(f"{name} still holds {found}; nothing should be pushed")
        (folder / name).write_text(text)
    return {"published": len(index), "withheld": withheld}


# ---- command line -----------------------------------------------------------------------------------


def main() -> int:
    flags = {f for f in ("--paid", "--incomplete") if f in sys.argv}
    args = [a for a in sys.argv[1:] if a not in flags]
    stop_after = None
    if "--stop-after" in args:
        k = args.index("--stop-after")
        stop_after = int(args[k + 1])
        del args[k:k + 2]
        if stop_after < 1:
            raise SystemExit("--stop-after needs a number above 0")
    sizes = {"rows": 2, "validate": 4, "lock": 1, "check": 2, "run": 5, "status": 2, "report": 2, "publish": 3}
    mode = args[0] if args else ""
    if len(args) != sizes.get(mode):
        raise SystemExit(__doc__)
    paths = [Path(a) for a in args[1:]]
    if mode == "rows":
        import open_session_pool as pool
        have = {r["instance_id"]: r for r in pool.rows()}
        paths[0].write_text(json.dumps([have[i] for i in every_id()]))
    elif mode == "lock":
        LOCK.write_text(json.dumps(make_lock(), indent=1) + "\n")
        print(LOCK.read_text())
    elif mode in ("status", "report"):
        rows = ab.read_rows(paths[0])
        print(json.dumps((status if mode == "status" else report)(rows), indent=1))
    elif mode == "publish":
        print(json.dumps(publish(paths[0], paths[1], "--incomplete" not in flags), indent=1))
    else:
        if mode == "run" and "--paid" not in flags:
            raise SystemExit("this uses real money or plan limits (about $22-28 at list prices, at most "
                             f"${BUDGET:.0f}). Add --paid to go ahead.")
        tasks = load(paths[0])
        check_lock(tasks)
        if mode == "check":
            print("as locked")
        elif mode == "validate":
            print(json.dumps(validate(tasks, paths[1], paths[2]), indent=1))
        else:
            os.environ.pop("RECKON_CLAUDE_BIN", None)
            if ab.sha(paths[2]) not in PROTOCOL.read_text():
                raise SystemExit("the protocol doesn't name this validation file by its SHA-256. It needs a dated "
                                 "addendum before the first paid session.")
            sessions, todo = pick(json.loads(paths[2].read_text()))
            if todo:
                raise SystemExit(f"not validated yet: {todo}")
            for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(s, ab.on_signal)
            run_all(tasks, schedule(sessions), paths[1], paths[3].resolve(), stop_after, lambda: check_lock(tasks))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
