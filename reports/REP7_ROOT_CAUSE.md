# REP7 root-cause register (ACT-12) — evidence-ranked, no presupposed causation

**Root cause: undetermined.** No hypothesis below is confirmed. The P_L statistic is a
majority-parity error estimator; full graph decoding is blocked on these job IDs (no frozen
detector graph bound to them). The adverse result is a hardware-measured adverse result and is
preserved unaltered.

Measured fact (HARDWARE_MEASURED): dd_data P_L = 0.3612 [0.3589, 0.3636] vs baseline_data
0.2973 [0.2951, 0.2995]; grouped (pub-cluster) 95%: baseline [0.248, 0.346], dd [0.327, 0.396];
Welch t=2.09 (df≈69.7, p≈0.04), Cohen's h=0.136 (small). DD arm is WORSE by +6.4 pp (+21.5% rel).
ECHO error rates similar (5.86% vs 6.35%, overlapping CIs) — no evidence of gross readout drift
between arms. ECHO preceded but did not bracket data (chunk_timing).

| # | Hypothesis | Supporting evidence | Contradicting evidence | Missing evidence | Discriminating experiment (REP8) | Classification |
|---|---|---|---|---|---|---|
| 1 | DD sequence itself adds error (pulse overhead) | DD arm higher P_L | — | pulse-level gate counts, per-gate fidelities on fez | DD vs identity-padding same duration, interleaved | OPEN |
| 2 | Timing/scheduling: longer circuits accumulate idle decoherence | positive per-pub slope (+0.0086/pub both arms) | slope similar in both arms | per-qubit idle durations from ISA | randomized circuit order; vary idle | OPEN |
| 3 | Physical mapping/layout differences between arms | arm manifests list different final layouts | — | coupling map, per-edge error rates at run time | swap arms across two chains, interleaved | OPEN |
| 4 | Backend calibration drift between 18:30:35–18:31:20 and 18:31:22–18:32:07 | ECHO rates differ slightly (5.86→6.35%) but CIs overlap | CIs overlap; no calibration snapshot captured | calibration data at both times | pre/post calibration snapshots + ECHO bracketing (ACT-13) | OPEN |
| 5 | Syndrome-extraction timing / measurement misalignment | syn_r0 nonzero frac ~81% both arms | similar in both arms | per-detector timing, flag qubits | vary meas order, check flagged detectors | OPEN |
| 6 | Correlated errors | 32 distinct syndromes, clustered counts | — | two-qubit error correlations from data | correlated-noise model fit | OPEN |
| 7 | Decoder/register-ingestion error | ingestion verified 4/4 incl. real fixture; P_L is a majority-parity error estimator, NOT graph decode | full graph decoding blocked (no frozen graph bound to these job IDs) | frozen DEM bound to job IDs | bind graph digest to receipts; run pymatching vs majority-parity error estimator | PARTIALLY EXCLUDED (ingestion), OPEN (decoder) |
| 8 | Shot-count/pub heterogeneity drives the difference | chi2 homogeneity p≈0: per-pub rates vary widely (stdev 0.11–0.16) | pooled and cluster analyses agree on direction | per-pub logical-state labels | stratify by logical state in REP8 | SUPPORTED as analysis caveat |

No hypothesis is confirmed — root cause undetermined. The original negative result (hardware-measured
adverse result: DD arm worse than baseline) is preserved unaltered in REP7_ANALYSIS.json.

## Addendum (ACT-10 paired analysis, deterministic seed 20260213) — reports/REP7_PAIRED.json, analysis/rep7_paired.py

**PUB structure (measured, HARDWARE_MEASURED):** pub_index = init_codeword_idx + 8*round_idx
(8 prepared 7-bit bitstrings x 5 round depths R in {1,3,5,7,9}); the modal data bitstring is
identical across arms for every one of the 40 pub indices, so the arms are genuinely paired by
configuration. The chi2 ~ 19272 (df=39) between-PUB heterogeneity is therefore *structured*, not
noise: baseline mean P_L rises monotonically with round depth (R=1: 0.135, R=3: 0.241,
R=5: 0.333, R=7: 0.384, R=9: 0.393).

**Paired result:** mean per-PUB delta (dd - baseline) = +0.0640, paired t = 3.82 (df=39),
paired bootstrap 95% CI [+0.0340, +0.0982] (20000 resamples), sign-flip randomization two-sided
p = 0.00005 (27 positive / 13 negative). The adverse DD effect survives pairing — it is stronger,
not weaker, than the unpaired Welch result (p ~ 0.04). Conclusion unchanged: **REFUTED**.

**New sharpened observation:** the DD penalty is concentrated on the *cleanest* cells. The five
|0000000>-prepared pubs (indices 0, 8, 16, 24, 32) sit at P_L ~ 0.030-0.038 in baseline at every
round depth, but rise monotonically under DD to 0.129 / 0.279 / 0.347 / 0.406 / 0.432
(deltas +0.09 to +0.39). Pairs already noisy in baseline (~0.4-0.5) are essentially unchanged by DD
(deltas ~ 0). So DD does not uniformly add error; it specifically degrades the low-error
(prepared |0...0>) configurations, with the penalty growing with round depth.

**Register note:** every PUB exposes only syn_r0 (6 bits) + data (7 bits); multi-round PUBs
(R>1) therefore have their syndrome collapsed/overwritten into a single 6-bit register. The
majority-parity P_L used here is computed from the data register only and is a provisional
logical-error estimator, not a detector-graph decode (no frozen graph is bound to these job IDs;
graph decode of these jobs remains EXPLORATORY). This is now recorded as hypothesis 9 below.

| 9 | Multi-round syndrome overwrite into syn_r0 makes P_L a provisional estimator; true detector-graph decode could shift both arms | every PUB has only syn_r0(6b)+data(7b); R in {1..9} by pub structure | P_L still a real hardware-measured data-register parity statistic | frozen DEM/detector graph bound to these 4 job IDs; per-round registers | bind graph digest to submission receipts (ACT-13); re-decode with pymatching when graph recovered | OPEN (estimator caveat, EXPLORATORY if graph reconstructed) |
| 10 | DD penalty concentrated on prepared |0...0> codeword cells, growing with round depth (asymmetric degradation) | |0...0> pubs: baseline ~0.035 flat vs dd 0.129->0.432 monotone in R; noisy pubs unchanged | per-qubit idle/pulse schedules per codeword mapping; per-edge fidelities | REP8: per-codeword stratified arms, interleaved, with pre/post ECHO bracketing | OPEN (new, sharpened by paired analysis) |
