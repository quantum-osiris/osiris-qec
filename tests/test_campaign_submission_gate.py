# SPDX-License-Identifier: Apache-2.0
"""CLOSEOUT ACT-B: integration tests proving campaign_infra's submission gate is wired
into the actual QPU submission pathways (Quantinuum Nexus via osiris_cli.qnexus_client
and BlueQubit via osiris_qec.bluequbit_provider) and CANNOT be bypassed.

All backends are offline mocks; no network, no QPU, no credentials. Each bypass attempt
must raise BEFORE the provider's submit call (execute_calls / run_calls stay empty).
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

import pytest
from pytket import Circuit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hardware.quantinuum_h2 import local_h2_compile
from osiris_cli.qec_runner import load_manifest
from osiris_cli.qnexus_client import ManifestError as QNexusManifestError
from osiris_cli.qnexus_client import execute_h2_qnexus
from osiris_qec.bluequbit_provider import (
    BlueQubitGovernanceError,
    GovernedBlueQubitAdapter,
)
from osiris_qec.campaign_infra import (
    BudgetExceededError,
    CalibrationError,
    CalibrationSnapshot,
    CampaignSubmissionRequest,
    EchoOrderError,
    ManifestError,
    QpuBudget,
    authorize_submission,
    freeze_manifest,
    hash_detector_graph,
)
from wen_plaquette_pass import WenPlaquetteFeedForwardPass

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_V1_1 = str(ROOT / "hardware" / "experiment_manifest_v1_1_0.json")

DEM = "# stim dem v1\nM 0 1\nDETECTOR(0,0) 0 1\n"


# ---------------------------------------------------------------------------
# Offline mock backends
# ---------------------------------------------------------------------------


class _MockJobRef:
    def __init__(self, id: str, status: str = "COMPLETED"):
        self.id = id
        self.status = status


class _MockCircuitRef:
    def __init__(self, id: str, circuit: Circuit):
        self.id = id
        self._circuit = circuit

    def download_circuit(self) -> Circuit:
        return self._circuit.copy()


class MockQNexusModule:
    """Offline recording mock of the qnexus SDK surface used by execute_h2_qnexus."""

    def __init__(self) -> None:
        self.login_calls = 0
        self.upload_calls = 0
        self.compile_calls: List[dict] = []
        self.execute_calls: List[dict] = []

        parent = self

        class _Projects:
            @staticmethod
            def get_or_create(name: str) -> dict:
                return {"name": name, "id": "proj-mock"}

        class _Circuits:
            @staticmethod
            def upload(name: str, circuit: Circuit, project: Any) -> _MockCircuitRef:
                parent.upload_calls += 1
                return _MockCircuitRef(id=f"cref-{parent.upload_calls}", circuit=circuit.copy())

        class _Jobs:
            @staticmethod
            def wait_for(job_ref: _MockJobRef) -> None:
                return None

            @staticmethod
            def results(job_ref: _MockJobRef) -> List[dict]:
                return [{"c5_end_bitstrings": ["0" * 16] * 16, "syndrome_trajectories": ["0000:0000"] * 16}]

        self.projects = _Projects()
        self.circuits = _Circuits()
        self.jobs = _Jobs()

    def login(self) -> None:
        self.login_calls += 1

    @staticmethod
    def QuantinuumConfig(*, device_name: str, no_opt: bool = True, **kwargs: Any) -> dict:
        return {"device_name": device_name, "no_opt": no_opt, **kwargs}

    def compile(self, *, programs, name, project, optimisation_level, backend_config) -> List[_MockCircuitRef]:
        self.compile_calls.append({"optimisation_level": optimisation_level, "backend_config": backend_config})
        return [_MockCircuitRef(id="cref-compiled", circuit=programs[0].download_circuit())]

    def start_execute_job(self, *, programs, n_shots, backend_config, name, project) -> _MockJobRef:
        self.execute_calls.append({"n_shots": n_shots, "name": name})
        return _MockJobRef(id=f"job-mock-{len(self.execute_calls)}")


class _MockBQClient:
    def __init__(self) -> None:
        self.run_calls: List[dict] = []

    def estimate(self, qc, device="cpu"):
        return SimpleNamespace(estimated_cost=1.0, estimated_runtime=5)

    def run(self, qc, **kwargs):
        self.run_calls.append(kwargs)
        return SimpleNamespace(
            job_id=f"bq-job-{len(self.run_calls)}",
            run_status="COMPLETED",
            get_counts=lambda: {"00": 32, "11": 32},
            expectation_value=None,
            cost=1.0,
            run_time_ms=10,
            has_statevector=False,
            error_message=None,
        )


# ---------------------------------------------------------------------------
# Fixtures / builders
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def frozen_isa_circuit() -> Circuit:
    b = WenPlaquetteFeedForwardPass(measurement_setting="X", target_device="H2-1")
    pre = Circuit()
    b.to_tket_pass().apply(pre)
    return local_h2_compile(pre, optimisation_level=2)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ok_echo_windows() -> dict:
    return {
        "echo_pre": ("2026-12-16T10:00:00", "2026-12-16T10:00:05"),
        "data": ("2026-12-16T10:00:05", "2026-12-16T10:00:50"),
        "echo_post": ("2026-12-16T10:00:50", "2026-12-16T10:00:55"),
    }


def _rep7_pre_only_echo_windows() -> dict:
    # REP7 actual ordering: ECHO BEFORE data only -> gate must reject
    return {
        "echo": ("2026-12-15T18:30:31", "2026-12-15T18:30:35"),
        "data": ("2026-12-15T18:30:35", "2026-12-15T18:31:20"),
    }


def make_campaign(tmp_path: Path, **kw) -> CampaignSubmissionRequest:
    dem = kw.pop("dem", DEM)
    graph_sha = kw.pop("graph_sha", None) or hash_detector_graph(dem)
    manifest = freeze_manifest(
        {
            "campaign": "REP8-GATE-TEST",
            "arm": "data",
            "detector_graph_sha256": graph_sha,
            "shots": 4096,
        }
    )
    if kw.pop("tamper_manifest", False):
        manifest = dict(manifest)
        manifest["shots"] = 1  # breaks self-consistent digest
    req_backend = kw.pop("req_backend", "ibm_fez")
    calibration = kw.pop(
        "calibration",
        CalibrationSnapshot(backend=req_backend, captured_utc=_now_iso()),
    )
    budget = kw.pop("budget", QpuBudget(limit_seconds=100.0))
    echo_windows = kw.pop("echo_windows", _ok_echo_windows())
    receipts_path = kw.pop("receipts_path", tmp_path / "campaign_receipts.jsonl")
    return CampaignSubmissionRequest(
        arm=kw.pop("arm", "data"),
        backend=req_backend,
        frozen_manifest=manifest,
        detector_graph_dem=dem,
        calibration=calibration,
        budget=budget,
        shots=4096,
        est_qpu_seconds=kw.pop("est_qpu_seconds", 47.0),
        echo_windows=echo_windows,
        receipts_path=receipts_path,
    )


def _run_qnexus(campaign, manifest_extra: dict | None = None, monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.delenv("QNEXUS_TOKEN", raising=False)
        monkeypatch.delenv("NEXUS_API_TOKEN", raising=False)
    manifest = load_manifest(MANIFEST_V1_1)
    if manifest_extra:
        manifest = {**manifest, **manifest_extra}
    mock = MockQNexusModule()
    circ = _frozen_circuit_cached()
    res = execute_h2_qnexus(
        isa_circuit=circ,
        manifest=manifest,
        shots=1000,
        qnx_module=mock,
        sleep_fn=lambda _: None,
        campaign=campaign,
    )
    return res, mock


_CIRCUIT_CACHE: dict = {}


def _frozen_circuit_cached() -> Circuit:
    if "c" not in _CIRCUIT_CACHE:
        b = WenPlaquetteFeedForwardPass(measurement_setting="X", target_device="H2-1")
        pre = Circuit()
        b.to_tket_pass().apply(pre)
        _CIRCUIT_CACHE["c"] = local_h2_compile(pre, optimisation_level=2)
    return _CIRCUIT_CACHE["c"]


# ---------------------------------------------------------------------------
# A. Gate unit-level: authorize_submission enforces all six controls fail-closed
# ---------------------------------------------------------------------------


def test_gate_happy_path_authorizes_and_writes_pending_receipt(tmp_path):
    req = make_campaign(tmp_path)
    auth = authorize_submission(req)
    assert auth.manifest_sha256 == req.frozen_manifest["manifest_sha256"]
    assert auth.detector_graph_sha256 == hash_detector_graph(DEM)
    assert auth.budget_used_seconds_after == 47.0
    lines = [json.loads(l) for l in req.receipts_path.read_text().splitlines()]
    assert len(lines) == 1 and lines[0]["job_id"] == "PENDING"
    assert lines[0]["receipt_kind"] == "contemporaneous_submission"
    assert lines[0]["receipt_sha256"] == auth.authorization_receipt_sha256


def test_gate_blocks_tampered_frozen_manifest(tmp_path):
    with pytest.raises(ManifestError, match="digest mismatch"):
        authorize_submission(make_campaign(tmp_path, tamper_manifest=True))


def test_gate_blocks_unbound_or_mismatched_detector_graph(tmp_path):
    # manifest does not bind the graph digest
    req = make_campaign(tmp_path)
    req.frozen_manifest["detector_graph_sha256"] = "0" * 64  # now inconsistent AND wrong
    with pytest.raises(ManifestError):
        authorize_submission(req)
    # manifest binds a DIFFERENT graph than the provided DEM
    req2 = make_campaign(tmp_path, graph_sha=hash_detector_graph(DEM + "\n"))
    with pytest.raises(ManifestError, match="detector graph binding failed"):
        authorize_submission(req2)


def test_gate_blocks_stale_or_wrong_backend_calibration(tmp_path):
    stale = CalibrationSnapshot(
        backend="ibm_fez",
        captured_utc=(datetime.now(timezone.utc) - timedelta(hours=3)).isoformat(),
    )
    with pytest.raises(CalibrationError, match="stale"):
        authorize_submission(make_campaign(tmp_path, calibration=stale))
    wrong = CalibrationSnapshot(backend="ibm_other", captured_utc=_now_iso())
    with pytest.raises(CalibrationError, match="backend"):
        authorize_submission(make_campaign(tmp_path, calibration=wrong, req_backend="ibm_fez"))


def test_gate_blocks_rep7_pre_only_echo_ordering(tmp_path):
    with pytest.raises(EchoOrderError, match="do not bracket"):
        authorize_submission(make_campaign(tmp_path, echo_windows=_rep7_pre_only_echo_windows()))


def test_gate_blocks_budget_overrun_before_any_receipt(tmp_path):
    req = make_campaign(tmp_path, budget=QpuBudget(limit_seconds=10.0), est_qpu_seconds=47.0)
    with pytest.raises(BudgetExceededError):
        authorize_submission(req)
    assert not req.receipts_path.exists()  # no provenance written when budget blocks


def test_gate_blocks_missing_receipts_path(tmp_path):
    req = make_campaign(tmp_path, receipts_path=None)
    with pytest.raises(ManifestError, match="receipts_path"):
        authorize_submission(req)


# ---------------------------------------------------------------------------
# B. QPU pathway integration (offline mock qnexus): submission cannot bypass the gate
# ---------------------------------------------------------------------------


def test_qnexus_campaign_happy_path_submits_and_chains_receipt(tmp_path, monkeypatch):
    req = make_campaign(tmp_path)
    res, mock = _run_qnexus(req, monkeypatch=monkeypatch)
    assert len(mock.execute_calls) == 1  # submission happened (gate passed)
    assert res["job_id"] == "job-mock-1"
    lines = [json.loads(l) for l in req.receipts_path.read_text().splitlines()]
    assert [l["job_id"] for l in lines] == ["PENDING", "job-mock-1"]
    assert all(l["receipt_kind"] == "contemporaneous_submission" for l in lines)
    assert lines[1]["manifest_sha256"] == req.frozen_manifest["manifest_sha256"]
    assert lines[1]["detector_graph_sha256"] == hash_detector_graph(DEM)


def test_qnexus_campaign_manifest_without_gate_is_refused(tmp_path, monkeypatch):
    # manifest declares a campaign but no CampaignSubmissionRequest -> hard refuse, no submit
    with pytest.raises(QNexusManifestError, match="non-bypassable"):
        _run_qnexus(None, manifest_extra={"campaign": {"arm": "data"}}, monkeypatch=monkeypatch)


def test_qnexus_bypass_attempts_never_reach_start_execute_job(tmp_path, monkeypatch):
    cases = [
        ("tampered manifest", make_campaign(tmp_path, tamper_manifest=True), ManifestError),
        ("graph mismatch", make_campaign(tmp_path, graph_sha=hash_detector_graph(DEM + "x")), ManifestError),
        (
            "stale calibration",
            make_campaign(
                tmp_path,
                calibration=CalibrationSnapshot(
                    backend="ibm_fez",
                    captured_utc=(datetime.now(timezone.utc) - timedelta(hours=5)).isoformat(),
                ),
            ),
            CalibrationError,
        ),
        ("echo pre-only (REP7)", make_campaign(tmp_path, echo_windows=_rep7_pre_only_echo_windows()), EchoOrderError),
        (
            "budget exceeded",
            make_campaign(tmp_path, budget=QpuBudget(limit_seconds=1.0)),
            BudgetExceededError,
        ),
        ("no receipts path", make_campaign(tmp_path, receipts_path=None), ManifestError),
    ]
    for name, req, exc in cases:
        mock = MockQNexusModule()
        manifest = load_manifest(MANIFEST_V1_1)
        with pytest.raises(exc):
            execute_h2_qnexus(
                isa_circuit=_frozen_circuit_cached(),
                manifest=manifest,
                shots=1000,
                qnx_module=mock,
                sleep_fn=lambda _: None,
                campaign=req,
            )
        assert mock.execute_calls == [], f"bypass succeeded for case: {name}"


# ---------------------------------------------------------------------------
# C. BlueQubit pathway integration (offline mock client)
# ---------------------------------------------------------------------------


def _bq_adapter(client):
    from qiskit import QuantumCircuit

    qc = QuantumCircuit(2, 2)
    qc.h(0)
    qc.cx(0, 1)
    qc.measure([0, 1], [0, 1])
    return qc, GovernedBlueQubitAdapter(
        execution_mode="cloud",
        client=client,
        env={"BLUEQUBIT_API_TOKEN": "bq_test_platform_token_non_jwt"},
    )


def test_bluequbit_campaign_happy_path_submits_and_chains_receipt(tmp_path):
    req = make_campaign(tmp_path)
    client = _MockBQClient()
    qc, adapter = _bq_adapter(client)
    job_res, rec = adapter.execute(qc, device="cpu", shots=64, campaign=req)
    assert len(client.run_calls) == 1
    lines = [json.loads(l) for l in req.receipts_path.read_text().splitlines()]
    assert [l["job_id"] for l in lines] == ["PENDING", "bq-job-1"]
    assert rec.hardware is False  # cpu device is never hardware-claimed


def test_bluequbit_campaign_required_without_gate_is_refused(tmp_path):
    client = _MockBQClient()
    qc, adapter = _bq_adapter(client)
    with pytest.raises(BlueQubitGovernanceError, match="CAMPAIGN_GATE_REQUIRED"):
        adapter.execute(qc, device="cpu", shots=64, options={"campaign_required": True})
    assert client.run_calls == []


def test_bluequbit_gate_failures_never_reach_client_run(tmp_path):
    for name, req, exc in [
        ("budget", make_campaign(tmp_path, budget=QpuBudget(limit_seconds=1.0)), BudgetExceededError),
        ("echo", make_campaign(tmp_path, echo_windows=_rep7_pre_only_echo_windows()), EchoOrderError),
        ("manifest", make_campaign(tmp_path, tamper_manifest=True), ManifestError),
    ]:
        client = _MockBQClient()
        qc, adapter = _bq_adapter(client)
        with pytest.raises(exc):
            adapter.execute(qc, device="cpu", shots=64, campaign=req)
        assert client.run_calls == [], f"bypass succeeded for case: {name}"
