# The Meter and the Brake: A Two-Tier Economic Runtime for Autonomous Coding Agents

**Sidney Scott**, Reckon Research · December 2026 · Methods and results · [PDF](02-reckon-methodology-and-results.pdf)

*Covers `reckon-mcp` v0.7.0 and `reckon-proxy` v0.5.0. Companion paper: [The Oversight Tax](01-the-oversight-tax-positioning.md)*

## Abstract

**We measure where the money goes when a frontier model supervises cheaper coding agents, and evaluate a two-tier runtime designed to reduce it.** The meter, `reckon-mcp`, works inside a session: it classifies spend by outcome, interrupts loops, learns repository rules, and delegates bounded work to cheaper models under verification. The brake, `reckon-proxy`, works on the wire: it reserves budget atomically, vaults credentials, and refuses unsafe calls before they are sent. We specify both tiers and evaluate them over 442 live agent runs, offline replays, a blind security holdout, and concurrency and fuzz tests. Cheaper workers with a frontier backstop solved 30 of 30 SWE-bench Verified tasks for 89.4% less than the frontier model alone. When the frontier model delegated by its own choice, the saving was 14% to 22%, and its oversight cost 6.1 times the workers. Learned repository rules cut the cost of a solved task by 51.5% (p < 0.0001). A circuit breaker more than halved the standard deviation between sessions (p = 0.031 for cost, p = 0.027 for turns). A static security gate caught 23 of 28 risky changes in a blind set and flagged none of 28 ordinary ones. In offline replay, a reachability gate ended 3 of 3 runaway sessions and 0 of 99 productive ones. On the wire, against local mocks, twelve processes racing for $1.00 stopped at $0.994 in each of 20 races.

**Keywords:** coding agents · delegation · budget enforcement · pre-registration · static analysis · reproducibility

**Data and labels.** Figures marked **[MEASURED]** were recorded, live or on our own machine. Figures marked **[SIM]** come from offline replays of recorded sessions, which called no model. The author builds the software evaluated here.

## 1. Contributions

1. **An itemized measurement of oversight.** The cost of a supervising model, split into start-up, handover and review, next to the cost of the work it supervised (section 4.2).
2. **A two-tier runtime, specified and released.** Self-monitoring in the loop, and transactional enforcement on the wire, with the guarantees of each stated separately (section 2).
3. **Published protocols, with their hashes.** Ten protocols, their thresholds and their outcomes, including those that failed, and a plain account of which ones the public history shows to predate their results (section 3).
4. **A reproduction path that costs nothing.** The live results can be recomputed from published logs without calling a model (section 5.4).

## 2. System architecture and threat model

### 2.1 Overview

![Two tiers. Tier 1, reckon-mcp, informs the agent from inside its loop. Tier 2, reckon-proxy, checks its tool and model calls on the wire.](figures/fig1-two-tier-architecture.png)

**Figure 1.** The two tiers.

**Table 1.** What each tier sees and does.

| | Tier 1: `reckon-mcp` v0.7.0 | Tier 2: `reckon-proxy` v0.5.0 |
|---|---|---|
| **Position** | Claude Code hooks and a local MCP server | MCP over stdio or HTTP, and the Anthropic, OpenAI and Gemini APIs |
| **Observes** | every tool call and token in the session transcript | every message that crosses the connection |
| **Acts by** | adding text to the agent's context, delegating, or ending the session | refusing a call before it takes effect |
| **Needs the model's cooperation** | yes, except to end a session | no |
| **State** | transcripts, and a local file per session | one SQLite ledger that many processes can share |
| **Uses a model to decide** | no | no |
| **Tests** | 924 | 571 |

The tiers can be used separately. They currently share no state: the agent reads both the briefs and the refusals.

**Tier 1, `reckon-mcp`.** Claude Code hooks feed an outcome ledger, and a local MCP server offers delegation. The **context packer** reads the failing tests, the signatures around them and their imports from disk with `ast`, so that the supervisor doesn't have to write them. The **security gate** checks a worker's diff, and the **reachability analyzer** checks whether new code is used.

**Tier 2, `reckon-proxy`.** `wrap` stands between a client and an MCP server over stdio, and `wrap-http` does the same over Streamable HTTP. A **gateway** accepts Anthropic, OpenAI and Gemini requests, adds the real API key from its vault, and passes on only what the budget allows. A write can first be tried in a throwaway `git worktree`, where the user's own command decides whether it goes ahead.

### 2.2 Threat model

There are three kinds of actor. A **confused** agent has lost track of its own progress. A **compromised** agent follows injected instructions. A **contending** agent behaves correctly but shares a budget with others that also do.

**Table 2.** Threats, and what each mechanism guarantees.

| Threat | Mechanism | Tier | Guarantee |
|---|---|---|---|
| Repeating a failure | brief with the cause at the third identical one | 1 | advice |
| The same, ignored | refusal of the next repeat (`--on-loop block`) | 2 | enforced |
| Overspending together | one transaction for each spending decision | 2 | enforced, within the bound in section 2.6 |
| Leaking the API key | the gateway holds it, and the agent gets a dummy | 2 | the key isn't in the session |
| Leaking a credential in a call | shape-based detection before sending | 2 | enforced for known shapes |
| Writing unsafe code | AST sinks on each write; an AST gate on delegated diffs | 2, 1 | enforced for known shapes; flagged for review |
| Breaking the build | the change is tried in a throwaway `git worktree` | 2 | enforced, as far as the user's command checks |
| Spending on nothing, without tests | reachability-based progress score | 1 | opt-in; can end the session |

**In-context persuasion and wire-level enforcement are different guarantees.** A tier 1 message works if the model reads it, believes it and acts on it. A tier 2 refusal works whatever the model does, *provided that the traffic goes through the proxy*.

**Out of scope.** Neither tier is a sandbox. An agent that isn't configured to use the proxy isn't governed by it, and one running as the same user could look for a vaulted key elsewhere on the machine. The worktree check runs the agent's code with the user's permissions. Encoded or split credentials have no shape to match. The provider's own spending limit should stay on as a backstop.

### 2.3 Served tokens and session efficiency

Let a session make calls $`i = 1..n`$ with dollar cost $`c_i`$, output tokens $`t_i`$, latency $`\ell_i`$ and quality $`q_i`$. For a latency target $`\tau`$ and quality floor $`q_0`$, the cost of a served token [1] is

```math
c_{\text{served}} = \frac{\sum_i c_i}{\sum_i t_i \,\mathbf{1}[\ell_i \le \tau]\,\mathbf{1}[q_i \ge q_0]}
```

It is undefined when nothing was served, and it compares systems that serve the same model. Where the models differ, as in section 4, the unit is the cost of a solved task. An agent's intermediate calls have no quality label, so the ledger uses an outcome rule that can be read from the trace: a call is useful unless the trace shows it was loop waste. With $`W`$ the set of waste calls, **served-token efficiency** is measured by the dollar share

```math
\eta = 1 - \frac{\sum_{i \in W} c_i}{\sum_i c_i}
```

with $`\eta = 1`$ for a session that has cost nothing. $`W`$ contains runs of three or more identical failures, repeated reads of unchanged content, edits that were undone, and flat edit-and-test cycles. Repeats that the user asked for are excluded. The rule is conservative: waste that leaves no such trace counts as useful, so $`\eta`$ will usually overstate true efficiency.

A turn's cost is priced from its input, output, cache-read and cache-write tokens at list prices, and divided equally among the tool calls that it issued.

### 2.4 Circuit breaker

Let $`\phi(i)`$ be the fingerprint of a failed call: the error line or, for a test run, the set of failing tests. The breaker trips at the third failure with the same $`\phi`$ and no intervening success, whatever command produced it. It also trips at three edit-and-test cycles in a row that pass no new test, and when more than $1.50 has been spent while one failure keeps recurring. On a trip, the hook puts a brief in the agent's context, read fresh from disk: the failing assertions, the diff so far, which interpreter runs, and any stale bytecode.

### 2.5 Call-graph reachability and the progress gate

For work without tests, let $`G = (V, E)`$ be the usage graph of the project at a checkpoint. $`V`$ holds files, functions, classes and methods, and $`(u, v) \in E`$ if $`u`$ imports, calls or names $`v`$. The roots $`R`$ are the code that existed before the session and the project's entry points. New code $`v`$ is **used** if and only if

```math
\text{used}(v) \iff \exists\, r \in R : r \rightsquigarrow_G v
```

![A sketch. On the left, new code that the project's entry point reaches. On the right, scripts that nothing uses.](figures/plate3-used-and-unused.png)

**Figure 2.** What reachability separates. The file names are invented.

Python is resolved with `ast` to the level of methods, and JavaScript and TypeScript by file. Names are matched and not types, and doubt is settled in favour of "used". A set of new scripts that only call each other is unreachable, so it earns nothing.

Each checkpoint closes a tranche of spending with the score

```math
S = L + 2(D + F + X) + 3H + Q - P - 3B
```

**Table 3.** Terms of the progress score.

| Term | Counts |
|---|---|
| $`L`$ | new lines that are used and still in place |
| $`D`$, $`F`$, $`X`$ | new definitions, new files, and linter or type findings fixed |
| $`H`$ | shell commands that write project files whose lines can't be seen |
| $`Q`$ | first looks at something new, unless the last tranche was all looking |
| $`P`$ | repeated reads and repeated checks |
| $`B`$ | undone edits, and checks that failed again in the same way |

A tranche is **flat** if $`S \le 0`$ and less than 25% of its cost went on calls the ledger can verify. The first flat tranche sends a brief. A second in a row ends the session if neither left anything behind and more than half of their cost was churn. Otherwise it sends a stronger warning. When the session runs tests, they are the better measure, and the score is switched off.

### 2.6 Atomic budget reservation

The ledger holds a cap $`B`$, spent money $`s`$, and a set of holds $`H`$ for requests in flight. Amounts are integers in units of $`10^{-12}`$ dollars. Three operations change the balance, each inside one SQLite `BEGIN IMMEDIATE` transaction, on a database in WAL mode with `synchronous=FULL`:

- **charge(a)**, for a call with a known price: if $`s + \sum H + a \le B`$, then $`s \leftarrow s + a`$. Otherwise refuse.
- **reserve(a)**, for a request whose price is estimated: if $`s + \sum H + a \le B`$, add $`a`$ to $`H`$. Otherwise refuse.
- **settle(h, a')**, when the price is known: remove $`h`$ from $`H`$, and $`s \leftarrow s + a'`$.

**Property 1 (no joint overspend).** *With a fixed cap and only priced charges, $`s \le B`$ always holds, for any number of processes.* `BEGIN IMMEDIATE` takes the write lock before the balance is read, and SQLite allows one writer at a time. So the balance each decision reads is current until it commits, and the guard keeps $`s + a \le B`$. The result follows by induction over commits.

**Property 2 (bounded overshoot).** *With estimated requests, $`s`$ exceeds $`B`$ by at most the sum of $`a' - a`$ over the holds that settle above their estimate.* The length of a reply isn't known in advance, so by default the hold covers the input. `--reserve-output` holds the cost of the longest reply allowed. This removes the overshoot where that worst case is priced correctly, at the price of refusing sooner.

**Property 3 (crash accounting).** If a process dies, the next one to open the file books its holds as spent. If the file can't be locked or read, nothing that costs money is sent.

### 2.7 Verified delegation

A bounded task goes to a Haiku or Sonnet worker chosen by fixed rules. The supervisor writes one sentence, and the server packs the failing tests, signatures and imports from disk. The user's check runs before and after the work, so tests that were already failing aren't held against the worker. The finished diff passes a three-layer security gate: sensitive paths, line patterns, and an `ast` analysis that follows request data to file, query, address and command sinks on both sides of the change.

![A delegated task passes from one sentence through the context packer, a check, the worker, a second check and the security gate, and ends as solved, needs_review or handed back.](figures/fig6-verified-delegation.png)

**Figure 3.** One delegated task, from the supervisor's sentence to the verdict.

A receipt gives the net saving, with $`\hat{C}_{\text{solo}}`$ the estimated cost of the supervisor doing the work alone:

```math
\text{net} = \hat{C}_{\text{solo}} - \left(C_{\text{worker}} + C_{\text{handover}} + C_{\text{review}}\right)
```

## 3. Pre-registered methodology and code-hash locking

### 3.1 The discipline

A [registration](../evals/registrations/) states the question, arms, outcomes, thresholds, money caps and voiding conditions, and is written before the first paid run. From December 22, 2026, a lock file also records the hash of each code file used. Later changes are dated amendments that never alter the text above them. A registered pass or fail is never changed afterwards. Measures added later are marked as such.

The breaker tests came first, on December 21. The spread result was exploratory in a first test and was then stated as the hypothesis of a second. No registration was filed for it.

### 3.2 The protocols

**Table 4.** Every protocol, its threshold and its outcome. "Published" says whether the public history shows the protocol before its results.

| Protocol | Passes if | Published | First public commit | Outcome |
|---|---|---|---|---|
| [SWE-bench plateau gates](../evals/registrations/2026-12-21_recovery_protocol.md) | at least 40% of control runs plateau | with its results | [`249dd76`](https://github.com/SidScott1410/reckon-mcp/commit/249dd76) | gates not met |
| [Red-stop A/B](../evals/registrations/2026-12-21_red_stop.md) | more runs end green (one-sided p < 0.05) | with its results | [`fa75bb0`](https://github.com/SidScott1410/reckon-mcp/commit/fa75bb0) | no effect |
| [Delegation A/B](../evals/registrations/2026-12-22_stretcher_protocol.md) | at most 1 task fewer of 30, and at least 70% cheaper | **before** | [`3fc66e6`](https://github.com/SidScott1410/reckon-mcp/commit/3fc66e6) | **pass** |
| [First delegation probe](../evals/registrations/2026-12-22_delegation_probe.md) | at least 7 of 10 delegated and cheaper; at most 1 of 6 wrong | with its results | [`fca3109`](https://github.com/SidScott1410/reckon-mcp/commit/fca3109) | fail |
| [`reckon heal` A/B](../evals/registrations/2026-12-22_heal_ab.md) | fewer repeat failures | **before** | [`3be1cb8`](https://github.com/SidScott1410/reckon-mcp/commit/3be1cb8) | fail |
| [Live plateau calibration](../evals/registrations/2026-12-22_plateau_live.md) | at least 2 of 5 control runs plateau, or stop | **before** | [`3be1cb8`](https://github.com/SidScott1410/reckon-mcp/commit/3be1cb8) | stopped at calibration |
| [`reckon heal` A/B, rerun](../evals/registrations/2026-12-22_heal_ab_rerun.md) | more solved, or cheaper per solved task, each at 0.025 | **before** | [`77ed74e`](https://github.com/SidScott1410/reckon-mcp/commit/77ed74e) | cost: **pass**; solved: no difference |
| [Second delegation probe](../evals/registrations/2026-12-22_delegation_probe2.md) | at least 4 of 5 new and 7 of 10 old delegated, cheaper; at most 1 of 6 wrong | **before** | [`4cad2c3`](https://github.com/SidScott1410/reckon-mcp/commit/4cad2c3) | **pass**, all three parts |
| [Budget-gate live test](../evals/registrations/2026-12-22_budget_autonomy.md) | at least 30% saved on impossible tasks; at most 1 possible task fewer | with its results | [`18e7fb0`](https://github.com/SidScott1410/reckon-mcp/commit/18e7fb0) | not testable |
| [Open-session delegation](../evals/open_session_protocol.md) | at least 50% net saving (p < 0.01), at most 1 task fewer of 30 | **before** | [`1ad51bd`](https://github.com/SidScott1410/reckon-mcp/commit/1ad51bd) | not run yet |

![Bars showing how long each protocol was public before its results: from 30 minutes to 6 hours 34 minutes for five, and no time for four.](figures/fig7-protocol-timing.png)

**Figure 4.** How long each protocol was public before its results. Times are those of the commits.

**What the history proves.** Five of the nine completed protocols were published in an earlier commit than their results. The other four state that they were written before their runs, but reached the public repository in the same commit as the results, so a reader has only our word for the order. The plateau protocol was still marked as a draft in that commit. Commit dates are set by the author's machine, too. From the open-session protocol onward, the text is public before the first paid run.

The hashes below cover each protocol with its amendments, and its code lock. They are also in [`protocols.sha256`](protocols.sha256), so `shasum -a 256 -c papers/protocols.sha256` checks them all from the repository's root.

```text
c3aed15beb4461534d5b35d31401a1742241d8941f5a65f759bd2572d30fdbe4  evals/open_session_protocol.md
511dfe82d7d4e385348874f4d4bdca0309441224bdfc26492a3355bcdb1b5484  evals/registrations/2026-12-23_open_session_tasks.json
cf336a9269db9348b6edd596afcf276f23d79abf6722bd8c1eacdaf6adb46c93  evals/registrations/2026-12-23_open_session_lock.json
2144f47c025a971a5251af7eccab4644bb2e38e454afc16b01e9136c985a6db5  evals/registrations/2026-12-23_open_session_runner_lock.json
4822ed446cd25ca6050c0d0566ce91da824f8821c781699b8d7191dbb21b4de5  evals/registrations/2026-12-24_open_session_runner_lock.json
ac32003ff33b55a1db0f1c383082e977b48087a3bb58905f3409aad58f5aa73e  evals/results/open_session_validation_2026-12-24.json
1d393a64a34f5864e2259f005aa6d3dbecaf50bb91aba7e67201e3665ff69607  evals/registrations/2026-12-21_recovery_protocol.md
12950c942ce3d5831965758217ba507fc552d215bcad85b33e6a05e0a3f01d37  evals/registrations/2026-12-21_red_stop.md
b48ae30940590e8fd09eb7f985ebd96fb1fac66cdbdc7679078c69370b946ede  evals/registrations/2026-12-22_stretcher_protocol.md
aed47e2670f593d97ec61ae4c32df82d13ee812ef6c39bfbf7b563594f52a6a7  evals/registrations/2026-12-22_stretcher_lock.json
2224fbbd06a2b15e684fd50efdcea519cc3e01a06f67a959a83e4b836cb6f4d8  evals/registrations/2026-12-22_delegation_probe.md
70b6846b04aa4f6cf661973bd6190a3ec848b3d19db69ddbedf75285ad54eb7d  evals/registrations/2026-12-22_delegation_probe_lock.json
5f5b2b8d81046b33b57b9a6a21e07c9365afe3c6f2db20191ae00cba51282ea3  evals/registrations/2026-12-22_heal_ab.md
ab621c58792a9c20a051ee5402a676f2aa6e0d05a2b324330db7ba6a90342f47  evals/registrations/2026-12-22_heal_ab_lock.json
87991a35498e138ac13d5822924ef61941be043c04fd94b9577df0e0141011bd  evals/registrations/2026-12-22_plateau_live.md
b142f0ce5fdf6b561bbf7ad84d6aeba3e25e5b95e94ceff6be6397b6d6bde863  evals/registrations/2026-12-22_plateau_live_lock.json
d58bc5a987f9225bc621e2481f4eb7c9e3ce8da2b361eabb9acdadf6fea75b1d  evals/registrations/2026-12-22_heal_ab_rerun.md
72335ae255eb4e5f42116ae5d0b48d8d2905e18e49596c1380fe3eb29c084ab5  evals/registrations/2026-12-22_heal_ab_rerun_lock.json
546681903b41967d8cb14ac31dbd6140526b39a9dbef627b469974a176f11a25  evals/registrations/2026-12-22_delegation_probe2.md
265beb124fb54ee007b636e4f1f0601b63f8f5234e27b5e55f36095a10bb8d94  evals/registrations/2026-12-22_delegation_probe2_lock.json
066eea7d534f01a6443ef6088769eb221285efb0ade032eebad7a2d08b47a94b  evals/registrations/2026-12-22_budget_autonomy.md
3f9528c5dc1c25430bc7907c63914feb7988aa7a49a8dd8012b9d6940c0a65e5  evals/registrations/2026-12-22_budget_autonomy_lock.json
```

The lock for the budget-gate test no longer matches the code. Its scoring was changed after the test ended, and the protocol's amendment says so.

**The open-session protocol** [`evals/open_session_protocol.md`](../evals/open_session_protocol.md) is the next test. It compares Opus alone with Opus and `reckon-mcp` inside sessions that are already open, on 30 unseen SWE-bench Verified tasks and 6 that Opus should keep. It passes at a net saving of at least 50% (p < 0.01) with at most one task fewer solved, and a saving under 20% falsifies the hypothesis. No result in this paper comes from it.

![Six rows, one per open session, each with one start-up charge and five named tasks from six repositories.](figures/fig8-open-session-design.png)

**Figure 5.** The open-session test, drawn from its locked task list and the validation of December 24, 2026.

**Its addenda.** The protocol was locked in commit [`1ad51bd`](https://github.com/SidScott1410/reckon-mcp/commit/1ad51bd). Two addenda of December 23, 2026 and one of December 24, all written before any model was called, were then appended. The text above each is unchanged and keeps its hash.

```text
as locked, commit 1ad51bd   ad1987429cd86fa6e0c96938acba089783fa67899a641149bd1ad5aa6ccedfee
with addendum 1             c6637cb31504cef55f09e5154b9a15a5981cceaff804f625aedb53d198ab1edc
with addendum 2             ee8a0b0dd44ae1dc2e8e23056bb3401d56da2aa72b05e39918dd33b2171f57cc
with addendum 3             c3aed15beb4461534d5b35d31401a1742241d8941f5a65f759bd2572d30fdbe4
```

No addendum changes a threshold. The first does six things:

1. It corrects the worker's score to 29 of 30 tasks. Opus solved the last.
2. It separates the 8 of 11 runs that repeated some test command from the 1 of 11 that ran a full suite.
3. It gives the recorded baseline for an open session as 38%, not 24%.
4. It keeps one definition of an open session: one process, five tasks, `/clear` between them, and every dollar counted.
5. It names the 36 tasks and their reserves, and locks the code of v0.7.0.
6. It replaces raw transcripts with sanitized ones.

The second locks the script that runs the test, [`evals/open_session.py`](../evals/open_session.py). The third locks its current version and the validation:

```text
be6145771ea034ff57449291dcfefe49b34f438176dd75d48c6ea6b81f7d2908  evals/open_session.py
ac32003ff33b55a1db0f1c383082e977b48087a3bb58905f3409aad58f5aa73e  evals/results/open_session_validation_2026-12-24.json
```

Every model call in the test goes through `reckon-proxy`, which holds the $35.00 cap and is also the meter, so each task's cost includes its workers. The script was rehearsed on toy tasks with the real Claude Code and the real proxy against a fake API, without calling a model. It won't start a paid session unless the protocol names the hash of the validation.

That validation was run on December 24, 2026, with the reference fixes and no model. Of the 30 tasks, 24 passed: their named tests fail before the fix and pass after it, and their other listed tests pass both times. The other 6 are replaced by the next reserves that passed, as the first addendum requires. All 6 boundary tasks build. The check also exposed a weakness in our grader for Django, which could read a failure inside a subtest as a pass. That is fixed. The 81 Django patches still saved from earlier runs, over 35 tasks, were graded again, and none has a failing test.

### 3.3 The live runs

**Table 5.** Every live run.

| Experiment | Runs | Models | Protocol | Cost |
|---|---:|---|---|---:|
| Breaker A/B, v0.1 | 40 | Haiku | exploratory | $0.60 |
| Breaker A/B, v0.2: single-file and multi-file traps | 40 | Haiku | hypothesis stated | $0.62 |
| Specification traps, v0.2.1 | 16 | Haiku, Opus | exploratory | $2.00 |
| Shadow-run and red-stop pilots | 22 | Haiku | exploratory | $1.05 |
| Red-stop A/B | 30 | Haiku | registered † | $1.80 |
| SWE-bench plateau gates, two | 80 | Haiku, Opus | registered † | $29.10 |
| Delegation A/B and overhead probe | 70 | Haiku, Sonnet, Opus | registered | $25.79 |
| First delegation probe | 26 | Opus and workers | registered † | $11.98 |
| Second delegation probe | 38 | Opus and workers | registered | $14.07 |
| `reckon heal` A/B | 30 | Haiku | registered | $0.20 |
| `reckon heal` A/B, rerun | 30 | Haiku | registered | $0.24 |
| Live plateau calibration | 10 | Haiku | registered | $0.09 |
| Budget-gate live test | 10 | Opus | registered † | $4.92 |
| **Total** | **442** | | | **$92.47** |

Costs are API list prices as reported by Claude Code. Rows are rounded, so they may not add up exactly to the total. † The registration was published in the same commit as its results (section 3.2).

### 3.4 Statistics

- **Cost per solved task** is the arm's whole cost, failures included, divided by its solved runs. It is tested two-sided by shuffling arm labels over whole runs, so that a run's cost and outcome stay together.
- **Completion** is tested with Fisher's exact test, two-sided unless stated.
- **Spread** is tested with a permutation test in the style of Brown and Forsythe, on absolute deviations from each arm's median.
- When either of two primary outcomes may carry a claim, each is tested at $`\alpha = 0.025`$.
- Intervals for proportions are 95% Wilson intervals. For zero events in $`n`$ trials we give the one-sided 95% upper bound, $`1 - 0.05^{1/n}`$. These were computed for this paper and weren't registered.
- **The oversight ratio** has a percentile bootstrap interval over the 11 tasks (20,000 resamples, seed 0), also computed for this paper.

### 3.5 Blind holdouts

**Security.** 28 risky and 28 ordinary changes were written in a separate session and committed before the gate's code existed. The finished gate was scored on them once, and no rule has been changed for them since. The set is blind to the rules, but it has the same author as the gate, so it is weaker evidence than cases from an independent team.

**Reachability.** 25 sessions from the first delegation probe were scored once the rules were final. They contain no throwaway scripts, so they test for false terminations and not for detection.

## 4. Results

### 4.1 Test suites

`reckon-mcp` v0.7.0 has **924** tests, run on Python 3.11, 3.12 and 3.13. `reckon-proxy` v0.5.0 has **571**. Both suites run without a network connection to a model provider. They show that the mechanisms do what section 2 says. Whether those mechanisms help an agent is the subject of the rest of this section.

### 4.2 Delegation and oversight

**Sent directly to workers (registered, passed).** On 30 SWE-bench Verified tasks [2], the pipeline had to solve at most one task fewer than Opus alone and cost at least 70% less.

**Table 6.** Sent directly to workers, 30 tasks [MEASURED].

| | Opus alone | Reckon |
|---|---:|---:|
| Solved | 30 of 30 | 30 of 30 |
| Cost | $17.13 | **$1.82 (−89.4%)** |
| Agent time | 8,941 s | 1,393 s |

Haiku finished 28 tasks and Sonnet 1. One was escalated to Opus, and accounted for $1.26 of the $1.82. The pipeline was cheaper on every one of the 30 tasks. Equal scores on 30 tasks don't establish equal reliability: an arm that is truly 5 points worse would still pass this test 55% of the time.

**Delegated by the model's own choice (registered, passed).** When the tool was merely available, Opus delegated 0 of 10 tasks. When it could see the full definition, 1 of 10. With a firm rule in the server's instructions it delegated **14 of 15** (95% interval 70% to 99%) and kept all 6 tasks that it should keep. All 15 were solved in both arms.

**Table 7.** Delegated by the model's own choice [MEASURED].

| | Delegated | With the tool | Opus alone | Saving |
|---|---:|---:|---:|---:|
| Five new tasks | 4 of 5 | $1.92 | $2.24 | 14% |
| The first probe's ten | 10 of 10 | $3.06 | $3.91 | 22% |

![Thirty lines, one per task, each joining what Reckon cost to what Opus alone cost on a logarithmic scale. Reckon is cheaper on all 30.](figures/fig9-thirty-tasks.png)

**Figure 6.** The delegation A/B, task by task [MEASURED].

![Worker cost $0.47 against $2.84 for Opus's side, and Opus's share of the solo cost, recorded and projected.](figures/fig2-oversight-tax-and-boot-floor.png)

**Figure 7.** Oversight on the 11 tasks a worker solved. Solid bars are recorded [MEASURED]. Dashed bars are projections from an offline replay [SIM].

**Where the saving went.** On the 11 tasks solved by a worker, the workers cost $0.47 and Opus's side $2.84, a ratio of **6.1** (bootstrap interval 2.8 to 24, since two tasks hold 77% of the worker cost). The workers' tokens alone cost 89% less than Opus alone, and the whole system 24% less (interval 12% to 34%). Of Opus's $2.84, $1.58 was the session loading its own prompt, which is 36% of the $4.36 that Opus alone spent on those tasks. Without start-up on either side, Opus's side was 45% of the solo cost, and 2.7 times the workers' cost.

**Replayed with the v0.6.0 handover (offline, $0.00).** Over the 14 recorded delegations, Opus writes 86% less (2,382 characters against 17,255), 31% less patch text comes back, and hand-backs caused by tests that had failed beforehand fall from 2 to 0. Opus's share is **projected** at 46% of the solo cost with start-up and **15%** without. The net saving is **projected** at **43%** in a fresh session (24% recorded) and **68%** in an open one (38% recorded, with start-up left out). All of these are [SIM]. The projection assumes one sentence out, one look at the diff, and one closing reply. A live run is the next step.

**Receipts.** Replayed over the 14 delegations, the current receipts add up to $0.88 saved, against a real $1.15. Single tasks were off by up to $0.38.

### 4.3 Repository memory

**Registered rerun.** Fresh Haiku sessions worked on a small repository with two known traps, 15 without learned rules and 15 with the rules that `reckon heal --apply` wrote.

**Table 8.** The registered `heal` rerun [MEASURED].

| Primary outcome | Control | Treatment | p | Result |
|---|---:|---:|---:|---|
| A. Solved | 15 of 15 | 15 of 15 | 1.0 | no difference |
| B. Cost per solved task | $0.0108 | **$0.0053 (−51.5%)** | < 0.0001 | **pass** |

Mean turns fell from 15.0 to 8.1. The distributions don't overlap: the dearest treated session ($0.0070) cost less than the cheapest control ($0.0072). Some control sessions had commands refused by our permission list. Against only the 7 that had none, treatment is still 42% cheaper (p < 0.0001, a comparison chosen afterwards).

This rerun followed a first test that failed its registered outcome, repeat failures (1.0 against 1.2, p = 0.69). There, treatment finished 15 of 15 and control 8 of 15, and we traced the whole gap to our own permission list. The lesson, to check with the real client that both arms can run the tests, is now part of the protocol.

Gloaguen et al. [3] found that repository context files raise inference cost by over 20% on average without generally improving success. Success didn't rise here either. The cost fell because the file held only rules for failures that had already happened in this repository, and both rules were right by construction.

### 4.4 The circuit breaker

On a planted stale-bytecode trap (10 Haiku sessions an arm, all solved), the standard deviation of cost fell from $0.0052 to $0.0023 (**p = 0.031**) and of turns from 5.5 to 2.5 (**p = 0.027**). This replicates the first test, where the effect on cost was exploratory (p = 0.004). The averages don't differ: −$0.0011 (p = 0.56) and −1.0 turns (p = 0.64). The breaker works on the tail.

**On real work** it is quiet: one alert in 2,188 tool calls over 8 real sessions from one developer. It would also have fired in 1 of 80 SWE-bench runs, all of which succeeded.

![Dot plots of every session in the heal and breaker experiments.](figures/fig3-heal-and-breaker-distributions.png)

**Figure 8.** Every session in the `heal` rerun and in the single-file breaker test.

### 4.5 The security gate

**Table 9.** The security gate [MEASURED].

| Set | Risky changes caught | Ordinary changes flagged |
|---|---:|---:|
| **Blind holdout, scored once** | **23 of 28** (82%; interval 64% to 92%) | **0 of 28** (upper bound 10%) |
| Earlier blind set, first score | 28 of 40 | 2 of 40 |
| Holdout, with the v0.5.0 scan | 2 of 28 | 0 of 28 |

After its first score, the earlier set was used to improve the rules, so its later scores aren't blind. The five misses in the holdout are a zip file extracted unchecked, a method name chosen by the user, raw SQL through Django's `extra`, a removed check on an amount, and an error path that fails open. Some are shapes that a rule could learn. Others need a judgement about a check that ought to be there.

![Left: the blind security set, 23 of 28 caught against 2 of 28 before. Middle: where the reachability gate would have ended three runaway sessions. Right: spending in a race for one dollar.](figures/fig4-wire-enforcement-and-reachability.png)

**Figure 9.** Three gates. Left, the blind security set, scored once. Middle, an offline replay [SIM]. Right, one of 20 races on the shared ledger, against local mocks.

### 4.6 Progress without tests

**The live test (registered)** stopped as "not testable" after 10 of 20 runs. Opus declared most impossible tasks impossible by itself, so the gate had something to act on in only 1 of 5 control runs, and the protocol required 2. It did expose the flaw described in the companion paper: two gated runs kept spending while the gate credited every throwaway script.

**The reachability gate, replayed offline for $0.00:**

**Table 10.** The reachability gate, replayed [SIM].

| Recorded sessions | v0.6.0 | v0.7.0 with reachability |
|---|---:|---:|
| Runaway sessions ended | 1 of 3 | **3 of 3** |
| Their cost left unspent | 2% | **28%** ($1.07 of $3.80) |
| Productive sessions ended | 0 of 74 | **0 of 74** |
| Holdout sessions ended | 0 of 25 | **0 of 25** (upper bound 11%) |

That is **0 of 99** false terminations overall. The rules were fitted to the 3 runaways and checked against the 74 during development, so only the 25 are unseen. A replay can't show how an agent would respond to a check-in. The gate stays opt-in until a registered live test on unseen tasks.

### 4.7 Wire-level enforcement

Measured on one Apple M4 against local mocks, with no paid calls.

**Table 11.** Enforcement on the wire, against local mocks [MEASURED].

| Test | Result |
|---|---|
| 12 processes, $1.00 cap, $0.007 a call, 20 races | **142 calls and $0.994 in every race**, the most that fits; 0 over the cap |
| Cost of an atomic charge, uncontended | **0.05 ms** median, 0.08 ms at p99, over 2,000 charges |
| Calls that plainly break one of five rules | **125 of 125 refused**, 0 reached the server |
| Malformed input, fixed seed | **82,500 cases**, 0 crashes, 0 holds left behind |
| Deliberate regressions | **69 of 69** caught by the tests |
| Gateway latency added, 2.4 KB and 3.5 MB requests | 0.3 ms and 7 ms; with secret blocking and the ledger, 0.6 ms and 42 ms |
| Worktree check added, 50 and 2,000 files | 0.09 s and 0.25 s |

$`\lfloor 1.00 / 0.007 \rfloor = 142`$, so the races reach the largest total that Property 1 allows. The fuzzer earned its place: run on the v0.3.0 ledger after its release, it found two faults, both fixed in v0.3.1. In v0.5.0 it found eight planted tokens passing through a request's `id`, fixed before release.

**What this doesn't cover.** The proxy has been run against local mocks, the official `anthropic` and `openai` SDKs, headless Claude Code and Codex CLI, and the official MCP Python SDK, all without paid calls. Gemini was tested only against a mock. No hosted MCP server, OAuth flow or live traffic from several developers has been tested. The effect of routing on quality hasn't been measured.

## 5. Limitations, negative results and reproduction

### 5.1 What failed

- **Holding a stop on failing tests** (registered): 7 of 15 solved against 6 of 15 (one-sided p = 0.50). The model had reached the limit of the task. The feature is off by default.
- **Patching plateaus.** The plateau rule has met no live plateau: none in 118 runs on five traps, and none in 80 SWE-bench runs. Recovery from one is untested.
- **The first delegation probe** (registered): 1 of 10 delegated, and the runs with the tool cost 46% more. That result led to the second.
- **The first `heal` test** (registered) failed its outcome, as section 4.3 reports.
- **The budget-gate live test** (registered) was not testable, and exposed a gate that paid for scripts nothing used.

### 5.2 What remains unmeasured

**Table 12.** Results that are still projections, or that no test has reached.

| Claim | Evidence so far | What would settle it |
|---|---|---|
| 43% saving in a fresh session, 68% in an open one | offline replay of 11 tasks | the open-session protocol |
| Opus's incremental oversight at 15% | offline replay of 11 tasks | the same run |
| 3 of 3 runaway sessions ended | offline replay, and the rules were tuned on them | a registered live test on unseen tasks |
| `reckon-proxy` with many developers | local mocks and SDKs | live traffic |
| Agents change course after a refusal | none | prediction P4 of the companion paper |
| Recovery from a patching plateau | none met in 198 runs | a setting where plateaus occur |

### 5.3 Threats to validity

**Internal.** One group wrote the software, the traps and the protocols. Registration, code locks and holdouts committed in advance reduce that risk without removing it. Two controls were affected by our permission lists, as reported above. In the budget-gate test, the agent could read a settings file that named the budget, and one task switched to an older model partway.

**External.** The live evidence covers one harness and one provider's models. The SWE-bench tasks are public and may be in the training data. The `heal` repository was built to contain its traps, so it shows what correct rules are worth and not how often real history yields them. Whether routing on the wire preserves quality, and how agents behave after a refusal, haven't been measured.

**Statistical.** Samples are small, and secondary outcomes aren't corrected for multiple tests. The two breaker tests on spread are correlated, since cost follows turns.

**Construct.** $`\eta`$ counts only waste that the rules can recognize. Reachability measures use and not correctness. "Solved" means that the named tests pass.

### 5.4 Reproducing the results for $0.00

None of the commands below calls a paid model. They need Python 3.11 or newer. Never pass `--paid`: that flag starts new live runs.

```bash
git clone https://github.com/SidScott1410/reckon-mcp && cd reckon-mcp
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
```

**Table 13.** Commands that reproduce each result.

| Result | Command | Reads |
|---|---|---|
| Delegation A/B (4.2) | `.venv/bin/python evals/stretcher_ab.py report evals/results/stretcher_ab_2026-12-22/out.jsonl` | raw log |
| Second probe (4.2) | `.venv/bin/python evals/delegation_probe.py report evals/results/delegation_probe2_2026-12-22/out.jsonl` | raw log |
| `heal` rerun (4.3) | `.venv/bin/python evals/ab_heal.py report evals/results/heal_ab_rerun_2026-12-22/out.jsonl` | raw log |
| Breaker rules (2.4) | `.venv/bin/python evals/loop_detection_eval.py` | scripted sessions |
| Progress gate (2.5) | `.venv/bin/python evals/budget_autonomy_eval.py` | scripted sessions |
| Security gate (4.5) | `.venv/bin/pytest tests/test_security_gate.py` | the published holdout |
| Protocol hashes (3.2) | `shasum -a 256 -c papers/protocols.sha256` | the protocols |
| All tier 1 tests | `.venv/bin/pytest` | |
| The PDFs of both papers | `.venv/bin/python papers/build_pdf.py` | the Markdown and figures |
| These figures | `.venv/bin/python papers/build_figures.py` | raw logs, and a checkout of `reckon-proxy` beside this one |

The handover and reachability replays need the original transcripts, which stay private. Their per-task and per-session numbers are in [`handover_replay`](../evals/results/handover_replay_2026-12-23/) and [`reachability_replay`](../evals/results/reachability_replay_2026-12-23/).

For tier 2, in a checkout of [`reckon-proxy`](https://github.com/SidScott1410/reckon-proxy) with its development install:

```bash
python benchmarks/measure.py && python benchmarks/fuzz.py && python benchmarks/regressions.py
```

Timings depend on the machine. The counts don't.

### 5.5 Related work

*Budget awareness.* BAGEN [4] finds that strong agents aren't reliably budget-aware, and that early stopping saves 28% to 64% of the tokens on failed runs. BATS [5] gives web-search agents a running budget signal. INTENT [6] plans tool use under a hard budget. Tier 1 differs in classifying spend by outcome and not only by amount.

*Enforcement.* Bounded Autonomy [7] enforces token budgets at a gateway, against attacks. Token Budgets [8] catalogues 63 overruns and prevents double spending within a process through Rust's type system. Reckon's ledger does so across processes, through transactions. guardscope [9] measures which of an agent's action paths a control can see, a coverage limit that applies to both of our tiers. Gateways such as LiteLLM, Cloudflare AI Gateway and agentgateway offer spend or token limits as products [10], and Cloudflare documents that concurrent requests can briefly exceed its limit. finops-proxy [11] combines a budget gate and loop detection with a supervisor that restarts the agent with a recovery prompt.

*The cost of coordination.* Kim et al. [12] measured a 285% overhead for centralized multi-agent coordination relative to a single agent. Catalini, Hui and Wu [13] argue that human verification becomes the binding constraint as automation gets cheaper. Oullier [14] defines an "Agentic Oversight Tax" on human supervisors. We measure the tokens and dollars of a supervising model.

*Delegation and routing.* FrugalGPT [15] and RouteLLM [16] choose a model per query. Delegent [17] keeps a frontier model in charge and hands subtasks to small local models. Saad et al. [18] study delegation without training, and HarnessTax [19] measures what harnesses add. We add a registered measurement of the supervisor's own cost, and receipts that include it.

*To our knowledge*, no earlier system combines spend classified by outcome and returned mid-session, verified delegation with supervisor-inclusive receipts, and transactional enforcement on the wire.

### 5.6 Conclusion

The two tiers do different jobs, and the evidence for each has a different shape. In the loop, information makes agents cheaper: about half the cost where the right rules exist, and a much shorter tail where loops occur. On the wire, a limit on priced calls holds exactly, by construction and under contention. The most consequential measurement concerns supervision itself. Once workers cost cents, the supervisor is the bill. The next steps are live, registered tests of the one-sentence handover and the reachability gate. The [companion paper](01-the-oversight-tax-positioning.md#53-falsifiable-predictions) gives their thresholds and a date, and the [open-session protocol](../evals/open_session_protocol.md) (section 3.2) registers the handover test.

## References

1. S. Scott. [The Missing Meter](https://themissingmeter.org). Reckon Research, 2026.
2. C. E. Jimenez et al. SWE-bench: Can Language Models Resolve Real-World GitHub Issues? [arXiv:2310.06770](https://arxiv.org/abs/2310.06770), 2023.
3. T. Gloaguen et al. Evaluating AGENTS.md: Are Repository-Level Context Files Helpful for Coding Agents? [arXiv:2602.11988](https://arxiv.org/abs/2602.11988), 2026.
4. Y. Lin et al. BAGEN: Are LLM Agents Budget-Aware? [arXiv:2606.00198](https://arxiv.org/abs/2606.00198), 2026.
5. T. Liu et al. Budget-Aware Tool Use Enables Effective Agent Scaling. [arXiv:2511.17006](https://arxiv.org/abs/2511.17006), 2025.
6. H. Liu et al. Budget-Constrained Agentic Large Language Models. [arXiv:2602.11541](https://arxiv.org/abs/2602.11541), 2026.
7. Z. Chen, Y. Lyu, S. Li. Bounded Autonomy. [arXiv:2611.30383](https://arxiv.org/abs/2611.30383), 2026.
8. S. Khan. Token Budgets: An Empirical Catalog of 63 LLM-Agent Budget-Overrun Incidents. [arXiv:2606.04056](https://arxiv.org/abs/2606.04056), 2026.
9. K. Toyoda et al. guardscope: Measuring Which Actions Runtime Controls Check in LLM Agent Systems. [arXiv:2611.15223](https://arxiv.org/abs/2611.15223), 2026.
10. LiteLLM. [Budgets and rate limits](https://docs.litellm.ai/docs/proxy/users); Cloudflare. [AI Gateway: spend limits](https://developers.cloudflare.com/ai-gateway/features/spend-limits/); agentgateway. [Rate limit token budgets](https://agentgateway.dev/docs/standalone/latest/documentation/llm/cost-controls/budget-limits/rate-limit/). Documentation, read December 2026.
11. [finops-proxy](https://pkg.go.dev/github.com/adaleks/finops-proxy), v0.1.0, September 2026.
12. Y. Kim et al. Towards a Science of Scaling Agent Systems. [arXiv:2512.08296](https://arxiv.org/abs/2512.08296), 2025.
13. C. Catalini, X. Hui, J. Wu. Some Simple Economics of AGI. [arXiv:2602.20946](https://arxiv.org/abs/2602.20946), 2026.
14. O. Oullier. [The Agentic Oversight Tax](https://neurips.cc/virtual/2026/poster/140110). NeurIPS 2026, position paper.
15. L. Chen, M. Zaharia, J. Zou. FrugalGPT. [arXiv:2305.05176](https://arxiv.org/abs/2305.05176), 2023.
16. I. Ong et al. RouteLLM: Learning to Route LLMs with Preference Data. [arXiv:2406.18665](https://arxiv.org/abs/2406.18665), 2024.
17. L. Gu, J. Lin. Delegent: A Multi-Agent Harness That Reduces Cost without Sacrificing Performance. [arXiv:2611.33098](https://arxiv.org/abs/2611.33098), 2026.
18. M. Saad et al. Does Training-Free Delegation Improve Cost Efficiency in Multi-Agent Software Engineering Systems? [arXiv:2612.02273](https://arxiv.org/abs/2612.02273), 2026.
19. M. Z. Pan et al. HarnessTax: How Much Does the Harness Matter for Coding Agents? [arXiv:2612.05657](https://arxiv.org/abs/2612.05657), 2026.
