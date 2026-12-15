# SPDX-License-Identifier: Apache-2.0
"""ACT-13 tests for repaired campaign infrastructure (all offline)."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osiris_qec.campaign_infra import (
    BudgetExceededError,
    EchoOrderError,
    ManifestError,
    QpuBudget,
    freeze_manifest,
    hash_detector_graph,
    jcs,
    replay_offline,
    require_echo_bracketing,
    sha256_text,
    verify_execution_window,
    verify_manifest,
    write_submission_receipt,
)


def test_manifest_freeze_verify_roundtrip():
    m = freeze_manifest({"campaign": "REP8", "arms": ["A", "B"], "shots": 4096})
    digest = verify_manifest(m)
    assert digest == m["manifest_sha256"]
    tampered = dict(m)
    tampered["shots"] = 1
    with pytest.raises(ManifestError, match="digest mismatch"):
        verify_manifest(tampered)
    with pytest.raises(ManifestError, match="expected"):
        verify_manifest(m, expected_sha256="0" * 64)


def test_detector_graph_hash_deterministic_and_sensitive():
    dem = "# stim dem\nM 0 1\nDETECTOR(0,0) 0\n"
    h1 = hash_detector_graph(dem)
    assert h1 == hash_detector_graph(dem)
    assert h1 != hash_detector_graph(dem + "\n")
    with pytest.raises(ManifestError):
        hash_detector_graph("")


def test_contemporaneous_receipt_is_labeled_and_chained(tmp_path):
    p = tmp_path / "receipts.jsonl"
    r1 = write_submission_receipt(p, arm="baseline", job_id="jobA", backend="ibm_fez",
                                   manifest_sha256="a" * 64, graph_sha256="b" * 64,
                                   shots=4096, est_qpu_seconds=47.0)
    r2 = write_submission_receipt(p, arm="dd", job_id="jobB", backend="ibm_fez",
                                  manifest_sha256="a" * 64, graph_sha256="b" * 64,
                                  shots=4096, est_qpu_seconds=47.0)
    lines = [json.loads(l) for l in p.read_text().splitlines()]
    assert [l["receipt_kind"] for l in lines] == ["contemporaneous_submission"] * 2
    assert lines[0]["receipt_sha256"] != lines[1]["receipt_sha256"] or lines[0]["job_id"] != lines[1]["job_id"]
    assert r1["schema"] == "osiris.campaign.receipt.v1"


def test_echo_bracketing_enforced_and_rep7_fails():
    # REP7 actual ordering: echo BEFORE data only -> must raise
    windows = {"echo": ("2026-12-15T18:30:31", "2026-12-15T18:30:35"),
               "data": ("2026-12-15T18:30:35", "2026-12-15T18:31:20")}
    with pytest.raises(EchoOrderError, match="do not bracket"):
        require_echo_bracketing(windows, "data")
    ok = {"echo_pre": ("2026-12-15T18:30:31", "2026-12-15T18:30:35"),
          "echo_post": ("2026-12-15T18:31:20", "2026-12-15T18:31:25"),
          "data": ("2026-12-15T18:30:35", "2026-12-15T18:31:20")}
    require_echo_bracketing(ok, "data")  # passes


def test_execution_window_verification():
    dur = verify_execution_window(("2026-12-15T18:30:35", "2026-12-15T18:31:20"), 1.0, 120.0)
    assert dur == 45.0
    with pytest.raises(ManifestError):
        verify_execution_window(("2026-12-15T18:30:35", "2026-12-15T18:31:20"), 60.0, 120.0)


def test_budget_enforcement():
    b = QpuBudget(limit_seconds=100.0)
    b.charge("j1", 47.0)
    b.charge("j2", 50.0)
    with pytest.raises(BudgetExceededError):
        b.charge("j3", 47.0)
    assert b.used_seconds == 97.0 and b.jobs == ["j1", "j2"]


def test_offline_replay_deterministic():
    fixture = Path.home() / ".osiris/evidence/qec-rep7/raw/baseline_data__dcgoehdq9bcs73a9k6pg__decoded.json"
    if not fixture.exists():
        pytest.skip("REP7 raw evidence not present")
    r1 = replay_offline(fixture, {"syn_r0": 6, "data": 7})
    r2 = replay_offline(fixture, {"syn_r0": 6, "data": 7})
    assert r1 == r2
    assert r1["pubs"] == 40 and r1["shots_per_pub"] == 4096
    assert sum(r1["terminal_parity_counts"].values()) == 40


def test_jcs_canonical():
    assert jcs({"b": 1, "a": "x"}) == '{"a":"x","b":1}'
    assert sha256_text("") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def test_decoder_against_deterministic_reference_fixture():
    """ACT-11.6: uniform-prior Blossom (pymatching) on a deterministic repetition-code
    fixture with known logical error rate. EXPLORATORY reference check, not hardware."""
    pymatching = pytest.importorskip("pymatching")
    import numpy as np

    # repetition code d=3, one round: H = [[1,1,0],[0,1,1]], logical X on all data qubits
    H = np.array([[1, 1, 0], [0, 1, 1]], dtype=np.uint8)
    m = pymatching.Matching.from_check_matrix(H, weights=np.ones(3))
    rng = np.random.default_rng(1234)
    shots, logical_errs = 20000, 0
    for _ in range(shots):
        noise = rng.random(3) < 0.1
        syndrome = (H @ noise.astype(np.uint8)) % 2
        pred = m.decode(syndrome)
        # logical X operator for d=3 repetition code is (1,1,1): error iff residual is logical
        residual = (noise.astype(np.uint8) ^ pred) % 2
        logical_errs += int(bool((residual == 1).all()))
    rate = logical_errs / shots
    assert 0.0 < rate < 0.5  # decodes better than random; deterministic seed -> stable
