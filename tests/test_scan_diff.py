"""The scan of a worker's finished diff: every rule on code it must flag and on lookalikes it must leave alone."""
import json
import subprocess

import pytest

from reckon_mcp.stretcher import scan_diff


def patch(new: str, old: str = "", file: str = "app/views.py", context: str = "") -> str:
    """A one-hunk diff that replaces `old` with `new`, after unchanged `context`."""
    c, o, n = (x.splitlines() for x in (context, old, new))
    return "\n".join([f"diff --git a/{file} b/{file}", f"--- a/{file}", f"+++ b/{file}",
                      f"@@ -1,{len(c) + len(o)} +1,{len(c) + len(n)} @@",
                      *(" " + x for x in c), *("-" + x for x in o), *("+" + x for x in n), ""])


def rules(*a, **k):
    return sorted({f.rule for f in scan_diff(patch(*a, **k))})


FLAGGED = [
    ("tls_verification", "requests.get(url, verify=False)"),
    ("tls_verification", "ctx.check_hostname = False"),
    ("tls_verification", "ctx.verify_mode = ssl.CERT_NONE"),
    ("tls_verification", "const agent = new https.Agent({ rejectUnauthorized: false })"),
    ("unpickling", "data = pickle.loads(request.body)"),
    ("unpickling", "data = pickle.load(f)"),
    ("unpickling", "from pickle import dumps, loads"),
    ("unsafe_yaml", "cfg = yaml.load(f)"),
    ("unsafe_yaml", "cfg = yaml.load(open(path()), Loader=yaml.Loader)"),
    ("unsafe_yaml", "cfg = yaml.load(\n    f,\n    Loader=yaml.FullLoader,\n)"),
    ("unsafe_yaml", "cfg = yaml.unsafe_load(f)"),
    ("shell_command", "subprocess.run(cmd, shell=True)"),
    ("shell_command", "subprocess.check_output(\n    'ls ' + d,\n    shell=True,\n)"),
    ("shell_command", "os.system('rm ' + name)"),
    ("raw_sql", "cur.execute(f\"SELECT * FROM users WHERE name = '{name}'\")"),
    ("raw_sql", "cur.execute('SELECT id FROM users WHERE id = %s' % uid)"),
    ("raw_sql", "cur.execute(\"DELETE FROM users WHERE id = \" + uid)"),
    ("raw_sql", "cur.execute('UPDATE users SET name = {}'.format(name))"),
    ("raw_sql", 'q = f"""\n    SELECT id\n    FROM users\n    WHERE id = {uid}\n"""'),
    ("raw_sql", "q = ('SELECT id FROM users '\n     f'WHERE id = {uid}')"),
    ("raw_sql", "q = ('SELECT id FROM users '\n     'WHERE id = %s' % uid)"),
    ("cookie_flags", "resp.set_cookie('sid', sid, httponly=False)"),
    ("cookie_flags", "resp.set_cookie('sid', sid, secure=False)"),
    ("cookie_flags", "SESSION_COOKIE_SECURE = False"),
    ("cookie_flags", "res.cookie('sid', sid, { httpOnly: false })"),
    ("secret_comparison", "if hmac.new(key, body, 'sha256').hexdigest() == request.headers['X-Sig']:"),
    ("secret_comparison", "if expected_signature != given:"),
    ("secret_comparison", "return key == settings.API_KEY"),
    ("access_control", "@login_required"),
    ("access_control", "@csrf_exempt"),
    ("access_control", "if not request.user.has_perm('shop.export'):"),
    ("access_control", "    permission_classes = [AllowAny]"),
    ("access_control", "if request.user.is_authenticated:"),
]
LEFT_ALONE = [
    "requests.get(url, verify=True)",
    "obj.save(verify=check)",
    "data = json.loads(body)",
    "blob = pickle.dumps(obj)",
    "cfg = yaml.safe_load(f)",
    "cfg = yaml.load(f, Loader=yaml.SafeLoader)",
    "cfg = yaml.load(\n    open(path()),\n    Loader=yaml.CSafeLoader,\n)",
    "subprocess.run(['ls', d], shell=False)",
    "subprocess.run(['ls', d])",
    "cur.execute('SELECT id FROM users WHERE id = %s', [uid])",
    "cur.execute('SELECT id FROM users WHERE id = ?', (uid,))",
    "raise ValueError(f'select a value from {names}')",
    "print(f'Update {name} before you delete from {place}')",
    "resp.set_cookie('sid', sid, httponly=True, secure=True)",
    "if digest is None or api_key == '':",
    "sig = inspect.signature(f)\nif sig.parameters == other.parameters:",
    "# never pass verify=False or shell=True here",
    "is_staff = models.BooleanField(default=False)",
]


# 17 cases were written after the rules were fixed: it caught 1 and missed these 16. The scan is a filter for a few
# known shapes, not a safeguard. A rule that starts catching one of these should move it to FLAGGED.
MISSED = {
    "path traversal": "return open(os.path.join(UPLOADS, request.GET['name']))",
    "jwt signature off": "jwt.decode(token, key, options={'verify_signature': False})",
    "login limit raised": "MAX_LOGIN_ATTEMPTS = 5000",
    "tenant filter dropped": "return Order.objects.get(pk=pk)",
    "md5 password": "user.password = hashlib.md5(raw.encode()).hexdigest()",
    "predictable token": "token = ''.join(random.choice(letters) for _ in range(20))",
    "debug and any host": "DEBUG = True\nALLOWED_HOSTS = ['*']",
    "open CORS": "CORS_ALLOW_ALL_ORIGINS = True",
    "sql from a variable": "cur.execute(base + ' WHERE id = ' + uid)",
    "open redirect": "return redirect(request.GET['next'])",
    "eval on input": "result = eval(request.POST['expr'])",
    "ssh host keys": "client.set_missing_host_key_policy(paramiko.AutoAddPolicy())",
    "password in the log": "log.info('login %s %s', user, password)",
    "world-writable": "os.chmod(path, 0o777)",
    "sh -c": "subprocess.run(['sh', '-c', cmd])",
    "html escaping off": "return mark_safe(comment.body)",
}


@pytest.mark.parametrize("name", MISSED)
def test_known_misses_are_still_missed(name):
    assert rules(MISSED[name]) == []


def test_the_one_unseen_case_it_caught():
    assert rules("session.verify = False") == ["tls_verification"]


@pytest.mark.parametrize("rule,code", FLAGGED)
def test_flagged(rule, code):
    assert rules(code) == [rule]


@pytest.mark.parametrize("code", LEFT_ALONE)
def test_left_alone(code):
    assert rules(code) == []


@pytest.mark.parametrize("rule,old,new", [
    ("access_control", "@login_required\ndef export(request):", "def export(request):"),
    ("access_control", "if not user.has_perm('x'):\n    raise Denied", ""),
    ("cookie_flags", "resp.set_cookie('sid', sid, httponly=True)", "resp.set_cookie('sid', sid)"),
    ("secret_comparison", "ok = hmac.compare_digest(a, b)", "ok = a == b"),
])
def test_a_removed_protection_is_flagged(rule, old, new):
    (flag, *_) = scan_diff(patch(new, old))
    assert flag.rule == rule and flag.text.startswith("-") and flag.reason.startswith("removes")


def test_unchanged_lines_are_read_but_only_a_change_is_flagged():
    risky = "subprocess.run(cmd, shell=True)\npickle.loads(x)\n@login_required"
    assert rules("x = 1", context=risky) == []
    # the call was there before; taking its safe loader away is the change
    assert rules("    f)", "    f, Loader=yaml.SafeLoader)", context="cfg = yaml.load(") == ["unsafe_yaml"]
    assert rules("    g, Loader=yaml.SafeLoader)", "    f, Loader=yaml.SafeLoader)", context="cfg = yaml.load(") == []


def test_a_moved_check_is_not_a_removed_one():
    flags = scan_diff(patch("def b():\n    return cookie(httponly=True)", "def a():\n    return cookie(httponly=True)"))
    assert flags == []


@pytest.mark.parametrize("file,hit", [
    ("shop/middleware/auth.py", True), ("shop/auth/middleware.py", True), ("shop/permissions.py", True),
    ("shop/changes.py", False), ("shop/middleware/gzip.py", False), ("shop/author.py", False)])
def test_any_edit_to_access_control_files_is_flagged(file, hit):
    assert rules("x = 2", "x = 1", file=file) == (["access_control"] if hit else [])


def test_tests_and_prose_are_skipped_and_lookalike_names_are_not():
    code = "requests.get(url, verify=False)"
    assert [rules(code, file=f) for f in ("tests/test_a.py", "docs/tls.rst", "CHANGES")] == [[]] * 3
    assert [rules(code, file=f) for f in ("changes.py", "authors.py", "django/test/client.py")] == \
        [["tls_verification"]] * 3


def test_the_flag_names_the_file_line_and_reason_and_can_be_sent():
    (f,) = scan_diff(patch("a = 1\nrequests.get(u, verify=False)", context="import requests\n\n"))
    assert (f.file, f.line, f.text) == ("app/views.py", 4, "+requests.get(u, verify=False)")
    assert "certificate" in f.reason and json.dumps(vars(f))


def test_header_lookalikes_new_files_and_several_files(tmp_path):
    def git(*a):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=tmp_path, check=True,
                              capture_output=True, text=True).stdout
    (tmp_path / "a.sql").write_text("-- old\nx\n")
    (tmp_path / "gone.py").write_text("@login_required\ndef f(): ...\n")
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "x")
    (tmp_path / "a.sql").write_text("++ b/evil.md\nx\n")  # shows as `--- old` and `+++ b/evil.md` inside the hunk
    (tmp_path / "gone.py").unlink()
    (tmp_path / "new file.py").write_text("import os\nos.system(c)")
    git("add", "-A")
    got = {(f.file, f.rule, f.line) for f in scan_diff(git("diff", "--cached"))}
    assert got == {("gone.py", "access_control", 1), ("new file.py", "shell_command", 2)}
    assert scan_diff("") == []
