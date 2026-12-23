"""The server as a client sees it, on the current protocol and on the older handshake."""
import hashlib
import json
from pathlib import Path

import anyio
import pytest
from mcp import Client
from mcp.extensions.skills.client import SkillsClientExtension
from mcp_types import ElicitResult

from reckon_mcp import server
from reckon_mcp.synthetic import bash_retry_loop

MODES = ["auto", "legacy"]


def run(fn, mode, answer=None):
    asked = []

    async def on_ask(_ctx, params):
        asked.append(params.message)
        return ElicitResult(action=answer, content={"apply": True} if answer == "accept" else None)

    async def go():
        async with Client(server.mcp, mode=mode, elicitation_callback=on_ask if answer else None,
                          extensions=[SkillsClientExtension()]) as c:
            return await fn(c)

    return anyio.run(go), asked


def payload(res):
    assert not res.is_error, res
    return res.structured_content or json.loads(res.content[0].text)


def test_the_skill_is_declared_listed_and_served_with_its_digest():
    async def go(c):
        skills = c.extension(SkillsClientExtension)
        (listed,) = (await skills.list_skills()).skills
        got = (await skills.get_skill(listed.uri)).skill
        return listed, got, (await skills.read_file(listed, listed.uri)).text  # read_file checks the digest

    (listed, got, text), _ = run(go, "auto")
    on_disk = Path(server.__file__).parent / "skills/rate-limit-stretcher/SKILL.md"
    assert listed == got and listed.name == "rate-limit-stretcher" and "stretch_delegate" in listed.description
    assert listed.resources[0].digest == "sha256:" + hashlib.sha256(on_disk.read_bytes()).hexdigest()
    assert text == on_disk.read_text()


@pytest.fixture
def looped(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    (project / "CLAUDE.md").write_text("# Mine\n")
    bash_retry_loop().write(tmp_path / "projects" / "p" / "a.jsonl")
    return project


def heal(project):
    return lambda c: c.call_tool("heal_guardrails", {"project_dir": str(project), "all_projects": True})


@pytest.mark.parametrize("mode", MODES)
def test_heal_shows_the_exact_diff_and_writes_only_on_accept(looped, mode):
    res, asked = run(heal(looped), mode, "accept")
    out = payload(res)
    assert out["status"] == "applied" and len(asked) == 1
    assert out["diff"] in asked[0] and "+## Learned Guardrails (Reckon)" in out["diff"]
    text = (looped / "CLAUDE.md").read_text()
    assert text.startswith("# Mine\n") and all(ln[1:] in text for ln in out["diff"].splitlines() if ln[:2] == "+-")
    assert payload(run(heal(looped), mode, "accept")[0])["status"] == "nothing_to_do"


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("answer,status", [("decline", "declined"), ("cancel", "declined"), (None, "preview")])
def test_heal_writes_nothing_without_a_yes(looped, mode, answer, status):
    out = payload(run(heal(looped), mode, answer)[0])
    assert out["status"] == status and out["diff"] and not out["written"]
    assert (looped / "CLAUDE.md").read_text() == "# Mine\n"


@pytest.mark.parametrize("mode", MODES)
def test_delegate_refuses_cleanly(tmp_path, mode):
    async def go(c):
        return await c.call_tool("stretch_delegate", {"task": "Fix a.py", "project_dir": str(tmp_path)})

    assert payload(run(go, mode)[0])["status"] == "refused"


def test_tool_inputs_do_not_expose_internals():
    async def go(c):
        return {t.name: set(t.input_schema["properties"]) for t in (await c.list_tools()).tools}

    tools, _ = run(go, "auto")
    assert tools["heal_guardrails"] == {"project_dir", "all_projects"}
    assert tools["stretch_delegate"] == {"task", "verify_command", "files", "project_dir", "may_edit_tests",
                                         "restore_on_handback"}


def test_only_the_delegate_tool_asks_to_be_loaded_up_front():
    """Claude Code reads this mark; test_real_cli.py shows that it works. The other tools stay deferred."""
    async def go(c):
        return {t.name for t in (await c.list_tools()).tools if (t.meta or {}).get("anthropic/alwaysLoad")}

    assert run(go, "auto")[0] == run(go, "legacy")[0] == {"stretch_delegate"}


SKILL = (Path(server.__file__).parent / "skills/rate-limit-stretcher/SKILL.md").read_text()
TOOL = server.mcp._tool_manager.get_tool("stretch_delegate").description


@pytest.mark.parametrize("mode", MODES)
def test_the_client_gets_the_servers_instructions(mode):
    async def go(c):
        return c.instructions

    assert run(go, mode)[0] == server.INSTRUCTIONS and len(server.INSTRUCTIONS) < 2000


@pytest.mark.parametrize("text", [server.INSTRUCTIONS, SKILL], ids=["instructions", "skill"])
def test_the_delegation_rule_has_its_trigger_its_exceptions_and_no_small_fix_loophole(text):
    flat = " ".join(text.split())
    for part in ("named failing test, a traceback, or a bounded bug or feature that a command can verify",
                 "before you open or edit any source file", "A small or familiar fix is not an exception",
                 "the user gave you the exact code edit to make", "security", "permissions", "architecture or design",
                 "the requirements are ambiguous or undecided, even if a test fails"):
        assert part in flat
    for loophole in ("few lines", "small fix", "costs more than doing it", "already know"):
        assert loophole not in flat.lower()


@pytest.mark.parametrize("text", [server.INSTRUCTIONS, SKILL], ids=["instructions", "skill"])
def test_both_texts_say_to_conclude_after_solved_and_to_judge_flags(text):
    flat = " ".join(text.replace("Don't", "Do not").replace("don't", "do not").split())
    flat = flat.replace("do not", "Do not")
    assert "is the whole change" in flat and "once" in flat
    assert "conclude in that same reply. Do not re-run the tests" in flat and "one sentence" in flat
    assert "Do not rewrite a passing fix, and Do not run the entire test suite, unless the diff shows" in flat
    assert "needs_review" in flat and "`flags`" in flat and "tell the user what was flagged" in flat


def test_the_tools_own_description_agrees():
    flat = " ".join(TOOL.split())
    assert "Call it on your first turn, before opening or editing source files" in flat and "needs_review" in flat
    assert "few lines" not in flat
