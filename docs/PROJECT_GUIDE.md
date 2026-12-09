# Project Guide: Implementation, Evidence, and Structure

## Overview

This repository implements and evaluates **Sample-Efficient FunSearch** on Online Bin Packing across three configurations:

- **Standard:** evaluates every statically valid candidate on the full Development benchmark.
- **Exact:** skips previously evaluated normalized source code (`phase2/filters.py`).
- **S2-N16:** applies Exact-source lookup, reuses verified prior behavioral skips for repeated sources (`C1`), probes remaining candidates on 16 stratified Development states (`S2`), and runs full evaluation inside the same isolated worker upon a novel vector or recoverable `F1` probe error.

## Study Progression

| Stage | Scope & Evidence | Key Findings |
| --- | --- | --- |
| **1. Initial 5-setting replay** | Fixed 16-request Qwen pool across `Standard`, `Exact`, and `S0` at `N=16/64/128` (`results/RESULTS.md`) | Confirmed evaluation savings but uncovered `#10/#8` collision under `S0` and separate-container startup overhead. |
| **2. State Policy v2 calibration** | `S0` vs `S2` at `N=16/64/128` with fused worker (`C1`/`F1`), 3 timing repeats, 138 skip audits (`docs/STATE_POLICY_V2_RESULTS.md`) | `S2` eliminated `#10/#8` false matches with 0 validation/fitness mismatches and `13.211 s` vs `15.275 s` (`Exact C1`); selected `N=16`. |
| **3. Matched live main study** | 540 LLM requests (3 pairs × 3 methods × 60 waves), 18-event independent skip audit, and held-out evaluation (`paper/FINAL_REPORT.md`, `results/main_study/`) | Cut full evaluations by 42.2% vs Exact (48 vs 83), saved time in Pairs 0–1 (`−90.8 s`, `−13.0 s`), and found Pair 2 heuristic `#162` (`+22.917` Dev / `+21.875` held-out). |

## Source and Results Navigation

- **Reports & figures:** [paper/CS5491_FINAL_REPORT.pdf](../paper/CS5491_FINAL_REPORT.pdf), [paper/FINAL_REPORT.md](../paper/FINAL_REPORT.md), [paper/SUPPLEMENT.md](../paper/SUPPLEMENT.md), [paper/PROPOSAL_SCOPE.md](../paper/PROPOSAL_SCOPE.md), [figures/](../figures/)
- **Data tables:**
  - Main study, audit, baselines, held-out & heuristic `#162`: [results/main_study/](../results/main_study/)
  - State Policy v2 replay & audits: [results/state_policy_v2/](../results/state_policy_v2/)
  - Stage-1 5-setting replay: [results/RESULTS.md](../results/RESULTS.md)
- **Code modules:**
  - `phase1b/`: upstream FunSearch evaluator, specification template, and Development fixture loader.
  - `phase2/`: normalized exact-source & representative filters (`filters.py`), replay harness (`replay.py`), audit runner (`audit.py`), and container worker (`research_worker.py`).
  - `phase3/`: numerical AST validator (`static_policy.py`), S2 state construction & fused worker (`state_policy_v2/`), matched live main-study controllers (`main_study_v1/`, `main_study_auto_v1/`, `live_pilot_v1/`), and held-out worker/controller (`final_test_v1/`).
  - `tools/`: offline verification, plotting, and dataset acquisition scripts (`verify_release.py`, `reproduce_main_study.py`, `analyze_state_policy_v2.py`, `reproduce_analysis.py`, `prepare_datasets.py`).
