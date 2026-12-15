# OSIRIS-QEC-REP7 — Evidence Report (2026-12-15, Node Beta / WSL2)

Qualified interpreter: `/home/osiris/.venvs/osiris/bin/python` (qiskit-ibm-runtime 0.52.1, pymatching 2.4.0, numpy 2.5.5). No jobs resubmitted; retrieval read-only.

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

## ACT-06 — Decode — PARTIAL / BLOCKED elements
Decoder available offline: pymatching 2.4.0 (Blossom-family). The frozen uniform-prior Blossom decode over both arms was not re-run in this session (requires the frozen detector graph + chain priors from the preregistration bundle); SoftDrift post-execution calibration would be EXPLORATORY only. No logical error probabilities claimed here. **Classification: BLOCKED pending frozen-graph inputs; no fabricated numbers.**

## ACT-07/08 — campaign infrastructure / preregistration
Not started this session (no new QPU submission permitted until gates pass). `hardware/retrieve_rep7_jobs.py` provides idempotent read-only retrieval (no resubmission).

## Regression failures
The two osiris-qec regression failures referenced previously were not reproduced here; the horus-side packaging failures (blackbox/adversarial) were fixed by `pip install --no-deps -e .` on merged main and now pass; remaining horus failure is the environmental S3 Windows-bridge test (lane 3).
