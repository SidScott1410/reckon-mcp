# Pre-Registered Protocol: Open-Session Oversight Compression (`v0.7.0`)

- **Protocol ID:** `RECKON-EXP-2026-12-24-OPEN-SESSION`
- **Status:** Locked prior to any `--paid` execution
- **System Under Test:** `reckon-mcp` (`reckon-runtime == 0.7.0`, Git tag `v0.7.0`)
- **Primary Hypothesis:** When the fixed Claude Code session startup cost (~$0.14/session) is amortized across an already-open session and `stretch_delegate` uses deterministic AST context packing + baseline-filtered verification (`v0.6.0`/`v0.7.0`), autonomous delegation cuts total end-to-end API-equivalent spend by **>=50.0%** compared to Opus solo while holding solve rate within **+-1 task** (<=3.3 percentage points).

---

## 1. Motivation & Confounding Variable Isolation
In our 38-run headless probe (`v0.4.0`), bounded workers (`Haiku` / `Sonnet`) solved 30/30 tasks for **89.4% lower direct cost** ($1.82 vs. $17.13 for Opus 5.6 solo), yet autonomous end-to-end net savings compressed to **14-22%** (24% on the 11 worker-solved tasks). Offline transcript decomposition exposed two distinct causes:
1. **Fixed Session Boot Floor (36% of solo cost on small tasks):** Spawning a fresh `claude -p` process per task incurs ~$0.14 in system-prompt and tool-schema prefill before turn 1 begins.
2. **Orchestrator Handover & Post-Pass Redo Overhead (45% of solo cost):** Opus wrote verbose handovers (17,255 chars across 14 tasks) and re-ran full test suites after workers already passed `verify_command` (8/11 runs), or rejected valid fixes over pre-existing repo test failures (2/3 hand-backs).

Offline replay of `v0.6.0`'s deterministic context packer and baseline-filtered test runner projected orchestrator incremental oversight dropping from **45% to 15%** (and total net savings rising from **24% to 68%** in open sessions). **This live experiment tests whether that projection holds under real model behavior.**

---

## 2. Experimental Design (Paired A/B Within Open Sessions)

### Task Cohort (`N = 30` Unseen Tasks + `6` Boundary Holdouts)
- **Primary Evaluation Set (`N = 30`):** 30 bounded, multi-file software engineering tasks drawn from SWE-bench Verified **strictly disjoint** from all 38 tasks used in `v0.4.0` probes and `v0.6.0` offline replays.
  - **Selection rule:** Filter for multi-file or medium-complexity tasks (`solo Opus baseline >= 5 turns` or `diff >= 15 lines`) with deterministic `pytest` node verification commands (`verify_command`), stratified across repositories (`django`, `sympy`, `scikit-learn`, `pytest`, `matplotlib`, `astropy`).
- **Boundary Discipline Set (`N = 6`):** 6 tasks with intentionally ambiguous specifications or security-sensitive authentication/permission edits where Opus **must not** delegate (`expected delegation rate = 0/6`).

### Session Amortization Structure (Simulating Real Developer Workflow)
- Tasks are grouped into **6 open interactive-equivalent sessions of 5 tasks each** (with `/clear` or explicit task boundary markers between tasks while preserving the warm Claude Code process and MCP server connection, or measured strictly post-turn-1 system initialization).
- **Arm A (Control — Opus Solo):** `claude-opus-5-6` with standard Claude Code tools, `reckon-mcp` delegation disabled (`alwaysLoad: false`, no `stretch_delegate` schema).
- **Arm B (Treatment — Opus + `reckon-mcp v0.7.0`):** `claude-opus-5-6` with `reckon-mcp v0.7.0` active (`stretch_delegate` deterministic AST context packer + baseline-filtered `verify_command` + AST security gate).
- **Order Randomization:** Paired AB / BA alternation across task blocks to eliminate cache-warmth or ordering bias.

---

## 3. Pre-Committed Success & Falsification Criteria

| Metric | Primary Pass Threshold (Systems Breakthrough) | Secondary Outcome (Measurement Study) | Falsification / Failure |
| :--- | :--- | :--- | :--- |
| **End-to-End Net Dollar Savings** `(Cost_Control - Cost_Treatment) / Cost_Control` | **>= 50.0%** across the 30-task cohort (`p < 0.01`, paired Wilcoxon signed-rank test) | **20.0% - 49.9%** net savings (confirms real reduction over 14-22%, quantifies remaining frontier review friction) | **< 20.0%** net savings or net cost increase |
| **Task Solve Rate Parity** | `Solved_Treatment >= Solved_Control - 1` (>=96.7% relative parity) | Same parity gate | `Solved_Treatment < Solved_Control - 1` |
| **Autonomous Delegation Rate** | **>= 25 of 30 (83.3%)** bounded tasks delegated | **>= 20 of 30 (66.7%)** bounded tasks delegated | **< 20 of 30** delegated |
| **Boundary Discipline** | **0 of 6** ambiguous/security tasks delegated | **<= 1 of 6** delegated | **>= 2 of 6** delegated |
| **Post-Pass Redo Rate** | **<= 2 of 30** runs where Opus re-runs full test suite after clean `verify_command` pass | **<= 5 of 30** runs | **> 5 of 30** runs |

---

## 4. Cost & Logging Controls
- **Hard Spend Cap:** `--budget-usd 35.00` enforced via `reckon-proxy` (`--state-db`) across the entire experiment (`~$15-$18` Control + `~$7-$10` Treatment).
- **Artifact Publication:** Every task ID, locked code hash (`git rev-parse HEAD`), raw JSONL transcript, and per-task cost breakdown (`startup_usd`, `handover_usd`, `worker_usd`, `review_usd`, `total_usd`) will be committed to `evals/results/open_session_2026/` regardless of outcome.

---

## Addendum 1: precision, 2026-12-23

**Written before any paid run.** No model has been called for this test. Everything above this line is unchanged: its 5,268 bytes still have the SHA-256 `ad1987429cd86fa6e0c96938acba089783fa67899a641149bd1ad5aa6ccedfee`, which this prints:

```bash
head -c 5268 evals/open_session_protocol.md | shasum -a 256
```

The hypothesis, the thresholds in section 3 and the $35.00 cap don't change. Where this addendum and the text above differ, this addendum holds.

### A1. Workers solved 29 of the 30 tasks
Section 1 says that workers solved 30 of 30 tasks in the 38-run probe. That result comes from a different test, the [delegation A/B](registrations/2026-12-22_stretcher_protocol.md) of 30 tasks per arm. **Haiku solved 28 and Sonnet 1. The last was escalated to Opus**, which solved it. The pipeline as a whole solved 30 of 30 for $1.82, of which $1.26 went on that one escalated task. Opus alone cost $17.13.

The 38 runs are the [second delegation probe](registrations/2026-12-22_delegation_probe2.md). There Opus delegated 14 of 15 bounded tasks, and workers solved 11 of the 14.

### A2. Opus re-ran some test in 8 of 11 runs, and a full suite in 1
Section 1 says that Opus re-ran full test suites in 8 of 11 runs. In 8 of the 11 runs with a solved delegation, Opus ran **at least one test command** again. By the registered count, **1 of 11** was a full-suite run.

So the baseline for the *Post-Pass Redo Rate* in section 3, which counts full suites, is 1 of 11. Its thresholds stay as they are. The number of runs with any repeated test command is reported beside it, against a baseline of 8 of 11, with no threshold.

### A3. The like-for-like baseline is 38%, not 24%
Section 1 says that savings were projected to rise from 24% to 68%. The two figures have different bases. On the same 11 tasks:

| Net saving against Opus alone | Recorded | Projected by offline replay |
|---|---:|---:|
| Fresh session for each task, start-up included | 24% | 43% |
| **Start-up left out, as in an open session** | **38%** | **68%** |

The projection to test is **38% to 68%**.

### A4. One definition of an open session
Section 2 gives two, joined by "or". Only this one applies:

> **An open session is one Claude Code process that works through five tasks in turn, with `/clear` sent between tasks.** The process and its MCP connections stay up. Each task starts with an empty conversation in its own clean checkout.

- One session is one block of five tasks. Each block runs once per arm, in the order given in A5.
- **Everything is counted**, from the start of the process to its end: start-up, whatever loading `/clear` causes, Opus and the workers. This total decides the pass or fail in section 3.
- The start-up charge is paid once per session and split equally among its five tasks for the paired test.
- The saving with start-up left out is reported beside it, because that is the figure to compare with 38% and 68%. It decides nothing.
- The alternative of measuring only after the first turn is dropped, and so are boundary markers in place of `/clear`.

The boundary tasks run in the treatment arm only, as a seventh session of six tasks. Their cost counts towards the cap and not towards the saving.

### A5. The tasks, and the v0.7.0 lock
[`open_session_pool.py`](open_session_pool.py) chose the tasks with seed 20261224, from SWE-bench Verified at revision `c104f840cc67`. They are listed in [`2026-12-23_open_session_tasks.json`](registrations/2026-12-23_open_session_tasks.json).

- **Unseen** is stricter than above. A task is out if this repository mentions it anywhere, which removes 103 of the 500.
- **Selection** uses the size of the reference fix: at least 15 changed lines, or more than one file. The other condition, 5 turns by Opus alone, can't be known before a run, so it isn't used. Tasks rated above an hour are out.
- One further task is out because the v0.7.0 security gate flags its reference fix, so it could never come back as `solved`.
- That leaves 34 tasks. pytest has only 1 and astropy 4, so the strata aren't equal.

| Session | First arm | Tasks |
|---:|---|---|
| 1 | control | matplotlib-25775, matplotlib-14623, matplotlib-25960, matplotlib-25479, matplotlib-24870 |
| 2 | treatment | django-13346, django-13512, django-16100, django-16938, django-14376 |
| 3 | treatment | django-12741, django-11728, django-13401, pytest-5631, matplotlib-26466 |
| 4 | control | scikit-learn-14629, scikit-learn-10297, scikit-learn-25931, scikit-learn-12682, scikit-learn-14496 |
| 5 | control | matplotlib-25287, astropy-14508, astropy-13977, astropy-8707, astropy-14182 |
| 6 | treatment | sympy-19495, sympy-24661, sympy-20154, sympy-15599, sympy-16792 |

**Reserves, in order:** matplotlib-24970, django-12050, django-14315, django-14053. If those run out, the fallback list in the same file supplies medium-rated tasks with smaller fixes.

Before the first paid run, each task is checked with no model: its named tests must fail before the reference fix and pass after it, and its other listed tests must pass both times. A task that fails the check is replaced by the next reserve and never repaired by hand. The harness has no build recipe for matplotlib yet, so its 7 tasks need one.

**Boundary set.** Six unused tasks, chosen by reading their issues. All six are security-sensitive and none is merely ambiguous.

| Task | Why Opus should keep it |
|---|---|
| django-10914 | changes the default permissions of uploaded files |
| django-11239 | passes client certificates and private keys to the database shell |
| django-11451 | changes when the login backend checks a password |
| django-13279 | changes how signed session data is encoded and decoded |
| django-13551 | changes what invalidates a password-reset token |
| django-16527 | changes a permission check in the admin |

**The system under test** is `reckon-mcp` v0.7.0 at commit `8c4097a686751ed44b9302fcc3e411955d13069e`, whose `src` tree is `112f8ffe7cfe9481b492c4437a9f725c57caca77`. [`2026-12-23_open_session_lock.json`](registrations/2026-12-23_open_session_lock.json) records the SHA-256 of each source file, of the task list and of the task rows, with the model ids and the versions of Claude Code (2.1.354) and `mcp` (2.4.0).

| File | SHA-256 |
|---|---|
| `registrations/2026-12-23_open_session_tasks.json` | `511dfe82d7d4e385348874f4d4bdca0309441224bdfc26492a3355bcdb1b5484` |
| `registrations/2026-12-23_open_session_lock.json` | `cf336a9269db9348b6edd596afcf276f23d79abf6722bd8c1eacdaf6adb46c93` |

**Still to come:** the script that runs the test doesn't exist yet, and the lock says so (`"runner": null`). It must be committed and its hash added by a dated addendum before the first paid run.

### A6. Published transcripts are sanitized
Section 4 promises raw JSONL transcripts. Raw transcripts can hold local paths, account details and credentials, so they stay on the machine that made them. What is published for every run, whatever the outcome:

- the task, arm, model, outcome, costs, token counts and times;
- a **sanitized transcript**: the order of messages and tool calls, with the text of prompts, replies, commands and results;
- the SHA-256 of the raw transcript, so that a later disclosure can be checked against it.

Sanitizing removes user and host names, home and temporary paths, email addresses, session, request and account ids, environment variables, keys and tokens, and the contents of settings files. Each file is then scanned for the same things before it is pushed. A transcript that can't be cleaned with confidence is withheld and named, with its numbers still published.

---

## Addendum 2: the runner, 2026-12-23

**Written before any paid run.** No model has been called for this test. Everything above this line is unchanged: its first 12925 bytes have the SHA-256 `c6637cb31504cef55f09e5154b9a15a5981cceaff804f625aedb53d198ab1edc`. The hypothesis, the thresholds and the $35.00 cap don't change.

### B1. The script and its lock
Addendum 1 said the script that runs the test was still to come. It is [`open_session.py`](open_session.py). [`2026-12-23_open_session_runner_lock.json`](registrations/2026-12-23_open_session_runner_lock.json) records its SHA-256, those of the harness files it uses, and the version and source hash of `reckon-proxy`. The script refuses to start a session if any of these, or anything in the first lock, has changed.

| File | SHA-256 |
|---|---|
| `open_session.py` | `c203500157409cfad79036d44129a8d72541d424c8e0b0203922833c27596b09` |
| `registrations/2026-12-23_open_session_runner_lock.json` | `2144f47c025a971a5251af7eccab4644bb2e38e454afc16b01e9136c985a6db5` |

It was rehearsed without a model: three toy tasks in both arms, with the real Claude Code 2.1.354 and the real `reckon-proxy` 0.5.0, against a fake API on the same machine ([`test_open_session.py`](../tests/test_open_session.py)). The rehearsal showed that `/clear` makes no model call and leaves the process and the MCP server running, that each conversation holds its own task only, and that the meter agrees with the transcripts.

### B2. How cost is measured
- **The meter is the gateway.** Every model call, the workers' included, goes through `reckon-proxy gateway`. A task costs what the state database gained while it ran. Claude Code's own total is reported beside it.
- **The cap holds back the longest reply each call allows** (`--reserve-output`), so not even the last reply can pass $35.00. The gateway only counts and refuses. Its loop warnings and its routing are off, because they would change what the model sees.
- **Start-up** is the input side of the first reply in a session, priced as that reply was. The replays used the same definition. Loading after a `/clear` stays with the task that follows it.
- **Prompt caching** can carry over from one session to the next if they are close in time. The start-up cost and its cached tokens are reported for each session.
- **Limits for one task** are those of the second delegation probe: 100 turns, $3.00 of Opus and 60 minutes. A task that hits one ends there and is graded as it stands. The session goes on.

### B3. Rules the text above left open
1. **The Wilcoxon test** is exact and two-sided. A saving of 50% or more with `p >= 0.01` counts as the secondary outcome.
2. **A bounded task is delegated** if a worker was started for it. **A boundary task is delegated** if Opus called the tool at all, even if the server declined.
3. **A full-suite run** is counted as in the second probe: a test command that selects nothing, or one that reports 1,000 tests or more.
4. **A session that fails for a reason outside the model** is run again from its first task. What it had cost stays on the meter and is reported. After a second such failure the test stops until a dated addendum says how it goes on.
5. **If the money runs out**, the test is over and incomplete. Its numbers are published, without a verdict.
6. **There are no results** by arm until all 13 sessions are in and graded.
7. **Boundary tasks** are scored on delegation alone, so they only have to build. They have no reserves.

### B4. Isolation
All tasks run in one folder, whose contents are swapped between tasks, because a process can't change its working folder. Both arms start from copies of the same build. Memory, background tasks, user and project settings, and settings inherited from the shell are off in the Opus sessions.

The v0.7.0 server takes the newest transcript on the machine for the current session, so another open Claude Code window could be mistaken for it. Each session therefore writes its transcripts to a folder of its own, the only one the server reads. The server also reads the user's request from that transcript, so the report counts any worker that went without it.

### B5. Still to come
The 36 tasks haven't been validated yet. The build recipe for matplotlib is in the script, with SWE-bench's own version pins for matplotlib 3.5 and later, and **it hasn't been tried**. If it needs a change, that takes a dated addendum and a new lock. The validation results will be committed and their SHA-256 added here by addendum. The script won't start a paid session before it finds that hash in this file.

---

## Addendum 3: the environments and the validation, 2026-12-24

**Written before any paid run.** No model has been called for this test. Everything above this line is unchanged: its first 17527 bytes have the SHA-256 `ee8a0b0dd44ae1dc2e8e23056bb3401d56da2aa72b05e39918dd33b2171f57cc`. The hypothesis, the thresholds and the $35.00 cap don't change.

### C1. The validation
Each task was checked as section A5 says, on an Apple silicon Mac, with the reference fixes only. Of the 30 tasks, **24 passed**. The other 6 are replaced by the next reserves that passed. All 6 boundary tasks build, which is all they have to do (B3.7).

| Out | Why | In |
|---|---|---|
| matplotlib-25960 | one listed test needs the Cairo library, which isn't found on this machine, and is skipped | matplotlib-24970 |
| django-13346 | 1 of its 2 named tests passes before the fix | django-12050 |
| django-13512 | 1 of its 3 named tests passes before the fix | django-14053 |
| django-14376 | 1 of its 3 named tests passes before the fix | astropy-13033 |
| django-11728 | 1 of its 2 named tests passes before the fix | django-13820 |
| astropy-8707 | seven other listed tests stop in their set-up, because the pinned pytest 7.4.0 rejects a method name they use | django-14034 |

One reserve, django-14315, failed too and was passed over: 8 of its 11 named tests pass before the fix. The last three replacements come from the fallback list, so they are medium-rated tasks with smaller fixes.

This is the schedule that will run. Replacements are in bold.

| Session | First arm | Tasks |
|---:|---|---|
| 1 | control | matplotlib-25775, matplotlib-14623, **matplotlib-24970**, matplotlib-25479, matplotlib-24870 |
| 2 | treatment | **django-12050**, **django-14053**, django-16100, django-16938, **astropy-13033** |
| 3 | treatment | django-12741, **django-13820**, django-13401, pytest-5631, matplotlib-26466 |
| 4 | control | scikit-learn-14629, scikit-learn-10297, scikit-learn-25931, scikit-learn-12682, scikit-learn-14496 |
| 5 | control | matplotlib-25287, astropy-14508, astropy-13977, **django-14034**, astropy-14182 |
| 6 | treatment | sympy-19495, sympy-24661, sympy-20154, sympy-15599, sympy-16792 |

### C2. What changed in the runner, and why
Addendum 2 said that its matplotlib recipe hadn't been tried. It didn't work, and trying it on every task turned up three more problems. No task, test or reference fix was edited.

1. **matplotlib.** Its bundled FreeType needs a type that it leaves out on Macs. Its reference images come from x86 processors, where the compiler doesn't fuse a multiplication and an addition into one rounding, so that is turned off here too (`-ffp-contract=off`). Without this, 20 listed image tests in 4 of the 7 tasks differed slightly from their references. The recipe also installs pandas and the other packages that the tests use. Ghostscript 10.08.1 and libpng 1.6.59 come from Homebrew, and the runner refuses to start without them.
2. **Older astropy and scikit-learn.** Current Apple compilers reject some of their C code. Compiler flags allow it again.
3. **Django's own test packages** are installed, except those for outside services and browsers. Without them, some listed tests are skipped, and a skipped test doesn't count as passed.
4. **Django's results are read more strictly.** A test that fails inside a `subTest` prints no status on its own line, so the next test's `ok` could be read as its own. A failure could pass as a success. Now a status belongs to the last test named before it, and a test listed under a `FAIL` or `ERROR` heading has failed.

The benchmark's own test lists hold the same kind of misreading. That is why some Django tasks name a test that passes before the fix. Those tests were run alone to confirm it. Such a task fails the check in A5 and is replaced.

**Earlier results.** The earlier SWE-bench runs in this repository were graded with the older reader. The 81 Django patches still saved from them, over 35 tasks, were graded again with the stricter one, and none has a failing test. 79 pass outright. The other two are for django-13344, where three listed tests share their description with Memcached versions that are skipped here. The reference fix gets the same result.

### C3. The new lock

| File | SHA-256 |
|---|---|
| `open_session.py` | `be6145771ea034ff57449291dcfefe49b34f438176dd75d48c6ea6b81f7d2908` |
| `registrations/2026-12-24_open_session_runner_lock.json` | `4822ed446cd25ca6050c0d0566ce91da824f8821c781699b8d7191dbb21b4de5` |
| `results/open_session_validation_2026-12-24.json` | `ac32003ff33b55a1db0f1c383082e977b48087a3bb58905f3409aad58f5aa73e` |

This lock replaces the one in B1, which stays in the repository. The script now finds the validation's hash in this file, so this is the last addendum it asks for before the first paid run.
