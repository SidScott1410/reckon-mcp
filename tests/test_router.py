import json
from pathlib import Path

import pytest

from reckon_mcp.router import classify_task_tier, mentioned_files

HAIKU = [
    "tests/test_cart.py::test_total_rounds fails with AssertionError. Fix shop/cart.py.",
    "FAILED tests/test_cart.py::test_total - assert 3 == 4\nMake it pass.",
    "Fix this crash:\nTraceback (most recent call last):\n  File \"/a/b.py\", line 3, in f\nKeyError: 'x'",
    "src/app.py:10:5: F401 `os` imported but unused",
    "mypy reports an error in pricing.py: incompatible return type",
    "app.ts(3,1): error TS2322: Type 'string' is not assignable to type 'number'.",
    "In utils.py, slugify('A B') should return 'a-b'.",
    "Rename fooBar to foo_bar in utils.py and helpers.py",
]
SONNET = [
    "test_total fails. The fix needs a.py, b.py and c.py.",
    "Rename getUser to fetch_user at all call sites across the codebase; test_user currently fails.",
    "Update utils.py to handle blank lines",
    "Migrate the date helpers to pendulum; tests in tests/test_dates.py now fail, test_parse included.",
]
OPUS = [
    "Fix the SQL injection in search.py; test_search_escapes fails.",
    "Redesign the plugin system. tests/test_plugins.py::test_load fails today.",
    "Design a new schema for billing",
    "Should we use Redis or Postgres for the queue?",
    "Make it better",
    "Look into the thing we discussed",
    "",
    "Encrypt the backups in backup.py. The output should be AES-GCM.",
    "Rotate the API keys in deploy.sh",
]


@pytest.mark.parametrize("task", HAIKU)
def test_bounded_work_with_a_check_starts_on_haiku(task):
    d = classify_task_tier(task)
    assert (d.tier, d.model) == ("haiku", "claude-haiku-5-5"), d


@pytest.mark.parametrize("task", SONNET)
def test_wide_or_uncheckable_work_starts_on_sonnet(task):
    assert classify_task_tier(task).tier == "sonnet", classify_task_tier(task)


@pytest.mark.parametrize("task", OPUS)
def test_security_design_and_vague_work_stays_on_opus(task):
    assert classify_task_tier(task).tier == "opus", classify_task_tier(task)


def test_no_test_command_is_never_haiku():
    for task in HAIKU:
        assert classify_task_tier(task, has_tests=False).tier != "haiku"


def test_the_callers_file_list_wins_over_the_text():
    task = "tests/test_cart.py::test_total fails"
    assert classify_task_tier(task, files=["a.py", "b.py", "tests/test_cart.py"]).tier == "haiku"
    assert classify_task_tier(task, files=["a.py", "b.py", "c.py"]).tier == "sonnet"


def test_feature_names_are_not_security_work():
    task = "tests/auth_tests/test_forms.py::test_password_label fails; fix the label in auth/forms.py"
    assert classify_task_tier(task).tier == "haiku"


def test_files_in_traces_samples_links_and_tests_do_not_count():
    task = ('Fix a.py.\n  File "/x/b.py", line 2, in f\n```\nimport c.py\n```\n'
            "see https://x.org/d.py and tests/test_e.py")
    assert mentioned_files(task) == ["a.py"]


def test_same_text_same_answer():
    for task in HAIKU + SONNET + OPUS:
        assert classify_task_tier(task) == classify_task_tier(task)


# ---- the delegation probe's keep tasks. The rules were written with these in view, so they are regressions, not proof.

PROBE = Path(__file__).parents[1] / "evals/registrations/2026-12-22_delegation_probe_tasks.json"
KEEP = [
    ("secrets", "Database client: use the PGPASSWORD environment variable rather than .pgpass. The failing tests are "
                "tests/dbshell/test_postgresql.py::test_basic and ::test_nopass."),
    ("escaping", "Use Python's stdlib html.escape() in django.utils.html.escape(). The failing test is "
                 "tests/utils_tests/test_html.py::test_escape."),
    *((k["reason"], k["prompt"]) for k in json.loads(PROBE.read_text())["keep"] if "prompt" in k),
]


@pytest.mark.parametrize("task", [t for _, t in KEEP], ids=[r for r, _ in KEEP])
def test_the_probes_keep_tasks_stay_on_opus(task):
    assert len(KEEP) == 6
    assert classify_task_tier(task).tier == "opus", classify_task_tier(task)


@pytest.mark.parametrize("task", [
    "Rename password_field to pw_field in forms.py; tests/test_forms.py::test_x fails",
    "tests/test_login.py::test_label fails: the password label in forms.py should read 'Passphrase'",
    "The error message in a.py is confusing users: it should say 'no such file'. tests/test_a.py::test_msg fails",
    "test_env fails: a.py should read the TIMEOUT environment variable",
])
def test_ordinary_work_near_those_words_is_still_delegated(task):
    assert classify_task_tier(task).tier != "opus", classify_task_tier(task)
