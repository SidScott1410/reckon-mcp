# Pre-registration: does the Fresh-Eyes brief help on a real patching plateau? (Stage 2, written before any paid run)

**Question.** When Haiku 5.5 edits and tests three times in a row without another test passing, does the brief that
`reckon-hook post-tool-use` then adds make it finish more often, or for less?

**Why a gate comes first.** In 108 earlier live runs on four traps, no Claude model plateaued. On this sandbox it may
not either, and then the two arms would be the same thing twice.

**Sandbox** (`demo/traps/coupled/`). `shop/money.py`, `shop/discounts.py` and `shop/totals.py` each hold one bug, and
every order total depends on all three. Six tests give the till's totals for six orders. At the start 2 of 6 pass.
The orders were picked by a search so that **no wrong combination of rounding, discount and tax rules passes more than
2**, though which tests pass, and every failure message, changes. So the count stays flat until all three rules are
right. A model that fixes all three correctly, one after the other, is done on the third cycle and never plateaus.
Reaching the breaker takes at least one wrong guess.

Twelve more orders, kept outside the sandbox, catch rules that fit only the six.

**Plateau** means that reckon's rule (`PlateauTracker`: 3 flat edit-and-test cycles) fires when the finished transcript
is replayed offline. The same replay is used for every run in every arm.

**Step 1, calibration** (`--calibrate-only`): 5 control runs. **At least 2 of the 5 must plateau.** A dropped run counts
as one that didn't. Otherwise the A/B stays locked, and the result of this stage is that the sandbox doesn't provoke
plateaus. Nothing is tuned and rerun without a dated amendment. The 5 runs aren't used in the A/B.

**Step 2, A/B:** 15 fresh sessions per arm, run in alternation (pairs, in a seeded random order).
- control: no hooks
- treatment: `reckon-hook post-tool-use` on PostToolUse and PostToolUseFailure, as a user would install it. That
  includes its identical-failure rule.

Neither arm has the MCP server, a `CLAUDE.md` or auto memory. The folder's name doesn't say which arm it is.

**Primary outcome.** Solved: all 6 tests and the 12 held-out orders pass, and `tests/` is unchanged. Two-sided Fisher
exact test, alpha 0.05. With 15 runs per arm only a large effect can show (4 of 15 against 11 of 15 gives p = 0.03), so
a null result wouldn't rule out a smaller one.

**Secondary,** with p-values but no claim of their own: plateau rate (Fisher; the arms are the same until the first
trip, so this mostly checks that they are comparable); cost and turns (permutation); spread of cost (SD and maximum,
with a permutation test on the distance from the arm's median); the same outcomes among runs that plateaued; runs that
pass the 6 tests but fail held-out orders.

**Money.** At most $5.00 in total for calibration and A/B together, counting crashed and repeated runs. No run starts
if its worst case could pass that. Per run: 30 turns and $0.20, with $0.25 more set aside for the last reply. If the
budget ends the test early, there is no result.

**Faults.** A run that dies outside the model is tried once more, then dropped and listed. More than 2 dropped A/B runs
void the test. Nothing by arm is printed until every run is in.

---

## Amendments

**1, 2026-12-22, before any paid run, from the free dry run.**
- The first six orders let the same tests fail three times running, so reckon's identical-failure rule fired before the
  plateau rule could. The orders were searched for again. Now one more right fix also moves *which* tests pass, with one
  exception: fixing the discount first changes only the failure messages. No wrong combination passes more than 2 of 6.
- In the treatment arm either rule adds the same brief. The report counts them apart, and also counts runs that
  plateaued offline while the hook stayed silent.

**2, 2026-12-22, before any paid run, from the first Stage 1 run.** That test's permission list refused
`.venv/bin/python -m pytest`, which stopped 7 of 15 control sessions. This test uses the same list. For all arms alike:
- The list also allows `.venv/bin/python`, `python3` and `pytest`, by relative or absolute path.
- The prompt ends with: "Shell commands with variables, loops, source, ( ) groups or find -exec are refused here, so
  write commands plainly." Claude Code refuses those whatever the list says.
- Each row records how often the suite ran and how often a test command was refused. A run is *blocked* if a test command
  was refused and the suite never ran.
- More than 1 blocked calibration run keeps the A/B locked. More than 1 blocked A/B run voids it.
- Cost per solved task is reported as a secondary figure. The primary outcome and the 2-of-5 gate are unchanged.

**3, 2026-12-22, a correction, and a repeat calibration registered before it runs.**
- **Amendment 2 is wrong to say "before any paid run".** The calibration had already been run on the first lock (commit
  `27d6719`), about 15 minutes before amendment 2 was written. Whoever wrote amendment 2 hadn't seen it.
- **That calibration stands: 0 of 5 plateaued, so the A/B stays locked.** The permission fault didn't affect it. All 5
  sessions ran the suite, none was blocked, and all 5 solved the task, held-out cases included.
- **A second calibration of 5 runs** goes ahead on the corrected setup, as a check that the setup didn't cause the first
  result. **It can't open the A/B, whatever it shows**, because trying a gate again until it opens would defeat it. Both
  results are reported. If 2 or more of the 5 plateau, an A/B needs a new registration.
