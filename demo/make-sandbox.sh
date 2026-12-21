#!/usr/bin/env bash
# Build a throwaway Claude Code project wired to this checkout's reckon-mcp:
# a broken calculator, a failing unittest suite, .mcp.json for the server and
# .claude/settings.json for the PostToolUse / PostToolUseFailure / Stop hooks.
#
#   demo/make-sandbox.sh [dir]        default dir: /tmp/reckon-dogfood
set -euo pipefail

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

(cd "$SANDBOX" && git init -q && git add -A && git -c user.name=dogfood -c user.email=dogfood@localhost commit -qm "broken calculator")

echo "Sandbox ready: $SANDBOX"
echo "  transcripts: $TRANSCRIPTS"
echo "  hook state:  $STATE"
