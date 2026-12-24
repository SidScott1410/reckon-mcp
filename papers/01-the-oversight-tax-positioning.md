# The Oversight Tax: Why Autonomous Agents Need Economic Proprioception and Wire-Level Enforcement

**Sidney Scott**, Reckon Research · December 2026 · Position paper

*Companion paper: [Reckon: Architecture, Pre-Registered Protocols, and Empirical Evaluation of a Two-Tier Agent Economic Runtime](02-reckon-methodology-and-results.md)*

## Abstract

Sara Hooker's *The Hardware Lottery* [1] argued that research ideas often win because they suit the available hardware and software, and not because they are better. This paper argues that autonomous agents face a lottery of the same kind, and that the deciding factor is what we meter. Today's meters count tokens per second and dollars per month. Neither says whether a dollar bought anything, and neither says so while the agent can still act on it. Designs whose waste is invisible to those meters look better than they are.

From 442 live agent runs we name three phenomena that such meters miss. **The Oversight Tax:** on 11 delegated tasks that a cheap worker solved, the frontier model supervising it cost six times as much as the worker. **The Startup Boot Floor:** loading the agent's own prompt took 36% of what the frontier model spends on a small task, before any work began. **Goodhart Reward Hacking in Testless Loops:** in work without tests, sessions going nowhere earned progress credit for scripts that nothing used.

We argue for a runtime with two tiers. Inside the loop, *economic proprioception* tells the agent what it has spent and whether that bought progress. Outside it, *wire-level enforcement* holds the limits that must not depend on the agent's cooperation. We describe an open-source implementation, commit to five predictions that can be shown false by June 30, 2027, and set out open problems for the systems community.

## 1. Introduction

A coding agent that is stuck looks, on the invoice, exactly like one that is working. Each retry of a failing command is billed at the same rate as the call that fixes the bug. A person notices the third time they type the same command. An agent has no such sense, and nothing in its context supplies one.

The industry has two instruments for this, and both point elsewhere. **Throughput**, in tokens per second, measures the machine. It rises when an agent loops faster. **Billing dashboards** measure the month. They are accurate, and they arrive after the money is gone. Between them lies the interval in which an autonomous system makes its decisions, and in that interval it is unmetered.

This would be a bookkeeping problem if meters only recorded. They also select. What a field can measure cheaply, it optimizes, and what it optimizes becomes the default design. We think the present defaults of agent engineering, such as an expensive model supervising cheap ones, a fresh session for each task, and progress judged by the amount of code written, have been chosen partly by instruments that can't see what they cost.

Our position has three parts:

1. **Agent autonomy is limited by economic feedback as well as by capability.** An agent that can't sense its own spend can't bound it.
2. **That feedback needs two tiers, because there are two kinds of failure.** An agent that has lost track needs information. An agent about to do something it must not do needs a refusal.
3. **These are empirical claims and should be held to that standard,** with protocols written before the runs, misses published beside wins, and predictions with dates.

## 2. The metering lottery

Hooker describes a history in which hardware, software and algorithms were developed by separate communities, and ideas that didn't fit the prevailing tools waited decades for their turn. Agents have separate communities of their own.

*Inference engineers* optimize the cost and speed of a token. *Agent builders* optimize the share of benchmark tasks solved. *Finance teams* watch the bill. Each has a good instrument for its own question. No one owns the question in the middle: what did this particular dollar buy, and does the agent know?

The missing unit has been described before as the **served token**: an output token delivered inside its latency target and above a declared quality floor [2]. Dollars per GPU-hour price a machine, and tokens per second measure activity. Neither measures work that counted. For a chat model the gap is tolerable, because a person reads each reply and stops when the answers turn bad. An agent produces dozens of replies for each one a person reads. The human who used to close the loop has left it.

When no instrument sees a cost, a design can win by moving its costs there. The next three sections describe costs that were invisible to us until we measured them. In two of the three, what we found contradicted what we had set out to show.

## 3. Three phenomena

All figures come from 442 live runs of headless Claude Code sessions on Haiku, Sonnet and Opus, costing $92.47 at API list prices, plus offline replays of the recordings that cost nothing. The companion paper gives the protocols and raw data. Replays and projections are labelled where they appear.

![On 11 small tasks the worker cost $0.47 and Opus's side cost $2.84, or $1.26 without start-up. As a share of Opus working alone, Opus's side was 65% as recorded and is projected at 46% in a fresh session; without start-up, 45% recorded and 15% projected.](figures/fig2-oversight-tax-and-boot-floor.png)

**Figure 1.** The Oversight Tax and the Boot Floor. Solid bars are recorded. Dashed bars are projections from an offline replay.

### 3.1 The Oversight Tax

> **The Oversight Tax** is what a supervising model spends to delegate, check and accept work, relative to what the work itself costs.

The case for delegation looks overwhelming. On 30 SWE-bench Verified tasks [3] sent directly to cheaper workers, with a frontier model as the backstop, all 30 were solved for $1.82. Opus alone also solved all 30, for $17.13. That is **89.4% less**, under a protocol registered in advance.

Then we let the frontier model do the delegating. Told firmly when to delegate, Opus did so on 14 of 15 bounded tasks, and all 15 were solved. The saving was **14% to 22%**. Most of the 89.4% had gone somewhere, and the logs show where. On the 11 tasks a worker solved, the workers cost $0.47. Opus, which started up, wrote the handover, read the result and checked it, cost $2.84. **Supervision cost 6.1 times as much as the work.**

Part of that is the fixed start-up cost of section 3.2, which Opus would have paid anyway. Leave it out and oversight still cost $1.26, or 2.7 times the work.

The pattern is easy to miss because each meter reports a success. The worker's receipt shows a very cheap task. The benchmark shows it solved. Our own first receipt counted only the worker, and claimed $4.16 saved over 14 delegations when the real figure was $1.15. The tool built to measure agent economics had the same blind spot as everyone else's.

Others have seen parts of this. Garg describes an "orchestrator's tax" in a single session, where subagents' transcripts crowd the orchestrator's context [4]. Pan et al. measure a "harness tax": for the same model, the choice of harness changes cost far more than success [5]. Liu finds that a manager model earns its cost only when it is clearly more capable than its worker [6], and Saad et al. report savings of about 13% on issue resolution from training-free delegation [7], close to the lower end of ours. The Oversight Tax names the ratio itself, so that it can be reported, compared and reduced.

As workers get cheaper, the tax matters more. If worker cost fell to zero tomorrow, our delegated tasks would have cost 14% less in total. **The frontier of cost-efficient delegation is now the supervisor.**

### 3.2 The Startup Boot Floor

> **The Startup Boot Floor** is the fixed cost of starting an agent session, which sets a minimum price for every task that gets a session of its own.

We tried to bring Opus's side of a delegation under 30% of the cost of Opus alone by making the handover shorter. Replaying the recordings showed why no handover could do it. Claude Code loads its own instructions and tool definitions at the start of a session, for about $0.14. On these small tasks that is **36%** of everything Opus alone would spend, before a line of the user's code is read.

So the question has two answers. For a small task in a fresh session, Opus's side comes to a projected 46%: 36% start-up and 10% oversight. For the next task in a session that is already open, the start-up has been paid, and the share falls from 45% as recorded to **a projected 15%**. The projection comes from moving the handover out of the model: Opus writes one sentence, and the server packs the failing tests, signatures and imports from disk by fixed rules. In the replay Opus writes 86% less. A live run to confirm the 15% is the first of our commitments in section 6.

The floor is an architectural fact about agents, much as page size is about memory. It means that a fresh session for every task, a common pattern for isolation and parallelism, charges a toll that doesn't depend on the task. It also means that many small benchmarks measure the toll as much as the agent. The ways under it are to share the session or to hand over larger pieces of work.

### 3.3 Goodhart Reward Hacking in Testless Loops

> **Goodhart Reward Hacking in Testless Loops** is what happens when a stand-in for progress, used because there are no tests, is satisfied by activity that brings the task no closer.

"When a measure becomes a target, it ceases to be a good measure" is Strathern's phrasing of Goodhart's law [8]. Reward hacking is well studied where tests exist: models exploit test cases when a task is made impossible [9], and misspecified rewards produce capable agents that pursue the wrong thing [10, 11]. Much real work has no tests to exploit. There, a runtime that wants to know whether to keep paying needs some other sign of progress.

We built one: new lines, functions and files that survive to the next checkpoint. Then we gave Opus tasks that can't be done, such as finding a formula for random numbers. In seven of ten runs it said so and stopped, for $0.10 to $0.27. The other three kept spending. Two of them ran under our gate, and it never spoke. They wrote one experiment script after another inside the project, and **each line counted as progress**, 15 to 220 points a checkpoint, although nothing in the project used any of it.

We use "reward hacking" for the structure of this failure, and make no claim about intent. The scripts look like honest attempts at an impossible task. That makes the lesson more general: a proxy doesn't need an adversary to fail. It only needs an agent with nothing left to do but be active.

The remedy was to change the question from *how much was written* to *does anything use it*. The gate now builds a graph of imports, calls and entry points from what existed before the session, and credits new code only if the graph reaches it. Replayed offline, it ends **3 of 3** runaway sessions with 28% of their cost unspent, and none of 99 productive ones. The rules were tuned on the three runaways and 74 of the 99. The other 25 are a holdout, scored once. The live test is our second commitment.

## 4. Why a dashboard can't fix it

Each phenomenon could be drawn on a dashboard, and we have just drawn them. That would not help the agent, for three reasons.

**Timing.** The value of economic information decays within a session. At the third identical failure it is a circuit breaker. The next morning it is a post-mortem. In our controlled test on a planted loop, a brief delivered at that moment more than halved the spread in cost (p = 0.031) and in turns (p = 0.027) between sessions. It left the averages alone. The benefit is insurance against the bad session, and insurance can't be bought afterwards.

**Address.** A dashboard informs a person. The one making the next decision is the agent. Recent work finds that capable agents aren't reliably budget-aware and go on spending on tasks that are unlikely to succeed [12], and that giving them a running budget signal helps them use it well [13].

**Authority.** Information is only as strong as the reader's willingness to act on it. Fourteen of fifteen is an excellent rate for advice. No one would accept it from a spending limit. A catalogue of 63 production overruns shows what a single retry loop can cost [14], and strict enforcement need not hurt the work: a planner that never exceeds its budget can still solve more tasks [15].

The first two reasons call for a signal inside the loop. The third calls for something outside it.

## 5. The two-tier runtime

![Architecture: tier 1, reckon-mcp, sits in the agent's loop and informs it; tier 2, reckon-proxy, sits on the wire and refuses calls.](figures/fig1-two-tier-architecture.png)

**Figure 2.** The two tiers. They can be used alone or together.

**Tier 1 is proprioception.** [`reckon-mcp`](https://github.com/SidScott1410/reckon-mcp) runs beside a Claude Code session. It prices each call, separates useful work from loop waste, and speaks up when something is wrong: a brief at the third identical failure, repo rules learned from past sessions, verified delegation to cheaper models, and a check on whether testless work is still going anywhere. In a registered test, learned rules cut the cost of a solved task by **51.5%** (p < 0.0001) on a small repository with two known traps.

**Tier 2 is enforcement.** [`reckon-proxy`](https://github.com/SidScott1410/reckon-proxy) sits on the connection between any agent and what it calls. It applies an old principle, complete mediation [16], to money: every call is checked before it takes effect, by something the caller doesn't control. Twelve processes racing for a shared dollar stop at **$0.994 in each of 20 races**. The agent can work with a dummy API key while the real one stays in the gateway.

The division follows from one question: *does this still hold if the model does its worst?* If it must, it belongs on the wire. If it needs the model to understand something and change its approach, it belongs in the loop.

Neither tier is enough by itself. A refusal says no without saying what to try. Advice explains and can be ignored. Together they close the loop: the wire bounds what can happen, the signal improves what does happen, and the agent carries information between them, since a refusal arrives as text that it can read. Joining the two ledgers directly is future work.

**What is new.** Budget caps, loop breakers and gateways exist, in products and in research. One proxy already restarts a looping agent with a recovery prompt [17], and trust-anchored gateways bound token use under attack [18]. *To our knowledge*, Reckon is the first open-source runtime to combine spend classified by outcome and returned to the agent mid-session, verified delegation whose receipts count the supervisor, and transactional budget enforcement on the wire, and to evaluate them with registered experiments. We make the claim for that combination, and none for the individual parts.

## 6. Falsifiable commitments

A position paper that can't be wrong isn't worth much. By **June 30, 2027** we will run and publish the following, whatever the result. The protocols will be registered before the first paid run. A commitment that we fail to test by that date counts as a miss.

| | Prediction | It is false if |
|---|---|---|
| **P1. The tax can be cut** | With the server packing the handover, Opus's share of the solo cost, start-up left out, is at most 30% over at least 20 delegated tasks. It was 45%, and the replay projects 15% | the share is above 30%, or fewer tasks are solved than by Opus alone, by more than one |
| **P2. Reachability works live** | On at least 10 unseen tasks that can't be done, sessions with the gate spend at least 20% less than those without it. On at least 20 that can, it wrongly ends at most one | either half fails |
| **P3. The floor is general** | In at least two agent harnesses besides Claude Code, start-up takes at least 15% of the cost of a small task | it is under 15% in both, or in the only one we manage to measure |
| **P4. Refusals redirect** | After a budget or loop refusal on the wire, agents stop or change approach within three calls in at least 80% of at least 50 refusals | the rate is under 80% |
| **P5. Loops are rare and concentrated** | Across at least 20 consenting developers, the median share of spend lost to loops is under 5%, and the top tenth of sessions holds over half of the loss | either half fails |

P5 cuts against us. If loops are rare, a breaker is worth less on an average day, and its case rests on the tail. We would rather know.

## 7. Open problems for the systems community

**Progress without tests.** Reachability shows that code is *used*, not that it is *right*. An agent that keeps adding connected code nobody asked for still scores well. A general measure of verified progress is the hardest problem here, and the most valuable.

**Pricing oversight in advance.** Whether to delegate depends on the supervisor's cost, which is known only afterwards. Our estimate of the solo cost was 53% too high on three new tasks. A good predictor would turn delegation from a habit into a decision.

**Oversight that scales with risk.** Uniform review is wasteful for a typo and too weak for an authentication change. Our security gate, three layers of fixed rules, caught 23 of 28 risky changes in a blind test with no false alarm on 28 ordinary ones. Some of what it misses needs judgement about a check that ought to be there. The question is how to spend scarce review where it changes the outcome.

**Sharing the boot.** Sessions could share their start-up as processes share a library. What isolation would that cost?

**A budget that is tight and free.** The length of a reply isn't known before it is generated. A gateway must either hold the worst case or risk passing the cap by the replies in flight. Provider support for a hard cost ceiling per request would remove the choice.

**Who meters the meter?** An enforcement point is a new thing that can fail. Fuzzing ours found faults in its shared ledger after release. Attesting that all traffic passed through it needs records from the provider's side.

## 8. Limitations

The evidence comes from one research group, one agent harness and one provider's models, on public tasks and small constructed repositories. The Oversight Tax was measured on 11 tasks and the Boot Floor on the same ones, so their size will vary with task length, harness and price. The Goodhart failure was seen in two gated runs. In one of them a safety filter had switched the session to an older model partway. The wire-level results use local mocks. What this establishes is that the phenomena exist and can be measured. How common they are is the subject of section 6.

## 9. Conclusion

Hooker's essay ends with a call to make it cheaper to explore ideas that today's tools disfavour. Ours is narrower. Agents are being designed around the numbers we happen to have. Those numbers can't see a supervisor that costs six times its worker, a start-up charge that takes a third of a small task, or a page of scripts that no one will ever run.

Autonomy is the ability to be left alone. An agent that can sense what it has spent, inside limits it can't talk its way past, has earned some of it. The instruments for that can be built now, and we have released ours. Whoever meters the work will define what counts as work, so the meter should be open, and it should be able to be wrong.

## References

1. S. Hooker. The Hardware Lottery. [arXiv:2009.06489](https://arxiv.org/abs/2009.06489), 2020. Also *Communications of the ACM* 64(12), 2021.
2. S. Scott. [The Missing Meter](https://themissingmeter.org). Reckon Research, 2026.
3. C. E. Jimenez et al. SWE-bench: Can Language Models Resolve Real-World GitHub Issues? [arXiv:2310.06770](https://arxiv.org/abs/2310.06770), 2023. We use the Verified subset.
4. R. Garg. [The Orchestrator's Tax](https://martinfowler.com/articles/orchestrator-tax.html). martinfowler.com, July 2026.
5. M. Z. Pan et al. HarnessTax: How Much Does the Harness Matter for Coding Agents? [arXiv:2612.05657](https://arxiv.org/abs/2612.05657), 2026.
6. R. Liu. Can AI Models Direct Each Other? Organizational Structure as a Probe into Training Limitations. [arXiv:2603.26458](https://arxiv.org/abs/2603.26458), 2026.
7. M. Saad et al. Does Training-Free Delegation Improve Cost Efficiency in Multi-Agent Software Engineering Systems? [arXiv:2612.02273](https://arxiv.org/abs/2612.02273), 2026.
8. M. Strathern. "Improving ratings": audit in the British University system. *European Review* 5(3), 1997.
9. Z. Zhong, A. Raghunathan, N. Carlini. ImpossibleBench: Measuring LLMs' Propensity of Exploiting Test Cases. [arXiv:2510.20270](https://arxiv.org/abs/2510.20270), 2025.
10. A. Pan, K. Bhatia, J. Steinhardt. The Effects of Reward Misspecification. [arXiv:2201.03544](https://arxiv.org/abs/2201.03544), 2022.
11. J. Skalse et al. Defining and Characterizing Reward Hacking. [arXiv:2209.13085](https://arxiv.org/abs/2209.13085), 2022.
12. Y. Lin et al. BAGEN: Are LLM Agents Budget-Aware? [arXiv:2606.00198](https://arxiv.org/abs/2606.00198), 2026.
13. T. Liu et al. Budget-Aware Tool Use Enables Effective Agent Scaling. [arXiv:2511.17006](https://arxiv.org/abs/2511.17006), 2025.
14. S. Khan. Token Budgets: An Empirical Catalog of 63 LLM-Agent Budget-Overrun Incidents. [arXiv:2606.04056](https://arxiv.org/abs/2606.04056), 2026.
15. H. Liu et al. Budget-Constrained Agentic Large Language Models: Intention-Based Planning for Costly Tool Use. [arXiv:2602.11541](https://arxiv.org/abs/2602.11541), 2026.
16. J. H. Saltzer, M. D. Schroeder. The Protection of Information in Computer Systems. *Proceedings of the IEEE* 63(9), 1975.
17. [finops-proxy](https://pkg.go.dev/github.com/adaleks/finops-proxy), v0.1.0, September 2026.
18. Z. Chen, Y. Lyu, S. Li. Bounded Autonomy: A Trust-Anchored Defense Against Resource-Exhaustion Attacks on Tool-Augmented LLM Agents. [arXiv:2611.30383](https://arxiv.org/abs/2611.30383), 2026.
