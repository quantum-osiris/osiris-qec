"""Shor N=15 (a=7) period-finding probe with optional BlueQubit verification and RFC 8785 receipt."""
from __future__ import annotations

import hashlib
import math
import os
import platform
from datetime import datetime, timezone

from qiskit import QuantumCircuit

SHOTS = 4096
EXPECTED_PEAKS = (0, 4, 8, 12)


def build_shor_n15_a7() -> QuantumCircuit:
    qc = QuantumCircuit(8, 4, name="osiris_shor_n15_a7")
    qc.h([0, 1, 2, 3])
    qc.x(7)  # work register |0001>

    # Controlled U (7x mod 15) on q[3]: cyclic shift then bitwise complement
    qc.cswap(3, 6, 7)
    qc.cswap(3, 5, 6)
    qc.cswap(3, 4, 5)
    for target in (4, 5, 6, 7):
        qc.cx(3, target)

    # Controlled U^2 (4x mod 15) on q[2]
    qc.cswap(2, 4, 6)
    qc.cswap(2, 5, 7)

    # Inverse QFT with terminal bit reversal
    for j in range(4):
        for m in range(j):
            qc.cp(-math.pi / (2 ** (j - m)), m, j)
        qc.h(j)
    qc.swap(0, 3)
    qc.swap(1, 2)
    # c[3..0] string reads q0 q1 q2 q3, i.e. big-endian k = 8*q0 + 4*q1 + 2*q2 + q3
    qc.measure([0, 1, 2, 3], [3, 2, 1, 0])
    return qc


def counts_to_k(counts: dict[str, int]) -> dict[int, int]:
    return {int(bits, 2): n for bits, n in counts.items()}


def make_receipt(qc: QuantumCircuit, counts: dict[str, int], est, backend: str) -> dict:
    import rfc8785

    core = {
        "backend": backend,
        "circuit_name": qc.name,
        "counts": counts,
        "estimated_cost": getattr(est, "estimated_cost", None),
        "estimated_runtime": getattr(est, "estimated_runtime", None),
        "hardware": False,
        "host_arch": platform.machine(),
        "schema": "osiris.evidence-receipt.v2",
        "shots": SHOTS,
        "tier": "CLASSICAL_SIMULATOR",
    }
    core["canonical_sha256"] = hashlib.sha256(rfc8785.dumps(core)).hexdigest()
    core["timestamp_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return core


def main(device: str = "cpu") -> dict:
    import bluequbit

    qc = build_shor_n15_a7()
    bq = bluequbit.init(os.environ["BLUEQUBIT_API_TOKEN"])
    est = bq.estimate(qc, device=device)
    res = bq.run(qc, device=device, shots=SHOTS)
    return make_receipt(qc, dict(res.get_counts()), est, f"bluequbit:{device}")


if __name__ == "__main__":
    import json

    print(json.dumps(main(), sort_keys=True, separators=(",", ":"), default=str))
