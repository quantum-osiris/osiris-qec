# REP8 factorial preregistration (ACT-08/ACT-14) — OFFLINE DELIVERABLE, NOT SUBMITTED

Status: **PREREGISTERED-DRAFT (offline)**. No QPU submission authorized or performed.
Frozen inputs required before any submission: decoder (uniform Blossom, pymatching 2.4.0),
SoftDrift variant (exploratory-only label), detector graph digest, calibration snapshot,
chain selection, budget.

## Hypotheses
- H1 (primary): DD (staggered XY4) reduces logical error probability vs baseline at fixed code distance, when timing/mapping/calibration/measurement are controlled.
- H0: no difference (or DD worse) once controls are equalized.

## Design
Factorial 2×2: {baseline, staggered XY4} × {uniform Blossom, SoftDrift Blossom} (A/B/C/D per ACT-08).
- Independent variable: DD sequence placement (present/absent, identical total duration via identity padding).
- Dependent variable: logical error probability P_L from frozen graph decode (REP7's P_L was only a majority-parity error estimator; full graph decoding was blocked on the REP7 job IDs).
- Controls: same 13Q chain (immutable selection, digest-bound), interleaved randomized arm order,
  pre AND post ECHO sentinels bracketing each data block, calibration snapshot per block,
  fixed shot count per pub, per-pub logical-state labels recorded.
- Sample size: pubs × shots chosen so 95% CI half-width ≤ 0.5 pp on P_L ≈ 0.30 (≈ 15k shots/arm minimum; final number set at freeze).
- Analysis plan: per-pub binomial rates, cluster-robust (pub-level) CIs, Welch t + Cohen's h,
  chi-square homogeneity, bootstrap ratio; no post-hoc redefinition of endpoints.
- Exclusion criteria: jobs failing execution-time verification, ECHO bracket violation, calibration
  snapshot missing, ingestion validation failure (malformed records rejected, never patched).
- Resource budget: explicit QPU-seconds cap enforced by `campaign_infra.QpuBudget` (hard fail).
- Stopping criteria: budget exhausted, ≥2 consecutive calibration-drift alerts, or hardware error.
- Artifacts: contemporaneous submission receipts (JCS, job-bound), raw pickles preserved before
  decode, retrospective recovery receipts labeled separately, REP7_VERIFY-style reproduction.

## Non-goals
No claim of quantum advantage/fault tolerance from REP7. REP7 is a hardware-measured adverse
result (DD arm worse than baseline; suppression claim REFUTED), preserved unaltered, with full
graph decoding blocked on the recovered job IDs and root cause undetermined. REP7 Job 1 is NOT
redefined as confirmatory evidence.
