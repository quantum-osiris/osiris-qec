# Lesson 01 — Preserving adverse results
REP7 is a hardware-measured adverse result: DD measured worse than baseline (P_L 0.361 vs 0.297,
cluster CIs [0.327,0.396] vs [0.248,0.346]). P_L is a majority-parity error estimator, not a
graph-decoded rate — full graph decoding was blocked on these job IDs, and root cause is
undetermined.
Rules: report adverse results unaltered; never redefine endpoints post hoc; label every number with
its classification (HARDWARE_MEASURED etc.); a suppression claim requires the CI to exclude 1 in the
claimed direction — here it excludes 1 in the OPPOSITE direction, so the claim is REFUTED.
