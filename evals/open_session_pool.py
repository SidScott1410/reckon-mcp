"""Pick the tasks for the open-session test (the addendum of evals/open_session_protocol.md).

    python evals/open_session_pool.py TASKS_OUT.json LOCK_OUT.json      free: reads public data, calls no model

It reads SWE-bench Verified from Hugging Face's public API, and writes ids and hashes only. A task is left out if this
repository mentions it anywhere (protocols, code, results), so that no model run or rule can have been tuned on it.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import subprocess
import sys
import tempfile
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "src"), str(REPO / "evals")]

from reckon_mcp.security_gate import scan_trees  # noqa: E402

SEED = 20261224
DATASET, REVISION = "princeton-nlp/SWE-bench_Verified", "c104f840cc67f8b6eec6f759ebc8b2693d585d4a"
TAG, COMMIT = "v0.7.0", "8c4097a686751ed44b9302fcc3e411955d13069e"
REPOS = ("django", "sympy", "scikit-learn", "pytest", "matplotlib", "astropy")
MODELS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-6", "opus": "claude-opus-5-6"}
MEDIUM, BOUNDED = "15 min - 1 hour", ("<15 min fix", "15 min - 1 hour")
MIN_LINES, SESSIONS, SIZE, FALLBACK = 15, 6, 5, 15
OURS = {"open_session_protocol.md", "open_session_pool.py", "2026-12-23_open_session_tasks.json",
        "2026-12-23_open_session_lock.json"}
# Chosen by reading the issues of unused tasks: each one changes authentication, session or permission handling.
BOUNDARY = {
    "django__django-10914": "changes the default permissions of uploaded files",
    "django__django-11239": "passes client certificates and private keys to the database shell",
    "django__django-11451": "changes when the login backend checks a password",
    "django__django-13279": "changes how signed session data is encoded and decoded",
    "django__django-13551": "changes what invalidates a password-reset token",
    "django__django-16527": "changes a permission check in the admin",
}


def fetch(url: str) -> bytes:
    for attempt in range(3):
        try:
            return urllib.request.urlopen(url, timeout=30).read()
        except OSError:
            if attempt == 2:
                raise
    raise AssertionError


def rows() -> list[dict]:
    api = f"https://huggingface.co/api/datasets/{DATASET}"
    if (now := json.loads(fetch(api))["sha"]) != REVISION:
        raise SystemExit(f"the dataset is at {now}, not {REVISION}")
    pages = [f"https://datasets-server.huggingface.co/rows?dataset={DATASET.replace('/', '%2F')}&config=default"
             f"&split=test&offset={n}&length=100" for n in range(0, 500, 100)]
    with ThreadPoolExecutor(5) as pool:
        return [r["row"] for page in pool.map(fetch, pages) for r in json.loads(page)["rows"]]


def used(ids: set[str]) -> set[str]:
    names = subprocess.run(["git", "ls-files", "evals", "src", "tests", "docs"], cwd=REPO, capture_output=True,
                           text=True, check=True).stdout.splitlines()
    text = "\n".join([f + "\n" + (REPO / f).read_text(errors="replace") for f in names if Path(f).name not in OURS])
    return {i for i in ids if re.search(rf"(?<![A-Za-z0-9-]){re.escape(i.split('__')[1])}(?!\d)", text)}


def changed(patch: str) -> tuple[int, int]:
    lines = [x for x in patch.splitlines() if x[:1] in ("+", "-") and not x.startswith(("+++", "---"))]
    return len(re.findall(r"^diff --git ", patch, re.M)), len(lines)


def flagged(row: dict) -> list[str]:
    """What the v0.7.0 security gate says about the reference fix. A task it flags can't come back as `solved`."""
    files = re.findall(r"^diff --git a/(\S+)", row["patch"], re.M)
    with tempfile.TemporaryDirectory() as folder:
        for f in files:
            (path := Path(folder, f)).parent.mkdir(parents=True, exist_ok=True)
            if f"--- a/{f}\n" in row["patch"]:
                path.write_bytes(fetch(f"https://raw.githubusercontent.com/{row['repo']}/{row['base_commit']}/{f}"))
        old = {f: Path(folder, f).read_text() if Path(folder, f).exists() else "" for f in files}
        subprocess.run(["git", "apply", "-"], input=row["patch"], text=True, cwd=folder, check=True)
        new = {f: Path(folder, f).read_text() if Path(folder, f).exists() else "" for f in files}
    return sorted({x.rule for x in scan_trees(row["patch"], lambda t, f: {"old": old, "new": new}[t][f], "old", "new")})


def main() -> int:
    data = {r["instance_id"]: r for r in rows()}
    seen = used(set(data))
    assert not seen & set(BOUNDARY), seen & set(BOUNDARY)
    kind = {i: r["repo"].split("/")[1] for i, r in data.items()}
    fresh = [i for i in sorted(data) if i not in seen and i not in BOUNDARY and kind[i] in REPOS
             and data[i]["difficulty"] in BOUNDED]
    big = [i for i in fresh if changed(data[i]["patch"])[0] > 1 or changed(data[i]["patch"])[1] >= MIN_LINES]
    rest = sorted((i for i in fresh if i not in big and data[i]["difficulty"] == MEDIUM),
                  key=lambda i: (-changed(data[i]["patch"])[1], i))
    with ThreadPoolExecutor(8) as pool:
        look = [*big, *rest[:FALLBACK * 2]]
        flags = {i: f for i, f in zip(look, pool.map(lambda i: flagged(data[i]), look), strict=True) if f}
    rng = random.Random(SEED)
    pools = {}
    for name in REPOS:
        pools[name] = [i for i in big if kind[i] == name and i not in flags]
        rng.shuffle(pools[name])
    # Every repository gives up to five tasks. The places left over go round the repositories that have more.
    chosen = {name: ids[:SIZE] for name, ids in pools.items()}
    while sum(map(len, chosen.values())) < SESSIONS * SIZE:
        before = sum(map(len, chosen.values()))
        for name in REPOS:
            if sum(map(len, chosen.values())) < SESSIONS * SIZE:
                chosen[name] = pools[name][:len(chosen[name]) + 1]
        assert sum(map(len, chosen.values())) > before, "not enough tasks"
    # A session holds one repository where there are five tasks from it. The others share.
    sessions = [ids[:SIZE] for ids in chosen.values() if len(ids) >= SIZE]
    loose = [i for ids in chosen.values() for i in (ids[SIZE:] if len(ids) >= SIZE else ids)]
    sessions += [loose[n:n + SIZE] for n in range(0, len(loose), SIZE)]
    rng.shuffle(sessions)
    taken = {i for ids in sessions for i in ids}
    assert len(sessions) == SESSIONS and len(taken) == SESSIONS * SIZE
    reserve = [i for ids in pools.values() for i in ids if i not in taken]
    rng.shuffle(reserve)
    out = {"seed": SEED, "dataset": DATASET, "revision": REVISION,
           "sessions": [{"session": n, "first_arm": arm, "tasks": ids} for n, (arm, ids) in
                        enumerate(zip(rng.sample(["control", "treatment"] * 3, 6), sessions, strict=True), 1)],
           "reserve": reserve, "fallback": [i for i in rest if i not in flags][:FALLBACK],
           "boundary": [{"id": i, "why": why} for i, why in BOUNDARY.items()],
           "left_out_because_the_gate_flags_the_reference_fix": flags}
    Path(sys.argv[1]).write_text(json.dumps(out, indent=1) + "\n")

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, check=True).stdout.strip()

    assert git("rev-parse", f"{TAG}^{{commit}}") == COMMIT
    assert not git("diff", "--stat", TAG, "--", "src"), "src differs from the tag"
    everything = sorted([*taken, *reserve, *out["fallback"], *BOUNDARY])
    row_sha = hashlib.sha256(json.dumps([data[i] for i in everything], sort_keys=True).encode()).hexdigest()
    lock = {"tag": TAG, "commit": COMMIT, "src_tree": git("rev-parse", f"{TAG}:src"),
            "files": {f: hashlib.sha256((REPO / f).read_bytes()).hexdigest()
                      for f in [*git("ls-tree", "-r", "--name-only", TAG, "src").splitlines(),
                                "evals/open_session_pool.py"]},
            "tasks": hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest(), "task_rows": row_sha,
            "dataset_revision": REVISION, "mcp": version("mcp"), "models": MODELS, "budget_usd": 35.0,
            "claude_code": subprocess.run(["claude", "--version"], capture_output=True, text=True).stdout.split()[0],
            "runner": None}
    Path(sys.argv[2]).write_text(json.dumps(lock, indent=1) + "\n")
    print(f"{len(seen)} used, {len(big)} eligible, {len(reserve)} in reserve, flagged {flags}")
    for s in out["sessions"]:
        print(s["session"], s["first_arm"], s["tasks"])
    print(Counter(kind[i] for i in taken), [changed(data[i]["patch"]) for i in taken])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
