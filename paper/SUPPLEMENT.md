# Technical Supplement

The [final paper](CS5491_FINAL_REPORT.pdf) has four body pages and a separate references page. This supplement indexes the complete evidence tables and operational accounting in the repository.

## Frozen Replay Calibration and Live Main Study

The Stage-1 State Policy v2 replay fed the same ordered 16-request candidate pool to every arm across three counterbalanced block orders (seeded, reversed, and rotated) without new LLM calls. Independent live search databases evolved only in the Stage-2 matched main-study runs.

| Replay Arm | Completed Full Evals / Block | Mean Normal Wall Time (s) | Final Incumbent Fitness |
| --- | ---: | ---: | ---: |
| Exact (C1) | 8 | 15.275 | −1,142.542 |
| S2-N16 | 3 | 13.211 | −1,142.542 |
| S2-N64 | 3 | 13.143 | −1,142.542 |
| S2-N128 | 3 | 13.224 | −1,142.542 |

All three S2 sizes separated the known `#10/#8` false match from `S0` on this pool and achieved identical full-evaluation counts and best fitness. `N=16` supplied the same observed discrimination with minimal probes and was fixed for the main study ([State Policy v2 results](../docs/STATE_POLICY_V2_RESULTS.md), [replay summary](../results/state_policy_v2/comparison_summary.csv)).

The live main study compared `S2-N16`, `Exact`, and `Standard` at matched 180-request budgets (60 requests × 3 pairs). [Nine matched-run rows](../results/main_study/matched_runs.csv) break down generation active time, evaluation active time, Docker container lifecycle, pure packing compute, fingerprint phase time, and pure fingerprint computation. Lifecycle and pure compute are nested within active intervals; inter-wave orchestration overhead and idle pauses are tracked separately. [All nine trajectories](../results/main_study/trajectories.csv) and [Pair 2 trajectory](../figures/fitness_pair2.png) document the search progression.

## Audit, Baselines, and Held-Out Provenance

- **Skip audit:** [All 18 audit events](../results/main_study/audit_events.csv) record candidate ID, matched representative, selected island, fitness delta, 256-state validation disagreements, and global/island opportunity margins.
- **Baselines and discovered heuristic:** [Development baselines](../results/main_study/baselines.csv) record First Fit (`−1,145.375`), Best Fit (`−1,142.542`), and Seed (`−2,750.0`). Pair 2's winning heuristic is archived in [pair2_s2_n16_candidate162.py](../results/main_study/discovered_heuristics/pair2_s2_n16_candidate162.py).
- **Held-out comparison:** [All nine held-out rows](../results/main_study/heldout.csv) carry source/body hashes, task indices (eight unique sources because Pair 0 Exact and S2-N16 shared one source), and per-family bin counts across four retrospective OR3 instances and one Weibull 5k instance.
- **Configuration provenance:** [Provenance summary](../results/main_study/provenance.json) records model digest, pair seeds, dataset/bank SHA-256 hashes, and exact resource totals across main search, audit, and held-out runs.

## LLM Request and Container Accounting

| Scope | Generation Requests | Coverage |
| --- | ---: | --- |
| Proposal estimate | ~570 | Nominal 30 pilot plus 540 main requests |
| Earlier logged pool & diagnostics | 30 | Initial two-wave pool and early diagnostics |
| V3 mini-pilot | 3 | Three rejected outputs |
| Revised-prompt V4 mini-pilot | 18 | Six rounds × three methods prompt calibration |
| Known pre-main subtotal | 51 | 30 + 3 + 18 |
| Matched live main study | 540 | 60 × 3 methods × 3 pairs |
| **Classified logged total** | **591** | Pre-main + main (≥2 early connectivity calls unquantified) |

The proposal originally planned `Qwen2.5-Coder-7B-Instruct` with a conditional DeepSeek fallback. The fixed generator used throughout main search was local Ollama `qwen3.8:27b-q4_K_M` on an NVIDIA GeForce RTX 5090 (`temperature=0.2`, `top_p=0.9`, `max_tokens=512`, `context=32,768`, reasoning disabled), incurring `$0` in external API charges.

| Measured Scope | Containers | Full Tasks | Completed Full Evals | Fingerprints |
| --- | ---: | ---: | ---: | ---: |
| Formal main study | 362 | 311 | 311 | 99 |
| Independent skip audit | 48 | 24 | 24 | 24 |
| Initial held-out startup failure | 1 | 1 | 0 | 0 |
| Final held-out completion | 8 | 8 | 8 | 0 |

The independent audit consumed zero model calls and took `112.635 s` wall time. Final held-out evaluation consumed zero model calls and took `19.260 s` across 8 unique incumbent evaluations (cumulative held-out total: 9 container dispatches for 8 completed evaluations).
