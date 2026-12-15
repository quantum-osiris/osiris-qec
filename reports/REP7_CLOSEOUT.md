# REP7 CLOSEOUT — final evidence report, production integration, HORUS-QE-01 transfer, handoff

Date: 2026-12-15, Node Beta (WSL2). No QPU submissions were made. No new paid services or model
purchases. No push/merge/destructive operations — all changes are uncommitted working-tree
diffs for operator review (propose-only).

## 0. Repositories, revisions, PR status

| repo (remote) | local checkout | branch | HEAD | open PRs |
|---|---|---|---|---|
| `quantum-osiris/osiris-qec` | `src/quantum-osiris/osiris-qec` | (detached at) | `99afa6ed1c5becbefcddf5eee6f36567627483ea` | **none open**; PR #1 (`fix/wp-rec-04-verification-bluequbit-dep`) MERGED 2026-12-10T20:02:54Z |
| `quantum-osiris/horus` | `src/quantum-osiris/horus` | `fix/s1-timeout-and-jcs-parity` | `d0345eece66cbfb0af8412d984c1cd663368d6f4` | **PR #12 OPEN** `fix/s1-timeout-and-jcs-parity -> main`, +172/−6, created 2026-12-15T19:04:59Z, **no review decision recorded**; touches only `src/horus/engine/{bridge_receipts,edits,loop}.py` + engine tests — no overlap with the THOTH additions below |

Toolchain: Python 3.14.4 (`/home/osiris/.venvs/osiris/bin/python`), pytest 9.2.0, scipy 1.18.1,
qiskit-ibm-runtime 0.52.1, pymatching 2.4.0, numpy 2.5.5; Ollama 0.40.21 @ 127.0.0.1:11434
(model `agy-qwen3-8b-16k:16k`, digest `8276102ed86a55bd88532c550588f163ca47b67a0c5f1e66c5a0d762a30265e`).

## A. Scientific integrity

### A.1 Terminology (corrected throughout REP7 documentation)
Canonical terms now used verbatim in `reports/REP7_EVIDENCE.md`, `reports/REP7_ROOT_CAUSE.md`,
`analysis/rep7_{decode,stats,verify}.py`, `submission/REP8_FACTORIAL_PREREGISTRATION.md`,
`thoth/rep7_package/**` (82 occurrences; zero remaining "majority vote / suppression confirmed /
decoding succeeded / root cause identified" phrasings in REP7 docs):
- **majority-parity error estimator** — the P_L statistic (per-pub majority parity of the
  terminal `data` register, uniform prior), not a graph-decoded logical error rate.
- **hardware-measured adverse result** — DD arm measured HIGHER logical error; suppression claim
  REFUTED; preserved unaltered.
- **full graph decoding blocked** — no frozen detector graph bound to the four fez job IDs.
- **root cause undetermined** — all 8 hypotheses OPEN / PARTIALLY EXCLUDED.

### A.2 Independent audit of grouped statistical assumptions
`analysis/rep7_stats_audit.py` (does NOT import `rep7_stats`/`rep7_decode`; recomputes from the
frozen raw decoded inputs, cross-checked against scipy) → `reports/REP7_STATS_AUDIT.json`
(`overall_pass = true`). Reproduced the preserved originals to <1e-9: pooled P_L
baseline 0.297260 [Wilson 0.2951–0.2995], dd 0.361249 [0.3589–0.3636]; pub-clustered 95% CIs
baseline [0.2481, 0.3465] (t(df=39) variant [0.2465, 0.3480]), dd [0.3269, 0.3955]; chi2 homogeneity
≈19272 (df 39, p≈0, scipy cross-check agrees); Welch t = 2.0910 (df 69.68, two-sided p = 0.0402,
scipy cross-check agrees); +6.39 pp (+21.5%), Cohen's h = 0.1363; suppression-ratio bootstrap 95%
CI [0.8149, 0.8311] (seed 7, 2000 iters) — entirely below 1 → REFUTED. ECHO 5.86% vs 6.35%,
overlapping CIs, no drift inference.

### A.3 PUB-level heterogeneity vs temporal confounding (now distinguished explicitly)
- Heterogeneity = within-arm pub-rate variance (chi2 p≈0; stdev 0.16/0.11) → pooled binomial CIs
  understate uncertainty; pub-clustered analysis is the defensible one and agrees on direction.
- Temporal confounding = arm perfectly aliased with absolute execution window (baseline_data
  18:30:35–18:31:20 UTC, dd_data 18:31:22–18:32:07 UTC, 2 s gap, NOT interleaved; ECHO pre-only, no
  bracketing). Within-arm slopes vs pub index are nearly identical (+0.00869 vs +0.00862) and the
  common-slope-detrended level difference is still +6.40 pp, so the within-window trend does not
  explain the arm difference — but an absolute-time/calibration confound cannot be excluded from
  these data (root cause undetermined; REP8 interleaves arms to break the aliasing).

### A.4 Exact methods and reproducible inputs
Documented in `reports/REP7_STATS_AUDIT.md`: Wilson score CI (z=1.959964); cluster = pub, SE =
stdev/√40, normal 1.96 and t(0.975,39) multipliers; chi-square homogeneity (own + `scipy.stats.chisquare`);
Welch t (own + `scipy.stats.ttest_ind(equal_var=False)`); Cohen's h; percentile bootstrap ratio
(seed 7, 2000 iters, `random.Random(7).binomialvariate`). Inputs: the four
`~/.osiris/evidence/qec-rep7/raw/*__decoded.json` files + `receipts.jsonl`, full SHA-256 recorded in
`REP7_STATS_AUDIT.json`; raw pickles hash-verified against retrospective receipts by
`analysis/rep7_verify.py` (overall PASS, `reports/REP7_VERIFY.json` regenerated with canonical
terminology labels). Reproduce:
`cd osiris-qec && /home/osiris/.venvs/osiris/bin/python analysis/rep7_stats_audit.py && … analysis/rep7_verify.py`.

### A.5 Original negative result preserved
`reports/REP7_ANALYSIS.json` and `reports/REP7_STATS.json` are byte-identical to the sealed run
(`git status` shows neither as modified). The adverse result stands: DD worse than baseline on
these four jobs; no quantum-advantage/fault-tolerance claim; root cause undetermined.

## B. Production engineering

### B.1/B.2 campaign_infra integrated into the actual QPU submission pathway (non-bypassable)
- `osiris_qec/campaign_infra.py`: new `CalibrationSnapshot`, `CampaignSubmissionRequest`,
  `authorize_submission()` (fail-closed gate: frozen-manifest verification → detector-graph
  digest binding → calibration presence/backend/freshness → ECHO pre+post bracketing →
  QPU budget charge → contemporaneous PENDING receipt) and `record_submitted_job()`
  (post-submit receipt chained to the real job id).
- Wired into `osiris_cli/qnexus_client.execute_h2_qnexus(..., campaign=...)` (gate runs before
  `start_execute_job`; a manifest declaring `"campaign"` without a request is refused) and
  through `osiris_cli/qec_runner.execute_h2(..., campaign=...)`; and into
  `osiris_qec/bluequbit_provider.GovernedBlueQubitAdapter.execute(..., campaign=...)`
  (gate before `client.run`; `options={"campaign_required": True}` without a request is
  refused; `campaign_required` added to the allowed governed options).
- `tests/test_campaign_submission_gate.py` (13 tests, offline mock qnexus + mock BlueQubit
  client): happy paths submit and chain PENDING→job-id receipts; every bypass attempt
  (tampered manifest, unbound/mismatched detector graph, stale/wrong-backend calibration, REP7
  pre-only ECHO ordering, budget overrun, missing receipts path, campaign-manifest-without-gate)
  raises **before** the provider submit call (`execute_calls`/`run_calls` stay empty).

### B.3/B.4/B.5 Regression suites (exact counts, revisions, limitations)
- osiris-qec @ `99afa6e`: `python -m pytest -q -p no:cacheprovider` → **158 collected, 158 passed,
  0 failed, 0 skipped, 0 errors** (exit 0), includes the 13 new gate tests. `git diff --check` clean.
- horus @ `d0345ee` (branch `fix/s1-timeout-and-jcs-parity`): full suite with
  `OLLAMA_HOST=http://127.0.0.1:9` → **167 passed, 2 skipped, 0 failed** (exit 0), includes the
  4 new `tests/test_horus_qe_01.py` tests. `git diff --check` clean.
- Limitations: suites ran with Ollama mocked/unreachable per workspace rules (the single real
  Ollama run is the HORUS-QE-01 attempt below, loopback only, one resident model); the 2 horus
  skips are pre-existing environment-dependent skips (S3 Windows-bridge lane per prior reports);
  no QPU/credentials were touched; gate tests use mocks, so provider SDK behavior under real
  network failure is out of scope.

### B.6 Outstanding PRs (resolved)
See table in §0: osiris-qec has no open PRs (PR #1 merged); horus has exactly one open PR —
#12 (engine timeout/JCS parity, +172/−6, no review decision yet, engine-only files).

## C. HORUS / THOTH knowledge transfer (existing interfaces only)

- The REP7 package (`thoth/rep7_package/`) now builds a self-contained THOTH manifest:
  `thoth/rep7_package/build_horus_manifest.py` → `horus_qe_01_manifest.json`
  (sha256 `17124993bd4936b56690f1d39940123373bf0d3b690ac28427e79784a9ed2749`, copy installed at
  `horus/src/horus/thoth/manifests/horus_qe_01.json`). Course `horus-qe-01`, examination
  `horus-qe-01-final` (pass_threshold 0.85, 7 held-out labs, 40 held-out tests), covering all
  required areas: hardware data ingestion, register mapping, detector graph validation,
  statistical robustness, experimental design, provenance recovery, identification of unsupported
  scientific claims. Synthetic/sanitized fixtures only (no raw hardware artifacts; no real fez job
  IDs in the manifest — asserted by test).
- Imported through the EXISTING THOTH interfaces (no new framework): `horus thoth create-course
  --manifest …`, `horus thoth compile-course horus-qe-01` → compiled_digest
  `d720f340d697060711d69a823d9eff057898655a07b4242c5c8c3613e08e779f`, 7 labs, anti-leakage
  `anti_leakage_ok=True` (held-out test names and reference solution absent from student bundles);
  `horus thoth catalog` lists it next to `python-foundations`.
- Held-out inaccessibility: exam prompts contain only instruction + starter; held-out tests run
  only in the isolated grader sandbox; compiler post-check enforces it (test asserts).
- **Real qualification attempt** (local Ollama, loopback): `horus thoth grade-exam
  horus-qe-01-final --subject ollama:agy-qwen3-8b-16k:16k --provider ollama --model
  agy-qwen3-8b-16k:16k --allow-gpu-contend --award-qualifications` → attempt
  `attempt_5455f9d8b96247`: **score 0.65 (26/40) < 0.85 → FAILED, capability_class=live_inference,
  is_fixture=false, 0 qualifications awarded** (CLI exit 1). Per-lab: ingest 6/6, regmap 1/5, graph
  4/5, stats 4/6, design 3/6, provenance 4/6, claims 4/6. **No credential was awarded to the failing
  model.** (A first run against `qwen3-8b-16k` was correctly refused by the single-slot GPU
  contention guard; the already-resident `agy-qwen3-8b-16k:16k` was used instead.)
- **Independent grading**: a second deterministic pass
  (`horus.thoth.grader.grade_examination` over the same model-authored code + inference receipts
  from the db) reproduces the CLI attempt per-lab exactly (`independent_regrade_matches=true`,
  26/40). Full run record: `reports/THOTH_HORUS_QE_01_RUN.json`; db `/tmp/horus_qe01/thoth.db`.
- horus tests `tests/test_horus_qe_01.py` (4 tests): manifest covers all 7 areas + canonical
  terminology + no raw job IDs; import/compile/anti-leakage; failing and fixture attempts earn
  NO credential (`ValueError: failed exam attempt` / `FixtureCredentialBlockedError`); a
  live-receipt passing attempt earns 7 `verified_credential` qualifications.

## D. Handoff

### Remaining technical debt
1. REP7 root cause undetermined — needs REP8 factorial (interleaved arms, pre+post ECHO,
   calibration snapshots, graph digest bound to receipts) before any resubmission; REP8 is a
   PREREGISTERED-DRAFT only; the new campaign gate is the enforcement point.
2. Full graph decoding remains blocked on the four fez job IDs (no frozen DEM bound); do not run
   pymatching on them except as labeled EXPLORATORY.
3. horus PR #12 (engine timeout/JCS parity) still OPEN with no review decision — operator to
   review/merge; unrelated to THOTH.
4. HORUS-QE-01: the local 8B model failed (0.65); re-attempts need a stronger local model or
   curriculum support; the exam is deliberately held-out and was not leaked.
5. `submission/run_nexus_qec002.py::submit_nexus_bundle` (QEC-002 bundle path) was NOT modified —
   it has its own operator-token gate; campaign-gate wiring there is a follow-up if REP8 uses it.
6. Re-grade driver labels authorship `unverified` unless the claimed class is passed explicitly;
   cosmetic, noted for the next THOTH iteration.
7. `docs/QPU_RESEARCH_ROADMAP.md` / manuscript (`docs/HERON_R2_CAMPAIGNS_AB_MANUSCRIPT.md`) describe
   the separate Kingston Campaign B with different terminology ("frozen space-time majority
   vote") — intentionally untouched here; reconcile in a follow-up if Campaign B is published.

### Proposed release and merge sequence (operator executes; nothing pushed/merged by this agent)
1. osiris-qec @ `99afa6e` + this diff: operator reviews `git diff`, commits on a branch
   (e.g. `closeout/rep7-horus-qe-01`), runs `pytest -q` (expect 158 passed), opens PR to `main`.
2. horus @ `d0345ee` (branch `fix/s1-timeout-and-jcs-parity`) + new files
   `src/horus/thoth/manifests/horus_qe_01.json`, `tests/test_horus_qe_01.py`: operator reviews,
   runs full suite (expect 167 passed, 2 skipped), merges PR #12 first (engine-only), then adds
   the THOTH files on a separate branch/PR to avoid mixing with #12.
3. Release order: merge osiris-qec closeout → merge horus THOTH import → only then authorize any
   REP8 submission through the new gate (operator action; requires fresh calibration, budget,
   ECHO bracketing plan, bound detector graph).
4. THOTH: re-run `horus thoth grade-exam horus-qe-01-final` with a stronger local model when
   available; credentials issue automatically only on a passing live_inference attempt.

### Files changed (all uncommitted, propose-only)
- osiris-qec: `osiris_qec/campaign_infra.py`, `osiris_cli/qnexus_client.py`, `osiris_cli/qec_runner.py`,
  `osiris_qec/bluequbit_provider.py`, `tests/test_campaign_submission_gate.py` (new),
  `analysis/rep7_verify.py`, `analysis/rep7_decode.py`, `analysis/rep7_stats.py`,
  `analysis/rep7_stats_audit.py` (new), `reports/REP7_EVIDENCE.md`, `reports/REP7_ROOT_CAUSE.md`,
  `reports/REP7_VERIFY.json` (regenerated, PASS), `reports/REP7_STATS_AUDIT.{md,json}` (new),
  `reports/THOTH_HORUS_QE_01_RUN.json` (new), `submission/REP8_FACTORIAL_PREREGISTRATION.md`,
  `thoth/rep7_package/README.md`, `lessons/01_adverse_results.md`, `lessons/05_decoder_verification.md`,
  `thoth/rep7_package/build_horus_manifest.py` + `horus_qe_01_manifest.json` (new).
  Untouched/preserved: `reports/REP7_ANALYSIS.json`, `reports/REP7_STATS.json`, all frozen
  manifests/locks/SHA256SUMS.
- horus: `src/horus/thoth/manifests/horus_qe_01.json` (new), `tests/test_horus_qe_01.py` (new).

Execution class: none (no EDGE_MOBILE / SIMULATOR / HARDWARE_EMULATOR / PHYSICAL_QPU run; the
single Ollama call was a local loopback THOTH qualification attempt, not a QPU job).

REP7 expansion is stopped. Remaining engineering capacity redirects to HORUS per the directive.
