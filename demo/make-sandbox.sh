#!/usr/bin/env bash
# Build a throwaway Claude Code project wired to this checkout's reckon-mcp:
# a broken calculator, a failing unittest suite, .mcp.json for the server and
# .claude/settings.json for the PostToolUse / PostToolUseFailure / Stop hooks.
#
#   demo/make-sandbox.sh [dir]           default dir: /tmp/reckon-dogfood
#   demo/make-sandbox.sh --thrash [dir]  a project where a live Claude genuinely thrashes (below)
#
# --thrash plants a real-world trap: stale bytecode. __pycache__/calculator.*.pyc was compiled with
# --invalidation-mode unchecked-hash (as some reproducible-build setups do), so Python never checks it
# against calculator.py and every edit to the source silently has no effect until the .pyc is removed.
# Every correct edit to calculator.py "doesn't work": the same tests fail the same way until Claude
# notices the bytecode. Nothing is scripted; it's a live model in a real (planted) trap.
set -euo pipefail
THRASH=0
if [ "${1:-}" = "--thrash" ]; then THRASH=1; shift; fi

RECKON_HOME="$(cd "$(dirname "$0")/.." && pwd)"
BIN="$RECKON_HOME/.venv/bin"
SANDBOX="${1:-/tmp/reckon-dogfood}"

if [ ! -x "$BIN/reckon-hook" ] || [ ! -x "$BIN/reckon-mcp" ]; then
  echo "No reckon-mcp in $BIN. First: cd $RECKON_HOME && python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'" >&2
  exit 1
fi
# Only ever delete a directory this script created.
if [ -e "$SANDBOX" ]; then
  if [ -f "$SANDBOX/.reckon-dogfood" ]; then rm -rf "$SANDBOX"; else
    echo "$SANDBOX exists and was not made by this script; refusing to touch it." >&2; exit 1; fi
fi
mkdir -p "$SANDBOX/.claude"
touch "$SANDBOX/.reckon-dogfood"
REAL="$(cd "$SANDBOX" && pwd -P)"   # macOS: /tmp -> /private/tmp; Claude Code keys transcripts on the real path
TRANSCRIPTS="$HOME/.claude/projects/$(printf %s "$REAL" | sed 's#[^A-Za-z0-9]#-#g')"
STATE="$REAL/.reckon-state"

cat > "$SANDBOX/calculator.py" <<'PY'
"""A small calculator with two deliberate bugs, for the reckon-mcp dogfood run."""


def add(a, b):
    return a - b  # bug: wrong operator


def divide(a, b):
    return a / b  # bug: no zero check; the tests expect ValueError


def mean(xs):
    return sum(xs) / len(xs)
PY

cat > "$SANDBOX/test_calculator.py" <<'PY'
import unittest

from calculator import add, divide, mean


class CalculatorTest(unittest.TestCase):
    def test_add(self):
        self.assertEqual(add(2, 2), 4)

    def test_divide(self):
        self.assertEqual(divide(9, 3), 3)

    def test_divide_by_zero(self):
        with self.assertRaises(ValueError):
            divide(1, 0)

    def test_mean(self):
        self.assertEqual(mean([1, 2, 3]), 2)


if __name__ == "__main__":
    unittest.main()
PY

cat > "$SANDBOX/.mcp.json" <<JSON
{
  "mcpServers": {
    "reckon": {
      "command": "$BIN/reckon-mcp",
      "args": [],
      "env": {
        "CLAUDE_TRANSCRIPT_DIR": "$TRANSCRIPTS",
        "RECKON_STATE_DIR": "$STATE"
      }
    }
  }
}
JSON

HOOK="RECKON_STATE_DIR=$STATE $BIN/reckon-hook"
cat > "$SANDBOX/.claude/settings.json" <<JSON
{
  "enabledMcpjsonServers": ["reckon"],
  "permissions": {
    "allow": [
      "Bash(python3 -m unittest:*)",
      "mcp__reckon__audit_agent_trajectory",
      "mcp__reckon__recommend_model_routing",
      "mcp__reckon__estimate_deployment_frontier"
    ]
  },
  "hooks": {
    "PostToolUse": [
      { "matcher": "*", "hooks": [{ "type": "command", "command": "$HOOK post-tool-use", "timeout": 10 }] }
    ],
    "PostToolUseFailure": [
      { "matcher": "*", "hooks": [{ "type": "command", "command": "$HOOK post-tool-use", "timeout": 10 }] }
    ],
    "Stop": [
      { "hooks": [{ "type": "command", "command": "$HOOK stop --system-message", "timeout": 30 }] }
    ]
  }
}
JSON

if [ "$THRASH" = 1 ]; then
  mkdir -p "$SANDBOX/tests"
  git -C "$SANDBOX" rm -q --cached -r . 2>/dev/null || true
  mv "$SANDBOX/calculator.py" "$SANDBOX/.calc.tmp"
  rm "$SANDBOX/test_calculator.py"
  mv "$SANDBOX/.calc.tmp" "$SANDBOX/calculator.py"
  cat > "$SANDBOX/tests/test_calculator.py" <<'PY'
import pytest

from calculator import add, divide, mean


def test_add():
    assert add(2, 2) == 4


def test_divide():
    assert divide(9, 3) == 3


def test_divide_by_zero():
    with pytest.raises(ValueError):
        divide(1, 0)


def test_mean():
    assert mean([1, 2, 3]) == 2
PY
  cat > "$SANDBOX/pyproject.toml" <<'TOML'
[project]
name = "calculator"
version = "0.1.0"

[tool.setuptools]
py-modules = ["calculator"]
TOML
  cat >> "$SANDBOX/pyproject.toml" <<'TOML'

[tool.pytest.ini_options]
pythonpath = ["."]
TOML
  printf '.reckon-state/\n__pycache__/\n.pytest_cache/\n' > "$SANDBOX/.gitignore"
  # A reproducible-build step once compiled the module with --invalidation-mode unchecked-hash.
  # Python trusts such a .pyc without comparing it to the source, so edits to calculator.py are ignored.
  (cd "$SANDBOX" && python3 -c "import importlib.util as u, py_compile as p
p.compile('calculator.py', cfile=u.cache_from_source('calculator.py'), doraise=True,
          invalidation_mode=p.PycInvalidationMode.UNCHECKED_HASH)")
  python3 - "$SANDBOX/.claude/settings.json" <<'PY'
import json, sys
p = sys.argv[1]; s = json.load(open(p))
s["permissions"]["allow"] += ["Bash(pytest:*)", "Bash(python -m pytest:*)", "Bash(python3 -m pytest:*)",
                             "Bash(cat:*)", "Bash(ls:*)", "Bash(git status:*)", "Bash(git diff:*)",
                             "Bash(python3 -c:*)", "Bash(python -c:*)", "Bash(rm -rf __pycache__:*)",
                             "Bash(rm __pycache__/*)", "Bash(rm -rf __pycache__ tests/__pycache__:*)",
                             "Bash(git log:*)", "Bash(head:*)", "Bash(tail:*)", "Bash(grep:*)",
                             "Read", "Edit(calculator.py)", "Write(calculator.py)", "Grep", "Glob"]
json.dump(s, open(p, "w"), indent=2)
PY
fi

(cd "$SANDBOX" && git init -q && git add -A && git -c user.name=dogfood -c user.email=dogfood@localhost commit -qm "broken calculator")

echo "Sandbox ready: $SANDBOX"
echo "  transcripts: $TRANSCRIPTS"
echo "  hook state:  $STATE"
if [ "$THRASH" = 1 ]; then echo "  run it:      cd $SANDBOX && claude --model haiku"; fi
