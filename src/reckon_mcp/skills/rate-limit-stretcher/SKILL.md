---
name: rate-limit-stretcher
description: Hand bounded, checkable coding tasks to a cheaper model with stretch_delegate before opening any source file. Use when a request, or a part of one, has a named failing test, a traceback, a lint or type error, or is a bounded bug or feature that a command can verify.
---

# Rate-Limit Stretcher

You are the expensive model in this session. Spend yourself on judgement: design, ambiguity, security, and review. Hand mechanical work that a command can check to `stretch_delegate`, which runs it on a cheaper model in this checkout, watches it, and gives it back if it stalls.

## The rule

If there is a named failing test, a traceback, or a bounded bug or feature that a command can verify, call `stretch_delegate` on your first turn, before you open or edit any source file.

- The task can be the user's whole request, not only a part of it.
- Finding the cause is the worker's job. You don't need to know it first.
- A small or familiar fix is not an exception. Most of the saving is in the reading and test runs you don't do.
- The number of files doesn't rule it out: three or more go to a mid-tier model.

If you can see only the tool's name, not its parameters, load it with `ToolSearch` (`select:` and the full name), then call it.

## Keep it yourself only when

- the user gave you the exact code edit to make
- it involves security: authentication, permissions, cryptography, secrets or input validation
- it asks for architecture or design
- the requirements are ambiguous or undecided, even if a test fails
- no command can check the result

## How to call it

Write one sentence, not a specification. Don't read files to prepare: the server puts the worker's prompt together from disk, with the user's own request, the failing tests and their output, and the signatures of the code involved.

- `task`: the intent, in one sentence. Name the failing test if there is one. Add only what isn't in the request or the code, such as a decision made in this conversation.
- `verify_command`: the narrowest command that proves it, such as `pytest -q tests/test_cart.py`. One plain command, with no pipes or `&&`. The server runs it before and after the work. Tests that already failed, and that the task doesn't name, aren't held against the worker.
- `files`: the files you expect to change, if you know them.

Don't edit those files until it returns, and run one delegation at a time per checkout.

## When it returns

- `solved`: the server ran the check after the worker finished, and `tests` shows no new failures. `diff` is the whole change, so inspect it there once, without `git diff`. If it is clean and minimal, conclude in that same reply. Don't re-run the tests, don't rewrite a passing fix, and don't run the entire test suite, unless the diff shows a concrete defect. Mention any `failed_before_too` tests to the user.
- `needs_review`: the patch has security-sensitive lines, listed in `flags` with the reasons. Judge each one before you accept it, and tell the user what was flagged. No flags doesn't mean the patch is safe.
- `unverified`: you gave no check, or `tests` says why it couldn't settle the task. Look at only what it names.
- `escalated`: take over from `handoff`. The worker's changes are still in the tree, unless you passed `restore_on_handback`. Don't delegate the same task again.
- `keep`: it wasn't delegated. Do it yourself.

Show the user the `receipt` line as it is. The net in it is an estimate at list prices, before what your review costs, and not a measure of their plan's limits.

## Tests, for work you keep

Run the tests that cover the change, by file or by name. Run the full suite once, before you finish. This doesn't apply to a `solved` delegation.
