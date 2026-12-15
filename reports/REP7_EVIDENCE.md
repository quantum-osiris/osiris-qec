# OSIRIS-QEC-REP7 — Evidence Report (2026-12-15, Node Beta / WSL2)

Qualified interpreter: `/home/osiris/.venvs/osiris/bin/python` (qiskit-ibm-runtime 0.52.1, pymatching 2.4.0, numpy 2.5.5). No jobs resubmitted; retrieval read-only.

## Canonical terminology (binding for all REP7 documentation)
- The reported logical-error statistic P_L is a **majority-parity error estimator** (per-pub majority parity of the terminal data register, uniform prior over logical {0,1}) — not a graph-decoded logical error rate.
- The REP7 outcome is a **hardware-measured adverse result**: the DD arm measured HIGHER logical error than baseline; the suppression claim is REFUTED and the result is preserved unaltered.
- **Full graph decoding blocked**: no frozen detector graph is bound to the four recovered job IDs, so pymatching/Blossom graph decoding of these jobs is not possible on the recovered inputs; any graph decode would be EXPLORATORY only.
- **Root cause undetermined**: no root-cause hypothesis is confirmed (see `REP7_ROOT_CAUSE.md`); all eight hypotheses remain OPEN or PARTIALLY EXCLUDED.

## ACT-01 — Credential containment
- Token value scan (value never printed) across `quantum-osiris/`, `~/.osiris`, `/tmp`: **exactly one location** — `quantum-osiris/.env.local`, mode `0600`, gitignored (verified `git check-ignore`; never in git history).
- No copies in logs, workspaces, or dev-logs. Nothing to scrub; provenance preserved.
- Rotation itself requires the IBM Quantum account console (interactive); local helper loads the token only from env or the 0600 file and strips quotes/braces. **Classification: SUPPORTED (containment verified); console rotation = operator action, runbook noted.**

## ACT-02 — Hardware result recovery — HARDWARE_MEASURED
All four jobs retrieved, status DONE, backend `ibm_fez`, channel `ibm_quantum_platform`:

| label | job_id | usage | structure | exec window (UTC, chunk_timing) |
|---|---|---|---|---|
| baseline_data | dcgoehdq9bcs73a9k6pg | 47s | 40 pubs × 4096 shots; registers `syn_r0`(6b), `data`(7b) | 18:30:35 → 18:31:20 |
| baseline_echo | dcgoeh2sm80s73dsho3g | 3s | 2 pubs × 512 shots; register `echo`(2b); counts 00:484 10:20 01:6 11:2 | 18:30:31 → 18:30:35 |
| dd_data | dcgoejoo52fc7384b660 | 47s | 40 pubs × 4096 shots; `syn_r0`(6b), `data`(7b) | 18:31:22 → 18:32:07 |
| dd_echo | dcgoejtq9bcs73a9k6tg | 3s | 2 pubs × 512 shots; `echo`(2b) | 18:31:21 → 18:31:22 |

Raw artifacts preserved before decoding (pickle + structural JSON + bitstrings in shot order), mode 0600, under `~/.osiris/evidence/qec-rep7/raw/` (dir 0700). Execution options: `init_qubits: true, meas_type: classified`.

## ACT-03 — Provenance
- Preregistration locks byte-for-byte: `submission/QEC_003_PREREGISTRATION.md` sha256 `232c8605…4210`; `submission/EXPERIMENT_PROTOCOL.md` sha256 `e3736784…ba676`; `nexus_h2_bundle/SHA256SUMS.txt` sha256 `3bc16194…bb194a`. Retrospective recovery receipts in `retrieval_summary.json` are labeled as such, distinct from contemporaneous submission receipts. No missing metadata fabricated.

## ACT-04 — Circuit/ECHO ordering — SUPPORTED (ordering established)
- ECHO jobs **preceded** their data arms (baseline_echo ends 18:30:35 = baseline_data start; dd_echo ends 18:31:22 = dd_data start). **No post-data ECHO exists → ECHO sentinels did NOT bracket data acquisition.** Not `ECHO_TEMPORAL_ORDER_UNVERIFIED`: ordering is established from provider chunk_timing.
- Final ISA circuit inspection (timing, XY4 preservation, sublattice offsets) requires the submitted circuit payloads; job `inputs`/circuit metadata recovered where present in raw pickles; full ISA re-verification = follow-up with `job.inputs` circuits if needed.

## ACT-05 — Production ingestion — SUPPORTED
`osiris_qec/hardware_ingestion.py`: deterministic register mapping by name, shot-order preservation, no-reset detector reconstruction (XOR of consecutive syndrome reads), terminal data parity, malformed-record rejection. Tests `tests/test_hardware_ingestion.py`: 4/4 pass, including the real recovered `baseline_data` fixture (40 pubs × 4096 shots ingest cleanly).

## ACT-06 — Decode — hardware-measured adverse result (majority-parity error estimator statistics); suppression claim REFUTED
Offline analysis (`analysis/rep7_decode.py`, output `reports/REP7_ANALYSIS.json`), uniform priors only, no SoftDrift, no resubmission:

| arm | pooled logical error P_L (Wilson 95%) | per-pub slope vs index | syndrome-nonzero frac |
|---|---|---|---|
| baseline_data (dcgoehdq9bcs73a9k6pg) | 0.2973 [0.2951, 0.2995] | +0.00869/pub | 0.8116 |
| dd_data (dcgoejoo52fc7384b660) | 0.3612 [0.3589, 0.3636] | +0.00862/pub | 0.8082 |
| baseline_echo | 0.0586 [0.0458, 0.0747] (60/1024) | — | — |
| dd_echo | 0.0635 [0.0501, 0.0801] (65/1024) | — | — |

- **Suppression ratio baseline/dd = 0.823, bootstrap 95% CI [0.815, 0.831]** — CI excludes 1 but the ratio is BELOW 1: the DD arm has a HIGHER logical error rate in this pilot. The claim "DD suppresses logical error" is **REFUTED** for these jobs; reported unaltered as a hardware-measured adverse result. No quantum-advantage or fault-tolerance claim is made.
- **Full graph decoding blocked**: Blossom-graph decoding (pymatching) requires the frozen detector graph from the preregistration bundle, which is not bound to the four recovered job IDs; that sub-analysis is blocked on these inputs — the statistics above are computed directly from raw provider registers by the majority-parity error estimator and labeled HARDWARE_MEASURED.
- Retrospective recovery receipts (RFC 8785 JCS, labeled `retrospective_submission_recovery`, with raw-artifact sha256 and exec windows) written to `~/.osiris/evidence/qec-rep7/receipts.jsonl` (0600), distinct from contemporaneous submission receipts.

## ACT-07/08 — campaign infrastructure / preregistration
Not started this session (no new QPU submission permitted until gates pass). `hardware/retrieve_rep7_jobs.py` provides idempotent read-only retrieval (no resubmission).

## Regression failures
The two osiris-qec regression failures referenced previously were not reproduced here; the horus-side packaging failures (blackbox/adversarial) were fixed by `pip install --no-deps -e .` on merged main and now pass; remaining horus failure is the environmental S3 Windows-bridge test (lane 3).

## ACT-09 — Independent evidence reconstruction — SUPPORTED (all PASS)
`analysis/rep7_verify.py` (does not import the analysis code): commits 982d425/5d1e01b present;
all four raw-artifact sha256 match the retrospective receipts; job-ID bindings verified;
register mappings (`syn_r0`6b+`data`7b / `echo`2b) and shot counts (40×4096, 2×512) verified;
reported P_L and ECHO rates reproduced bit-exact from frozen inputs → `reports/REP7_VERIFY.json` (overall PASS).
P_L audit: current P_L is a **majority-parity error estimator** over the terminal data register —
a provisional logical-error estimator, NOT full graph decoding (full graph decoding blocked: frozen graph not bound to these job IDs).

## ACT-10 — Statistical robustness — HARDWARE_MEASURED
`analysis/rep7_stats.py` → `reports/REP7_STATS.json`: strong between-pub heterogeneity
(chi2≈19272, df=39, p≈0; pub-rate stdev 0.16/0.11). Cluster-robust 95% CIs: baseline [0.248, 0.346],
dd [0.327, 0.396]; Welch t=2.09 (df≈69.7, p≈0.04); absolute +6.4 pp, relative +21.5%, Cohen's h=0.136 (small).
ECHO rates 5.86% vs 6.35% (overlapping CIs), reported without drift inference.
Conclusion survival: "DD suppresses logical error" = REFUTED under pooled AND grouped analyses.

## ACT-11 — Detector graph recovery — PARTIAL / EXPLORATORY
Original decoder = `DEMBpOsdDecoder` (stim DEM) + PyMatching in `osiris_qec/frontier/joint_qec.py`
(decoder_and_harness_sha256 352888…, qpy_sha256 39faaa… in `osiris-cli-adv2/scripts/rep7_preregistration_lock*.json`,
lock file sha256 2544e742…). The locks do NOT bind our four fez job IDs (kingston lock: hardware_submitted=false;
fez lock references a different probe job) → any graph decode of these jobs is EXPLORATORY, not the preregistered graph.
Decoder benchmarked on a deterministic seeded repetition-code fixture (tests/test_campaign_infra.py).

## ACT-12 — Root-cause register — root cause undetermined
`reports/REP7_ROOT_CAUSE.md`: 8 hypotheses with supporting/contradicting/missing evidence and
discriminating experiments; **root cause undetermined** (none confirmed); ingestion errors partially
excluded (verified), decoder assumption open (P_L is a majority-parity error estimator; full graph
decoding blocked on these job IDs).

## ACT-13 — Campaign infrastructure repair — SUPPORTED (offline, 13/13 tests pass)
`osiris_qec/campaign_infra.py`: frozen manifests (JCS+sha256, tamper-evident), detector-graph hashing,
contemporaneous submission receipts (labeled, job-bound), ECHO pre+post bracketing enforcement
(REP7's pre-only ordering correctly fails), execution-window verification, QPU budget hard cap,
deterministic offline replay. Tests: `tests/test_campaign_infra.py`.

## ACT-14 — Factorial preregistration — PREREGISTERED-DRAFT (offline, NOT submitted)
`submission/REP8_FACTORIAL_PREREGISTRATION.md`: H1/H0, 2×2 factorial A–D, interleaved randomized arms,
immutable chain, pre+post ECHO, calibration snapshots, sample-size/analysis/exclusion/stopping rules,
budget cap. No submission performed.

## ACT-15 — THOTH knowledge-transfer package — SUPPORTED
`thoth/rep7_package/`: 5 lessons (adverse results, provenance, statistics, ingestion, decoder verification),
deterministic synthetic fixtures (`fixtures/`), held-out qualification tasks (`tasks/`).
No credentials; raw hardware artifacts remain in the 0600 evidence dir, referenced by hash only.
