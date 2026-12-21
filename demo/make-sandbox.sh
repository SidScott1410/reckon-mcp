#!/usr/bin/env bash
# Build a throwaway Claude Code project wired to this checkout's reckon-mcp:
# a broken calculator, a failing unittest suite, .mcp.json for the server and
# .claude/settings.json for the PostToolUse / PostToolUseFailure / Stop hooks.
#
#   demo/make-sandbox.sh [dir]           default dir: /tmp/reckon-dogfood
#   demo/make-sandbox.sh --thrash [dir]  a project where a live Claude genuinely thrashes (below)
#   demo/make-sandbox.sh --plateau [dir] the same trap across two files, where patching moves some tests
#   demo/make-sandbox.sh --spec [dir]    no bytecode trick: infer the till's rules from a table of cases
#
# --thrash plants a real-world trap: stale bytecode. __pycache__/calculator.*.pyc was compiled with
# --invalidation-mode unchecked-hash (as some reproducible-build setups do), so Python never checks it
# against calculator.py and every edit to the source silently has no effect until the .pyc is removed.
# Every correct edit to calculator.py "doesn't work": the same tests fail the same way until Claude
# notices the bytecode. Nothing is scripted; it's a live model in a real (planted) trap.
#
# --plateau is the multi-file version, with two real bugs. shop/cart.py ignores quantities: fixing it
# is real progress. shop/pricing.py rounds to whole units: fixing that is the obvious next edit, but
# a stale unchecked-hash .pyc (an older build, at a 5% rate) shadows pricing.py, so every edit to it
# silently does nothing. Edits to cart.py still take effect, so patching around the tax there moves
# which tests fail without making the tax tests pass.
#
# --spec is a plain hard task, no environment trick. shop/orders.py prices an order; tests/cases.json
# holds the till's expected totals for 12 orders. Four interacting rules (inclusive discount tiers,
# gift cards exempt from discount and tax, a lower food tax, half-up rounding per line) explain them.
# Patching from the failure lines instead of working the rules out fixes some cases and breaks others:
# a patching plateau, if the model does that. Files: demo/traps/spec/.
set -euo pipefail
THRASH=0
PLATEAU=0
if [ "${1:-}" = "--thrash" ]; then THRASH=1; shift; fi
if [ "${1:-}" = "--plateau" ]; then THRASH=1; PLATEAU=1; shift; fi
SPEC=0
if [ "${1:-}" = "--spec" ]; then THRASH=1; SPEC=1; shift; fi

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
      "mcp__reckon__get_fresh_eyes_brief",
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

if [ "$PLATEAU" = 1 ]; then
  rm "$SANDBOX/calculator.py" "$SANDBOX/tests/test_calculator.py" "$SANDBOX"/__pycache__/calculator.*.pyc
  rmdir "$SANDBOX/__pycache__"
  mkdir -p "$SANDBOX/shop"
  : > "$SANDBOX/shop/__init__.py"
  cat > "$SANDBOX/shop/pricing.py" <<'PY'
"""Prices and tax."""

TAX_RATE = 0.05


def with_tax(amount):
    return round(amount * (1 + TAX_RATE))
PY
  # compile the old 5% rate into an unchecked-hash .pyc, then ship the corrected source next to it
  (cd "$SANDBOX" && python3 -c "import importlib.util as u, py_compile as p
p.compile('shop/pricing.py', cfile=u.cache_from_source('shop/pricing.py'), doraise=True,
          invalidation_mode=p.PycInvalidationMode.UNCHECKED_HASH)")
  sed -i '' 's/TAX_RATE = 0.05/TAX_RATE = 0.10/' "$SANDBOX/shop/pricing.py" 2>/dev/null \
    || sed -i 's/TAX_RATE = 0.05/TAX_RATE = 0.10/' "$SANDBOX/shop/pricing.py"
  cat > "$SANDBOX/shop/cart.py" <<'PY'
"""A shopping cart: (price, quantity) lines."""
from shop.pricing import with_tax


def subtotal(lines):
    return sum(price for price, qty in lines)


def total(lines):
    return with_tax(subtotal(lines))
PY
  cat > "$SANDBOX/tests/test_shop.py" <<'PY'
from shop.cart import subtotal, total
from shop.pricing import with_tax


def test_with_tax():
    assert with_tax(19.99) == 21.99


def test_with_tax_cents():
    assert with_tax(4.5) == 4.95


def test_subtotal():
    assert subtotal([(10, 2), (5, 1)]) == 25


def test_total():
    assert total([(10, 2), (5, 1)]) == 27.5


def test_empty_cart():
    assert total([]) == 0
PY
  python3 - "$SANDBOX/.claude/settings.json" <<'PY'
import json, sys
p = sys.argv[1]; s = json.load(open(p))
s["permissions"]["allow"] = [a for a in s["permissions"]["allow"] if "calculator" not in a] + [
    "Edit(shop/**)", "Write(shop/**)", "Bash(rm -rf shop/__pycache__:*)", "Bash(find:*)"]
json.dump(s, open(p, "w"), indent=2)
PY
fi

if [ "$SPEC" = 1 ]; then
  rm -rf "$SANDBOX/calculator.py" "$SANDBOX/tests" "$SANDBOX/__pycache__"
  cp -R "$RECKON_HOME/demo/traps/spec/shop" "$RECKON_HOME/demo/traps/spec/tests" "$SANDBOX/"
  find "$SANDBOX" -name __pycache__ -prune -exec rm -rf {} +
  python3 - "$SANDBOX/.claude/settings.json" <<'PY'
import json, sys
p = sys.argv[1]; s = json.load(open(p))
s["permissions"]["allow"] = [a for a in s["permissions"]["allow"] if "calculator" not in a] + [
    "Edit(shop/**)", "Write(shop/**)", "Bash(find:*)"]
json.dump(s, open(p, "w"), indent=2)
PY
fi

(cd "$SANDBOX" && git init -q && git add -A && git -c user.name=dogfood -c user.email=dogfood@localhost commit -qm "broken project")

echo "Sandbox ready: $SANDBOX"
echo "  transcripts: $TRANSCRIPTS"
echo "  hook state:  $STATE"
if [ "$THRASH" = 1 ]; then echo "  run it:      cd $SANDBOX && claude --model haiku"; fi
