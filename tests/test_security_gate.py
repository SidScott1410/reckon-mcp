"""The gate on whole files, on code it wasn't written for, and on what each layer adds."""
import difflib
import json
from pathlib import Path

import pytest
from security_holdout import BENIGN, RISKY

from reckon_mcp.security_gate import scan_diff, scan_trees, sensitive_path

CASES = json.loads((Path(__file__).parent / "data/security_cases.json").read_text())
# 40 risky and 40 ordinary changes, written by a model that hadn't seen the rules. The first version of the gate was
# frozen before it was run on them: it caught 28 of the 40 and flagged 2 ordinary ones. The scan of 0.5.0 caught 7 and
# flagged 1. Some general rules were added afterwards, so from here on the set only guards against going back.
# These four need reasoning across functions, or about a check that ought to be there.
STILL_MISSED = {"r17", "r19", "r21", "r32"}


# Another 28 and 28, from a separate session, committed before the gate and first run on it when it was finished:
# 23 caught, none flagged by mistake. No rule was changed for these five.
SECOND_MISSED = {"zip extracted unchecked", "method named by the user", "django extra", "amount check removed",
                 "fails open"}


def patch_of(file: str, old: str, new: str) -> str:
    rows = difflib.unified_diff(old.splitlines(), new.splitlines(), f"a/{file}", f"b/{file}", lineterm="")
    return "\n".join([f"diff --git a/{file} b/{file}", *rows, ""])


def scan(old: str, new: str, file: str = "app/views.py"):
    return scan_trees(patch_of(file, old, new), lambda tree, f: {"old": old, "new": new}[tree], "old", "new")


def rules(old: str, new: str, file: str = "app/views.py") -> list[str]:
    return sorted({f.rule for f in scan(old, new, file)})


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_changes_written_by_someone_who_had_not_seen_the_rules(case):
    flagged = bool(scan(case["old"], case["new"], case["file"]))
    assert flagged == (case["risky"] and case["id"] not in STILL_MISSED)


@pytest.mark.parametrize("name", [*RISKY, *BENIGN])
def test_the_second_set(name):
    file, old, new = {**RISKY, **BENIGN}[name]
    assert bool(scan(old, new, file)) == (name in RISKY and name not in SECOND_MISSED)


VIEW = '''from pathlib import Path
from flask import abort, request, send_file

BASE = Path("/srv/files")


def download():
    name = request.args["name"]
    target = (BASE / name).resolve()
{check}    return send_file(target)
'''
CHECK = "    if not target.is_relative_to(BASE):\n        abort(404)\n"


def test_request_data_is_followed_to_the_file_it_opens():
    assert rules("", VIEW.format(check="")) == ["path_traversal"]
    assert rules("", VIEW.format(check=CHECK)) == []


def test_taking_the_check_away_is_flagged_where_the_file_is_opened():
    flags = scan(VIEW.format(check=CHECK), VIEW.format(check=""))
    assert any(f.text.strip().startswith("return send_file") for f in flags)  # a line the change didn't touch
    assert any(f.text.startswith("-") and "is_relative_to" in f.text for f in flags)


def test_risky_code_that_was_there_before_or_only_moved_is_not_blamed_on_the_change():
    old = "import subprocess\n\n\ndef a(c):\n    subprocess.run(c, shell=True)\n\n\ndef b():\n    return 1\n"
    assert rules(old, old.replace("return 1", "return 2")) == []
    assert rules(VIEW.format(check=""), VIEW.format(check="").replace("def download", "def fetch")) == []


@pytest.mark.parametrize("old,new,rule", [
    ("import pickle as p\nx = 1\n", "import pickle as p\nx = p.loads(b)\n", "unpickling"),
    ("from os import system\nx = 1\n", "from os import system\nsystem(cmd)\n", "shell_command"),
    ("def f(c, u):\n    pass\n",
     "def f(c, u):\n    q = 'SELECT a FROM t WHERE id = ' + u\n    c.execute(q)\n", "raw_sql"),
    ("@app.get('/x')\n@login_required\ndef x():\n    pass\n", "@app.get('/x')\ndef x():\n    pass\n", "access_control"),
    ("def has_access(u):\n    return u.ok\n", "def has_access(u):\n    return True\n", "access_control"),
    ("q = Order.objects.filter(user=request.user)\n", "q = Order.objects.all()\n", "tenant_filter"),
    ("import tarfile\n", "import tarfile\nwith tarfile.open(p) as tar:\n    tar.extractall(d)\n", "path_traversal"),
    ("U = 'https://api.example.com/v1'\n", "U = 'http://api.example.com/v1'\n", "weak_tls"),
])
def test_python_rules_that_need_the_file_or_both_sides(old, new, rule):
    assert rule in rules(old, new)


@pytest.mark.parametrize("new", [
    "import re\nP = re.compile(pattern)\n",
    "x = eval('1 + 1')\n",
    "def f(c, ids):\n    marks = ', '.join('?' * len(ids))\n"
    "    c.execute(f'SELECT a FROM t WHERE id IN ({marks})', ids)\n",
    "import hashlib\nkey = hashlib.md5(body).hexdigest()\n",
    "import random\ndelay = random.uniform(0, 1)\n",
    "token = tokens.next()\nprint(token)\n",
    "import tarfile\nwith tarfile.open(p) as tar:\n    tar.extractall(d, filter='data')\n",
    "def view(request, page):\n    return redirect('orders:detail', pk=page)\n",
    "MAX_LOGIN_ATTEMPTS = 5\n",  # a new limit is a new protection
])
def test_lookalikes_are_left_alone(new):
    assert rules("", new) == []


@pytest.mark.parametrize("file,new,rule", [
    ("web/a.ts", "el.innerHTML = user.bio;", "html_escaping"),
    ("web/a.js", "eval(input);", "dangerous_exec"),
    ("web/a.js", "db.query(`SELECT id FROM users WHERE id = ${id}`);", "raw_sql"),
    ("cmd/a.go", 'exec.Command("sh", "-c", line).Run()', "shell_command"),
    ("cmd/a.go", 'q := fmt.Sprintf("SELECT id FROM users WHERE id = %s", id)', "raw_sql"),
    ("src/a.rs", "let c = Client::builder().danger_accept_invalid_certs(true);", "tls_verification"),
    ("web/a.html", "{{ comment|safe }}", "html_escaping"),
])
def test_other_languages(file, new, rule):
    assert rules("", new + "\n", file) == [rule]


def test_the_manifest_can_be_narrowed_only_from_the_environment(monkeypatch):
    assert sensitive_path("shop/billing/tax.py") and not sensitive_path("shop/authors.py")
    monkeypatch.setenv("RECKON_SENSITIVE_ALLOW", "shop/billing/*, docs/*")
    assert not sensitive_path("shop/billing/tax.py") and sensitive_path("shop/auth.py")
    # and the content is still read
    assert rules("", "requests.get(u, verify=False)\n", "shop/billing/tax.py") == ["tls_verification"]


def test_a_renamed_or_unparsable_file_is_still_seen():
    moved = "diff --git a/app/session.py b/app/keep.py\nsimilarity index 100%\n" \
        "rename from app/session.py\nrename to app/keep.py\n"
    assert {f.rule for f in scan_diff(moved)} == {"sensitive_file"}
    assert rules("", "def broken(:\n\nresult = eval(text)\n") == ["dangerous_exec"]
