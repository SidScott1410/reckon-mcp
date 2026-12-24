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
