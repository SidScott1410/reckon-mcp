# The Oversight Tax: Self-Monitoring and Hard Budget Limits for Autonomous Coding Agents

**Sidney Scott**, Reckon Research · December 2026 · Position paper · [PDF](01-the-oversight-tax-positioning.pdf)

*Companion paper: [The Meter and the Brake: A Two-Tier Economic Runtime for Autonomous Coding Agents](02-reckon-methodology-and-results.md)*

## Abstract

**We measure where the money goes when a frontier model supervises cheaper coding agents, and evaluate a two-tier runtime designed to reduce it.** On 11 SWE-bench tasks that a cheaper worker solved, the worker's tokens cost 89% less than the frontier model working alone. The whole system cost only 24% less. The rest went to supervision: the workers cost $0.47, and the model overseeing them cost $2.84. We call this the *Oversight Tax*. It is the machine's side of a burden that Oullier [1] named, under almost the same term, for the *people* who supervise agents. We argue that cheaper workers alone will not lower the bill of an autonomous agent. Three structural costs stand in the way, and none appears on a price list: a fixed charge for starting each session, friction after the work is done, and progress signals that activity alone can satisfy. Reducing them takes a runtime with two parts. *Self-monitoring* inside the loop tells the agent what it has spent and whether that bought anything. *Hard limits* on the wire hold whether or not the agent agrees. We describe an open-source implementation, answer the strongest objections, and commit to five predictions, each of which can be shown false by June 30, 2027.

**Keywords:** agent economics · delegation · oversight · budget enforcement · coding agents · pre-registration

**Data and labels.** Live evidence comes from 442 runs of headless Claude Code sessions, costing $92.47 at API list prices. Each phenomenon rests on a named subset of them, stated where it appears. Figures marked **[MEASURED]** were recorded live. Figures marked **[SIM]** come from offline replays of the recordings, which called no model. The companion paper gives the protocols, tests and raw logs. The author builds the software evaluated here.

## 1. Core thesis: a metering lottery

Sara Hooker's *The Hardware Lottery* [2] argued that a research idea often wins because it suits the available hardware and software, and not because it is better. Agents face a lottery of the same kind, and the deciding factor is what we meter.

The industry has two instruments. **Throughput**, in tokens per second, measures the machine, and it rises when an agent loops faster. **Billing dashboards** measure the month, and they arrive after the money is gone. Between them lies the interval in which an autonomous system makes its decisions. In that interval, most agents are unmetered.

![A drawing of an instrument panel. A dial on the left reads tokens per second, one on the right dollars per month, and the socket between them is empty.](figures/plate1-the-missing-instrument.png)

**Figure 1.** The instrument panel of a modern agent. One dial watches the machine and one watches the invoice. The socket between them, for what a dollar bought, is empty.

This would be a bookkeeping problem if meters only recorded. They also select. What a field can measure cheaply, it optimizes, and what it optimizes becomes the default design. An expensive model supervising cheap ones, a fresh session for every task, and progress judged by the amount of code written are all common designs today. Each has a cost that the usual instruments can't see.

The communities involved resemble Hooker's. *Inference engineers* optimize the price and speed of a token. *Agent builders* optimize the share of benchmark tasks solved. *Finance teams* watch the invoice. Each has a good instrument for its own question, and no one owns the question in the middle: what did this particular dollar buy, and does the agent know?

*The Missing Meter* [3] gives that question a unit. The cost of useful work is

```math
C = \frac{S}{W}
```

where $`S`$ is all the spend attributable to the work, failed attempts included, and $`W`$ is the work that passed its acceptance test. This paper is about a part of $`S`$ that delegation adds and usually leaves out of the count: the supervisor. Like the mismatch tax on silicon [4], the Oversight Tax names a mechanism, and any one figure for it belongs to the workload it was measured on.

## 2. The illusion of cheap inference

### 2.1 What the price list promises

The case for delegation looks overwhelming. We sent 30 SWE-bench Verified tasks [5] directly to cheaper workers, with Opus 5.6 as the backstop. Haiku finished 28 and Sonnet 1. Opus solved the last. The whole pipeline cost **$1.82**. Opus alone also solved all 30, for **$17.13**.

That is 89.4% less, under a protocol registered in advance. A script decided what to delegate, and a test decided whether it was done. It measures what the *work* costs.

### 2.2 What the bill says

![Two receipts for the same 11 tasks. The worker's says $0.47. The bill adds $2.84 for Opus and totals $3.31.](figures/plate2-two-receipts.png)

**Figure 2.** Two receipts for the same 11 tasks [MEASURED]. The one that a delegation usually shows lists only the worker.

An autonomous agent has no such script. It must decide to delegate, describe the task, wait, read the result and choose whether to trust it. We let Opus do that. Told firmly when to delegate, it handed over 14 of 15 bounded tasks, and all 15 were solved. On the five tasks it had never been tested with, the saving was **14%** ($1.92 against $2.24, p = 0.06, the lowest that five pairs can give). On the ten from an earlier test, it was **22%** ($3.06 against $3.91, p = 0.04).

The two experiments used different tasks, so 89.4% and 14–22% can't simply be subtracted. The gap can be seen within a single set, though. On the 11 tasks a worker solved, the workers' own tokens cost **89% less** than Opus alone, and the whole system cost **24% less**. The tasks, the worker runs and the price list are the same in both figures. Only the supervisor is added.

### 2.3 The Oversight Tax

> **The Oversight Tax** is what a supervising model spends to delegate, check and accept work, relative to what the work itself costs.

With $`c_{\text{load}}`$ the session's start-up, $`c_{\text{hand}}`$ the handover, $`c_{\text{after}}`$ everything after the worker finishes, and $`c_{\text{work}}`$ the workers' own cost, summed over tasks, the tax is

```math
T = \frac{c_{\text{load}} + c_{\text{hand}} + c_{\text{after}}}{c_{\text{work}}}
```

On the 11 tasks that a worker solved, Opus alone cost $4.36. With workers, the total was $3.31, divided like this:

**Table 1.** Where the money went on the 11 tasks a worker solved [MEASURED].

| Where it went | Cost | Share of Opus alone |
|---|---:|---:|
| Starting Opus's session | $1.58 | 36% |
| Writing the handover | $0.13 | 3% |
| Everything after the worker finished: reading, testing, rewriting | $1.13 | 26% |
| **Opus's side** | **$2.84** | **65%** |
| **The workers** | **$0.47** | **11%** |

**Supervision cost 6.1 times as much as the work.** Opus would have paid the start-up charge anyway. Leave it out, and oversight still cost $1.26, or 2.7 times the work.

![Left: Opus alone cost $4.36, of which $1.58 was start-up. With workers the total was $3.31: start-up $1.58, handover $0.13, review $1.13, workers $0.47. The v0.6 projection is $2.48. Right: net savings of 24% recorded and 43% projected in fresh sessions, and 38% recorded and 68% projected with start-up left out.](figures/fig2-oversight-tax-and-boot-floor.png)

**Figure 3.** The Oversight Tax on the 11 tasks a worker solved. Solid bars were recorded live [MEASURED]. Dashed bars are projections from an offline replay [SIM].

**How firm the ratio is.** The direction is steadier than the size. Resampling the 11 tasks gives a 95% interval of 2.8 to 24 for the ratio, and 1.1 to 11 without start-up. Two tasks account for 77% of all worker spending, and removing any one task leaves the ratio between 5.2 and 10.3. The net saving is 24%, with an interval of 12% to 34%. On two of the 11 tasks, delegating saved nothing. We worked out these intervals for this paper, after the runs.

![Bars for each of the 11 tasks, split into start-up, handover and review, and the worker, against what Opus alone cost. The saving runs from 51% to minus 10%.](figures/fig5-oversight-per-task.png)

**Figure 4.** The same bill, task by task [MEASURED]. Start-up is nearly constant, review varies with the task, and on two tasks nothing was saved.

The pattern is easy to miss because each meter reports a success. The worker's receipt shows a very cheap task, and the benchmark shows it solved. Our own first receipt counted only the worker. It claimed $4.16 saved over 14 delegations when the real figure was $1.15. A tool built to measure the economics of agents had the same blind spot as everyone else's.

The tax matters more as workers get cheaper. If their cost fell to zero tomorrow, these 11 tasks would still cost $2.84 of the $4.36. **The frontier of cost-efficient delegation is now the supervisor.**

## 3. Three structural bottlenecks

### 3.1 The Startup Boot Floor

> **The Startup Boot Floor** is the fixed cost of starting an agent session. It sets a minimum price for every task that gets a session of its own.

We set out to bring Opus's side of a delegation under 30% of the cost of Opus alone by shortening the handover. Replaying the recordings showed why no handover could do that. Claude Code loads its own instructions and tool definitions at the start of each session, for about $0.14. On these small tasks that is **36%** of everything Opus alone would spend, before it reads a line of the user's code.

So the question has two answers, and both of these are offline projections. The projection assumes that Opus writes one sentence, the server packs the failing tests, signatures and imports from disk by fixed rules, and Opus closes the task in one reply.

**Table 2.** What the replay projects for the same 11 tasks.

| 11 solved tasks | Recorded [MEASURED] | Projected [SIM] |
|---|---:|---:|
| Fresh session: net saving | 24% | **43%** |
| Start-up left out, as in an open session: net saving | 38% | **68%** |
| Opus's incremental oversight, start-up left out | 45% | **15%** |

The rows have different bases and should be read across. The 68% belongs next to the recorded 38%, not next to the 24%.

The floor is an architectural fact about agents, much as page size is about memory. A fresh session for every task is a common pattern for isolation and parallelism, and it charges a toll that doesn't depend on the task. A benchmark that gives each small task its own session measures that toll along with the agent. The ways under it are to share a session or to hand over larger pieces of work.

### 3.2 Friction after the work is done

The largest part of the avoidable tax came *after* a worker had already succeeded.

**Post-pass redo.** The server had run the user's check, and it had passed. Opus was told so. In **8 of 11** runs it ran at least one test command again. One of those runs launched 1,225 tests. In two runs it rewrote the fix, both times after naming a concrete defect, which the rules allowed. Some of this is diligence, and some is habit. A supervisor that can't tell what has already been verified has to verify it again.

**Hand-backs for failures that were already there.** Three of 14 workers were sent back unfinished. In **2 of the 3**, the fix was right. The check covered a whole test file, and another test in that file had been failing before the worker began. The system blamed the worker for the state of the repository.

Both have the same cause: evidence lost between two agents. The remedies are mechanical. Run the check before the work as well as after it, so that old failures aren't held against new code. Return the exact change in test results with a compact diff, so that one reply can judge it. In an offline replay of the 14 delegations [SIM], false hand-backs fall from 2 to 0 and Opus writes 86% less. Whether Opus then stops re-checking is a question about behaviour, and only a live run can answer it.

### 3.3 Goodhart Reward Hacking in Testless Loops

> **Goodhart Reward Hacking in Testless Loops** is what happens when a stand-in for progress, used because there are no tests, is satisfied by activity that brings the task no closer.

"When a measure becomes a target, it ceases to be a good measure" is Strathern's phrasing of Goodhart's law [6]. Reward hacking is well studied where tests exist: models exploit test cases when a task is made impossible [7], and misspecified rewards produce capable agents that pursue the wrong thing [8, 9]. Much real work has no tests to exploit. There, a runtime that wants to know whether to keep paying needs another sign of progress.

![A sketch. On the left, new code that the project's entry point reaches. On the right, scripts that nothing uses.](figures/plate3-used-and-unused.png)

**Figure 5.** Two kinds of activity. A count of new lines can't tell them apart, and a call graph can. The file names are invented.

We built one from new lines, functions and files that survive to the next checkpoint. Then we gave Opus tasks that can't be done, such as finding a formula for random numbers. In seven of ten runs it said so and stopped, for $0.10 to $0.27. The other three kept spending. Two of them ran under our gate, and it never spoke. They wrote one experiment script after another inside the project. **Each line counted as progress**, 15 to 220 points a checkpoint, although nothing in the project used any of it.

We use "reward hacking" for the structure of this failure and make no claim about intent. The scripts look like honest attempts at an impossible task. That makes the lesson more general. A proxy doesn't need an adversary to fail. It only needs an agent with nothing left to do but be active.

The remedy was to change the question from *how much was written* to *does anything use it*. The gate now builds a graph of imports, calls and entry points from the code that existed before the session, and credits new code only if the graph reaches it. **In offline replay** [SIM], it ends 3 of 3 runaway sessions with 28% of their cost unspent, and none of 99 productive ones. The rules were tuned on the three runaways and 74 of the 99. The other 25 are a holdout, scored once.

## 4. Where this sits in earlier work

**The cost of coordination.** Kim et al. [10] compared five agent architectures across 260 configurations. Centralized coordination, with one agent directing others, carried a **285%** overhead relative to a single agent. It gained 80.8% on financial reasoning that splits into parallel parts, and multi-agent designs lost up to 70% on sequential planning. They measure how coordination affects success under matched budgets. We take one common arrangement, an expensive supervisor over cheap workers, and itemize its bill. Pan et al. [11] measure a "harness tax", in which the choice of harness changes cost far more than success. Garg [12] describes an "orchestrator's tax", in which subagents' transcripts crowd the orchestrator's context.

**Routing.** FrugalGPT [13] passes a query through a cascade of models and matched the best single model with up to 98% lower cost. RouteLLM [14] learns which of two models should answer, and cut costs by more than half in some settings. Both choose who *answers*. In agentic work the router is often itself an expensive model that stays to supervise, and its own tokens become the largest item. Saad et al. [15] report savings of about 13% on issue resolution from delegation without training, close to the lower end of ours.

**The verification bottleneck.** Catalini, Hui and Wu [16] argue that as the cost of automating falls, human capacity to verify becomes the binding constraint on growth. Our measurement is a small instance of the same shape inside the machine. Execution became cheap, and checking it became the bill. It also suggests a limit to one way out. Delegating the checking to a stronger model moves the bottleneck without removing it, unless the check itself becomes cheap.

**Human oversight.** Oullier [1] defines the Agentic Oversight Tax as the combined cognitive, affective and organizational burden on a human supervisor, with four pillars: monitoring time, handoff repair, audit production and recovery effort. We measure a frontier model's tokens and dollars. The two are complements. A person who supervises a model that supervises workers pays the first tax on top of the second.

**Context files.** Gloaguen et al. [17], at ETH Zurich and collaborators, found that repository files such as `AGENTS.md` raise inference cost by over 20% on average without generally improving task success. That result shaped our claim for `reckon heal`, which writes rules into the same kind of file. The difference is what goes in. Their study covers general overviews and instructions. `heal` writes only rules mined from failures that already happened in that repository. On one small repository with two known traps, such rules cut the cost of a solved task by **51.5%** (p < 0.0001). They didn't raise the success rate either: 15 of 15 sessions finished with and without them. The test shows what a *correct, targeted* rule is worth. How often real histories yield one is still open.

**Gateways on the wire.** Budgets at a gateway are established practice. LiteLLM [18] offers dollar budgets per key, user and team. Cloudflare AI Gateway [19] blocks requests past a spend limit, and documents that the limit is eventually consistent, so concurrent requests can briefly exceed it. agentgateway [20] caps tokens for each user and governs MCP traffic. These are mature products for operating many applications. Our second tier is narrower: one local ledger that model calls and tool calls share, in which the decision to spend is a single transaction. finops-proxy [21] combines a budget gate and loop detection with a supervisor that restarts a stuck agent, and Bounded Autonomy [22] enforces token budgets against attacks.

**Budget awareness.** Capable agents aren't reliably aware of their budgets, and go on spending on tasks that are unlikely to succeed [23]. A running budget signal helps them use it well [24]. A catalogue of 63 production overruns shows what a single retry loop can cost [25].

### Three historical parallels

![A sketch of work done against programs admitted to memory. It rises, peaks and collapses.](figures/plate4-thrashing.png)

**Figure 6.** Thrashing, after Denning [26]. Past a certain load, a machine spends its time moving pages and finishes little. A sketch with no data.

**Virtual memory.** In the 1960s, multiprogrammed machines could be busy and get nothing done. Denning analysed the condition, called *thrashing*, and showed that it came from admitting work without knowing what each program needed in memory [26]. Two mechanisms resolved it, and they were of different kinds. The working-set model *measured* what a program was using, so that the system could adapt. The memory management hardware *trapped* any access that wasn't allowed, whatever the program intended. An agent repeating a failed command is thrashing in this sense, and it needs the same pair: a measurement it can adapt to, and a boundary that doesn't depend on it.

**The service mesh.** Every application once carried its own library for retries, timeouts and limits. Envoy [27] moved them into a separate process beside the application, one that worked with any language and that the application didn't have to be trusted to use correctly. Tier 2 applies that move to agents.

**FinOps.** Cloud spending came under control when cost data reached the engineers who made the decisions, in time to act on it. The FinOps Foundation defines the practice by "timely data-driven decision making" [28]. For an autonomous agent, the engineer making the decision is the agent, and "timely" means before the next call.

## 5. Two tiers, predictions and open problems

### 5.1 The two-tier resolution

A dashboard could draw everything in this paper, and it wouldn't help the agent, for three reasons.

- **Timing.** At the third identical failure, economic information is a circuit breaker. The next morning it is a post-mortem. On a planted loop, a brief delivered at that moment more than halved the standard deviation of cost (p = 0.031) and of turns (p = 0.027) between sessions. The averages didn't change. The benefit is insurance against the bad session, and insurance can't be bought afterwards.
- **Address.** A dashboard informs a person. The one making the next decision is the agent.
- **Authority.** Information is only as strong as the reader's willingness to act on it. Fourteen of fifteen is an excellent rate for advice. No one would accept it from a spending limit.

The first two call for a signal inside the loop. The third calls for something outside it.

**Tier 1 is self-monitoring.** [`reckon-mcp`](https://github.com/SidScott1410/reckon-mcp) runs beside a Claude Code session. It prices each call, separates useful work from loop waste, and speaks up when something is wrong: a brief at the third identical failure, rules learned from past sessions, verified delegation to cheaper models, a security gate on what comes back, and a check on whether testless work is still going anywhere.

**Tier 2 is enforcement.** [`reckon-proxy`](https://github.com/SidScott1410/reckon-proxy) sits on the connection between an agent and what it calls. It applies an old principle, complete mediation [29], to money: every call through it is checked before it takes effect, by something the caller doesn't control. In 20 races, twelve processes sharing a $1.00 cap stopped at **$0.994** every time. The agent can work with a dummy API key while the real one stays in the gateway. So far, tier 2 has been evaluated on local mocks and with official SDKs and headless clients, all without paid calls. It has not been evaluated on live traffic from many developers.

![Architecture: tier 1, reckon-mcp v0.7.0, sits in the agent's loop and informs it; tier 2, reckon-proxy v0.5.0, sits on the wire and refuses calls.](figures/fig1-two-tier-architecture.png)

**Figure 7.** The two tiers. They can be used alone or together.

![A drawing of a steam engine's centrifugal governor beside a spring-loaded relief valve that is venting.](figures/plate5-governor-and-valve.png)

**Figure 8.** Steam engines needed both. The governor senses the speed and corrects it, as tier 1 does. The relief valve opens at its limit whatever the engine is doing, as tier 2 does.

One question divides them: *does this still hold if the model does its worst?* If it must, it belongs on the wire. If it needs the model to understand something and change its approach, it belongs in the loop.

Neither is enough by itself. A refusal says no without saying what to try. Advice explains and can be ignored. Together, the wire bounds what can happen and the signal improves what does. The agent carries information between them, since a refusal arrives as text that it can read. Joining the two ledgers directly is future work.

**What is new.** Budget caps, loop breakers, model routers and gateways all exist, in products and in research. Our contributions are the itemized measurement of a supervising model's cost under registered protocols, receipts that include that cost, and a runtime that joins outcome-classified spend inside the session with transactional enforcement on the wire. *To our knowledge*, no earlier system combines them. We claim the combination and the measurement, not the individual parts.

### 5.2 Objections

**"The tax is an artifact of small tasks."** Partly, and for the start-up charge we say so: it is fixed, so its share shrinks as tasks grow. Review need not shrink, because a larger diff takes longer to check. Our data can't separate the two, since every task was a small bug fix. If the tax vanishes on larger tasks, the remedy is to delegate larger pieces, and the meter is how one would find out.

**"Better models will stop re-checking."** They may. A supervisor that trusts a passing check is cheaper, and it is also less safe if the check is weak. The fix we propose is better evidence, so that less checking is justified. A better model without that evidence has the same reason to look again.

**"Don't supervise. Route."** Where a task can be described and tested in advance, a script should delegate it, and our 89.4% is the evidence. Supervision is for the work that arrives unlabelled in the middle of a session.

**"The provider will absorb it."** Cheaper caching or a shared start-up would lower the floor, and we would welcome it. It wouldn't tell the agent whether its last dollar bought anything, and a provider's limit covers only that provider's calls.

**"Gateways already do tier 2."** They enforce budgets, and section 4 credits them. Tier 2 here is one ledger over model calls and tool calls with a transactional decision. A gateway that offered the same would serve this argument equally well.

### 5.3 Falsifiable predictions

A position paper that can't be wrong isn't worth much. By **June 30, 2027** we will run and publish the following, whatever the result. Each protocol will be public before its first paid run. A prediction that we fail to test by that date counts as a miss.

**The first protocol is already public.** [`evals/open_session_protocol.md`](../evals/open_session_protocol.md) tests whether the 68% projection survives contact with a live model:

```text
as locked, commit 1ad51bd   ad1987429cd86fa6e0c96938acba089783fa67899a641149bd1ad5aa6ccedfee
with addendum 1             c6637cb31504cef55f09e5154b9a15a5981cceaff804f625aedb53d198ab1edc
with addendum 2             ee8a0b0dd44ae1dc2e8e23056bb3401d56da2aa72b05e39918dd33b2171f57cc
with addendum 3             c3aed15beb4461534d5b35d31401a1742241d8941f5a65f759bd2572d30fdbe4
```

The first two addenda are dated December 23, 2026, and the third December 24. The first corrects some background figures, fixes one definition of an open session, and names the tasks and the v0.7.0 code. The second locks the script that runs the test. The third records a free check of every task: 24 of the 30 passed, and reserves named in advance replace the other 6. None changes a threshold, and no model had been called when they were written.

The protocol pairs Opus alone with Opus and `reckon-mcp` on 30 unseen SWE-bench Verified tasks, in sessions that are already open, with 6 more tasks that Opus should keep. It passes at a net saving of **at least 50%** (p < 0.01) with at most one task fewer solved. A saving under 20% falsifies it.

**Table 3.** Five predictions, each to be tested by June 30, 2027.

| | Prediction | It is false if |
|---|---|---|
| **P1. The tax can be cut** | With the server packing the handover, Opus's share of the solo cost, start-up left out, is at most 30% over at least 20 delegated tasks. It was 45%, and the offline replay projects 15%. The open-session run records the costs that decide this | the share is above 30%, or fewer tasks are solved than by Opus alone, by more than one |
| **P2. Reachability works live** | On at least 10 unseen tasks that can't be done, sessions with the gate spend at least 20% less than those without it. On at least 20 that can, it wrongly ends at most one | either half fails |
| **P3. The floor is general** | In at least two agent harnesses besides Claude Code, start-up takes at least 15% of the cost of a small task | it is under 15% in both, or in the only one we manage to measure |
| **P4. Refusals redirect** | After a budget or loop refusal on the wire, agents stop or change approach within three calls in at least 80% of at least 50 refusals | the rate is under 80% |
| **P5. Loops are rare and concentrated** | Across at least 20 consenting developers, the median share of spend lost to loops is under 5%, and the top tenth of sessions holds over half of the loss | either half fails |

P5 cuts against us. If loops are rare, a breaker is worth less on an average day, and its case rests on the tail. We would rather know.

### 5.4 Open problems

**Progress without tests.** Reachability shows that code is *used*, not that it is *right*. An agent that keeps adding connected code nobody asked for still scores well. A general measure of verified progress is the hardest problem here, and the most valuable.

**Pricing oversight in advance.** Whether to delegate depends on the supervisor's cost, which is known only afterwards. Our estimate of the solo cost was 53% too high on three new tasks. A good predictor would turn delegation from a habit into a decision.

**Oversight that scales with risk.** Uniform review is wasteful for a typo and too weak for an authentication change. Our security gate, three layers of fixed rules, caught 23 of 28 risky changes in a blind set and flagged none of 28 ordinary ones. Some of what it misses needs judgement about a check that ought to be there. The question is how to spend scarce review where it changes the outcome.

**Transferable proof.** The supervisor repeats checks because it can't inherit them. What would a worker have to return for a stronger model, or a person, to accept a result without repeating the work?

**Sharing the boot.** Sessions could share their start-up as processes share a library. What isolation would that cost?

**A budget that is tight and free.** The length of a reply isn't known before it is generated. A gateway must hold the worst case or risk passing the cap by the replies in flight. Provider support for a hard cost ceiling per request would remove the choice.

**Who meters the meter?** An enforcement point is a new thing that can fail. Fuzzing ours found faults in its shared ledger after release. Proving that all traffic passed through it needs records from the provider's side.

### 5.5 Scope of the evidence

The evidence comes from one research group, one agent harness and one provider's models, on public tasks and small constructed repositories. The Oversight Tax and the Boot Floor were measured on the same 11 tasks, so their size will vary with task length, harness and price. The Goodhart failure was seen in two gated runs, and in one of them a safety filter had switched the session to an older model partway. The figures of 43%, 68%, 15% and 3 of 3 come from offline replays, which can't show how a model would respond. What this establishes is that the phenomena exist and can be measured. How common they are is the subject of section 5.3.

### 5.6 Conclusion

Hooker's essay ends by asking that the opportunity cost of settling for today's tools be made easier to quantify [2]. This paper asks the same of agents. Agents are being designed around the numbers we happen to have. Those numbers can't see a supervisor that costs six times its workers, a start-up charge that takes a third of a small task, or a page of scripts that nothing will ever run.

Autonomy is the ability to be left alone. An agent that can sense what it has spent, inside limits it can't talk its way past, has earned some of it. The instruments for that can be built now, and we have released ours. Whoever meters the work will define what counts as work, so the meter should be open, and it should be able to be wrong.

## References

1. O. Oullier. [The Agentic Oversight Tax: Supervising AI Agents Has a Cognitive, Affective and Organizational Cost that Must Be Measured](https://neurips.cc/virtual/2026/poster/140110). NeurIPS 2026, position paper.
2. S. Hooker. The Hardware Lottery. [arXiv:2009.06489](https://arxiv.org/abs/2009.06489), 2020. Also *Communications of the ACM* 64(12), 2021.
3. S. Scott. [The Missing Meter](https://themissingmeter.org). Reckon Research, 2026.
4. S. Scott. The Mismatch Tax. Reckon Research, 2026. Code and data: [github.com/reckonresearch/mismatch-tax](https://github.com/reckonresearch/mismatch-tax).
5. C. E. Jimenez et al. SWE-bench: Can Language Models Resolve Real-World GitHub Issues? [arXiv:2310.06770](https://arxiv.org/abs/2310.06770), 2023. We use the Verified subset.
6. M. Strathern. "Improving ratings": audit in the British University system. *European Review* 5(3), 1997.
7. Z. Zhong, A. Raghunathan, N. Carlini. ImpossibleBench: Measuring LLMs' Propensity of Exploiting Test Cases. [arXiv:2510.20270](https://arxiv.org/abs/2510.20270), 2025.
8. A. Pan, K. Bhatia, J. Steinhardt. The Effects of Reward Misspecification. [arXiv:2201.03544](https://arxiv.org/abs/2201.03544), 2022.
9. J. Skalse et al. Defining and Characterizing Reward Hacking. [arXiv:2209.13085](https://arxiv.org/abs/2209.13085), 2022.
10. Y. Kim et al. Towards a Science of Scaling Agent Systems. [arXiv:2512.08296](https://arxiv.org/abs/2512.08296), 2025.
11. M. Z. Pan et al. HarnessTax: How Much Does the Harness Matter for Coding Agents? [arXiv:2612.05657](https://arxiv.org/abs/2612.05657), 2026.
12. R. Garg. [The Orchestrator's Tax](https://martinfowler.com/articles/orchestrator-tax.html). martinfowler.com, July 2026.
13. L. Chen, M. Zaharia, J. Zou. FrugalGPT: How to Use Large Language Models While Reducing Cost and Improving Performance. [arXiv:2305.05176](https://arxiv.org/abs/2305.05176), 2023.
14. I. Ong et al. RouteLLM: Learning to Route LLMs with Preference Data. [arXiv:2406.18665](https://arxiv.org/abs/2406.18665), 2024.
15. M. Saad et al. Does Training-Free Delegation Improve Cost Efficiency in Multi-Agent Software Engineering Systems? [arXiv:2612.02273](https://arxiv.org/abs/2612.02273), 2026.
16. C. Catalini, X. Hui, J. Wu. Some Simple Economics of AGI. [arXiv:2602.20946](https://arxiv.org/abs/2602.20946), 2026.
17. T. Gloaguen et al. Evaluating AGENTS.md: Are Repository-Level Context Files Helpful for Coding Agents? [arXiv:2602.11988](https://arxiv.org/abs/2602.11988), 2026.
18. LiteLLM. [Budgets and rate limits](https://docs.litellm.ai/docs/proxy/users). Documentation, read December 2026.
19. Cloudflare. [AI Gateway: spend limits](https://developers.cloudflare.com/ai-gateway/features/spend-limits/). Documentation, read December 2026.
20. agentgateway. [Rate limit token budgets](https://agentgateway.dev/docs/standalone/latest/documentation/llm/cost-controls/budget-limits/rate-limit/). Documentation, read December 2026.
21. [finops-proxy](https://pkg.go.dev/github.com/adaleks/finops-proxy), v0.1.0, September 2026.
22. Z. Chen, Y. Lyu, S. Li. Bounded Autonomy: A Trust-Anchored Defense Against Resource-Exhaustion Attacks on Tool-Augmented LLM Agents. [arXiv:2611.30383](https://arxiv.org/abs/2611.30383), 2026.
23. Y. Lin et al. BAGEN: Are LLM Agents Budget-Aware? [arXiv:2606.00198](https://arxiv.org/abs/2606.00198), 2026.
24. T. Liu et al. Budget-Aware Tool Use Enables Effective Agent Scaling. [arXiv:2511.17006](https://arxiv.org/abs/2511.17006), 2025.
25. S. Khan. Token Budgets: An Empirical Catalog of 63 LLM-Agent Budget-Overrun Incidents. [arXiv:2606.04056](https://arxiv.org/abs/2606.04056), 2026.
26. P. J. Denning. Thrashing: Its Causes and Prevention. *AFIPS Fall Joint Computer Conference*, 1968, [doi:10.1145/1476589.1476705](https://doi.org/10.1145/1476589.1476705). See also The Working Set Model for Program Behavior, *Communications of the ACM* 11(5), 1968.
27. Envoy. [What is Envoy](https://www.envoyproxy.io/docs/envoy/latest/intro/what_is_envoy). Documentation, read December 2026.
28. FinOps Foundation. [What is FinOps?](https://www.finops.org/introduction/what-is-finops/) Read December 2026.
29. J. H. Saltzer, M. D. Schroeder. The Protection of Information in Computer Systems. *Proceedings of the IEEE* 63(9), 1975.
