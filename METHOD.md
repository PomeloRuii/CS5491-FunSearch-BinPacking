# Method and Experimental Scope

## Online Bin Packing Evaluator and Fitness

The Online Bin Packing evaluator filters bins to feasible residual capacities `r >= item`, calls the candidate's `priority(item, bins)`, and places the item into the first `np.argmax` bin (or opens a new bin if none fits). Fitness is the equal-family mean of negative per-family mean bin counts:

`F(h) = -0.5 * [mean_bins_OR3(h) + mean_bins_Weibull(h)]`.

All arms share the same static numerical AST screen (`phase3-numerical-ast-v2` in `phase3/static_policy.py`) and runtime validity contract (`obp-validity-v1`).

## Filtering Configurations

1. **Standard FunSearch:** evaluates every statically valid candidate completely on the Development suite.
2. **Exact-Source Filtering (`phase2/filters.py`):** normalizes only markdown code fences and the prompt-versioned function header name (`def priority_vK(` -> `def priority(`), skipping exact source repeats against previously evaluated representatives.
3. **Behavioral Fingerprinting (`S2-N16` with `C1` + `F1`):**
   - Checks Exact-source cache first, then checks the `C1` terminal-skip index (`phase3/state_policy_v2/terminal_index.py`) so exact repeats of previously skipped sources avoid redundant probing.
   - Runs remaining candidates inside an isolated Linux worker (`phase3/state_policy_v2/worker_v2.py`) on 16 stratified Development states (`S2` in `phase3/state_policy_v2/states.py`) spanning both benchmark families, four item-size quartiles (`<= C/4`, `< C/2`, `<= 3C/4`, `> 3C/4`), and two residual layouts.
   - If the 16-state decision vector matches an evaluated representative, skips full evaluation as a suspected duplicate (never registered into the island database). If the vector is novel or encounters a recoverable `F1` probe error, proceeds to full evaluation in a fresh isolated namespace within the same container.

## Experimental Stages

- **Stage 1 (Fixed-Pool Calibration):** Replayed a 16-request Qwen candidate stream across `Standard`, `Exact`, `S0`, and `S2` at `N=16/64/128`. `S0` (`FF != BF` sampling) failed to separate candidate `#10` (`-2,649.458`) from `#8` (`-2,750.0`) because `FF == BF` for items `>= C/2`. `S2` resolved this blind spot with zero observed validation or fitness mismatches across 138 skip audits, establishing `S2-N16` as the most parsimonious setting (`docs/STATE_POLICY_V2_RESULTS.md`).
- **Stage 2 (Matched Live Main Study):** Evaluated `Standard`, `Exact`, and `S2-N16` across three matched live pairs (60 LLM requests/method/pair, 540 total main requests) using local Ollama `qwen3.8:27b-q4_K_M`, followed by an 18-event independent skip audit and held-out evaluation (`paper/FINAL_REPORT.md`, `results/main_study/`).
