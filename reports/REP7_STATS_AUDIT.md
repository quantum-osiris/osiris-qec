# REP7 closeout — independent statistical audit (ACT-A2/A3/A4)

Date: 2026-12-15, Node Beta / WSL2. Interpreter: `/home/osiris/.venvs/osiris/bin/python`
(Python 3.14.4, scipy 1.18.1, pytest 9.2.0). osiris-qec HEAD at run time:
`99afa6ed1c5becbefcddf5eee6f36567627483ea` (working tree dirty only by closeout edits; see `git status`).

**Canonical terminology**: P_L is a **majority-parity error estimator**; the REP7 outcome is a
**hardware-measured adverse result**; **full graph decoding blocked** on the four recovered job IDs;
**root cause undetermined**. The original negative result is preserved unaltered:
`reports/REP7_ANALYSIS.json` and `reports/REP7_STATS.json` are byte-identical to the sealed run
(`git diff` empty for both).

## Reproducible inputs (exact files + SHA-256)

| input | path | sha256 (prefix) |
|---|---|---|
| baseline_data decoded | `~/.osiris/evidence/qec-rep7/raw/baseline_data__dcgoehdq9bcs73a9k6pg__decoded.json` | see `REP7_STATS_AUDIT.json` |
| dd_data decoded | `~/.osiris/evidence/qec-rep7/raw/dd_data__dcgoejoo52fc7384b660__decoded.json` | see `REP7_STATS_AUDIT.json` |
| baseline_echo decoded | `~/.osiris/evidence/qec-rep7/raw/baseline_echo__dcgoeh2sm80s73dsho3g__decoded.json` | see `REP7_STATS_AUDIT.json` |
| dd_echo decoded | `~/.osiris/evidence/qec-rep7/raw/dd_echo__dcgoejtq9bcs73a9k6tg__decoded.json` | see `REP7_STATS_AUDIT.json` |
| retrospective receipts | `~/.osiris/evidence/qec-rep7/receipts.jsonl` | see `REP7_STATS_AUDIT.json` |

Full SHA-256 of every input is recorded in `reports/REP7_STATS_AUDIT.json` (`inputs`).
Raw provider pickles are sealed 0600 under `~/.osiris/evidence/qec-rep7/raw/`; their SHA-256
match the retrospective recovery receipts (re-verified by `analysis/rep7_verify.py`, overall PASS,
`reports/REP7_VERIFY.json` regenerated 2026-12-15 with canonical terminology labels; all numeric
checks bit-exact PASS).

Reproduce:

```bash
cd /home/osiris/src/quantum-osiris/osiris-qec
/home/osiris/.venvs/osiris/bin/python analysis/rep7_stats_audit.py   # writes reports/REP7_STATS_AUDIT.json
/home/osiris/.venvs/osiris/bin/python analysis/rep7_verify.py        # writes reports/REP7_VERIFY.json
```

## Exact statistical methods (as audited)

- **Estimator**: per pub, parities of the 7-bit terminal `data` register per shot; inferred logical
  = majority parity (uniform prior); P_L(pub) = fraction of shots whose parity differs from it.
  Pooled P_L = total errors / total shots (40 pubs × 4096 shots per data arm).
- **Pooled uncertainty**: Wilson score 95% CI (z = 1.959964), independent reimplementation.
- **Grouped (cluster-robust) analysis**: cluster = pub; point = mean of the 40 per-pub rates;
  SE = stdev(pub rates)/sqrt(40). Original artifact used the normal 1.96 multiplier; the audit also
  reports the t(0.975, df=39) multiplier (baseline [0.2465, 0.3480], dd [0.3258, 0.3967]) — conclusions
  unchanged.
- **Heterogeneity test**: chi-square homogeneity across pubs per arm (own computation, cross-checked
  with `scipy.stats.chisquare`): chi2 ≈ 19272, df = 39, p ≈ 0 (scipy cross-check agrees).
- **Arm comparison**: Welch t on pub-level rates, own computation t = 2.0910, df = 69.68, cross-checked
  with `scipy.stats.ttest_ind(equal_var=False)` (t = 2.0910, two-sided p = 0.0402). Effect size:
  absolute +6.39 pp, relative +21.5%, Cohen's h = 0.1363 (small, dd worse).
- **Suppression ratio**: baseline/dd pooled ratio = 0.823; percentile bootstrap 95% CI
  [0.8149, 0.8311], 2000 iterations, `random.Random(7)`, per-iteration binomial resampling
  (`binomialvariate`) — reproduces the original CI; CI excludes 1 in the direction OPPOSITE the
  suppression claim → claim REFUTED (hardware-measured adverse result).
- **ECHO sentinels**: rates only (60/1024 = 5.86%, 65/1024 = 6.35%, overlapping Wilson CIs);
  **no drift inference** between sentinels.

## PUB-level heterogeneity vs temporal confounding (A.3)

- **PUB-level heterogeneity** (within-arm): strong (chi2 p ≈ 0; pub-rate stdev 0.16 baseline /
  0.11 dd). Consequence: pooled binomial CIs understate uncertainty; the pub-clustered grouped
  analysis is the defensible one, and it agrees with the pooled analysis on direction. Both are
  reported; conclusion survival: REFUTED under pooled AND grouped analyses.
- **Temporal confounding** (between-arm): the arms ran in disjoint, sequential absolute-time windows
  (baseline_data 18:30:35–18:31:20 UTC; dd_data 18:31:22–18:32:07 UTC; 2 s gap), NOT interleaved, so
  **arm is perfectly aliased with execution window** — an absolute-time/calibration confound cannot
  be excluded from these data alone. Within each arm, per-pub rate vs pub index (time proxy) has nearly
  identical slopes (+0.00869 vs +0.00862 per pub), and the common-slope-detrended level difference is
  still +6.40 pp, so the within-window trend does not explain the arm difference; ECHO sentinels
  ran pre-data only (no bracketing), so there is no post-data readout check. Net: heterogeneity is a
  within-arm variance phenomenon (handled by clustered CIs); confounding is an arm × time-window
  aliasing limitation (not resolvable without interleaving — designed into REP8).
- **Root cause: undetermined** (8 hypotheses OPEN/PARTIALLY EXCLUDED in `REP7_ROOT_CAUSE.md`).

## Audit verdict

`REP7_STATS_AUDIT.json` `overall_pass = true`: every audited quantity reproduces the preserved
original artifacts to < 1e-9 (pooled P_L, cluster CIs, Welch t, Cohen's h, chi2, bootstrap CI),
and the adverse direction is confirmed (DD arm worse; suppression-ratio CI entirely below 1).
Grouped statistical assumptions (pub-level clustering, Welch comparison, effect sizes, bootstrap
ratio) are sound; the only material caveat is the arm × time-window aliasing above, which the
original report already flags via hypothesis 4 (calibration drift) remaining OPEN.
