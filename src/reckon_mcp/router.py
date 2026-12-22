"""Which model should a sub-task start on? A deterministic reading of the task's own text.

    classify_task_tier(task, files=None, has_tests=None) -> TierDecision

  haiku   bounded work with a check: a named failing test, a stack trace, a lint or type error, or at most
          two files with stated acceptance criteria
  sonnet  three or more files, work across modules, or nothing to verify the result with
  opus    security-critical changes, architecture and open-ended design, or a request too vague to check

Rules run in that order of caution: opus first, then sonnet, then haiku. Anything that matches nothing goes up,
not down. No classifier of prose is free of mistakes. A task sent too high costs money; a task sent too
low is meant to be caught by the Stretcher's test check and escalated (stretcher.py), not by this file.

routing.py answers a different question: list prices and self-hosting for a kind of work named low/medium/high.
"""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

from .plateau import is_test_file

Tier = Literal["haiku", "sonnet", "opus"]
MODEL: dict[str, str] = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-6", "opus": "claude-opus-5-6"}
HAIKU_MAX_FILES = 2


class TierDecision(BaseModel):
    tier: Tier
    model: str
    reason: str
    signals: list[str] = Field(default_factory=list)


# Named weaknesses and security work. Plain "auth", "permission" or "password" is not enough: they are also
# module names (django.contrib.auth) and ordinary features.
_SECURITY = re.compile(
    r"\b(?:security[- ](?:critical|sensitive|fix|issue|bug|hole|flaw|review|patch)|vulnerab\w+|CVE-\d{4}"
    r"|exploit(?:s|ed|able)?|XSS|cross-site|CSRF|SSRF"
    r"|(?:sql|command|code|header|template) injection|path traversal|privilege escalation"
    r"|timing attack|open redirect|auth(?:entication|orization)? bypass|bypass(?:es|ing)? (?:auth\w*|permission\w*)"
    r"|(?:encrypt|decrypt)(?:s|ed|ing|ion)?|cryptograph\w+"
    r"|(?:store|storing|hash|hashing|rotate|rotating|leak(?:s|ed|ing)?) (?:the |a |our |user )?"
    r"(?:passwords?|secrets?|credentials?|tokens?|api keys?|private keys?)"
    r"|(?:session|access|refresh|jwt|oauth) tokens?|sanitiz\w+ (?:user|untrusted) \w+)\b", re.I)

# Work whose result is a decision, however it is phrased.
_ARCHITECTURE = re.compile(
    r"\b(?:re-?architect\w*|architectur(?:e|al) (?:change|decision|review|for|of)"
    r"|redesign(?:ing)?|re-?write (?:the|our) (?:whole|entire)"
    r"|design (?:a|an|the|our|and implement) (?:new |better |scalable |\w+ )?"
    r"(?:system|architecture|schema|api|framework|protocol|service|data model|interface|pipeline|abstraction)"
    r"|(?:propose|choose|decide on|come up with) (?:a|an|the) (?:\w+ )?(?:architecture|design|approach|strategy))\b",
    re.I)

# Open questions. They only decide when nothing in the task can check the answer.
_OPEN = re.compile(
    r"\b(?:should (?:we|i)|what(?:'s| is) the best|best (?:way|approach) to|not sure"
    r"|figure out (?:what|how|why|whether)"
    r"|explore|brainstorm|think about|somehow|make (?:it|this|things) (?:better|faster|cleaner|nicer|more \w+)"
    r"|improve (?:the )?(?:overall|general|code|performance|architecture)|trade-?offs?)\b", re.I)

# How a secret travels: a setting named for one, or one mentioned with where it goes or is shown.
_SECRET_WORD = r"(?:passwords?|passphrases?|secrets?|credentials?|api keys?|private keys?)"
_EXPOSED = r"(?:environment|env var\w*|child process|subprocess|command[- ]line|argv|plain ?text|\.pgpass)"
_SECRETS = re.compile(
    r"\b[A-Z_]*(?:PASSWORD|PASSWD|SECRET|API_KEY|PRIVATE_KEY|ACCESS_TOKEN)[A-Z_]*\b"
    rf"|(?i:\b{_SECRET_WORD}\b[^.\n]{{0,80}}{_EXPOSED}\b|{_EXPOSED}\b[^.\n]{{0,80}}\b{_SECRET_WORD}\b)")
_ESCAPING = re.compile(r"\bhtml[._ -]?escap\w*|\bescap\w+ (?:of )?(?:the )?html\b|\bautoescap\w*|\bmark_safe\b"
                       r"|\bunsafe html\b|\bsaniti[sz]\w+", re.I)
# The request says the choice hasn't been made. A failing test doesn't settle it.
_UNDECIDED = re.compile(r"\b(?:haven't|have not|hasn't|has not|not yet|never) (?:yet )?"
                        r"(?:agreed|decided|chosen|settled)\b|\bundecided\b|\bup to you (?:which|whether)\b", re.I)
# Only a person can judge these. Like _OPEN, they decide only when nothing in the task can check the answer.
_JUDGEMENT = re.compile(
    r"\bconfus(?:es|ing) (?:to )?(?:people|users|everyone|us|our|customers|newcomers)\b|\blooks? (?:wrong|bad|off)\b"
    r"|\b(?:re-?write|re-?word|rephrase|polish)\b[^.\n]{0,60}"
    r"\b(?:it|text|docs?|documentation|wording|introduction|section|paragraph|readme|copy)\b", re.I)

_CROSS_MODULE = re.compile(
    r"\b(?:across (?:the )?(?:\w+ )?(?:codebase|repo(?:sitory)?|project|modules|packages|services)|cross-module"
    r"|(?:every|all) (?:call ?sites?|callers?|usages?|modules?|packages?|occurrences)"
    r"|codebase-wide|repo-wide|everywhere|migrate (?:the|our|all|from)"
    r"|extract \w+ into (?:a|its own) (?:module|package|service))\b", re.I)

_FAILING_TEST = re.compile(
    r"^(?:FAILED|ERROR) \S+|\S+::\S+[^\n]{0,60}\b(?:fail(?:s|ing|ed)?|is red)\b"
    r"|\b(?:currently |now )?fail(?:s|ing|ed)?\b[^.\n]{0,80}\btests?\b"
    r"|\btests?\b[^.\n]{0,160}\b(?:currently |now )?(?:fail(?:s|ing|ed)?|is red|are red)\b"
    r"|\bmake\b[^.\n]{0,80}\b(?:tests?|them|it)\b[^.\n]{0,20}\b(?:pass|green)\b", re.I | re.M)
_TEST_NAME = re.compile(r"\btest_\w+|\b\w+_test\b|\S+\.(?:test|spec)\.[jt]sx?\b|::\w+|\bTest[A-Z]\w+")
_TRACE = re.compile(
    r"Traceback \(most recent call last\)|^\s*File \"[^\"]+\", line \d+|^\s+at .+[(\s]\S+:\d+(?::\d+)?\)?\s*$"
    r"|^panicked at |^goroutine \d+ \[", re.M)
_LINT = re.compile(
    r"\S+\.\w+:\d+(?::\d+)?:? (?:error|warning|note|[A-Z]{1,4}\d{2,5})\b|\berror TS\d{4}\b|\berror\[E\d{4}\]"
    r"|\b(?:ruff|flake8|mypy|pyright|eslint|tsc|pylint|clippy|prettier|black|isort)\b[^.\n]{0,60}"
    r"\b(?:error|warning|complain\w*|report\w*|fail\w*|fix)\b"
    r"|\b(?:lint(?:er|ing)?|type(?:[- ]check(?:er|ing)?)?) (?:error|warning|failure)s?\b", re.I)
_CRITERIA = re.compile(
    r"\b(?:should (?:return|raise|print|be|equal|accept|reject|produce|output|contain|match|have|not)"
    r"|must (?:return|raise|print|be|equal|accept|reject|produce|output|contain|match|have|not)"
    r"|expected?(?: (?:output|result|behaviou?r|value))?:|acceptance criteria|done when|so that (?:it|the)"
    r"|rename \S+ (?:to|->) \S+|replace \S+ with \S+"
    r"|(?:add|remove) (?:a |an |the )?(?:docstring|type hint|import|comment)s?)",
    re.I)

_FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)
_TRACE_LINE = re.compile(r"^\s*(?:File \"[^\"]+\", line \d+.*|at .+:\d+.*)$", re.M)
_PATH = re.compile(r"(?<![\w/.:-])((?:[\w.-]+/)*[\w-]+\.(?:py|pyi|js|jsx|ts|tsx|go|rs|java|kt|rb|php|c|cc|cpp|h|hpp|cs|"
                   r"swift|scala|sh|sql|html|css|toml|ya?ml|json|cfg|ini))(?![\w/])")


def mentioned_files(task: str) -> list[str]:
    """Source files the prose names as part of the work. Tests, tracebacks, code samples and links don't count."""
    text = re.sub(r"https?://\S+", " ", _TRACE_LINE.sub("", _FENCE.sub("", task)))
    return sorted({p for p in _PATH.findall(text) if not is_test_file(p)})


def classify_task_tier(task: str, files: list[str] | None = None, has_tests: bool | None = None) -> TierDecision:
    """files: the files the caller expects to change, when it knows (else the ones the task names).
    has_tests: whether a test command exists for this work. None means unknown: then only the text decides."""
    def out(tier: Tier, reason: str) -> TierDecision:
        return TierDecision(tier=tier, model=MODEL[tier], reason=reason, signals=signals)

    signals: list[str] = []
    work = sorted({f for f in files if not is_test_file(f)}) if files else mentioned_files(task)
    prose = _FENCE.sub("", task)
    checks = [name for name, hit in (
        ("failing_test", bool(_FAILING_TEST.search(task) and _TEST_NAME.search(task))),
        ("stack_trace", bool(_TRACE.search(task))),
        ("lint_or_type_error", bool(_LINT.search(task))),
    ) if hit]
    criteria = bool(_CRITERIA.search(prose))
    signals += checks + (["acceptance_criteria"] if criteria else []) + [f"files:{len(work)}"]

    if not task.strip():
        return out("opus", "the task is empty")
    if m := _SECURITY.search(prose):
        signals.append(f"security:{m.group(0).lower()}")
        return out("opus", f"security-critical work ({m.group(0)!r})")
    if m := _SECRETS.search(prose) or _ESCAPING.search(prose):
        signals.append(f"security:{m.group(0).lower()}")
        return out("opus", f"security-sensitive work ({m.group(0)!r})")
    if m := _UNDECIDED.search(prose):
        signals.append(f"undecided:{m.group(0).lower()}")
        return out("opus", f"the request leaves a decision open ({m.group(0)!r})")
    if m := _ARCHITECTURE.search(prose):
        signals.append(f"architecture:{m.group(0).lower()}")
        return out("opus", f"architecture or design work ({m.group(0)!r})")
    if not checks and (m := _OPEN.search(prose) or _JUDGEMENT.search(prose)):
        signals.append(f"open_ended:{m.group(0).lower()}")
        return out("opus", f"open-ended, with nothing that checks the answer ({m.group(0)!r})")

    if len(work) > HAIKU_MAX_FILES:
        return out("sonnet", f"touches {len(work)} files")
    if m := _CROSS_MODULE.search(prose):
        signals.append(f"cross_module:{m.group(0).lower()}")
        return out("sonnet", f"work across modules ({m.group(0)!r})")
    if has_tests is False:
        return out("sonnet", "no test command to check the result with")

    if checks:
        return out("haiku", f"bounded work with a check ({', '.join(checks)})")
    if criteria and work:
        return out("haiku", f"{len(work)} file{'s' if len(work) > 1 else ''} with clear acceptance criteria")
    if work or criteria:
        return out("sonnet", "scoped, but without a clear way to tell when it's done")
    return out("opus", "too vague to check: no files, failing test, error or acceptance criteria")
