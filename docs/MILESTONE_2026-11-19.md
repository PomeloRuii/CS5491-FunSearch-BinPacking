# CS5491 Milestone update — November 19, 2026

**Project:** Sample-Efficient FunSearch via Behavioral Fingerprinting for Online Bin Packing.

The fixed-pool replay showed that behavioral filtering avoided six completed
full evaluations per block relative to Exact. The S2 probe bank distinguished
a candidate pair that matched under every original bank.

The first public snapshot is available in the
[GitHub repository](https://github.com/PomeloRuii/CS5491-FunSearch-BinPacking) at
[commit bbc1855](https://github.com/PomeloRuii/CS5491-FunSearch-BinPacking/commit/bbc1855fd75c34633098224eb620eedea7a7c9eb).

We implemented Standard FunSearch, exact-source filtering and behavioral
fingerprints at 16/64/128 states, preserving the upstream islands, feasible-bin
filtering, first-maximum `np.argmax` selection and original packing fitness.
Qwen3.8 generated the 16-candidate pool in two waves with evaluation and database
feedback between them. The fixed-pool comparison used separate databases, two
serial, balanced timing blocks and independent audits across 158 disposable
Docker tasks.

| Setting | Full attempted/completed per block | Mean normal wall time |
| --- | ---: | ---: |
| Standard | 10/9 | 18.590s |
| Exact-source | 9/8 | 15.055s |
| Behavioral16 | 2/2 | 16.346s |
| Behavioral64 | 2/2 | 16.339s |
| Behavioral128 | 2/2 | 16.474s |

With separate fingerprint containers, behavioral filtering took **8.5–9.4%**
longer end to end than Exact. At 16 states, the ten fingerprint containers took
12.770 s, including 0.00684 s of successful fingerprint computation. All settings
retained a best fitness of −1142.541667 (OR3 mean 212.416667 and Weibull mean
2072.666667), matching the trusted Best Fit family means.

Independent audits covered all 42 behavioral skip events through 21 full
evaluations keyed by source and fingerprint size and 27 reserved-state probes.
Candidates 10 and 8 matched at every fingerprint size and on all 256 reserved
decisions, yet their measured fitness was −2649.458333 and −2750, respectively.
No audited skip exceeded the current best. The search had already reached
Best Fit quality early in the replay.

Development-only analysis identified a coverage gap. Selecting states where
First Fit and Best Fit disagree excludes items at least half the bin capacity.
Candidate 10 changes its ranking at two-thirds capacity. The Development data
contain 86 OR arrivals at that boundary and 584 Weibull arrivals above it.
All original fingerprint sizes omit these regions because they share the same
eligibility rule.

The fused follow-up plan capped the Development experiment at 45 tasks. It used
one container per candidate for fingerprinting and conditional full evaluation,
an Exact control and six Development boundary challenges for candidates 8 and 10.

The earlier setup initialized reference data on the host. The OR split was
retrospective and followed earlier data exposure. The Weibull generator seed
was unavailable, and fresh-machine runtime reproduction was incomplete. The Docker workers retained
the documented isolation risks.

## November 3 measured update

Recovery v1.2 completed 43 disposable Docker tasks across the two paired blocks
and the associated checks. Exact took 15.835 s and 15.721 s, compared with
14.581 s and 14.614 s for Fused16. Fused16 reduced mean elapsed time by 7.48%
and completed six fewer full evaluations per block. Best fitness stayed at
−1142.541667. The original bank continued to match candidates 10 and 8, and all
six post-hoc Development boundary probes distinguished them. The timing
comparison covers two paired repeats on one fixed candidate pool.
[Fused v1.2 results](FUSED_V12_MEASURED_RESULTS.md)

## Source cache and island-level feedback

The fused cache recorded fully evaluated sources. After candidate 14 was skipped,
candidate 15 reused its exact source but still required a fingerprint container.
Candidate 15 was one of seven behavioral matches. Fused16 used ten containers
per block and Exact used nine.

Under concurrent Exact evaluation, candidates 3 and 13 scored above the
incumbents in the islands selected for them by Fused16. This post-hoc comparison
uses the incumbents at each skip. Registrations and prompts differed between arms.

The [state-policy proposal](NEXT_STATE_POLICY_V2.md) broadened arrival and bin
configuration coverage, added an index of terminal source outcomes, and defined
a numerical fallback. It compared each probe count against the original banks
and Exact under shared controls. The Development validation states were frozen
before candidate execution. Previously inspected challenges served as diagnostics.

## November 4: State Policy v2 measured follow-up

S2-N16 mean normal wall time was 13.211 s (sample SD 0.076 s), compared with
15.275 s for Exact C1 and 12.867 s for S0-N16 C1/F1. S2 completed three full
evaluations per arm, S0 two, and Exact eight. S2 distinguished candidates
10 and 8 at 16/64/128 states. S0 matched the pair at all three sizes.
The independent Development validation found 22 disagreements in 256 decisions
for that pair. Eight unique-source full audits and eight validation workers
covered all 138 behavioral-origin skip events. The audit observed zero validation
decision or fitness mismatches among S2 skips in this pool. S2 and Exact tied in
global best fitness. They differed in island opportunities, database histories
and prompts.

The study completed 241 disposable tasks, with three timing repeats on the same
16-source pool. S2 took 2.7–3.5% longer than S0 and 13.4–14.0% less time than
concurrent Exact in normal processing. Audit worker lifecycle took 24.971 s.
Total controller wall time was 390.298 s. The per-arm comparison covers normal
processing. Complete audit host wall time was unmeasured. This Development replay
used fixed candidates and finite probes, with no new LLM requests. The observed
results apply to this pool. [State Policy v2 results](STATE_POLICY_V2_RESULTS.md)

## Historical status · November 3–4, 2026

By November 4, the two pilot allocations had used 30 logged Qwen3.8 requests.
Earlier connectivity activity remains unquantified. Qwen3.8 replaced the originally
proposed Qwen2.5-Coder. At that point the main study ledger was at 0/540 and the
unchanged 540-call plan was on hold. The next step was a bounded live-feedback
pilot. The pilot and the 540-call study subsequently completed.
[Live pilot closeout](V4_MINI_PILOT_CLOSEOUT.md) · [Final report](../paper/FINAL_REPORT.md)