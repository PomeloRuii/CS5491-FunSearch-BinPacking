# Stage-1 Five-Setting Controlled Replay (`S0` Baseline)

Early controlled replay of the fixed 16-candidate Qwen pool across two counterbalanced timing blocks (`Standard`, `Exact`, `S0-N16/64/128` using separate fingerprint/full containers):

| Configuration | Full Attempted / Completed per Block | Match Skips | FP Tasks | Mean Wall (s) | Range (s) | Delta vs Exact |
| --- | --- | ---: | ---: | ---: | --- | ---: |
| `standard` | 10 / 9 | 0 | 0 | 18.590041 | 16.776374–20.403708 | +3.534769 s |
| `exact` | 9 / 8 | 1 | 0 | 15.055272 | 14.985150–15.125395 | +0.000000 s |
| `behavioral-16` | 2 / 2 | 7 | 10 | 16.346234 | 16.345152–16.347317 | +1.290962 s |
| `behavioral-64` | 2 / 2 | 7 | 10 | 16.339309 | 16.298112–16.380505 | +1.284036 s |
| `behavioral-128` | 2 / 2 | 7 | 10 | 16.473904 | 16.444001–16.503806 | +1.418631 s |

All five settings retained best fitness `−1,142.541667` (OR3 mean `212.417`, Weibull mean `2,072.667`). Although `S0` saved six completed full evaluations per block versus Exact, launching separate fingerprint containers made it 8.5–9.4% slower than Exact, and Candidate `#10` (`−2,649.458`) falsely collided with `#8` (`−2,750.0`) at all three probe sizes. These two findings motivated fusing fingerprint + full execution into a single worker and upgrading state selection from `S0` to stratified `S2` (`docs/STATE_POLICY_V2_RESULTS.md`).
