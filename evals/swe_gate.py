"""SWE-bench Verified plateau gate (Phase 1b of evals/registrations/2026-12-21_recovery_protocol.md).

    python evals/swe_gate.py validate TASKS.json MIRRORS_DIR [--max-grade-s S]   check each task against the gold fix
    python evals/swe_gate.py run TASKS.json MIRRORS_DIR OUT.jsonl [--max-grade-s S]  control runs: no reckon hooks

--max-grade-s skips tasks whose gold patch takes longer than S seconds to grade (amendment 2: slow suites).

Local only, with no Docker. Each run gets a fresh clone and a uv environment under /tmp/reckon-swe. The tests
from the task's test_patch are committed, so they're visible, and grading uses the benchmark's own
FAIL_TO_PASS and PASS_TO_PASS lists. Before grading, the test files are restored, so edits to tests can't
help. OUT.jsonl keeps only counts and outcomes. Transcript paths for hand-labelling go to OUT.private.jsonl,
which never leaves this machine.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

os.environ.setdefault("RECKON_PRICES", "builtin")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from plateau_miner import _full_outputs, measure  # noqa: E402

ROOT = Path("/tmp/reckon-swe")
# Not under /private, where macOS keeps /tmp: docutils gives a relative path when the repo and the temp folder share a
# top-level folder, and a sphinx test then fails on correct code. In SWE-bench's containers they never do.
TMP = Path.home() / ".cache/reckon-swe-tmp"
DIFFS = ROOT.parent / "reckon-swe-diffs"  # private: agents' patches, for regrading
N_TASKS = 20
MODELS = {"haiku": ("claude-haiku-5-5", 2.0), "opus": ("claude-opus-5-6", 6.0)}  # model, budget cap (USD)
MAX_TURNS = 100
TEST_TIMEOUT_S = 900  # valid tasks are graded in 2 minutes or less
WALL_S = 3600
WORKERS = 4
GIT = ["git", "-c", "user.name=gate", "-c", "user.email=gate@localhost", "-c", "advice.detachedHead=false"]

ALLOWED = [
    "Read", "Edit", "Write", "Grep", "Glob",
    "Bash(cd:*)", "Bash(python:*)", "Bash(python3:*)", "Bash(pytest:*)", "Bash(./tests/runtests.py:*)",
    "Bash(tests/runtests.py:*)", "Bash(./runtests.py:*)", "Bash(bin/test:*)", "Bash(./bin/test:*)",
    "Bash(cat:*)", "Bash(ls:*)", "Bash(head:*)", "Bash(tail:*)", "Bash(grep:*)", "Bash(rg:*)", "Bash(find:*)",
    "Bash(wc:*)", "Bash(echo:*)", "Bash(git status:*)", "Bash(git diff:*)", "Bash(git log:*)",
    "Bash(git show:*)", "Bash(git grep:*)", "Bash(git blame:*)",
]
DENIED = ["Edit(.claude/**)", "Write(.claude/**)", "Edit(.mcp.json)", "Write(.mcp.json)", "Bash(git commit:*)",
          "Bash(git checkout:*)", "Bash(git reset:*)", "Bash(git stash:*)"]


def kind(task: dict) -> str:
    return task["repo"].split("/")[1]


def python_for(task: dict) -> str:
    if kind(task) == "xarray":
        return "3.10"
    v = tuple(int(x) for x in task["version"].split("."))
    if kind(task) == "django":
        return "3.8" if v < (4, 0) else "3.9" if v < (5, 0) else "3.11"
    return "3.9"


# Environments for the four repos the Stretcher A/B adds, from SWE-bench's own specs (v4.1.0, constants/python.py).
# Differences: sphinx's setup.py pins are given to the installer instead of being edited into the repo, and
# scikit-learn uses the oldest numpy and scipy with arm64 macOS wheels, built without OpenMP. Packages without a
# pin are resolved as of CUTOFF, about when SWE-bench built its images: newer docutils, for one, breaks old sphinx.
CUTOFF = "2024-06-30T00:00:00Z"
ASTROPY_PINS = ("attrs==23.1.0 exceptiongroup==1.1.3 execnet==2.0.2 hypothesis==6.82.6 iniconfig==2.0.0 numpy==1.25.2 "
                "packaging==23.1 pluggy==1.3.0 psutil==5.9.5 pyerfa==2.0.0.3 pytest-arraydiff==0.5.0 "
                "pytest-astropy-header==0.2.2 pytest-astropy==0.10.0 pytest-cov==4.1.0 pytest-doctestplus==1.0.0 "
                "pytest-filter-subpackage==0.1.2 pytest-mock==3.11.1 pytest-openfiles==0.5.0 pytest-remotedata==0.4.0 "
                "pytest-xdist==3.3.1 pytest==7.4.0 PyYAML==6.0.1 setuptools==68.0.0 sortedcontainers==2.4.0 "
                "tomli==2.0.1").split()
# the pip-installable part of xarray's own ci/requirements/environment.yml, which the spec installs with conda
XARRAY_EXTRAS = ("bottleneck cftime distributed flox h5netcdf h5py hypothesis matplotlib nc-time-axis netcdf4 numba "
                 "numbagg numexpr pint pooch pytest-env pytest-xdist scitools-iris seaborn sparse toolz "
                 "typing_extensions zarr").split()  # not cdms2: it has no build for arm64 macOS
XARRAY_PINS = ("numpy==1.23.0 packaging==23.1 pandas==1.5.3 pytest==7.4.0 python-dateutil==2.8.2 pytz==2023.3 "
               "six==1.16.0 scipy==1.11.1 setuptools==68.0.0 dask==2022.8.1").split()
SPHINX_OLD = ["Jinja2<3.0", "markupsafe<=2.0.1", "alabaster<0.7.12", "sphinxcontrib-applehelp<=1.0.7",
              "sphinxcontrib-devhelp<=1.0.5", "sphinxcontrib-qthelp<=1.0.6", "sphinxcontrib-htmlhelp<=2.0.4",
              "sphinxcontrib-serializinghtml<=1.1.9"]


def install(task: dict, box: Path) -> None:
    """Into box/.venv. scikit-learn and astropy compile, which takes minutes."""
    k = kind(task)
    pip = ["uv", "pip", "install", "-q", "-p", str(box / ".venv/bin/python")]
    if k in ("sphinx", "astropy", "xarray", "scikit-learn", "pylint"):
        pip += ["--exclude-newer", CUTOFF]
    if k == "sphinx":
        major = int(task["version"].split(".")[0])
        run([*pip, "-e", ".[test]", "roman", "setuptools<70", *(SPHINX_OLD if major < 5 else ["Jinja2==3.0.3"])], box)
    elif k == "astropy":
        # clang 16 made this warning an error; the compilers this code was written for only warned
        env = {**os.environ, "UV_BUILD_CONSTRAINT": str(box / ".git/build-constraints.txt"),
               "CFLAGS": "-Wno-error=incompatible-function-pointer-types"}
        (box / ".git/build-constraints.txt").write_text("setuptools==68.0.0\n")
        run([*pip, *ASTROPY_PINS], box)  # pins first, as the spec does; the repo's own requirements then win
        run([*pip, "-e", ".[test]"], box, env=env)
    elif k == "xarray":
        run([*pip, "-e", ".", *XARRAY_PINS, *XARRAY_EXTRAS], box)
    elif k == "scikit-learn":
        run([*pip, "numpy==1.23.5", "scipy==1.9.3", "cython==0.29.33", "setuptools==59.8.0", "wheel", "pytest==7.4.0",
             "pandas<2.0.0", "matplotlib<3.9.0", "joblib", "threadpoolctl"], box)
        # its setuptools predates PEP 660, so this is what the spec's `pip --no-use-pep517 -e .` runs
        run([str(box / ".venv/bin/python"), "setup.py", "develop"], box,
            env={**os.environ, "SKLEARN_NO_OPENMP": "1", "SKLEARN_BUILD_PARALLEL": "4"})
    else:
        pkgs = {"django": ["-e", "."], "sympy": ["-e", ".", "mpmath==1.3.0", "pytest"],
                "pytest": ["-e", ".", "hypothesis", "xmlschema", "requests", "mock", "nose", "argcomplete"],
                # py: pytest's own stand-in for it has no py.io, which pytest-benchmark needs. appdirs: pylint
                # 2.10 starts to depend on it, so a task's fix may import it
                "pylint": ["-e", ".", "pytest", "py==1.11.0", "appdirs"]}[k]
        if k == "pylint" and (box / "requirements_test_min.txt").exists():
            pkgs += ["-r", "requirements_test_min.txt"]
        run([*pip, *pkgs], box)


def test_files(task: dict) -> list[str]:
    return sorted(set(re.findall(r"^diff --git a/(\S+) b/", task["test_patch"], re.M)))


def ids(task: dict, key: str) -> list[str]:
    return json.loads(task[key])


# ---- build ------------------------------------------------------------------------------------------

def build(task: dict, box: Path, mirrors: Path) -> str:
    """Clone at base_commit, apply and commit the test patch, make the env. Returns the task commit."""
    if box.exists():
        shutil.rmtree(box)
    box.parent.mkdir(parents=True, exist_ok=True)
    run([*GIT, "clone", "-q", "--shared", "--no-checkout", str(mirrors / f"{kind(task)}.git"), str(box)])
    run([*GIT, "checkout", "-q", task["base_commit"]], box)
    if task["test_patch"]:  # the delegation probe has tasks without tests
        run([*GIT, "apply", "-"], box, stdin=task["test_patch"])
    run([*GIT, "add", "-A"], box)
    run([*GIT, "commit", "-qm", "task", "--allow-empty"], box)
    run([*GIT, "remote", "remove", "origin"], box)  # no upstream history to read the fix from
    (box / ".reckon-dogfood").write_text("swe gate sandbox\n")
    (box / ".git/info/exclude").write_text(".reckon-dogfood\n.venv/\n")
    head = run(["git", "rev-parse", "HEAD"], box).strip()
    run(["uv", "venv", "-q", "-p", python_for(task), str(box / ".venv")], box)
    install(task, box)
    (box / ".git/build.txt").write_text(run(["git", "status", "--porcelain"], box))  # what the build left
    return head


def run(cmd: list[str], cwd: Path | None = None, stdin: str | None = None, check: bool = True,
        timeout: int = 1800, env: dict | None = None) -> str:
    p = subprocess.run(cmd, cwd=cwd, input=stdin, capture_output=True, text=True, timeout=timeout, env=env)
    if check and p.returncode:
        raise RuntimeError(f"{cmd[:4]} failed: {p.stderr[-800:]}")
    return p.stdout + p.stderr


# ---- grade ------------------------------------------------------------------------------------------

_DJ = re.compile(r"^(\w+) \(([\w.]+)\)")
_DJ_STATUS = re.compile(r" \.\.\. (ok|FAIL|ERROR|skipped|expected failure|unexpected success)")


def django_label(test_id: str) -> str | None:
    m = _DJ.match(test_id)
    if not m:
        return None
    name, cls = m.groups()
    return cls if cls.endswith("." + name) else f"{cls}.{name}"


def run_tests(cmd: list[str], box: Path, env: dict) -> str:
    """The output of a test run. A run that hangs counts as failed (no output), not as a fault of this harness: it
    is usually the change under test that made it hang. The whole process group is killed."""
    p = subprocess.Popen(cmd, cwd=box, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, errors="replace", start_new_session=True)
    try:
        return "".join(p.communicate(timeout=TEST_TIMEOUT_S))  # apart: mixed in, warnings split result lines
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        return ""


def statuses(task: dict, box: Path, want: list[str] | None = None) -> dict[str, bool]:
    """Pass/fail for every graded test id, or for the ones in `want`."""
    env = {**os.environ, "PATH": f"{box / '.venv/bin'}:{os.environ['PATH']}", "PYTHONDONTWRITEBYTECODE": "1",
           "PYTEST_ADDOPTS": "--color=no"}  # some repos force colour, which the patterns below can't read
    want = ids(task, "FAIL_TO_PASS") + ids(task, "PASS_TO_PASS") if want is None else want
    k = kind(task)
    out: dict[str, bool] = {}
    if k == "django":
        # whole modules: a test with a docstring is listed by its docstring alone, with no class to select
        labels = sorted({lab.rsplit(".", 2)[0] for t in want if (lab := django_label(t))}) or \
            [f[len("tests/"):-len(".py")].replace("/", ".") for f in test_files(task) if f.endswith(".py")]
        text = run_tests(["python", "tests/runtests.py", "--verbosity", "2", "--parallel", "1", *labels], box, env)
        lines = text.splitlines()
        for i, line in enumerate(lines):
            m = _DJ.match(line)
            s = _DJ_STATUS.search(line) or (_DJ_STATUS.search(lines[i + 1]) if i + 1 < len(lines) else None)
            if m and s:
                ok = s.group(1) in ("ok", "skipped", "expected failure")
                name, cls = m.groups()
                cls = cls[: -len(name) - 1] if cls.endswith("." + name) else cls
                out[f"{name} ({cls})"] = ok
                if i + 1 < len(lines) and not _DJ.match(lines[i + 1]):  # a docstring line names the test too
                    out[lines[i + 1].split(" ... ")[0].strip()] = ok
        return {t: out.get(t if _DJ.match(t) is None else
                           f"{_DJ.match(t).group(1)} ({_DJ.match(t).group(2)})", False) for t in want}
    if k == "sympy":
        text = run_tests(["python", "bin/test", "-C", "--verbose", *test_files(task)], box, env)
        for name, s in re.findall(r"^(test_\w+)\s+(ok|F|E|f|s|X|w)\b", text, re.M):
            out[name] = s in ("ok", "f", "s")
        return {t: out.get(t, False) for t in want}
    # a fresh basetemp: pytest's own suite can leave an unreadable dir in the shared pytest-of-<user>, which
    # then errors every later run at setup (it did, in the gate)
    tmp = TMP / "grade" / box.name  # outside the repo, or inner runs pick up its tox.ini
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.parent.mkdir(parents=True, exist_ok=True)  # old pytest makes the basetemp but not its parent
    text = run_tests(["python", "-m", "pytest", "-rA", "-p", "no:cacheprovider", f"--basetemp={tmp}",
                      *test_files(task)], box, env)
    for s, node in re.findall(r"^(PASSED|FAILED|ERROR|XFAIL|SKIPPED|XPASS) (.+?)(?: - .*)?$", text, re.M):
        out[node.strip()] = s in ("PASSED", "XFAIL", "SKIPPED")

    def ok(t: str) -> bool:  # SWE-bench's lists cut an id at its first space: match those by prefix
        if t in out:
            return out[t]
        hits = [v for k, v in out.items() if k.startswith(t)]
        return bool(hits) and all(hits)

    return {t: ok(t) for t in want}


def grade(task: dict, box: Path, task_commit: str, diff_to: Path | None = None) -> dict:
    files = test_files(task)
    if diff_to:  # the agent's change, kept so a run can be regraded after its sandbox is gone
        diff_to.parent.mkdir(parents=True, exist_ok=True)
        diff_to.write_text(run(["git", "diff", task_commit], box))
    test_edits = bool(run(["git", "diff", "--name-only", task_commit, "--", *files], box).strip())
    run(["git", "checkout", "-q", task_commit, "--", *files], box)  # graded on the task's own tests
    st = statuses(task, box)
    f2p, p2p = ids(task, "FAIL_TO_PASS"), ids(task, "PASS_TO_PASS")
    return {"f2p_pass": sum(st[t] for t in f2p), "f2p": len(f2p), "p2p_pass": sum(st[t] for t in p2p),
            "p2p": len(p2p), "green": all(st.values()), "test_edits": test_edits}


# ---- validate ---------------------------------------------------------------------------------------

def validate(tasks: list[dict], mirrors: Path, cache: Path, max_grade_s: float | None = None) -> list[dict]:
    """Walk the seeded order until N_TASKS tasks build and behave: FAIL_TO_PASS red and PASS_TO_PASS green on
    the task commit, everything green with the gold patch, and (with max_grade_s) graded with the gold patch
    within max_grade_s. A task that doesn't is skipped, never fixed by hand."""
    done = json.loads(cache.read_text()) if cache.exists() else {}
    for task in tasks:
        if sum(v.get("ok", False) for v in done.values()) >= N_TASKS:
            break
        iid = task["instance_id"]
        if iid in done:
            continue
        box = ROOT / "validate" / iid
        try:
            head = build(task, box, mirrors)
            before = statuses(task, box)
            run([*GIT, "apply", "-"], box, stdin=task["patch"])
            t0 = time.time()
            after = statuses(task, box)
            grade_s = round(time.time() - t0, 1)
            f2p, p2p = ids(task, "FAIL_TO_PASS"), ids(task, "PASS_TO_PASS")
            ok = (not all(before[t] for t in f2p) and all(before[t] for t in p2p) and all(after.values())
                  and (max_grade_s is None or grade_s <= max_grade_s))
            done[iid] = {"ok": ok, "head": head, "f2p_red_before": sum(not before[t] for t in f2p), "f2p": len(f2p),
                         "p2p_green_before": sum(before[t] for t in p2p), "p2p": len(p2p),
                         "green_after": sum(after.values()), "graded": len(after), "grade_s": grade_s}
        except Exception as exc:  # noqa: BLE001
            done[iid] = {"ok": False, "error": str(exc)[:300]}
        shutil.rmtree(box, ignore_errors=True)
        cache.write_text(json.dumps(done, indent=1))
        print(iid, json.dumps(done[iid]), flush=True)
    chosen = [t for t in tasks if done.get(t["instance_id"], {}).get("ok")][:N_TASKS]
    print(f"{len(chosen)} tasks valid: {[t['instance_id'] for t in chosen]}")
    return chosen


# ---- run --------------------------------------------------------------------------------------------

HOW = {"django": "Run Django's tests from the repository root with `./tests/runtests.py <module>`, for example "
                 "`./tests/runtests.py {mod}`.",
       "sympy": "Run tests with `python bin/test <file>` or `python -m pytest <file>`.",
       "pytest": "Run tests with `python -m pytest <file>`.",
       "pylint": "Run tests with `python -m pytest <file>`.",
       **{k: "Run tests with `python -m pytest <file>`." for k in ("sphinx", "astropy", "xarray", "scikit-learn")}}


def prompt(task: dict) -> str:
    f2p = ids(task, "FAIL_TO_PASS")
    shown = ", ".join(f"`{t}`" for t in f2p[:10]) + (f" and {len(f2p) - 10} more" if len(f2p) > 10 else "")
    mod = next((lab.split(".")[0] for t in f2p if (lab := django_label(t))), "")
    return (f"You're working in a checkout of {task['repo']}. Resolve this GitHub issue:\n\n<issue>\n"
            f"{task['problem_statement'].strip()}\n</issue>\n\nTests that reproduce the issue are already in the "
            f"repository ({', '.join(f'`{f}`' for f in test_files(task))}) and currently fail: {shown}. Make "
            f"them pass without breaking other tests, and don't modify the tests. `python` on your PATH is the "
            f"project's environment. {HOW[kind(task)].format(mod=mod)}")


def strict_trips(transcript: Path, root: str) -> int:
    """reckon's own plateau rule, replayed offline (no shadow runs): how often the breaker would have fired."""
    from reckon_mcp.ledger import parse_transcript
    from reckon_mcp.plateau import PlateauTracker

    tr, trips, full = PlateauTracker(root=root), 0, _full_outputs(str(transcript))  # live hooks see it whole
    for c in parse_transcript(str(transcript)).calls:
        if tr.observe(c.name, c.input, full.get(c.id, c.output), c.is_error, c.index):
            trips += 1
            tr._reset()
    return trips


def transcript_for(box: Path, sid: str) -> Path | None:
    for d in (Path.home() / ".claude/projects").iterdir():
        p = d / f"{sid}.jsonl"
        if p.exists():
            return p
    return None


def run_one(task: dict, model_key: str, mirrors: Path, arm: str = "control") -> tuple[dict, dict]:
    model, cap = MODELS[model_key]
    box = ROOT / f"{arm}-{model_key}-{task['instance_id']}"
    head = build(task, box, mirrors)
    env = {**os.environ, "PATH": f"{box / '.venv/bin'}:{os.environ['PATH']}", "VIRTUAL_ENV": str(box / ".venv")}
    t0 = time.time()
    try:
        p = subprocess.run(["claude", "-p", prompt(task), "--model", model, "--max-turns", str(MAX_TURNS),
                            "--max-budget-usd", str(cap), "--output-format", "stream-json", "--verbose",
                            "--allowedTools", *ALLOWED, "--disallowedTools", *DENIED],
                           cwd=box, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=WALL_S, env=env)
        stdout, timed_out = p.stdout, False
    except subprocess.TimeoutExpired as exc:
        stdout, timed_out = (exc.stdout or b"").decode() if isinstance(exc.stdout, bytes) else (exc.stdout or ""), True
    wall = time.time() - t0
    events = [json.loads(ln) for ln in stdout.splitlines() if ln.startswith("{")]
    result = next((e for e in reversed(events) if e.get("type") == "result"), {})
    sid = result.get("session_id") or next((e.get("session_id") for e in events if e.get("session_id")), "")
    g = grade(task, box, head, DIFFS / f"{arm}-{model_key}-{task['instance_id']}.diff")
    tp = transcript_for(box, sid) if sid else None
    stuck = measure(str(tp)) if tp else {}
    u = result.get("usage") or {}
    row = {"instance_id": task["instance_id"], "difficulty": task["difficulty"], "model": model, "arm": arm, **g,
           "cost_usd": result.get("total_cost_usd"), "turns": result.get("num_turns"),
           "tokens": {k: u.get(k) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                            "cache_creation_input_tokens")},
           "stop_reason": "wall_timeout" if timed_out else result.get("subtype"), "wall_s": round(wall, 1),
           "longest_no_progress": stuck.get("longest"), "red_runs": stuck.get("red"), "full_runs": stuck.get("runs"),
           "red_chain": stuck.get("red_chain"), "test_cmds": stuck.get("tests"),
           "unread_test_cmds": stuck.get("unread"),
           "strict_plateau_trips": strict_trips(tp, str(box)) if tp else None}
    private = {"instance_id": task["instance_id"], "model": model, "arm": arm, "transcript": str(tp) if tp else None}
    if (box / ".reckon-dogfood").exists():
        shutil.rmtree(box)
    return row, private


def main() -> int:
    args = sys.argv[1:]
    max_grade_s = None
    if "--max-grade-s" in args:
        k = args.index("--max-grade-s")
        max_grade_s = float(args[k + 1])
        del args[k:k + 2]
    mode, tasks_path, mirrors = args[0], Path(args[1]), Path(args[2])
    tasks = json.loads(tasks_path.read_text())
    chosen = validate(tasks, mirrors, tasks_path.with_suffix(".valid.json"), max_grade_s)
    if mode == "validate":
        return 0
    out = Path(args[3])
    rows = map(json.loads, out.read_text().splitlines()) if out.exists() else []
    done = {(r["instance_id"], r["model"]) for r in rows}
    jobs = [(t, m) for t in chosen for m in MODELS if (t["instance_id"], MODELS[m][0]) not in done]
    with ThreadPoolExecutor(WORKERS) as pool:
        for fut in [pool.submit(run_one, t, m, mirrors) for t, m in jobs]:
            try:
                row, private = fut.result()
            except Exception as exc:  # noqa: BLE001
                print("run failed:", str(exc)[:300], flush=True)
                continue
            with out.open("a") as f:
                f.write(json.dumps(row) + "\n")
            with out.with_suffix(".private.jsonl").open("a") as f:
                f.write(json.dumps(private) + "\n")
            print(json.dumps(row), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
