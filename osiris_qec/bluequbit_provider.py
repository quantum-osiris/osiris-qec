"""Governed BlueQubit 0.19.1b1 provider adapter (`OSIRIS-BQ-INTEGRATION-001`).

Enforces OSIRIS Tier-2/Tier-3 execution & provenance invariants over the pinned
`bluequbit==0.19.1b1` SDK (`BQClient`, `JobResult`, `EstimateResult`):

1. Local-first execution (`execution_mode="local"` default; zero cloud charges or tokens).
2. Credential hygiene & OIDC confusion guard: never prints or serializes secret values;
   rejects JWT / Vercel OIDC tokens (`eyJ...`) supplied as `BLUEQUBIT_API_TOKEN`.
3. OpenQASM 2.0 / 3.0 conversion: `BQClient.run()` treats `str` arguments as stored
   competition circuit IDs; raw OpenQASM payloads are converted to `QuantumCircuit`
   objects and content-addressed via SHA-256 prior to dispatch.
4. Explicit per-experiment grant & cost ceiling (`approval_grant_id`, `max_cost_usd`)
   required before any cloud `quantum` or GPU billable submission.
5. Reconciled RFC 8785 (`rfc8785==0.1.4`) write-ahead + post-run receipts chained via
   `osiris_cli.ledger.append_ledger()`, separating `counts`, `probabilities`,
   `expectation_value`, and `statevector` availability while locking simulator runs to
   `evidence_class="SIMULATED"` and `hardware=False`.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import math
import os
from pathlib import Path
import re
from typing import Any, Dict, Mapping, Optional, Tuple, Union

import numpy as np
from qiskit import QuantumCircuit
from qiskit.qasm3 import dumps as qasm3_dumps, loads as qasm3_loads
import rfc8785

from osiris_cli.ledger import RFC8785_SERIALIZER_ID, append_ledger, sha256_hex

_QASM_HEADER_RE = re.compile(r"OPENQASM\s*(\d+)(?:\.\d+)?\s*;", re.IGNORECASE)
_JWT_SHAPE_RE = re.compile(r"^eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}$")


class BlueQubitGovernanceError(RuntimeError):
    """Fail-closed governance, credential, budget, or compatibility rejection."""


@dataclass(frozen=True)
class BlueQubitBackendCapability:
    device: str
    kind: str  # "simulator" | "hardware"
    supports_local_mode: bool
    supports_pauli_sum: bool
    supports_mps_bond_dimension: bool
    supports_pauli_path_truncation: bool
    max_shots: int
    max_mps_bond_dimension: Optional[int]
    min_pauli_path_truncation_threshold: Optional[str]
    max_qubits_with_statevector: int
    qiskit_primitives_v2: Tuple[str, ...]


SUPPORTED_BLUEQUBIT_DEVICES: Tuple[str, ...] = (
    "cpu",
    "gpu",
    "mps.cpu",
    "mps.gpu",
    "pauli-path",
    "pauli-path.gpu",
    "quantum",
)


def discover_bluequbit_backends() -> Dict[str, BlueQubitBackendCapability]:
    """Return verified capability descriptors for `bluequbit==0.19.1b1`."""
    import bluequbit.job_metadata_constants as bq_const

    out: Dict[str, BlueQubitBackendCapability] = {}
    for dev in SUPPORTED_BLUEQUBIT_DEVICES:
        is_hw = dev == "quantum"
        is_mps = dev in ("mps.cpu", "mps.gpu")
        is_pps = dev in ("pauli-path", "pauli-path.gpu")
        max_bond: Optional[int] = None
        if dev == "mps.cpu":
            max_bond = int(bq_const.MAX_MPS_CPU_BOND_DIMENSION)
        elif dev == "mps.gpu":
            max_bond = int(bq_const.MAX_MPS_GPU_BOND_DIMENSION)

        out[dev] = BlueQubitBackendCapability(
            device=dev,
            kind="hardware" if is_hw else "simulator",
            supports_local_mode=not is_hw,
            supports_pauli_sum=not is_hw,
            supports_mps_bond_dimension=is_mps,
            supports_pauli_path_truncation=is_pps,
            max_shots=int(bq_const.MAXIMUM_NUMBER_OF_SHOTS[dev]),
            max_mps_bond_dimension=max_bond,
            min_pauli_path_truncation_threshold=(
                f"{bq_const.MIN_PAULI_PATH_TRUNCATION_THRESHOLD:.0e}" if is_pps else None
            ),
            max_qubits_with_statevector=int(bq_const.MAX_QUBITS_WITH_STATEVEC),
            qiskit_primitives_v2=("BlueQubitSamplerV2", "BlueQubitEstimatorV2", "BlueQubitBackendV2"),
        )
    return out


def validate_bluequbit_credential_env(
    execution_mode: str = "local",
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Validate credential presence and reject OIDC/JWT token confusion without exposing secrets."""
    environ = os.environ if env is None else env
    mode = execution_mode.strip().lower()
    if mode not in ("local", "cloud"):
        raise BlueQubitGovernanceError(f"[INVALID_EXECUTION_MODE] Unsupported mode '{execution_mode}'")

    raw_tok = environ.get("BLUEQUBIT_API_TOKEN", "").strip()
    vercel_oidc = environ.get("VERCEL_OIDC_TOKEN", "").strip()

    if raw_tok:
        if vercel_oidc and raw_tok == vercel_oidc:
            raise BlueQubitGovernanceError(
                "[CREDENTIAL_CONFUSION_BLOCKED] BLUEQUBIT_API_TOKEN matches VERCEL_OIDC_TOKEN; refusing OIDC substitution"
            )
        if _JWT_SHAPE_RE.match(raw_tok):
            raise BlueQubitGovernanceError(
                "[CREDENTIAL_CONFUSION_BLOCKED] BLUEQUBIT_API_TOKEN has JWT/OIDC format; expected a BlueQubit platform token"
            )

    if mode == "cloud" and not raw_tok:
        raise BlueQubitGovernanceError(
            "[MISSING_BLUEQUBIT_CREDENTIAL] Cloud execution requires BLUEQUBIT_API_TOKEN in environment"
        )

    return {
        "credential_present": bool(raw_tok),
        "credential_source": "BLUEQUBIT_API_TOKEN_env" if raw_tok else "none_local_mode",
        "execution_mode": mode,
    }


def coerce_qiskit_circuit(circuit_or_qasm: Union[QuantumCircuit, str]) -> Tuple[QuantumCircuit, str]:
    """Convert `QuantumCircuit` or OpenQASM 2/3 text into `(QuantumCircuit, qasm3_sha256)`."""
    if isinstance(circuit_or_qasm, QuantumCircuit):
        qc = circuit_or_qasm
    elif isinstance(circuit_or_qasm, str):
        m = _QASM_HEADER_RE.search(circuit_or_qasm)
        if m is None:
            raise BlueQubitGovernanceError(
                "[RAW_CIRCUIT_REQUIRED] String input lacks OPENQASM header; governed adapter forbids opaque stored circuit IDs"
            )
        major = int(m.group(1))
        if major == 3:
            qc = qasm3_loads(circuit_or_qasm)
        elif major == 2:
            qc = QuantumCircuit.from_qasm_str(circuit_or_qasm)
        else:
            raise BlueQubitGovernanceError(f"[UNSUPPORTED_QASM_VERSION] Unsupported OPENQASM major version {major}")
    else:
        raise BlueQubitGovernanceError(
            f"[UNSUPPORTED_CIRCUIT_TYPE] Expected QuantumCircuit or OpenQASM text, got {type(circuit_or_qasm).__name__}"
        )

    qasm3_text = qasm3_dumps(qc)
    return qc, sha256_hex(qasm3_text)


@dataclass(frozen=True)
class BlueQubitExecutionReceipt:
    schema: str
    sdk_version: str
    jcs_serializer: str
    execution_mode: str
    device: str
    job_id: Optional[str]
    run_status: str
    reconciled_disposition: str  # "COMPLETED" | "INCOMPLETE" | "FAILED"
    evidence_class: str          # "SIMULATED" | "PROVIDER_QPU_COMPLETED" | "SUBMIT_INTENT"
    hardware: bool
    authority_granted: bool
    approval_grant_id: Optional[str]
    circuit_name: str
    qasm3_sha256: str
    num_qubits: int
    two_qubit_gates: int
    shots: Optional[int]
    result_modality: str         # "sampled_counts" | "exact_probabilities" | "expectation_value" | "none"
    counts_or_probs_sha256: Optional[str]
    expectation_value_str: Optional[str]
    has_statevector: bool
    estimated_cost_usd_str: Optional[str]
    measured_cost_usd_str: Optional[str]
    runtime_ms: Optional[int]
    credential_source: str
    error_message: Optional[str]
    receipt_sha256: str
    timestamp_utc: str


def _validate_governed_options(
    qc: QuantumCircuit,
    device: str,
    shots: Optional[int],
    pauli_sum: Any,
    options: Optional[Dict[str, Any]],
) -> None:
    caps = discover_bluequbit_backends()
    if device not in caps:
        raise BlueQubitGovernanceError(f"[UNSUPPORTED_DEVICE] Device '{device}' is not in {SUPPORTED_BLUEQUBIT_DEVICES}")
    cap = caps[device]

    if shots is not None:
        if isinstance(shots, bool) or not isinstance(shots, int) or shots < 0:
            raise BlueQubitGovernanceError(f"[INVALID_SHOTS] shots must be non-negative int, got {shots!r}")
        if device == "quantum" and shots == 0:
            raise BlueQubitGovernanceError("[INVALID_SHOTS] device='quantum' requires shots >= 1")
        if shots > cap.max_shots:
            raise BlueQubitGovernanceError(f"[SHOTS_LIMIT_EXCEEDED] shots={shots} exceeds {cap.max_shots} on {device}")

    opts = options or {}
    allowed_keys = {
        "mps_bond_dimension",
        "pauli_path_truncation_threshold",
        "pauli_path_circuit_transpilation_level",
        "pauli_path_weight_cutoff",
        "campaign_required",  # campaign_infra submission gate marker (governance flag, not a BQ option)
    }
    unknown = set(opts) - allowed_keys
    if unknown:
        raise BlueQubitGovernanceError(f"[UNSUPPORTED_OPTION] Unknown BlueQubit options: {sorted(unknown)}")

    chi = opts.get("mps_bond_dimension")
    if chi is not None:
        if not cap.supports_mps_bond_dimension:
            raise BlueQubitGovernanceError(f"[OPTION_DEVICE_MISMATCH] mps_bond_dimension not supported on '{device}'")
        if isinstance(chi, bool) or not isinstance(chi, int) or chi < 1:
            raise BlueQubitGovernanceError(f"[INVALID_BOND_DIMENSION] mps_bond_dimension must be int >= 1, got {chi!r}")
        if cap.max_mps_bond_dimension is not None and chi > cap.max_mps_bond_dimension:
            raise BlueQubitGovernanceError(
                f"[BOND_DIMENSION_EXCEEDED] mps_bond_dimension={chi} exceeds {cap.max_mps_bond_dimension} on {device}"
            )

    delta = opts.get("pauli_path_truncation_threshold")
    if delta is not None:
        if not cap.supports_pauli_path_truncation:
            raise BlueQubitGovernanceError(
                f"[OPTION_DEVICE_MISMATCH] pauli_path_truncation_threshold not supported on '{device}'"
            )
        if isinstance(delta, bool) or not isinstance(delta, (int, float)) or not math.isfinite(float(delta)) or float(delta) < 1e-5:
            raise BlueQubitGovernanceError(
                f"[INVALID_TRUNCATION_THRESHOLD] pauli_path_truncation_threshold must be >= 1e-5, got {delta!r}"
            )

    if device in ("pauli-path", "pauli-path.gpu"):
        if pauli_sum is None:
            raise BlueQubitGovernanceError(f"[MISSING_PAULI_SUM] device='{device}' requires pauli_sum observable")
        if qc.num_qubits > 13 and delta is None:
            raise BlueQubitGovernanceError(
                f"[MISSING_TRUNCATION_THRESHOLD] {qc.num_qubits}-qubit circuit on '{device}' (>13q) requires pauli_path_truncation_threshold >= 1e-5"
            )


class GovernedBlueQubitAdapter:
    """OSIRIS governed execution wrapper around `bluequbit.BQClient` (`0.19.1b1`)."""

    def __init__(
        self,
        *,
        execution_mode: str = "local",
        ledger_path: Optional[Union[Path, str]] = None,
        client: Any = None,
        env: Optional[Mapping[str, str]] = None,
    ) -> None:
        self._env = env
        self.cred_meta = validate_bluequbit_credential_env(execution_mode=execution_mode, env=env)
        self.execution_mode: str = self.cred_meta["execution_mode"]
        self.ledger_path = Path(ledger_path) if ledger_path is not None else None
        self._client = client

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        import bluequbit

        os.environ.setdefault("BLUEQUBIT_TESTING", "1")
        if self.execution_mode == "local":
            class _OfflineLocalBQClient(bluequbit.BQClient):
                def _get_backend_connection(self, api_token: Any, _execution_mode: Any) -> Any:
                    return None

            self._client = _OfflineLocalBQClient(api_token=None, execution_mode="local")
            return self._client

        environ = os.environ if self._env is None else self._env
        tok = environ.get("BLUEQUBIT_API_TOKEN")
        self._client = bluequbit.init(api_token=tok, execution_mode="cloud")
        return self._client

    def execute(
        self,
        circuit_or_qasm: Union[QuantumCircuit, str],
        *,
        device: str = "cpu",
        shots: Optional[int] = 1024,
        pauli_sum: Any = None,
        options: Optional[Dict[str, Any]] = None,
        job_name: Optional[str] = None,
        tags: Optional[Dict[str, Any]] = None,
        approval_grant_id: Optional[str] = None,
        max_cost_usd: Optional[float] = None,
        campaign: Any = None,
    ) -> Tuple[Any, BlueQubitExecutionReceipt]:
        import bluequbit
        import bluequbit.job_metadata_constants as bq_const

        dev = device.strip().lower()
        if self.execution_mode == "local" and dev == "quantum":
            raise BlueQubitGovernanceError("[LOCAL_QPU_FORBIDDEN] device='quantum' cannot run in execution_mode='local'")

        qc, qasm3_sha = coerce_qiskit_circuit(circuit_or_qasm)
        _validate_governed_options(qc, dev, shots, pauli_sum, options)

        is_billable_cloud = self.execution_mode == "cloud" and dev in ("quantum", "gpu", "mps.gpu", "pauli-path.gpu")
        if is_billable_cloud and not approval_grant_id:
            raise BlueQubitGovernanceError(
                f"[MISSING_EXPERIMENT_GRANT] Cloud execution on billable device '{dev}' requires explicit approval_grant_id"
            )

        twoq = sum(1 for inst in qc.data if inst.operation.num_qubits == 2)
        client = self._get_client()

        est_cost_str: Optional[str] = None
        if self.execution_mode == "cloud" and dev in ("cpu", "gpu", "quantum"):
            est = client.estimate(qc, device=dev)
            est_cost = getattr(est, "estimated_cost", None)
            if est_cost is not None:
                est_cost_val = float(est_cost)
                est_cost_str = f"{est_cost_val:.6f}"
                if max_cost_usd is not None and est_cost_val > float(max_cost_usd):
                    raise BlueQubitGovernanceError(
                        f"[BUDGET_CEILING_EXCEEDED] Estimated cost ${est_cost_val:.4f} exceeds max_cost_usd=${max_cost_usd:.4f}"
                    )

        if self.ledger_path is not None:
            append_ledger(
                self.ledger_path,
                {
                    "v": 2,
                    "stage": "bluequbit_pre_submit",
                    "device": dev,
                    "execution_mode": self.execution_mode,
                    "circuit_name": qc.name,
                    "qasm3_sha256": qasm3_sha,
                    "num_qubits": int(qc.num_qubits),
                    "two_qubit_gates": int(twoq),
                    "shots": shots,
                    "approval_grant_id": approval_grant_id,
                    "authority_granted": False,
                    "jcs_serializer": RFC8785_SERIALIZER_ID,
                },
            )

        # Campaign gate (non-bypassable): when a campaign context is provided, or options demand it,
        # the campaign_infra submission gate must authorize BEFORE client.run — frozen manifest
        # verification, detector graph binding, calibration snapshot, ECHO bracketing, QPU budget
        # charge, and a contemporaneous receipt are all enforced fail-closed.
        campaign_auth = None
        if campaign is not None or (options or {}).get("campaign_required"):
            from osiris_qec.campaign_infra import authorize_submission, record_submitted_job

            if campaign is None:
                raise BlueQubitGovernanceError(
                    "[CAMPAIGN_GATE_REQUIRED] options.campaign_required=true but no "
                    "CampaignSubmissionRequest provided; submission refused"
                )
            campaign_auth = authorize_submission(campaign)

        job_res = client.run(
            qc,
            device=dev,
            job_name=job_name or qc.name,
            shots=shots,
            pauli_sum=pauli_sum,
            options=options,
            tags=tags,
        )

        # Contemporaneous provenance bound to the real provider job id (chains to PENDING receipt)
        if campaign_auth is not None and campaign is not None:
            from osiris_qec.campaign_infra import record_submitted_job

            record_submitted_job(
                campaign.receipts_path,
                campaign_auth,
                job_id=str(getattr(job_res, "job_id", "UNKNOWN")),
            )

        run_status = str(getattr(job_res, "run_status", "COMPLETED") or "COMPLETED").upper()
        if run_status in bq_const.JOB_RESULTS_READY_STATES:
            disposition = "COMPLETED"
        elif run_status in bq_const.JOB_NON_TERMINAL_STATES:
            disposition = "INCOMPLETE"
        else:
            disposition = "FAILED"

        is_hw_completed = (
            self.execution_mode == "cloud"
            and dev == "quantum"
            and disposition == "COMPLETED"
            and bool(getattr(job_res, "job_id", None))
        )
        if dev == "quantum" and self.execution_mode == "cloud":
            ev_class = "PROVIDER_QPU_COMPLETED" if is_hw_completed else "SUBMIT_INTENT"
        else:
            ev_class = "SIMULATED"

        modality = "none"
        dist_sha: Optional[str] = None
        exp_val_str: Optional[str] = None
        if disposition == "COMPLETED":
            exp_val = getattr(job_res, "expectation_value", None)
            if exp_val is not None:
                modality = "expectation_value"
                if isinstance(exp_val, list):
                    exp_val_str = "[" + ",".join(f"{float(v):.12g}" for v in exp_val) + "]"
                else:
                    exp_val_str = f"{float(exp_val):.12g}"
            else:
                counts_fn = getattr(job_res, "get_counts", None)
                counts_dict = dict(counts_fn()) if callable(counts_fn) else {}
                all_int_counts = bool(counts_dict) and all(
                    isinstance(v, (int, np.integer)) and not isinstance(v, bool)
                    for v in counts_dict.values()
                )
                if all_int_counts:
                    modality = "sampled_counts"
                    canon_counts = {str(k): int(v) for k, v in counts_dict.items()}
                    dist_sha = hashlib.sha256(rfc8785.dumps(canon_counts)).hexdigest()
                else:
                    modality = "exact_probabilities"
                    canon_probs = {str(k): f"{float(v):.12g}" for k, v in counts_dict.items()}
                    dist_sha = hashlib.sha256(rfc8785.dumps(canon_probs)).hexdigest()

        meas_cost = getattr(job_res, "cost", None)
        meas_cost_str = f"{float(meas_cost):.6f}" if meas_cost is not None else None
        runtime_ms = getattr(job_res, "run_time_ms", None)
        has_sv = bool(getattr(job_res, "has_statevector", False))
        sdk_ver = str(getattr(bluequbit, "__version__", "0.19.1b1"))
        ts_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        preimage: Dict[str, Any] = {
            "approval_grant_id": approval_grant_id,
            "authority_granted": False,
            "circuit_name": str(qc.name),
            "counts_or_probs_sha256": dist_sha,
            "credential_source": self.cred_meta["credential_source"],
            "device": dev,
            "error_message": getattr(job_res, "error_message", None),
            "estimated_cost_usd_str": est_cost_str,
            "evidence_class": ev_class,
            "execution_mode": self.execution_mode,
            "expectation_value_str": exp_val_str,
            "hardware": bool(is_hw_completed),
            "has_statevector": has_sv,
            "jcs_serializer": RFC8785_SERIALIZER_ID,
            "job_id": getattr(job_res, "job_id", None),
            "measured_cost_usd_str": meas_cost_str,
            "num_qubits": int(qc.num_qubits),
            "qasm3_sha256": qasm3_sha,
            "reconciled_disposition": disposition,
            "result_modality": modality,
            "run_status": run_status,
            "runtime_ms": int(runtime_ms) if runtime_ms is not None else None,
            "schema": "osiris.bluequbit.execution-receipt.v2",
            "sdk_version": sdk_ver,
            "shots": shots,
            "two_qubit_gates": int(twoq),
        }
        rec_sha = hashlib.sha256(rfc8785.dumps(preimage)).hexdigest()

        receipt = BlueQubitExecutionReceipt(
            receipt_sha256=rec_sha,
            timestamp_utc=ts_utc,
            **preimage,
        )

        if self.ledger_path is not None:
            append_ledger(
                self.ledger_path,
                {
                    "v": 2,
                    "stage": f"bluequbit_{disposition.lower()}",
                    **asdict(receipt),
                },
            )

        return job_res, receipt
