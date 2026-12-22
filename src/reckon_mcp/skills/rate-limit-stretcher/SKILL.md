---
name: rate-limit-stretcher
description: Hand bounded, checkable coding sub-tasks to a cheaper model with stretch_delegate and keep the hard ones. Use when a sub-task has a failing test, a stack trace, a lint or type error, or touches one or two files with clear acceptance criteria.
---

# Rate-Limit Stretcher

You are the expensive model in this session. Spend yourself on judgement: design, ambiguity, security, and review. Hand mechanical work that a command can check to `stretch_delegate`, which runs it on a cheaper model in this checkout, watches it, and gives it back if it stalls.

## Delegate when all of these hold

1. One command proves the result: a failing test, a linter, or a type checker.
2. You can state the task in a few sentences without saying "figure out" or "decide".
3. It should touch one or two files. Three or more goes to a mid-tier model.

Good: make a named failing test pass; fix a crash from its traceback; clear lint or type errors; apply a rename or a pattern you have already settled.

## Keep it yourself when

- the task needs a design decision, or you would have to guess what the user wants
- it touches authentication, cryptography, secrets, permissions or input validation
- you already know the fix and it's a few lines: delegating costs more than doing it
- the result can't be checked

## How to call it

- `task`: everything the worker needs. It sees none of this conversation. Name the files, the failing test and the expected behaviour.
- `verify_command`: the narrowest command that proves it, such as `pytest -q tests/test_cart.py`. One plain command, with no pipes or `&&`.
- `files`: the files you expect to change, if you know them.

Don't edit those files until it returns, and run one delegation at a time per checkout.

## When it returns

- `solved`: the check passed when the server ran it. Read the diff before you build on it.
- `unverified`: you gave no check. Test it yourself.
- `escalated`: take over from `handoff`. The worker's changes are still in the tree, unless you passed `restore_on_handback`. Don't delegate the same task again.
- `keep`: it wasn't delegated. Do it yourself.

Show the user the `receipt` line as it is. The saving in it is an estimate at list prices, not a measure of their plan's limits.

## Tests, for you too

Run the tests that cover the change, by file or by name. Run the full suite once, before you finish.
