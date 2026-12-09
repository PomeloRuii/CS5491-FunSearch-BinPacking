# State Policy v2: S0 vs S2 Fixed-Pool Comparison

This Stage-1 calibration experiment isolated **state coverage (`S0` vs `S2`)**, **probe count (`N=16/64/128`)**, **terminal-skip reuse (`C1`)**, and **same-worker fallback (`F1`)** on a fixed 16-request Qwen candidate stream across three counterbalanced block orders (seeded, reversed, and rotated).

## Main Finding

`S2` at `N=16`, `64`, and `128` distinguished Candidate `#10` (`−2,649.458`) from `#8` (`−2,750.0`), evaluated `#10` completely, and registered it. `S0` missed this distinction at every probe size (`22/256` validation disagreements on the prospective 256-state bank). Across all `138` behavioral skip events audited independently, `S2` showed **zero** validation-decision or per-family score mismatches, completing `3` full evaluations per block versus `8` for `Exact` and `2` for `S0`.

## Counts and Wall-Clock Timings (Three-Block Mean ± SD)

| Setting | Containers | Full Attempted / Completed | Skips (Exact / Behav. / C1) | Mean Wall ± SD (s) | Reduction vs Exact |
| --- | ---: | ---: | --- | ---: | ---: |
| `exact_c1` | 9 | 9 / 8 | 1 / 0 / 0 | 15.275489 ± 0.211082 | 0.000% |
| `s0_n16_c1_f1` | 9 | 3 / 2 | 0 / 6 / 1 | 12.867453 ± 0.141475 | 15.764% |
| `s0_n64_c1_f1` | 9 | 3 / 2 | 0 / 6 / 1 | 12.794445 ± 0.082223 | 16.242% |
| `s0_n128_c1_f1` | 9 | 3 / 2 | 0 / 6 / 1 | 12.777312 ± 0.037200 | 16.354% |
| `s2_n16_c1_f1` | 9 | 4 / 3 | 0 / 5 / 1 | 13.211130 ± 0.075740 | 13.514% |
| `s2_n64_c1_f1` | 9 | 4 / 3 | 0 / 5 / 1 | 13.143197 ± 0.043051 | 13.959% |
| `s2_n128_c1_f1` | 9 | 4 / 3 | 0 / 5 / 1 | 13.224019 ± 0.056360 | 13.430% |
| `bridge_s0_n16_c0_f0` | 10 | 2 / 2 | 0 / 7 / 0 | 14.047738 ± 0.048112 | 8.037% |

Per-block wall times (`Block 1 / Block 2 / Block 3`):
- `exact_c1`: `15.490588 s / 15.068667 s / 15.267212 s`
- `s2_n16_c1_f1`: `13.215098 s / 13.133484 s / 13.284808 s`
- `s2_n64_c1_f1`: `13.109634 s / 13.128220 s / 13.191736 s`
- `s2_n128_c1_f1`: `13.212925 s / 13.174031 s / 13.285101 s`

## Component Lifecycle and Pure Computation Breakdown

Per-block mean component seconds (all values in `results/state_policy_v2/comparison_summary.csv`):

| Setting | Lifecycle (s) | FP Phase (s) | Pure FP (s) | Full Phase (s) | Pure Full (s) | Docker Create / Cleanup (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `exact_c1` | 15.046696 | 0.000000 | 0.000000 | 4.162818 | 3.726380 | 1.804060 / 2.633716 |
| `s0_n16_c1_f1` | 12.714757 | 0.435731 | 0.006139 | 0.875170 | 0.872883 | 1.819785 / 2.645048 |
| `s0_n64_c1_f1` | 12.641362 | 0.450320 | 0.022954 | 0.869821 | 0.867455 | 1.803447 / 2.638828 |
| `s0_n128_c1_f1` | 12.626156 | 0.462729 | 0.043895 | 0.856935 | 0.854680 | 1.803936 / 2.633582 |
| `s2_n16_c1_f1` | 13.050835 | 0.445164 | 0.006318 | 1.303049 | 1.300108 | 1.816724 / 2.642228 |
| `s2_n64_c1_f1` | 12.988204 | 0.447229 | 0.022248 | 1.287824 | 1.284870 | 1.804909 / 2.627923 |
| `s2_n128_c1_f1` | 13.061974 | 0.476027 | 0.043673 | 1.291469 | 1.288569 | 1.806565 / 2.626766 |
| `bridge_s0_n16_c0_f0` | 13.891527 | 0.472068 | 0.006813 | 0.854252 | 0.852864 | 2.005180 / 2.929512 |

Normal arm windows totaled `322.022347 s`, and overall controller wall time was `390.297507 s`. Audit worker lifecycle totaled `24.971064 s` (`3.774240 s` pure full work and `0.086758 s` pure validation work).

## Independent Skip Audit Summary

| Setting | Skip Events (3 Blocks) | Decision / Fitness Mismatches | Missed Global Best | Selected-Island Opportunities |
| --- | ---: | ---: | ---: | ---: |
| `exact_c1` | 0 | 0 / 0 | 0 | 0 |
| `s0_n16_c1_f1` | 21 | 3 / 3 | 0 | 6 |
| `s0_n64_c1_f1` | 21 | 3 / 3 | 0 | 6 |
| `s0_n128_c1_f1` | 21 | 3 / 3 | 0 | 6 |
| `s2_n16_c1_f1` | 18 | 0 / 0 | 0 | 6 |
| `s2_n64_c1_f1` | 18 | 0 / 0 | 0 | 6 |
| `s2_n128_c1_f1` | 18 | 0 / 0 | 0 | 6 |
| `bridge_s0_n16_c0_f0` | 21 | 3 / 3 | 0 | 6 |

- All settings retained global best incumbent `−1,142.541667` (OR3 mean `212.417`, Weibull `2,072.667`).
- `C1` eliminated one duplicate fingerprint container per arm (Candidate 15 matching skipped Candidate 14's exact source).
- `F1` enabled Candidate 5's recoverable probe error to fall back to full evaluation inside the same worker, confirming it remained invalid under full evaluation.
- Because `N=16` matched `N=64` and `N=128` in observed discrimination with minimal probes (`13.211 s` vs `15.275 s` Exact C1), `S2-N16` was selected for the subsequent 540-request matched live study ([paper/FINAL_REPORT.md](../paper/FINAL_REPORT.md)).

To verify all scalar tables offline, run `python -B tools/analyze_state_policy_v2.py`.
