# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Agile Defense Systems LLC / Devin Phillip Davis
"""OSIRIS-QEC-REP7 ACT-13 — repaired prospective campaign infrastructure.

Offline-qualifiable pieces of ACT-07: frozen manifests, detector-graph hashing,
contemporaneous submission receipts, ECHO pre/post bracketing requirements,
calibration snapshots, execution-time verification, QPU budget enforcement,
deterministic hardware-ingestion validation, and offline replay.

No network calls; no submissions. Everything here is deterministic and unit-tested.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA_MANIFEST = "osiris.campaign.manifest.v1"
SCHEMA_RECEIPT = "osiris.campaign.receipt.v1"


class ManifestError(ValueError):
    pass


class BudgetExceededError(RuntimeError):
    pass


class EchoOrderError(ValueError):
    pass


def jcs(obj: Any) -> str:
    """RFC 8785 JCS subset: UTF-16-sorted keys, compact separators, escaped controls."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_text(s: str) -> str:
    return sha256_bytes(s.encode("utf-8"))


# --- frozen experiment manifest ---

def freeze_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    """Return a frozen manifest: JCS canonical form + embedded digest."""
    if not isinstance(manifest, dict):
        raise ManifestError("manifest must be an object")
    manifest = dict(manifest)
    manifest["schema"] = SCHEMA_MANIFEST
    manifest["frozen"] = True
    canon = jcs(manifest)
    manifest["manifest_sha256"] = sha256_text(canon)
    return manifest


def verify_manifest(frozen: dict[str, Any], expected_sha256: str | None = None) -> str:
    """Verify a frozen manifest's self-consistency (and optional expected digest). Fail closed."""
    if not isinstance(frozen, dict) or frozen.get("schema") != SCHEMA_MANIFEST:
        raise ManifestError("not a campaign manifest")
    if not frozen.get("frozen"):
        raise ManifestError("manifest not frozen")
    stored = frozen.get("manifest_sha256")
    if not isinstance(stored, str) or len(stored) != 64:
        raise ManifestError("missing/invalid manifest_sha256")
    body = {k: v for k, v in frozen.items() if k != "manifest_sha256"}
    if sha256_text(jcs(body)) != stored:
        raise ManifestError("manifest digest mismatch (tampered or re-serialized)")
    if expected_sha256 is not None and stored != expected_sha256:
        raise ManifestError("manifest digest does not match expected frozen digest")
    return stored


# --- detector graph serialization + hashing ---

def hash_detector_graph(dem_text: str) -> str:
    """Deterministic digest of a stim DEM (the preregistered detector graph format)."""
    if not isinstance(dem_text, str) or not dem_text.strip():
        raise ManifestError("empty detector graph")
    return sha256_text(jcs({"format": "stim_dem_v1", "dem": dem_text}))


# --- contemporaneous submission receipts ---

def write_submission_receipt(
    path: Path,
    *,
    arm: str,
    job_id: str,
    backend: str,
    manifest_sha256: str,
    graph_sha256: str,
    shots: int,
    est_qpu_seconds: float,
) -> dict[str, Any]:
    """Append a CONTEMPORANEOUS submission receipt (written at submission time, unlike
    retrospective recovery receipts)."""
    rec = {
        "schema": SCHEMA_RECEIPT,
        "receipt_kind": "contemporaneous_submission",  # distinct from retrospective recovery
        "arm": arm, "job_id": job_id, "backend": backend,
        "manifest_sha256": manifest_sha256, "detector_graph_sha256": graph_sha256,
        "shots": shots, "est_qpu_seconds": est_qpu_seconds,
    }
    rec["receipt_sha256"] = sha256_text(jcs(rec))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(jcs(rec) + "\n")
    return rec


# --- ECHO bracketing ---

def require_echo_bracketing(windows: dict[str, tuple[str, str]], data_arm: str) -> None:
    """windows: arm -> (start_utc, stop_utc) ISO strings. ECHO must run BOTH before and
    after the data arm. Our REP7 recovery showed ECHO pre-only -> this correctly raises."""
    if data_arm not in windows:
        raise EchoOrderError(f"no window for data arm {data_arm!r}")
    d0, d1 = windows[data_arm]
    pre = [k for k, (a, b) in windows.items() if "echo" in k and b <= d0]
    post = [k for k, (a, b) in windows.items() if "echo" in k and a >= d1]
    if not pre or not post:
        raise EchoOrderError(
            f"ECHO sentinels do not bracket {data_arm}: pre={pre} post={post} "
            "(REP7 finding: ECHO preceded data only)"
        )


# --- execution-time verification ---

def verify_execution_window(window: tuple[str, str], min_seconds: float, max_seconds: float) -> float:
    """Parse ISO 'YYYY-MM-DDTHH:MM:SS' window, return duration; fail outside bounds."""
    from datetime import datetime

    a = datetime.fromisoformat(window[0])
    b = datetime.fromisoformat(window[1])
    dur = (b - a).total_seconds()
    if not (min_seconds <= dur <= max_seconds):
        raise ManifestError(f"execution window {dur}s outside [{min_seconds}, {max_seconds}]s")
    return dur


# --- QPU budget enforcement ---

@dataclass
class QpuBudget:
    limit_seconds: float
    used_seconds: float = 0.0
    jobs: list[str] = field(default_factory=list)

    def charge(self, job_id: str, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("negative charge")
        if self.used_seconds + seconds > self.limit_seconds:
            raise BudgetExceededError(
                f"budget exceeded: used={self.used_seconds} + {seconds} > limit={self.limit_seconds}"
            )
        self.used_seconds += seconds
        self.jobs.append(job_id)


# --- offline replay ---

def replay_offline(decoded_path: Path, expected_registers: dict[str, int]) -> dict[str, Any]:
    """Deterministic replay: ingest a decoded provider JSON and recompute logical stats
    without any network access."""
    from osiris_qec.hardware_ingestion import ingest_job, terminal_parities

    decoded = json.loads(Path(decoded_path).read_text(encoding="utf-8"))
    job = ingest_job(decoded, expected_registers)
    parities = terminal_parities(job)
    return {
        "job_id": job.job_id,
        "pubs": len(job.pubs),
        "shots_per_pub": job.shots(expected_registers and next(iter(expected_registers))),
        "terminal_parity_counts": {"0": parities.count("0"), "1": parities.count("1")},
        "input_sha256": sha256_text(Path(decoded_path).read_text(encoding="utf-8")),
    }
