# Sample-Efficient FunSearch via Behavioral Fingerprinting for Online Bin Packing

**Author:** Sirui Hu · **Course:** CS5491 Artificial Intelligence — Final Project (FunSearch Enhancements)  
**Repository:** `https://github.com/PomeloRuii/CS5491-FunSearch-BinPacking` (tag `final`)

## Abstract

Full online bin-packing evaluations consume search time whenever an LLM produces syntactically distinct programs that induce identical placement decisions. We evaluate **S2-N16**, a stratified 16-state behavioral filter paired with terminal-skip reuse (`C1`) and recoverable fallback (`F1`), against **Standard FunSearch** and normalized **Exact-source** filtering across three matched live pairs (540 total LLM requests). S2-N16 reduced full Development evaluations from 180 (Standard) and 83 (Exact) to **48** (**42.2% fewer** than Exact), cutting pure packing compute by 46.0% (`36.872 s` vs `68.289 s`) with only `0.102 s` of pure probe compute (`5.524 s` fingerprint phase). Method-active time fell in two pairs (`−90.801 s`, `−13.049 s`) and rose in Pair 2 (`+28.131 s`) due to generation variance and seven extra container launches. An independent 18-event audit found two fitness mismatches, seven potential selected-island improvements (six tied with representatives), and zero missed global-best gains. Development and held-out fitness tied Best Fit (`−1,142.542` / `−1,133.875`) in Pairs 0–1; in Pair 2, S2-N16 discovered a heuristic (`candidate 162`) outperforming Best Fit and both controls by `+22.917` Development points and `+21.875` held-out points via a Weibull-vs-OR3 trade-off.

## 1. Motivation and Problem Definition

FunSearch [1–3] automates heuristic discovery by sampling candidate programs from an LLM, evaluating them on benchmark streams, and storing top performers in a multi-island evolutionary database to construct future prompts. In **online bin packing**, items `x > 0` arrive sequentially without lookahead and must be placed into a bin of capacity `C` without recall. At each arrival, the evaluator restricts `bins` to feasible residual capacities `r >= x`, calls the candidate's `priority(item, bins)`, places the item in the first `argmax` index, or opens a new bin if none fits. Fitness is negative equal-family mean bins (higher is better), benchmarked against **First Fit** (`−1,145.375`) and **Best Fit** (`−1,142.542`) on Development.

As search progresses around strong islands, LLMs frequently generate syntactically distinct programs (e.g., algebraic rewrites, dead expressions, or rescaled scores) that produce the same packing order. Running full multi-thousand-item evaluations on redundant candidates wastes search budget. We investigate whether a lightweight behavioral decision trace screens out redundant evaluations prior to full packing without degrading evolutionary search quality.

## 2. Method: Stratified Behavioral Fingerprinting (S2-N16)

Each candidate passes through a staged pipeline: (1) **Static AST screening** (`phase3-numerical-ast-v2`), rejecting unsafe nodes or output-buffer writes; (2) **Exact-source cache**, skipping normalized-source matches against previously evaluated representatives; (3) **C1 terminal-skip index**, skipping exact source repeats of previously validated behavioral skips; (4) **S2-N16 behavioral probing** inside an isolated Linux Docker container (`1` CPU, `512 MiB` RAM, read-only root, no network, `10 s` deadline); and (5) **Conditional full evaluation** in the same isolated worker using a fresh namespace if the fingerprint is novel or encounters a recoverable `F1` validity error. Only completely evaluated candidates register in the island database.

**Why S0 failed and how S2 fixes it.** Earlier replay (`S0`) selected probe states where First Fit and Best Fit disagreed (`FF != BF`). Because `FF = BF` whenever an item cannot fit into multiple distinct bins or exceeds half the bin capacity (`x >= C/2`), `S0` had a structural blind spot: it failed to separate archived candidate `#10` (whose ranking changed at `x = 2/3 C`) from `#8` (`−2,649.458` vs `−2,750.0`) across all bank sizes (`16/64/128`), missing `22/256` validation disagreements [E1]. **S2** eliminates this blind spot by collecting reachable states along First Fit, Best Fit, Worst Fit, and seeded random Development prefixes, stratified by family (`OR3`, `Weibull 5k`), four item-size quartile bands (`<= C/4`, `< C/2`, `<= 3C/4`, `> 3C/4`), and two bin layouts (one occupied bin vs `>= 2` distinct occupied residual capacities, plus an empty bin). Hash-sorted selection prioritizes exact-fit and tied-capacity coverage in nested rounds of 16 states (`16/64/128`). For state `s = (x, r, I)` with original indices `I`, the fingerprint is:

`d_h(s) = I[first argmax_j p_h(x, r)_j],   Phi_N(h) = (d_h(s_1), ..., d_h(s_N)).`

## 3. Experimental Setup and Replay Calibration

**Stage 1 (Fixed-pool replay calibration).** Replaying a 16-request Qwen candidate stream across three counterbalanced timing orders [E1] showed that **S2-N16**, **S2-N64**, and **S2-N128** each required 3 full evaluations per block versus 8 for Exact, separated `#10/#8` with zero observed decision/fitness false matches across 138 skip audits, and lowered mean normal wall time from `15.275 s` (Exact C1) to `13.211 s` (S2-N16). Because `N=16` matched `N=64` and `N=128` in discrimination with minimal probes, we froze **S2-N16** for live search.

**Stage 2 (Matched live main study).** We ran three matched pairs comparing Standard, Exact, and S2-N16 at 60 LLM requests per method per pair (540 total main requests), initialized from matched checkpoints with independent island databases, paired decoding seeds (`549100001–549102060`), and rotating serial order. Full Development evaluation covered 12 OR3 (`N=500`, `C=150`) and 3 Weibull (`N=5,000`, `C=100`) instances [1, 4] with equal-family fitness:

`F(h) = -0.5 * [mean_bins_OR3(h) + mean_bins_Weibull(h)].`

The generator was local Ollama `qwen3.8:27b-q4_K_M` on an NVIDIA RTX 5090 (`temperature=0.2`, `top_p=0.9`, `max_tokens=512`, `32,768` context, reasoning off), replacing the proposed `Qwen2.5-Coder-7B-Instruct` with no DeepSeek fallback and `$0` external API fees.

## 4. Efficiency, Detection Overhead, and Timing Insights

| Method | Requests | Full Evals | Containers | Gen (s) | Eval (s) | Pure Eval (s) | FP Phase / Compute (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Standard | 180 | 180 | 180 | 978.605 | 1,015.787 | 130.956 | 0.000 / 0.000 |
| Exact | 180 | 83 | 83 | 986.405 | 763.814 | 68.289 | 0.000 / 0.000 |
| S2-N16 | 180 | **48** | 99 | 925.612 | 748.887 | **36.872** | 5.524 / **0.102** |

![Figure 1. Full Development evaluations and paired method-active differences versus Exact.](../figures/efficiency.png)

Across 540 requests, S2-N16 avoided 35 full evaluations vs Exact (**42.2% reduction**) and 132 vs Standard (**73.3%**), cutting pure packing computation by **46.0%** (`36.872 s` vs `68.289 s`). Pure behavioral probe calculation totaled just **`0.102 s`** (~1 ms per fingerprinted candidate), and the entire fingerprint stage took `5.524 s`. However, paired method-active time differences (S2-N16 minus Exact) were `−90.801 s` (Pair 0), `−13.049 s` (Pair 1), and **`+28.131 s`** (Pair 2). Decomposing Pair 2 reveals two non-probe causes: `+19.662 s` from stochastic LLM generation latency (`335.322 s` vs `315.660 s`) and `+8.469 s` in evaluation time because S2-N16 launched **7 more disposable Docker containers** than Exact (`37` vs `30`) while saving 10 full evaluations (`20` vs `30`). **Insight:** behavioral fingerprinting is computationally free, so end-to-end speedup depends on whether avoided full-packing work exceeds extra sandbox container startup/teardown cost.

## 5. Packing Quality, Baselines, and Discovered Heuristic Analysis

| Pair | Method / Baseline | Final Fitness | OR3 Mean Bins | Weibull Mean Bins |
| --- | --- | ---: | ---: | ---: |
| Baseline | First Fit (`trusted_validation`) | −1,145.375 | 213.083 | 2,077.667 |
| Baseline | Best Fit (`trusted_validation`) | −1,142.542 | 212.417 | 2,072.667 |
| 0 & 1 | Standard, Exact, and S2-N16 (tied) | −1,142.542 | 212.417 | 2,072.667 |
| 2 | Standard and Exact | −1,142.542 | 212.417 | 2,072.667 |
| 2 | **S2-N16 (`candidate 162`, wave 42)** | **−1,119.625** | 225.583 | **2,013.667** |

![Figure 2. Best-so-far Development fitness across all three matched pairs.](../figures/fitness.png)

![Figure 3. Pair 2 Development trajectory at full scale and zoomed after wave 4.](../figures/fitness_pair2.png)

In Pairs 0 and 1, all three methods converged rapidly to Best Fit quality (`−1,142.542`), outperforming First Fit by `+2.833` points. In Pair 2, at wave 42, S2-N16 discovered `candidate 162` (`source_sha256` `6894842e…`), achieving **`+22.917` fitness over Best Fit/controls** (`+25.750` over First Fit). Inspecting its code (`results/main_study/discovered_heuristics/pair2_s2_n16_candidate162.py`) explains the mechanism:

`score = 300.0 * (residual / bins) - 1.5 * residual + 80.0 / bins` (with `1e6` when `residual == 0`).

**Insight:** By awarding `1e6` to exact fits (`residual == 0`) while positively weighting relative slack (`residual / bins`) and compactness (`1 / bins`) for non-exact placements, the heuristic sacrifices `13.167` uniform OR3 bins per instance (where Best Fit's tight packing excels) to avoid tiny unusable slivers on heavy-tailed Weibull streams, saving **59.000 Weibull bins** per instance. Because `F(h)` averages raw bin counts 50/50 across families whose scales differ ~10x, large Weibull savings dominate overall fitness.

## 6. Independent Skip Audit and Evolutionary Feedback Insight

From 68 eligible behavioral or `C1` skip events, a frozen hash rank sampled 6 events per pair (18 events covering 24 distinct sources) for independent full Development evaluation and 256-state prospective validation [E2]:

| Pair | Audited Events | Fitness Mismatches | Vector Mismatches | Island Opportunities | Above Global Best |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0 | 6 | 0 | 0 | 4 | 0 |
| 1 | 6 | 1 | 0 | 2 | 0 |
| 2 | 6 | 1 | 1 | 1 | 0 |
| **Total** | **18** | **2** | **1** | **7** | **0** |

Only two skips differed in full fitness: Pair 1 `#129` (`+1.208` above `#122`, despite 256/256 validation agreement) and Pair 2 `#166` (`−6.917` below `#139`, differing at 2/256 validation states). Zero skipped candidates beat the historical global-best threshold. **Insight:** In 6 of the 7 selected-island opportunities, the skipped candidate **tied its representative in fitness** yet still exceeded the *target island's* pre-skip incumbent. Global behavioral deduplication maximizes evaluation savings, but blocking identical-behavior candidates across islands restricts cross-island fitness propagation—an important design trade-off in multi-island FunSearch.

## 7. Held-Out Packing Quality, Accounting, Limitations, and Conclusion

**Held-out quality.** Evaluating the 9 final Development incumbents (8 unique source identities) on 4 OR3 (`N=500`) and 1 Weibull (`N=5,000`) held-out instances confirmed the Development result: Pairs 0–1 and Pair 2 controls tied at `−1,133.875` (`OR3 mean 209.75`, `Weibull 2,058`), whereas Pair 2 S2-N16 reached **`−1,112.000`** (`OR3 mean 224.00`, `Weibull 2,000`), a **`+21.875` improvement** (`+14.25` OR3 bins, `−58` Weibull bins).

**Accounting & Limitations.** Documented LLM usage totals `591` requests (`51` pre-main pilot/diagnostic + `540` main), with `48` audit containers and `8+1` held-out containers (`0` LLM calls). Limitations include the retrospective designation of the OR3 held-out split after historical infrastructure exposure, five held-out instances, three matched pairs on a single RTX 5090 host, and unquantified pre-ledger connectivity calls (`>= 2`).

**Conclusion.** At a matched 540-request budget, stratified 16-state behavioral fingerprinting (`S2-N16`) eliminated **42.2%** of full evaluations beyond exact-source caching, preserved or improved equal-family packing fitness in all three pairs, and demonstrated that separating structural state coverage from sandbox overhead and island-level deduplication is key to sample-efficient FunSearch.

## References

[1] B. Romera-Paredes et al. "Mathematical discoveries from program search with large language models." *Nature*, 625(7995), 468–475, 2024. https://doi.org/10.1038/s41586-023-06924-6  
[2] Google DeepMind. *FunSearch Official Source Repository*. Apache-2.0. https://github.com/google-deepmind/funsearch  
[3] RayZhhh. *FunSearch Bin-Packing Implementation* (commit `4b8b4e7`). https://github.com/RayZhhh/funsearch  
[4] J. E. Beasley. *OR-Library: One-Dimensional Bin Packing (`binpack3`)*. https://people.brunel.ac.uk/~mastjjb/jeb/orlib/binpackinfo.html  
[E1] S. Hu. *CS5491 State Policy v2 (`states.py`, `replay.py`, `results/state_policy_v2/`)*. https://github.com/PomeloRuii/CS5491-FunSearch-BinPacking  
[E2] S. Hu. *CS5491 Main Study, Audit & Held-Out Archive (`results/main_study/`, `paper/SUPPLEMENT.md`)*. https://github.com/PomeloRuii/CS5491-FunSearch-BinPacking
