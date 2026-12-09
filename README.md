# Sample-Efficient FunSearch via Behavioral Fingerprinting

CS5491 Artificial Intelligence final course project investigating **Sample-Efficient FunSearch** on Online Bin Packing. We insert a stratified 16-state behavioral screening filter (`S2-N16` with C1 terminal-skip reuse and F1 validity fallback) between LLM candidate generation and full packing evaluation, comparing **Standard FunSearch**, normalized **Exact-source filtering**, and **S2-N16** against **First Fit** and **Best Fit** baselines at matched LLM request budgets.

## Summary of Main Findings

| Evidence | Main Finding |
| --- | --- |
| **Live matched search** | 540 main LLM requests across 3 matched pairs (60 requests/method/pair, local `qwen3.8:27b-q4_K_M`). Standard, Exact, and S2-N16 completed **180**, **83**, and **48** full Development evaluations. |
| **Evaluation efficiency** | S2-N16 reduced full evaluations by **42.2%** vs Exact (**73.3%** vs Standard), cutting pure packing compute from **68.289 s** (Exact) to **36.872 s** with **0.102 s** pure probe compute (**5.524 s** fingerprint phase). Method-active time vs Exact was **−90.801 s** (Pair 0), **−13.049 s** (Pair 1), and **+28.131 s** (Pair 2, driven by +19.662 s LLM generation variance and 7 extra container launches). |
| **Development baselines** | First Fit: **−1,145.375** (OR3 213.083, Weibull 2,077.667). Best Fit: **−1,142.542** (OR3 212.417, Weibull 2,072.667). Pairs 0 & 1 and Pair 2 controls all matched Best Fit (`−1,142.542`); Pair 2 S2-N16 reached **−1,119.625** (OR3 225.583, Weibull 2,013.667; **+22.917** points). |
| **Independent skip audit** | 18 sampled skips (covering 24 distinct sources) received full re-evaluation + 256 validation probes: **2** fitness mismatches, **1** validation-vector mismatch, **7** potential selected-island gains (6 tied with representative), and **0** missed global-best improvements. |
| **Held-out evaluation** | 9 incumbent rows (8 unique sources) on 4 OR3 + 1 Weibull instances: Pairs 0–1 and Pair 2 controls scored **−1,133.875** (OR3 209.75, Weibull 2,058); Pair 2 S2-N16 scored **−1,112.000** (OR3 224.00, Weibull 2,000; **+21.875** points). |

> **Scope disclosures:** Finite probe agreement does not prove full-stream functional equivalence. The held-out comparison covers five instances and carries documented historical OR3 exposure prior to the retrospective split (`DATA_AND_SECURITY.md`).

---

## Environment Setup

- **Python version:** `Python 3.10.22` (pinned in `environment.yml`, with `numpy==1.26.4`, `scipy==1.13.1`, `absl-py==2.1.0`, and `matplotlib>=3.8` for figure generation).

```bash
conda env create -f environment.yml
conda activate cs5491-funsearch
```

Or install dependencies directly with `pip` in a Python 3.10+ environment:

```bash
pip install numpy==1.26.4 scipy==1.13.1 absl-py==2.1.0 "matplotlib>=3.8"
```

---

## Reproducing Every Result and Figure

All commands below run **from the repository root** on a fresh machine with no LLM endpoint or Docker daemon required (zero candidate code execution, `< 2 s` total runtime):

| Step | Exact Command | Expected Output | Measured Runtime |
| --- | --- | --- | --- |
| **1. Inventory & static AST check** | `python -B tools/verify_release.py` | Verifies SHA-256 digests of all inventoried files and asserts 10 static passes / 6 rejections on archived candidates (`candidate_functions_executed: 0`). | `< 0.5 s` |
| **2. Main-study tables & statistics** | `python -B tools/reproduce_main_study.py` | Recomputes and asserts all 9 matched runs (180/83/48 full evals, 42.17% reduction, `[-90.801, -13.049, +28.131]` s deltas), 18 audit events, 9 held-out rows, and baseline identities. | `0.36 s` |
| **3. Regenerate paper PNG figures** | `python -B tools/reproduce_main_study.py --figures ./reproduced_figures` | Prints the verified JSON summary and writes `efficiency.png`, `fitness.png`, and `fitness_pair2.png` to `./reproduced_figures/`. | `1.15 s` |
| **4. State Policy v2 replay (S0 vs S2)** | `python -B tools/analyze_state_policy_v2.py` | Recomputes 8-arm timing means/SDs across 24 runs (`13.211 s` S2-N16 vs `15.275 s` Exact C1), confirms 138 skip audits and 0 S2 false matches. | `0.37 s` |
| **5. Stage-1 5-setting replay check** | `python -B tools/reproduce_analysis.py --output ./reproduced_replay.json` | Verifies `timing_runs.csv` and `unique_behavioral_audits.csv` (21 unique matches, 3 score false matches) and writes JSON summary. | `0.35 s` |
| **6. Fused v1.2 paired check** | `python -B tools/analyze_fused_v12_results.py` | Verifies Exact (`15.778 s`) vs Fused16 (`14.598 s`, 7.48% lower) paired pilot timings. | `0.34 s` |
| **7. Dataset requirements & helper** | `python -B tools/prepare_datasets.py --check-only` | Prints frozen split counts (OR3: 12/4/4; Weibull 5k: 3/1/1) and expected partition SHA-256 hashes. | `0.16 s` |

To independently download OR-Library `binpack3` or generate synthetic Weibull 5k instances for fresh local runs:

```bash
python -B tools/prepare_datasets.py --download-or3 --generate-weibull --seed 5491 --output-dir ./data/local_prepared
```

---

## Repository Structure

- **Final report & supplements:** [paper/CS5491_FINAL_REPORT.pdf](paper/CS5491_FINAL_REPORT.pdf), [paper/FINAL_REPORT.md](paper/FINAL_REPORT.md), [paper/SUPPLEMENT.md](paper/SUPPLEMENT.md), [paper/PROPOSAL_SCOPE.md](paper/PROPOSAL_SCOPE.md)
- **Figures & main-study data:** [figures/](figures/), [results/main_study/](results/main_study/) (`matched_runs.csv`, `trajectories.csv`, `audit_events.csv`, `heldout.csv`, `baselines.csv`, `provenance.json`), and Pair 2 winning heuristic [results/main_study/discovered_heuristics/pair2_s2_n16_candidate162.py](results/main_study/discovered_heuristics/pair2_s2_n16_candidate162.py)
- **Phase 1b (upstream baseline & sandbox contracts):** [phase1b/](phase1b/)
- **Phase 2 (filtering & controlled replay):** [phase2/filters.py](phase2/filters.py), [phase2/replay.py](phase2/replay.py), [phase2/audit.py](phase2/audit.py), [phase2/research_worker.py](phase2/research_worker.py), [phase2/backend.py](phase2/backend.py)
- **Phase 3 (S2/C1/F1 policy, live controllers & held-out):** [phase3/static_policy.py](phase3/static_policy.py), [phase3/state_policy_v2/](phase3/state_policy_v2/), [phase3/main_study_v1/](phase3/main_study_v1/), [phase3/main_study_auto_v1/](phase3/main_study_auto_v1/), [phase3/live_pilot_v1/](phase3/live_pilot_v1/), [phase3/final_test_v1/](phase3/final_test_v1/)
- **Offline verification & dataset tools:** [tools/](tools/)
- **Methodology, provenance & safety docs:** [METHOD.md](METHOD.md), [REPRODUCIBILITY.md](REPRODUCIBILITY.md), [DATA_AND_SECURITY.md](DATA_AND_SECURITY.md), [docs/PROJECT_GUIDE.md](docs/PROJECT_GUIDE.md), [LICENSE](LICENSE), [NOTICE](NOTICE)

## Live Runtime Reproduction Boundary

The repository exports the full method, static AST policy, isolated container workers, main-study/pilot/held-out controllers, and receipt-derived measurement tables. Exact byte-for-byte live re-execution requires a Linux Docker daemon with the built worker images, local Ollama serving `qwen3.8:27b-q4_K_M` (digest `25b843619e944cd0ae6069f94ff4e5e26a16e109ccbc0a66a0f05979ed70098e`), and independently obtained benchmark inputs (the archival Weibull generator seed is unpublished and raw dataset literals are withheld; see [DATA_AND_SECURITY.md](DATA_AND_SECURITY.md)).
