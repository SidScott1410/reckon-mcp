"""Is money still buying progress, when there are no tests to say so?

`Progress` reads tool calls in order and scores each stretch of spending (a tranche) from what it left behind.

Counts for:
  - code or text lines that are new and still there when the tranche ends: 1 each. Blank lines and comments don't
    count, and neither does a line the session has already written or removed once, so A -> B -> A -> B scores once.
    A removed line counts too: deleting dead code is work. Only net change counts: rewriting its own new lines again and
    again, in a different way each time, leaves the project no further along than the first try did
  - functions, classes, headings and files among them: 2 each
  - linter or type-checker findings (ruff, mypy, pyright, tsc, eslint) below the lowest count so far: 2 each
  - a new shell command that writes project files, whose lines can't be seen: 3
  - looking at something new: 1 each, but only if the tranche before wasn't already all looking

Files the session made only to try something out are looking, not building. A new file is taken for one if the session
runs it, or only such files use it, and nothing else refers to it: no other file in the project, not the user's own
words, no `git add`. If the user asked for scripts, every one counts. The first script a session makes and runs counts
too, since it may be the job itself, unless it fails twice and never works. After that, a script written just before a
checkpoint and not run yet gets its credit at the next one, if it turns out to be used.

In a project on disk, "used" is read from the code instead (reachability.py). A new file, function, class or method
counts only if something that was there before the session leads to it: an import, a call, an entry point. What nothing
uses scores nothing, even the first script and even if it was committed, until something does. Neither does running it,
and a script the session keeps outside the project is treated the same. The user's own words still count as a use.

Going round in circles on one file scores nothing either: several edits of it in one tranche, most of what they wrote
overwritten again by the next one, and no function or class more to show for it. Three edits are enough if only values
and comments differ at the end, REWRITES otherwise.

Counts against:
  - the same file slice read again unchanged, or the same lookup or check run again with nothing edited since: 1 each
  - an edit that only goes back to something the session had before, and `git checkout` or `git restore`: 3 each
  - a command that fails with a message it has given before, although the project has changed since: 3 each

At 0 or below, the tranche is flat. `Gate` turns that into a decision. At each checkpoint, if the tranche was flat and
under a quarter of it went on calls the ledger can verify, it first sends the agent a brief. If the next tranche is flat
too, it ends the session only if neither tranche left anything behind, no commit either, and over half of what they cost
was churn: going back and forth, repeating, throwaway scripts, edits after which a check failed the same way. Otherwise
it sends a stronger warning. So looking at new things never ends a session, however long it goes on; only the budget
does. Reaching the budget sends a brief whatever the score, and ends the session a few calls later.

What this can't see: whether the new lines are any good, or wanted. An agent that keeps adding code nobody
asked for to the project, and connects it, scores well. It also can't tell a research task, which leaves no edits, from
one that is going nowhere. That is why the gate is off unless RECKON_AUTONOMY_BUDGET_USD or RECKON_TRANCHE_USD is set.

If the session ran tests, they are the better measure: the score is None and only the budget can stop it.
"""
from __future__ import annotations

import json
import math
import os
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from typing import TYPE_CHECKING

from . import reachability
from .plateau import EDIT_TOOLS, edited_path, outside

if TYPE_CHECKING:
    from .ledger import ToolCall, Trajectory

Tree = Callable[[str], str]  # a project's folder -> where to read it
MIN_VERIFIED = 0.25
MAX_CHURN = 0.5  # of the spend in two flat tranches, before the gate may end the session
MIN_CALLS = 4  # a dear reply or two can cross a checkpoint before there is anything to judge
REWRITES = 4  # edits of one file in one tranche, before they can be going round in circles
MAX_REWRITTEN = 0.6  # of the lines those edits wrote or took out, how many were changed again
JUDGED = 8  # checkpoints, the last ones, for which the project is searched: each can take a second in a big one
LAST_CALLS = 3  # after the budget brief, to finish the sentence
VERIFIED = ("test_pass", "clean_edit", "clean_write", "resolved_error")

_HASH = (".py", ".sh", ".bash", ".zsh", ".rb", ".yaml", ".yml", ".toml", ".cfg", ".ini", ".r", ".pl", ".tf")
_SLASH = (".js", ".jsx", ".ts", ".tsx", ".c", ".h", ".cc", ".cpp", ".hpp", ".java", ".go", ".rs", ".swift", ".kt",
          ".cs", ".scala", ".php", ".css", ".scss")
_NOT_RUN = (".yaml", ".yml", ".toml", ".cfg", ".ini", ".tf", ".css", ".scss", ".h", ".hpp")
_DASH = (".sql", ".lua", ".hs")
_SYMBOL = re.compile(r"(?:(?:export |default |public |private |static |async |pub )*"
                     r"(?:def|class|function|func|fn|interface|struct|enum|trait|type)\s+\w|#{1,6} \S)")
_DOCSTRING = re.compile(r'^[ \t]*[rRuU]?("""|\'\'\').*?\1[ \t]*$', re.S | re.M)

_CHECKER = re.compile(r"(?:^|[\s;&|(/])(ruff|mypy|pyright|tsc|eslint|flake8|pylint)\b(?!\s+format\b)")
_CLEAN = re.compile(r"All checks passed!|Success: no issues found|^0 errors\b|no problems found", re.M)
_FOUND = re.compile(r"\bFound (\d+) errors?\b|✖ (\d+) problems?\b|^(\d+) errors?,", re.M)
_TSC = re.compile(r"\berror TS\d+:")

_WRITES = re.compile(r"\bsed\s+(?:-\w+\s+)*-i|\bperl\s+-\w*i|\btee\s+(?!/dev/|/tmp/|/private/tmp/)[\w./~-]"
                     r"|\bgit\s+(?:mv|rm|apply)\b|(?:^|[;&|]\s*)(?:mv|cp|patch)\s|\s--fix\b|\s--write\b"
                     r"|\bruff\s+format\b(?!.*--(?:check|diff))|(?:^|[;&|]\s*)(?:black|isort)\s(?!.*--check)"
                     r"|\.write_text\(|\bopen\([^)\n]*['\"][wax]b?['\"]", re.M)
_REDIRECT = re.compile(r"(?<![\d&<>=-])>>?\s*(?!&)(?!/dev/|/tmp/|/private/tmp/)([\w./~-]+)")
_QUOTED = re.compile(r"(>\s*)?('[^']*'|\"(?:\\.|[^\"\\])*\")")
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1([^\n]*)\n.*?(?:\n\s*\2[ \t]*(?=\n|$)|$)", re.S)
_RUN = re.compile(r"(?:^|[;&|(]\s*|\s)(?:(?:\S*/)?(?:python[\d.]*|node|deno run|bun|tsx|ruby|perl|php|Rscript|bash|zsh"
                  r"|sh|go run|gcc|g\+\+|cc|clang|clang\+\+|rustc|javac)\s+([^;&|\n]*)|(\.{0,2}/[\w./-]+))")
_SCRATCH = re.compile(r"(?:/private)?/(?:tmp|var/folders|var/tmp)/")
_HEREDOC_FILE = re.compile(r"\bcat\s*(?:>\s*(?P<a>[\w./~-]+)\s*<<-?\s*(['\"]?)(?P<e>\w+)\2"
                           r"|<<-?\s*(['\"]?)(?P<f>\w+)\4\s*>\s*(?P<b>[\w./~-]+))[ \t]*\n"
                           r"(?P<text>.*?)\n[ \t]*(?:(?P=e)|(?P=f))[ \t]*(?=\n|$)", re.S)
_COPY = re.compile(r"(?:^|[;&|]\s*)(?:cp|mv)\s+(?:-\w+\s+)*([\w./~-]+)\s+([\w./~-]+)")
_COMMIT = re.compile(r"\bgit\s+(?:-\S+\s+)*commit\b")
_WANTS_SCRIPTS = re.compile(r"\b(?:write|create|add|build|make|generate)\W+(?:\w+\W+){0,6}?"
                            r"(?:scripts?|CLIs?|command[- ]line tools?)\b",
                            re.I)
_WANTS_PROGRAM = re.compile(r"\b(?:write|create|add|build|make|generate|implement|scaffold|set up)\W+(?:\w+\W+){0,4}?"
                            r"(?:apps?|applications?|services?|packages?|projects?|games?|tools?|sites?|websites?"
                            r"|librar(?:y|ies)|programs?|servers?|bots?|prototypes?|demos?|examples?|benchmarks?)\b",
                            re.I)
_GIT_KEEPS = re.compile(r"\bgit\s+(?:add\s+([^;&|\n]+)|commit\s+(?:-\w*a|--all))")
_USES = re.compile(r"\b(?:import|from|require|include|source|mod|use)\b")
_TIMES = re.compile(r"\b\d+(?:\.\d+)?\s*(?:ms|s|secs?|seconds?|minutes?)\b"
                    r"|\b0x[0-9a-f]+\b|\b\d+:\d\d(?::\d\d)?\b")
_RESTORE = re.compile(r"\bgit\s+(?:checkout|restore)\s+(?:--\s+|HEAD\s+(?:--\s+)?)?((?:[\w./-]+(?:\s+|$))+)$")
_RESTORE_ALL = re.compile(r"\bgit\s+(?:stash\b(?!\s+(?:pop|apply|list|show))|reset\s+--hard)")


_POP = re.compile(r"\bgit\s+stash\s+(?:pop|apply)\b")


def diagnostics(command: str, output: str) -> int | None:
    """How many findings a linter or type checker reported, or None if this wasn't one or its count isn't there."""
    if not _CHECKER.search(command or ""):
        return None
    if found := _FOUND.findall(output or ""):
        return int(next(x for x in found[-1] if x))
    if n := len(_TSC.findall(output or "")):
        return n
    return 0 if _CLEAN.search(output or "") else None


def _elsewhere(path: str, root: str) -> bool:
    """Not part of any project: temporary files, and Claude Code's own. A session can work in another folder than the
    one it was started in, so a path outside `root` still counts."""
    own = os.path.expanduser("~/.claude/")
    return outside(path, root) and bool(_SCRATCH.match(path) or path.startswith((own, os.environ.get("TMPDIR") or own)))


def _shell_only(raw: str) -> str:
    """The command without here-document bodies and quoted text, where `>` isn't a redirect."""
    return _QUOTED.sub(lambda m: m[1] + m[2][1:-1] if m[1] else "''", _HEREDOC.sub(r"<<\2\3", raw))


def _names(path: str, word: str) -> bool:
    """Does this word of a command mean that file?"""
    word = word.strip("'\"")
    while word.startswith("./"):
        word = word[2:]
    return bool(word) and (path == word or path.endswith("/" + word.lstrip("/")))


def meaningful(path: str, text: str) -> list[str]:
    """The lines that say something, with spacing evened out, so that reformatting isn't new."""
    ext = os.path.splitext(path)[1].lower()
    mark = "#" if ext in _HASH else ("//", "/*", "*") if ext in _SLASH else "--" if ext in _DASH else None
    if ext == ".py":
        text = _DOCSTRING.sub("", text)
    lines = (" ".join(x.split()) for x in text.splitlines())
    return [x for x in lines if x and not (mark and x.startswith(mark))]


def _changed(c: ToolCall, path: str) -> tuple[list[str], list[str]]:
    """(lines taken out, lines put in) by an edit. Claude Code's own patch has whole lines, so it comes first."""
    inp, meta = c.input, c.result_meta
    hunks = meta.get("structuredPatch")
    if isinstance(hunks, list) and hunks:
        lines = [str(x) for h in hunks if isinstance(h, dict) for x in h.get("lines") or []]
        old, new = ("\n".join(x[1:] for x in lines if x[:1] in (" ", s)) for s in "-+")
    elif c.name == "Write":
        old, new = meta.get("originalFile") or "", inp.get("content") or ""
    elif c.name == "NotebookEdit":
        old, new = "", inp.get("new_source") or ""
    else:
        edits = [e for e in inp.get("edits") or [inp] if isinstance(e, dict)]
        old, new = ("\n".join(str(e.get(k) or "") for e in edits) for k in ("old_string", "new_string"))
    a, b = Counter(meaningful(path, str(old))), Counter(meaningful(path, str(new)))
    return list(a - b), list(b - a)


def _text_after(c: ToolCall, path: str, before: str | None) -> str | None:
    """The whole file after this edit, or None if that can't be told."""
    inp = c.input
    if c.name == "Write":
        return str(inp.get("content") or "")
    text = c.result_meta.get("originalFile")
    text = text if isinstance(text, str) else before
    if text is None or c.name == "NotebookEdit":
        return None
    for e in inp.get("edits") or [inp]:
        old, new = (str(e.get(k) or "") for k in ("old_string", "new_string")) if isinstance(e, dict) else ("", "")
        if old and old not in text:
            return None
        text = text.replace(old, new) if e.get("replace_all") else text.replace(old, new, 1) if old else new
    return text


def found(calls: list[ToolCall]) -> dict[str, str | None]:
    """The files a session edited, as they were before its first edit. None for one that it made."""
    out: dict[str, str | None] = {}
    for c in calls:
        path = edited_path(c.name, c.input) if c.name in EDIT_TOOLS else ""
        if not path or path in out or c.is_error or c.refused or not c.has_result:
            continue
        original = c.result_meta.get("originalFile")
        if isinstance(original, str):
            out[path] = original
        elif c.name == "Write" and c.result_meta.get("type") == "create":
            out[path] = None
    return out


@dataclass
class Tranche:
    new_lines: int = 0
    reworked_lines: int = 0  # new, but in place of the session's own earlier ones: no credit
    new_symbols: int = 0
    new_files: int = 0
    diagnostics_fixed: int = 0
    shell_writes: int = 0
    explored: int = 0
    explored_counts: bool = True  # False when the tranche before was all looking too
    rereads: int = 0
    repeated_checks: int = 0
    rollbacks: int = 0
    same_failures: int = 0  # a check that fails as it did before, whatever was changed in between
    tryouts: int = 0  # files made only to try something: no credit
    unused: int = 0  # new files, functions, classes and methods that nothing in the project uses: no credit
    unused_names: list[str] = field(default_factory=list)  # some of them, for the brief
    circled: int = 0  # files edited over and over with nothing more in them at the end: no credit
    commits: int = 0
    churn_usd: float = 0.0  # spent on calls that got the session nowhere new
    spent_usd: float = 0.0
    verified_usd: float = 0.0

    @property
    def built(self) -> int:
        return (self.new_lines + 2 * (self.new_symbols + self.new_files + self.diagnostics_fixed)
                + 3 * self.shell_writes)

    @property
    def score(self) -> int:
        return (self.built + (self.explored if self.explored_counts else 0)
                - self.rereads - self.repeated_checks - 3 * (self.rollbacks + self.same_failures))

    @property
    def verified_share(self) -> float:
        return self.verified_usd / self.spent_usd if self.spent_usd > 0 else 0.0

    @property
    def flat(self) -> bool:
        return self.score <= 0 and self.verified_share < MIN_VERIFIED

    @property
    def left_nothing(self) -> bool:
        return not (self.built or self.commits)

    def as_dict(self) -> dict:
        return {**asdict(self), "score": self.score, "verified_share": round(self.verified_share, 4), "flat": self.flat,
                "spent_usd": round(self.spent_usd, 6), "churn_usd": round(self.churn_usd, 6),
                "verified_usd": round(self.verified_usd, 6)}


class Progress:
    """Feed it a session's calls in order, already labelled by ledger.classify; `close` scores what came since."""

    def __init__(self, root: str = "", asked: str = "", tree: Tree | None = None,
                 before: dict[str, str | None] | None = None) -> None:
        self.root = root
        self.asked = asked  # what the user wrote
        self.tree = tree  # where the project is on disk, or None to go by the session's own words only
        self.before = before or {}  # the files the session edits at any time, as it found them
        self.text = dict(self.before)  # and as they are now
        self.last_text: dict[str, str | None] = {}  # of those that a shell command may have changed
        self.symbols: dict[str, int] = {}  # per file, how many of its new definitions are used
        self.verdict: tuple[set[str], set[str], dict[str, Counter]] | None = None  # of the last checkpoint
        self.uncounted: dict[str, int] = {}  # per file, lines in new definitions that nothing uses
        self.delta: dict[str, Counter] = {}  # per file, how each line's count differs from the start
        self.born: set[tuple[str, int, str]] = set()  # (file, added or removed, line) the session has done before
        self.created: dict[str, int] = {}  # file the session made -> the call it was made in
        self.aside: set[str] = set()  # files it made outside the project
        self.ran: dict[str, None] = {}  # those of them it ran, in order
        self.outcomes: dict[str, list[bool]] = {}  # and whether each run worked
        self.said: set[tuple[str, str]] = set()  # (command, what it printed)
        self.kept: set[str] = set()  # those of them that went into git
        self.added: dict[str, list[str]] = {}  # every line it put into each file
        self.unpaid: dict[tuple[str, int, str], int] = {}  # lines of tryouts, for if they turn out to be wanted
        self.size: dict[str, int] = {}  # per file, what it added to `peak`
        self.stashed: dict[str, Counter] = {}  # work that `git stash` put away, until it is popped
        self.failures: dict[str, dict[str, int]] = {}  # per command, each way it failed -> the project's version then
        self.best: dict[str, int] = {}  # fewest findings per checker command
        self.seen: dict[str, tuple] = {}  # reads, lookups and checks -> what the project was then
        self.version = 0  # goes up with every change to the project
        self.file_version: Counter = Counter()
        self.shell: set[str] = set()
        self.peak = 0  # the most lines that differed from the start at any checkpoint
        self.looking = False  # was the last tranche all looking?
        self._start()

    def _start(self) -> None:
        self.t = Tranche()
        self.fresh: dict[tuple[str, int, str], int] = {}  # what this tranche did first -> the call that did it
        self.made: set[str] = set()
        self.wrote: list[str | None] = []  # shell commands that write: the file, where it can be read off
        self.checks_passed: set[int] = set()
        self.calls: list[ToolCall] = []
        self.churn: set[int] = set()  # calls
        self.looks: set[int] = set()  # calls that looked at something new
        self.edits: set[int] = set()
        self.rewrites: dict[str, list[int]] = {}  # file -> the edits of it
        self.written: Counter = Counter()  # file -> lines those edits put in or took out
        self.at_start = {p: Counter(d) for p, d in self.delta.items()}
        self.text_at_start = dict(self.text)
        self.runs: list[tuple[int, str]] = []  # (call, file of its own that it made or ran)

    def _survives(self, key: tuple[str, int, str]) -> bool:
        path, sign, line = key
        return self.delta.get(path, Counter())[line] * sign > 0

    def _touch(self, path: str) -> None:
        self.version += 1
        self.file_version[path] += 1

    def _edit(self, c: ToolCall) -> None:
        path = edited_path(c.name, c.input)
        if c.is_error or not path:
            return
        if _elsewhere(path, self.root):
            if c.name == "Write" and reachability.judged(path):
                self.aside.add(path)
                self.runs.append((c.index, path))
            return
        self.edits.add(c.index)
        self.runs.append((c.index, path))
        removed, added = _changed(c, path)
        d, new, back = self.delta.setdefault(path, Counter()), 0, 0
        for sign, lines in ((-1, removed), (1, added)):
            for line in lines:
                key = (path, sign, line)
                if d[line] * sign < 0:
                    back += 1  # undoes a change of the session's own
                elif key in self.born:
                    back += 1  # puts a change back that it had made and undone
                else:
                    self.born.add(key)
                    self.fresh[key] = c.index
                    new += 1
                d[line] += sign
        if c.name == "Write" and c.result_meta.get("type") == "create" and path not in self.created:
            self.created[path] = c.index
            self.made.add(path)
        self.added.setdefault(path, []).extend(added)
        self.rewrites.setdefault(path, []).append(c.index)
        self.written[path] += len(removed) + len(added)
        after = _text_after(c, path, self.text.get(path))
        if after is None:
            self.text.pop(path, None)  # read it from disk
        else:
            self.text[path] = after
        self.t.rollbacks += int(back > 0 and new == 0)
        if not new:
            self.churn.add(c.index)  # it went back, or changed nothing that counts
        self._touch(path)

    def _restore(self, cmd: str) -> bool:
        if _POP.search(cmd):  # also with the stash in the same command: a look at the code without the change
            for p, d in self.stashed.items():
                self.delta[p] = d
                self._touch(p)
            self.t.rollbacks -= bool(self.stashed and self.t.rollbacks)
            self.stashed = {}
            return False
        m = _RESTORE.search(cmd)
        everything = bool(_RESTORE_ALL.search(cmd)) or bool(m and "." in m[1].split())
        names = m[1].split() if m else []
        hit = [p for p in self.delta if everything or any(p == n or p.endswith("/" + n.lstrip("./")) for n in names)]
        hit = [p for p in hit if any(self.delta[p].values())]
        if "stash" in cmd:
            self.stashed = {p: self.delta[p] for p in hit}
        for p in hit:
            self.delta[p] = Counter()
            if p in self.before:
                self.text[p] = self.before[p]
            self._touch(p)
        self.t.rollbacks += bool(hit)
        if hit:
            self.churn.add(self.calls[-1].index)
        return bool(hit)

    def _run(self, raw: str, c: ToolCall) -> None:
        """Note which of the session's own files this command runs or puts into git."""
        cmd = _HEREDOC.sub(r"<<\2\3", raw)
        for args, itself in _RUN.findall(cmd):
            words = [itself] if itself else args.split()
            for p in self.created:
                if any(_names(p, w) for w in words):
                    self.ran[p] = None
                    self.outcomes.setdefault(p, []).append(not c.is_error)
                    self.runs.append((c.index, p))
            self.runs += [(c.index, p) for p in self.aside if any(_names(p, w) for w in words)]
        for m in _GIT_KEEPS.finditer(cmd):
            words = (m[1] or "-A").split()
            self.kept |= {p for p in self.created if {"-A", "--all", ".", "-u"} & set(words)
                          or any(_names(p, w) or f"/{w.strip('/')}/" in p for w in words)}

    def _tryouts(self) -> set[str]:
        """The files made only to try something out."""
        if _WANTS_SCRIPTS.search(self.asked):
            return set()

        def wanted(p: str) -> bool:
            return p in self.kept or self._asked_for(p)

        def uses(line: str, p: str) -> bool:
            name = os.path.basename(p)
            stem = os.path.splitext(name)[0]
            return name in line or bool(_USES.search(line) and re.search(rf"\b{re.escape(stem)}\b", line))

        users = {p: {q for q, lines in self.added.items() if q != p and any(uses(x, p) for x in lines)}
                 for p in self.created}
        first = next((p for p in self.ran if not wanted(p) and not users[p] - set(self.created)), None)
        just_now = self.calls[-1].index - 1 if self.calls and self.ran else math.inf
        if first and len(tries := self.outcomes[first]) > 1 and not any(tries):
            first = None
        loose = {p for p, at in self.created.items() if p != first and not wanted(p) and (
            p in self.ran or users[p]
            or (at >= just_now and p.endswith((*_HASH, *_SLASH)) and not p.endswith(_NOT_RUN)))}
        while used := {p for p in loose if users[p] - loose}:
            loose -= used
        return loose

    def _shell_edit(self, raw: str, c: ToolCall) -> None:
        """A shell command wrote files. Keep what can be read off it: the text of a here-document, and copies of the
        session's own files. The rest is read from disk."""
        for m in _HEREDOC_FILE.finditer(raw):
            path = os.path.normpath(os.path.join(self.root, m["a"] or m["b"]))
            if not _elsewhere(path, self.root) and (path in self.created or path in self.text):
                self.text[path] = m["text"]
        for src, dst in _COPY.findall(raw):
            a, b = (os.path.normpath(os.path.join(self.root, x)) for x in (src, dst))
            if a in self.created and b not in self.before and not _elsewhere(b, self.root):
                self.created.setdefault(b, c.index)
                self.text[b] = self.text.get(a)
                self.wrote = [b if x is None else x for x in self.wrote]
        for p in [p for p in self.text if p in self.delta and re.search(
                rf"(?<![\w.-]){re.escape(os.path.basename(p))}\b", _HEREDOC.sub("", raw))]:
            self.last_text[p] = self.text.pop(p)  # `sed -i`, say

    def _unused(self) -> tuple[set[str], set[str], dict[str, Counter]]:
        """(new files it can judge, those of them that nothing uses, per other file the lines nothing uses)"""
        checked: set[str] = set()
        files: set[str] = set()
        lines: dict[str, Counter] = {}
        if self.tree is None:
            return checked, files, lines
        if not self.rewrites and not self.wrote and self.verdict:
            return self.verdict  # nothing has changed since the last checkpoint
        roots: dict[str, set[str]] = {}
        for p in {*self.created, *self.delta}:
            if (reachability.judged(p) or os.path.basename(p) == "package.json") and not _elsewhere(p, self.root):
                root = reachability.project_root(p, self.root, self.created)
                if root:
                    roots.setdefault(root, set()).add(p)
        asked_for_more = self._scripts_wanted()
        self.symbols, names = {}, []
        for root, paths in roots.items():
            created = {p for p in paths if p in self.created}
            now = {p: t for p, t in self.text.items() if p in self.delta or p in self.created or p in self.before}
            folder = self.tree(root)
            now.update({p: t for p, t in self.last_text.items() if p in paths and p not in self.text
                        and not os.path.exists(os.path.join(folder, os.path.relpath(p, root)))})
            u = reachability.unused(root, created, now, self.before, self.asked, folder)
            if u is None:
                continue
            fine = {p for p in created if asked_for_more or self._asked_for(p)}
            idle = u.files - fine
            checked |= u.checked - (u.files if asked_for_more else set())
            files |= idle
            names += sorted(map(os.path.basename, idle))
            self.symbols.update(u.used)
            for p, dead in u.lines.items():
                if p not in fine:
                    lines[p] = Counter(x for text, n in dead.items() for x in meaningful(p, text) * n)
                    names += sorted(u.symbols[p])
        self.t.unused, self.t.unused_names = len(names), names[:5]
        self.verdict = checked, files, lines
        return self.verdict

    def _scripts_wanted(self) -> bool:
        """Did the user ask to have something made that may well stand by itself?"""
        return bool(_WANTS_SCRIPTS.search(self.asked) or _WANTS_PROGRAM.search(self.asked))

    def _asked_for(self, p: str) -> bool:
        folder = os.path.relpath(os.path.dirname(p), self.root) if self.root else "."
        return (bool(re.search(rf"(?<![\w.-]){re.escape(os.path.basename(p))}\b", self.asked))
                or (not folder.startswith(".") and f"{folder}/" in self.asked))

    def _circles(self, loose: set[str], symbols_before: dict[str, int]) -> set[str]:
        """The files that this tranche edited again and again without getting further."""
        out = set()
        for p, edits in self.rewrites.items():
            if p in loose or len(edits) < 3:
                continue
            was, now = self.at_start.get(p, Counter()), self.delta.get(p, Counter())
            net = sum(abs(now[x] - was[x]) for x in {*was, *now})
            if 1 - net / max(1, self.written[p]) < MAX_REWRITTEN:
                continue
            if self.symbols.get(p, 0) > symbols_before.get(p, 0):
                continue
            a, b = self.text_at_start.get(p), self.text.get(p)
            same = p.endswith(".py") and a is not None and b is not None and (
                (x := reachability.shape(a)) is not None and x == reachability.shape(b))
            if same or len(edits) >= REWRITES:
                out.add(p)
        return out

    def _failed_again(self, c: ToolCall, cmd: str) -> None:
        if not c.is_error:
            self.failures.pop(cmd, None)
        elif c.output and c.diagnostics is None:
            said, before = _TIMES.sub("", c.output), self.failures.setdefault(cmd, {})
            if said in before:
                self.churn.add(c.index)
                self.t.same_failures += before[said] != self.version
            before[said] = self.version

    def _look(self, key: str, state: tuple) -> bool:
        """Is this the first look? Looking again counts against, unless what is looked at may have changed."""
        first, again = key not in self.seen, self.seen.get(key) == state
        self.seen[key] = state
        self.t.explored += first
        if first:
            self.looks.add(self.calls[-1].index)
        if again:
            self.churn.add(self.calls[-1].index)
        return again

    def observe(self, c: ToolCall) -> None:
        self.calls.append(c)
        if c.refused:
            return
        if c.name in EDIT_TOOLS:
            return self._edit(c)
        if c.name == "Read":
            path = str(c.input.get("file_path", ""))
            key = json.dumps([path, c.input.get("offset"), c.input.get("limit")])
            self.t.rereads += self._look(key, (self.file_version[path], c.content_hash))
            return None
        if c.name != "Bash":
            if c.name in ("Grep", "Glob", "WebFetch", "WebSearch"):
                self.t.rereads += self._look(c.name + json.dumps(c.input, sort_keys=True), (self.version,))
            return None
        cmd = " ".join(str(c.input.get("command", "")).split())
        raw = str(c.input.get("command", ""))
        if self._restore(" ".join(_shell_only(raw).split())) and not _WRITES.search(raw):
            return None
        self._run(raw, c)
        self.t.commits += bool(_COMMIT.search(_shell_only(raw))) and not c.is_error
        if c.output and (cmd, c.output) in self.said:
            self.churn.add(c.index)  # the same answer as before
        self.said.add((cmd, c.output))
        self._failed_again(c, cmd)
        if c.diagnostics is not None:
            best = self.best.get(cmd)
            if best is not None and c.diagnostics < best:
                self.t.diagnostics_fixed += best - c.diagnostics
                self.checks_passed.add(c.index)
            self.best[cmd] = min(c.diagnostics, c.diagnostics if best is None else best)
        target = _REDIRECT.search(_shell_only(raw))
        if _WRITES.search(raw) or (target and not _elsewhere(os.path.expanduser(target[1]), self.root)):
            if not c.is_error:
                path = os.path.join(self.root, target[1]) if target else None
                if cmd not in self.shell:
                    self.wrote.append(path)
                if path and _HEREDOC.search(raw) and path not in self.delta:
                    self.created.setdefault(path, c.index)
                    self._run(raw, c)  # it may run the file it has just written
                self._shell_edit(raw, c)
                self.shell.add(cmd)
                self.version += 1
                self.file_version = Counter({p: n + 1 for p, n in self.file_version.items()})
            return None
        self.t.repeated_checks += self._look("$" + cmd, (self.version,))
        return None

    def close(self) -> Tranche:
        """Score the calls since the last close, by what is left of their edits now."""
        t, loose, symbols = self.t, self._tryouts(), self.symbols
        checked, unused, dead = self._unused()
        loose = (loose - checked) | unused  # the project's own code knows better than the session's words
        aside = self.aside if self.tree and not self._scripts_wanted() else set()
        t.explored -= len(self.looks & {i for i, p in self.runs if p in unused | aside})
        fresh = {**{k: n for k, n in self.unpaid.items() if k[0] not in loose}, **self.fresh}
        self.unpaid = {k: n for k, n in {**self.unpaid, **self.fresh}.items() if k[0] in loose}

        def idle(key: tuple[str, int, str]) -> bool:  # only in definitions that nothing uses
            path, sign, line = key
            return sign > 0 and 0 < self.delta.get(path, Counter())[line] <= dead.get(path, Counter())[line]

        self.unpaid.update({k: n for k, n in fresh.items() if idle(k)})
        left = [k for k in fresh if k[0] not in loose and self._survives(k) and not idle(k)]
        self.peak -= sum(self.size.pop(p, 0) for p in loose)  # counted before it was run, say
        skipped = {p: sum(min(n, max(0, self.delta.get(p, Counter())[x])) for x, n in lines.items())
                   for p, lines in dead.items() if p not in loose}
        self.peak -= sum(max(0, n - self.uncounted.get(p, 0)) for p, n in skipped.items() if p in self.size
                         and self.size[p] >= n)
        self.uncounted = skipped
        self.size = {p: sum(map(abs, d.values())) - skipped.get(p, 0) for p, d in self.delta.items() if p not in loose}
        circled = self._circles(loose, symbols)
        t.circled = len(circled)
        left = [k for k in left if k[0] not in circled]
        size = sum(self.size.values())
        t.tryouts = len(loose & {p for p, at in self.created.items() if at in {c.index for c in self.calls}})
        t.shell_writes = sum(p not in loose for p in self.wrote)
        t.new_lines = min(len(left), max(0, size - self.peak))
        t.reworked_lines, self.peak = len(left) - t.new_lines, max(size, self.peak)
        if not t.new_lines:
            left = []
        t.new_symbols = sum(sign > 0 and bool(_SYMBOL.match(line)) for _, sign, line in left)
        t.new_files = sum(any(self.delta.get(p, Counter()).values()) for p in self.made - loose - circled)
        t.explored_counts = not self.looking
        self.looking = t.built == 0
        useful = {fresh[k] for k in left} | self.checks_passed
        churn = self.churn | {i for i, p in self.runs if p in loose | aside}
        churn |= {i for p in circled for i in self.rewrites[p]}
        if t.same_failures and not left:
            churn |= self.edits
        t.churn_usd = sum(c.cost_usd for c in self.calls if c.index in churn or c.category != "useful")
        t.spent_usd = sum(c.cost_usd for c in self.calls)
        t.verified_usd = sum(c.cost_usd for c in self.calls if c.category == "useful" and (
            c.index in useful or (c.label in VERIFIED and c.name not in EDIT_TOOLS)))
        self._start()
        return t


def ran_tests(calls: list[ToolCall]) -> bool:
    from .ledger import _TEST_DID_NOT_RUN, _runs_tests  # ledger imports this module

    return any(c.name == "Bash" and not c.refused and c.has_result and _runs_tests(str(c.input.get("command", "")))
               and (c.test_counts or not _TEST_DID_NOT_RUN.search(c.output)) for c in calls)


def on_disk(root: str) -> str:
    return root


def tranches(tr: Trajectory, marks: list[int], tree: Tree | None = None) -> list[Tranche]:
    """The session cut after each of these calls, one score per piece. `tr` must have been classified. `tree` says where
    the project is, to see what is used in it: `on_disk`, or a copy from before the session for a replay."""
    asked = "\n".join(x.text for x in tr.prompts if x.before_call <= marks[-1])
    p, out, ends = Progress(tr.cwd or "", asked, tree, found(tr.calls) if tree else None), [], set(marks)
    judged_from = marks[-JUDGED] if len(marks) > JUDGED else -1
    for c in tr.calls:
        p.observe(c)
        if c.index in ends:
            p.tree = tree if c.index >= judged_from else None
            out.append(p.close())
    return out


def session_progress(tr: Trajectory) -> dict | None:
    """The whole session as one piece, for the ledger. None if it ran tests, or did nothing yet."""
    if not tr.calls or ran_tests(tr.calls):
        return None
    return tranches(tr, [tr.calls[-1].index])[0].as_dict()


# ---------------------------------------------------------------- the gate


def limits() -> tuple[float, float | None] | None:
    """(tranche, budget or None) in dollars, or None when the gate is off, as it is unless one of them is set."""
    def usd(name: str) -> float | None:
        try:
            x = float(os.environ.get(name, ""))
        except ValueError:
            return None
        return x if math.isfinite(x) and x > 0 else None

    budget, tranche = usd("RECKON_AUTONOMY_BUDGET_USD"), usd("RECKON_TRANCHE_USD")
    if budget is None and tranche is None:
        return None
    return tranche or budget / 4, budget  # type: ignore[operator]


@dataclass
class Gate:
    """One session's checkpoints. The hook keeps it in sqlite between calls; `simulate` runs it over a transcript."""
    next_usd: float = 0.0
    marks: list[int] = field(default_factory=list)  # the call each checkpoint fell on
    checkpoints: list[dict] = field(default_factory=list)
    briefed: bool = False  # the last checkpoint was flat, and the agent was told
    budget_call: int | None = None
    stopped: bool = False
    stop_call: int | None = None
    base_usd: float = 0.0  # spent before the user last took over

    @classmethod
    def from_dict(cls, d: dict | None) -> Gate:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (d or {}).items() if k in known})

    def due(self, spent: float, tranche: float, budget: float | None) -> bool:
        return (self.stopped or self.budget_call is not None or spent >= (self.next_usd or tranche)
                or (budget is not None and spent - self.base_usd >= budget))

    def _user_is_back(self, tr: Trajectory, spent: float, tranche: float, index: int) -> bool:
        """The user wrote something after the last checkpoint: a fresh start, with the whole budget."""
        if not any(p.before_call > self.marks[-1] for p in tr.prompts):
            return False
        self.stopped, self.briefed, self.budget_call, self.stop_call = False, False, None, None
        self.base_usd, self.next_usd = spent, spent + tranche
        self.marks.append(index)
        return True

    def step(self, spent: float, tranche: float, budget: float | None, index: int,
             load: Callable[[], Trajectory], ignore_tests: bool = False, tree: Tree | None = None) -> str | None:
        """After call number `index`: None, "brief", "warn", "budget" or "stop". `load` is asked only when due."""
        if not self.due(spent, tranche, budget):
            return None
        if self.stopped or self.budget_call is not None:
            if self._user_is_back(load(), spent, tranche, index):
                return None
            # said again on every call: Claude Code ignores a stop that comes with a failed one
            self.stopped = self.stopped or index - self.budget_call >= LAST_CALLS  # type: ignore[operator]
            self.stop_call = index if self.stopped and self.stop_call is None else self.stop_call
            return "stop" if self.stopped else None
        out_of_money = budget is not None and spent - self.base_usd >= budget
        since = index - (self.marks[-1] if self.marks else -1)
        if since < MIN_CALLS and not out_of_money:
            return None
        tr = load()
        self.marks.append(index)
        self.next_usd = self.base_usd + (math.floor((spent - self.base_usd) / tranche + 1e-9) + 1) * tranche
        calls = [c for c in tr.calls if c.index <= index]
        scored = ignore_tests or not ran_tests(calls)
        *earlier, t = tranches(tr, self.marks, tree)
        flat, action = scored and t.flat, None
        if flat and self.briefed:
            two = [earlier[-1], t]
            churn, cost = sum(x.churn_usd for x in two), sum(x.spent_usd for x in two)
            action = "stop" if all(x.left_nothing for x in two) and churn > MAX_CHURN * cost else "warn"
        if out_of_money and action != "stop":
            action, self.budget_call = "budget", index
        elif flat and not self.briefed:
            action = "brief"
        self.briefed, self.stopped = flat, action == "stop"
        self.stop_call = index if self.stopped else None
        t_ = t.as_dict()
        self.checkpoints.append({**t_, "tranche_usd": t_["spent_usd"], "spent_usd": round(spent, 6), "call": index,
                                 "action": action, "has_tests": not scored})
        return action


def simulate(tr: Trajectory, tranche: float, budget: float | None = None, ignore_tests: bool = False,
             tree: Tree | None = None) -> Gate:
    """What the gate would have done in a finished session, up to where it would have ended it."""
    from .ledger import classify

    classify(tr)
    gate, spent, by_id = Gate(), 0.0, {c.id: c.index for c in tr.calls}
    for turn in tr.turns:
        spent += turn.cost_usd or 0.0
        for i in turn.tool_ids:
            if gate.step(spent, tranche, budget, by_id[i], lambda: tr, ignore_tests, tree) == "stop":
                return gate
    return gate


def explain(gate: Gate, action: str, budget: float | None) -> str:
    """The brief: what was measured, then what to do. Or, for "stop", the reason the user sees."""
    c = gate.checkpoints[-1]
    spent = f"${c['spent_usd'] - gate.base_usd:.2f}" + (f" of a ${budget:.2f} budget" if budget else "")
    if action == "stop":
        if gate.budget_call is not None:
            return f"Reckon ended this session: its budget is spent ({spent})."
        return (f"Reckon ended this session at {spent}: two checkpoints in a row left nothing new behind, and most of "
                "that spend went on repeats, reversals and throwaway scripts.")
    seen = [f"{c['new_lines']} new lines of code or text still in place", *(f"{n} {what}" for n, what in (
        (c["reworked_lines"], "lines that only replaced your own earlier ones"),
        (c["diagnostics_fixed"], "linter or type findings fixed"),
        (c["shell_writes"], "shell commands that write files"),
        (c["tryouts"], "new files that were only for trying something"),
        (c.get("unused", 0), "new files, functions or classes that nothing in the project uses"
         + (f" ({', '.join(c['unused_names'])})" if c.get("unused_names") else "")),
        (c.get("circled", 0), "files edited over and over with nothing more in them"),
        (c["same_failures"], "commands that failed the same way as before"),
        (c["rollbacks"], "edits that only went back to an earlier version"),
        (c["rereads"], "repeated reads of something unchanged"),
        (c["repeated_checks"], "commands repeated with nothing changed")) if n)]
    facts = "Since the last checkpoint: " + ", ".join(seen) + "."
    if action == "budget":
        return (f"Reckon budget check-in: {spent} is spent.\n\n{facts}\n\nStop here. Start nothing new. Reply with: "
                "what is finished, what isn't, and what the next step would be. The session ends in a few tool calls.")
    if action == "warn":
        return (f"Reckon second check-in: {spent} is spent, and nothing measurable has come of it since before the "
                f"last check-in.\n\n{facts}\n\nLooking further is only worth it if it ends in something. Before any "
                "other tool call, say in one sentence what you now know that you didn't at the last check-in. If that "
                "is nothing, stop here and report what you looked at, what you ruled out and what someone must decide.")
    return (f"Reckon check-in: {spent} is spent, and the last stretch bought no measurable progress.\n\n{facts}\n\n"
            "Nobody is watching this session, so decide now, before any other tool call:\n"
            "1. If the task is done, say so and stop. Don't polish it.\n"
            "2. If the requirements contradict each other or can't be met, stop. Say which ones conflict, what you "
            "tried, and what someone has to decide.\n"
            "3. Only if there is one specific thing you haven't tried yet, say what it is and do it.\n"
            f"At ${gate.next_usd:.2f} reckon looks again. If it finds only repeats, reversals and throwaway "
            "scripts, it ends the session.")
