# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Agile Defense Systems LLC / Devin Phillip Davis
"""OSIRIS-QEC-REP7 ACT-05 — production hardware result ingestion.

Consumes actual IBM Sampler measurement records (registers emitted per pub, e.g.
``syn_r0`` + ``data`` on ibm_fez) instead of simulator-generated syndromes.

Guarantees:
- Deterministic register mapping by name (never by position alone).
- Shot ordering preserved exactly as returned by the provider (pub order, then
  shot order within each register's bitstrings).
- No-reset detector reconstruction helpers (XOR across consecutive syndrome reads).
- Terminal data parity extraction (XOR of the terminal ``data`` register).
- Malformed-record rejection with explicit reason (wrong bit width, missing
  register, wrong shot count, non-binary payload).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable


class MalformedRecordError(ValueError):
    """Raised when a provider measurement record fails validation."""


@dataclass(frozen=True)
class RegisterSpec:
    name: str
    num_bits: int


@dataclass
class IngestedPub:
    pub_index: int
    registers: dict[str, list[str]]  # register name -> bitstrings in shot order
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class IngestedJob:
    job_id: str
    label: str
    pubs: list[IngestedPub]
    register_specs: dict[str, RegisterSpec]

    def shots(self, register: str) -> int:
        return len(self.pubs[0].registers[register]) if self.pubs else 0


def _validate_bitstring(bs: str, num_bits: int, where: str) -> str:
    if len(bs) != num_bits:
        raise MalformedRecordError(f"{where}: bitstring length {len(bs)} != expected {num_bits}")
    if any(c not in "01" for c in bs):
        raise MalformedRecordError(f"{where}: non-binary characters in {bs!r}")
    return bs


def ingest_pub(pub_index: int, raw: dict[str, Any], expected: dict[str, int]) -> IngestedPub:
    """Validate and ingest one pub record from the decoded provider JSON.

    ``raw`` shape: {"pub_index": int, "metadata": {...}, <register>: {"num_shots": int,
    "num_bits": int, "counts": {...}, "bitstrings": [...]}, ...}
    ``expected`` maps register name -> required bit width.
    """
    regs: dict[str, list[str]] = {}
    for name, width in expected.items():
        if name not in raw:
            raise MalformedRecordError(f"pub {pub_index}: missing register {name!r}")
        rec = raw[name]
        if not isinstance(rec, dict):
            raise MalformedRecordError(f"pub {pub_index}: register {name!r} record is not an object")
        bits = rec.get("bitstrings")
        if not isinstance(bits, list) or not bits:
            raise MalformedRecordError(f"pub {pub_index}: register {name!r} has no bitstrings")
        if rec.get("num_bits") is not None and rec["num_bits"] != width:
            raise MalformedRecordError(
                f"pub {pub_index}: register {name!r} num_bits {rec['num_bits']} != expected {width}"
            )
        shots = rec.get("num_shots")
        if shots is not None and shots != len(bits):
            raise MalformedRecordError(
                f"pub {pub_index}: register {name!r} num_shots {shots} != len(bitstrings) {len(bits)}"
            )
        where = f"pub {pub_index} register {name!r}"
        regs[name] = [_validate_bitstring(b, width, where) for b in bits]
    # cross-register shot-count consistency
    counts = {len(v) for v in regs.values()}
    if len(counts) > 1:
        raise MalformedRecordError(f"pub {pub_index}: inconsistent shot counts across registers: {counts}")
    return IngestedPub(pub_index=pub_index, registers=regs, metadata=raw.get("metadata") or {})


def ingest_job(decoded: dict[str, Any], expected: dict[str, int]) -> IngestedJob:
    """Ingest a decoded provider job JSON. Preserves pub order and shot order."""
    job_id = decoded.get("job_id")
    if not job_id or not isinstance(job_id, str):
        raise MalformedRecordError("decoded job missing job_id")
    pubs_raw = decoded.get("pubs")
    if not isinstance(pubs_raw, list) or not pubs_raw:
        raise MalformedRecordError(f"job {job_id}: no pubs")
    pubs = [ingest_pub(i, p, expected) for i, p in enumerate(pubs_raw)]
    specs = {name: RegisterSpec(name, width) for name, width in expected.items()}
    return IngestedJob(job_id=job_id, label=decoded.get("label", ""), pubs=pubs, register_specs=specs)


def load_decoded(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


# --- detector / parity reconstruction ---

def xor_bits(a: str, b: str) -> str:
    if len(a) != len(b):
        raise MalformedRecordError("XOR across differing bit widths")
    return "".join("1" if x != y else "0" for x, y in zip(a, b))


def no_reset_detector(syndrome_prev: str, syndrome_curr: str) -> str:
    """No-reset detector: XOR of consecutive syndrome reads (no mid-circuit reset)."""
    return xor_bits(syndrome_prev, syndrome_curr)


def terminal_data_parity(data_bitstring: str) -> str:
    """Terminal data parity: XOR of all bits in the terminal data register readout."""
    if not data_bitstring or any(c not in "01" for c in data_bitstring):
        raise MalformedRecordError(f"terminal data bitstring invalid: {data_bitstring!r}")
    parity = 0
    for c in data_bitstring:
        parity ^= int(c)
    return str(parity)


def reconstruct_detectors(job: IngestedJob, syndrome_register: str = "syn_r0") -> list[list[str]]:
    """Per-pub detectors from consecutive syndrome reads across pub order.

    Returns detectors[pub_index] = list of per-shot detector strings for that pub
    (pub 0 has no previous round; its detectors are the raw syndrome read).
    """
    if syndrome_register not in job.register_specs:
        raise MalformedRecordError(f"no register {syndrome_register!r} in job {job.job_id}")
    out: list[list[str]] = []
    prev: list[str] | None = None
    for pub in job.pubs:
        curr = pub.registers[syndrome_register]
        if prev is None:
            out.append(list(curr))
        else:
            if len(prev) != len(curr):
                raise MalformedRecordError(f"job {job.job_id}: shot count changed between pubs")
            out.append([no_reset_detector(p, c) for p, c in zip(prev, curr)])
        prev = curr
    return out


def terminal_parities(job: IngestedJob, data_register: str = "data") -> list[str]:
    """Terminal data parity per pub, in pub order."""
    if data_register not in job.register_specs:
        raise MalformedRecordError(f"no register {data_register!r} in job {job.job_id}")
    return [terminal_data_parity(pub.registers[data_register][-1]) for pub in job.pubs]
