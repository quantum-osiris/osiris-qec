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
