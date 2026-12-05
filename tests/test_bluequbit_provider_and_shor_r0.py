"""Tests for GovernedBlueQubitAdapter (0.19.1b1) and the r0 <= 1 continued-fraction fix."""
from __future__ import annotations

from dataclasses import asdict
from fractions import Fraction
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from qiskit import QuantumCircuit
from qiskit.qasm3 import dumps as qasm3_dumps

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hardware"))
from shor_n15_bluequbit import (  # noqa: E402
    build_shor_n15_a7,
    build_shor_n21_a2,
    continued_fraction_period,
    counting_probabilities_by_y,
)
from osiris_cli.ledger import read_ledger, verify_ledger_file  # noqa: E402
from osiris_qec.bluequbit_provider import (  # noqa: E402
    BlueQubitGovernanceError,
    GovernedBlueQubitAdapter,
    coerce_qiskit_circuit,
    discover_bluequbit_backends,
    validate_bluequbit_credential_env,
)


def test_r0_eq_1_zero_phase_convergents_are_strictly_rejected() -> None:
    """Rejects y in {0..6} on N=21 (n_count=8) and y=1 on N=15 (n_count=6) where limit_denominator -> 0/1."""
    for y in range(0, 7):
        assert continued_fraction_period(y, n_count=8, mod=21, base=2) is None

    # Critical regression check: on N=15, a=7 (true order r=4), y=1 at n_count=6 gives 1/64 -> 0/1 (r0=1).
    # Without rejecting r0 <= 1, testing r0 * mult for mult=4 would falsely recover r=4 from 0/1!
    assert Fraction(1, 64).limit_denominator(15) == Fraction(0, 1)
    assert continued_fraction_period(1, n_count=6, mod=15, base=7) is None

    # Exact N=21, a=2 (n_count=8) direct vs multiple-assisted recovery probabilities
    probs = counting_probabilities_by_y(build_shor_n21_a2(), n_count=8, big_endian_wires=False)
    direct_mass = sum(
        p for y, p in probs.items()
        if y > 0 and Fraction(y, 256).limit_denominator(21).denominator == 6
    )
    total_valid_mass = sum(
        p for y, p in probs.items()
        if continued_fraction_period(y, n_count=8, mod=21, base=2) == 6
    )
    assert abs(direct_mass - 0.2850) < 0.001
    assert abs(total_valid_mass - 0.7621) < 0.001


def test_bluequbit_backend_discovery_and_oidc_confusion_guard() -> None:
    caps = discover_bluequbit_backends()
    assert {"cpu", "gpu", "mps.cpu", "mps.gpu", "pauli-path", "pauli-path.gpu", "quantum"} <= set(caps)
    assert caps["mps.cpu"].max_mps_bond_dimension == 2048
    assert caps["mps.gpu"].max_mps_bond_dimension == 4000
    assert caps["pauli-path"].min_pauli_path_truncation_threshold == "1e-05"

    # Local mode requires no token
    local_meta = validate_bluequbit_credential_env("local", env={})
    assert local_meta["credential_present"] is False
    assert local_meta["credential_source"] == "none_local_mode"

    # Cloud mode rejects missing token
    with pytest.raises(BlueQubitGovernanceError, match="MISSING_BLUEQUBIT_CREDENTIAL"):
        validate_bluequbit_credential_env("cloud", env={})

    # OIDC JWT token substitution is blocked fail-closed
    fake_jwt = "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ2ZXJjZWwifQ.signature12345"
    with pytest.raises(BlueQubitGovernanceError, match="CREDENTIAL_CONFUSION_BLOCKED"):
        validate_bluequbit_credential_env("cloud", env={"BLUEQUBIT_API_TOKEN": fake_jwt})

    with pytest.raises(BlueQubitGovernanceError, match="CREDENTIAL_CONFUSION_BLOCKED"):
        validate_bluequbit_credential_env(
            "cloud",
            env={"BLUEQUBIT_API_TOKEN": "same_tok_123", "VERCEL_OIDC_TOKEN": "same_tok_123"},
        )


def test_local_bluequbit_execution_qasm3_conversion_and_rfc8785_ledger(tmp_path: Path) -> None:
    ledger_file = tmp_path / "bq_ledger.jsonl"
    qc = build_shor_n15_a7("swap_x_optimized")
    qasm3_str = qasm3_dumps(qc)

    # Verify raw OpenQASM 3 text is converted to QuantumCircuit (never passed as opaque str ID)
    coerced_qc, sha = coerce_qiskit_circuit(qasm3_str)
    assert coerced_qc.num_qubits == 8
    assert len(sha) == 64

    with pytest.raises(BlueQubitGovernanceError, match="RAW_CIRCUIT_REQUIRED"):
        coerce_qiskit_circuit("snr-1-3")

    adapter = GovernedBlueQubitAdapter(execution_mode="local", ledger_path=ledger_file, env={})
    job_res, receipt = adapter.execute(qasm3_str, device="cpu", shots=512)

    assert receipt.reconciled_disposition == "COMPLETED"
    assert receipt.evidence_class == "SIMULATED"
    assert receipt.hardware is False
    assert receipt.authority_granted is False
    assert receipt.result_modality in ("sampled_counts", "exact_probabilities")
    assert receipt.counts_or_probs_sha256 is not None
    raw_dist = job_res.get_counts()
    if receipt.result_modality == "sampled_counts":
        assert sum(raw_dist.values()) == 512
    else:
        assert abs(float(sum(raw_dist.values())) - 1.0) < 1e-9

    # Verify RFC 8785 hash-chained write-ahead + completed entries
    ver = verify_ledger_file(ledger_file)
    assert ver["entry_count"] == 2
    entries = read_ledger(ledger_file)
    assert len(entries) == 2
    assert entries[0]["stage"] == "bluequbit_pre_submit"
    assert entries[1]["stage"] == "bluequbit_completed"
    assert all(not isinstance(v, float) for v in asdict(receipt).values())


def test_governed_options_budget_ceiling_and_status_reconciliation(tmp_path: Path) -> None:
    # 1. >13q pauli-path without truncation threshold fails closed
    qc14 = QuantumCircuit(14)
    qc14.h(0)
    adapter_local = GovernedBlueQubitAdapter(execution_mode="local", env={})
    with pytest.raises(BlueQubitGovernanceError, match="MISSING_TRUNCATION_THRESHOLD"):
        adapter_local.execute(qc14, device="pauli-path", shots=None, pauli_sum=[("Z" + "I" * 13, 1.0)])

    # 2. Cloud billable device requires approval_grant_id and enforces max_cost_usd
    class _MockCloudClient:
        def __init__(self, est_cost: float, status: str, job_id: str | None = "bq-job-99"):
            self._est_cost = est_cost
            self._status = status
            self._job_id = job_id

        def estimate(self, qc, device="cpu"):
            return SimpleNamespace(estimated_cost=self._est_cost, estimated_runtime=120)

        def run(self, qc, **kwargs):
            return SimpleNamespace(
                job_id=self._job_id,
                run_status=self._status,
                get_counts=lambda: {"00": 64, "11": 64},
                expectation_value=None,
                cost=self._est_cost,
                run_time_ms=85,
                has_statevector=False,
                error_message=None if self._status == "COMPLETED" else "insufficient credits",
            )

    qc2 = QuantumCircuit(2, 2)
    qc2.h(0)
    qc2.cx(0, 1)
    qc2.measure([0, 1], [0, 1])

    adapter_cloud = GovernedBlueQubitAdapter(
        execution_mode="cloud",
        client=_MockCloudClient(est_cost=12.50, status="COMPLETED"),
        env={"BLUEQUBIT_API_TOKEN": "bq_test_platform_token_non_jwt"},
    )
    with pytest.raises(BlueQubitGovernanceError, match="MISSING_EXPERIMENT_GRANT"):
        adapter_cloud.execute(qc2, device="quantum", shots=128)

    with pytest.raises(BlueQubitGovernanceError, match="BUDGET_CEILING_EXCEEDED"):
        adapter_cloud.execute(
            qc2,
            device="quantum",
            shots=128,
            approval_grant_id="GRANT-WP4-001",
            max_cost_usd=5.00,
        )

    # 3. Incomplete (QUEUED) and failed (NOT_ENOUGH_FUNDS) jobs never claim COMPLETED or hardware=True
    queued_adapter = GovernedBlueQubitAdapter(
        execution_mode="cloud",
        client=_MockCloudClient(est_cost=1.00, status="QUEUED"),
        env={"BLUEQUBIT_API_TOKEN": "bq_test_platform_token_non_jwt"},
    )
    _, q_rec = queued_adapter.execute(
        qc2,
        device="quantum",
        shots=128,
        approval_grant_id="GRANT-WP4-001",
        max_cost_usd=5.00,
    )
    assert q_rec.reconciled_disposition == "INCOMPLETE"
    assert q_rec.evidence_class == "SUBMIT_INTENT"
    assert q_rec.hardware is False

    failed_adapter = GovernedBlueQubitAdapter(
        execution_mode="cloud",
        client=_MockCloudClient(est_cost=1.00, status="NOT_ENOUGH_FUNDS"),
        env={"BLUEQUBIT_API_TOKEN": "bq_test_platform_token_non_jwt"},
    )
    _, f_rec = failed_adapter.execute(
        qc2,
        device="quantum",
        shots=128,
        approval_grant_id="GRANT-WP4-001",
        max_cost_usd=5.00,
    )
    assert f_rec.reconciled_disposition == "FAILED"
    assert f_rec.hardware is False
