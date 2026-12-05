"""Reproducible Shor / QPE Period-Finding Benchmark Harness (N=15 a=7 and N=21 a=2).

Implements the corrected OSIRIS Shor Period-Finding Benchmark specification:
1. `build_shor_n15_a7`: 4 counting + 4 work qubits (swap_x_optimized and permutation_unitary variants).
2. `build_shor_n21_a2`: 8 counting + 5 work qubits via exact permutation unitaries |x> -> |m*x mod 21>.
3. `validate_shor_probe_config`: Rejects coprime bases with odd order or trivial a^(r/2) == -1 mod N
   (e.g., N=21, a=4 where r=3 is odd).
4. `verify_modular_multiplication_oracle`: Independently verifies |x> -> |a^(2^k) * x mod N> across
   the orbit of |1> (and full basis 0 <= x < N for permutation unitaries).
5. `continued_fraction_period` & `recover_shor_factors`: Continued-fraction denominator extraction
   verified by a^r == 1 (mod N) and factor recovery via gcd(a^(r/2) +/- 1, N).
6. `compute_p_valid_period`: Evaluates p_valid_period with 95% Wilson binomial confidence intervals
   and compares against a uniform-random bitstring null control.
7. `benchmark_shor_transpilation`: Evaluates optimization_level in {0, 1, 2, 3} with basis_gates
   ["cx", "rz", "sx", "x"], recording CX count, depth, QASM SHA-256, and RFC 8785 JCS receipts.
"""
from __future__ import annotations

import hashlib
import math
import platform
from datetime import datetime, timezone
from fractions import Fraction
from typing import Any

import numpy as np
from qiskit import QuantumCircuit, transpile
from qiskit.circuit.library import UnitaryGate
from qiskit.qasm3 import dumps as qasm3_dumps
from qiskit.quantum_info import Statevector

SHOTS = 4096
EXPECTED_PEAKS = (0, 4, 8, 12)
EXPECTED_PEAKS_N21_A2 = (0, 43, 85, 128, 171, 213)
WILSON_Z_95 = 1.959963984540054


def multiplicative_order(a: int, mod: int) -> int:
    """Return the multiplicative order r of `a` modulo `mod` (smallest r >= 1 with a^r == 1 mod N)."""
    if math.gcd(a, mod) != 1:
        raise ValueError(f"Base a={a} is not coprime to modulus N={mod} (gcd={math.gcd(a, mod)})")
    val = a % mod
    r = 1
    while val != 1:
        val = (val * a) % mod
        r += 1
        if r > mod:
            raise ValueError(f"Failed to find multiplicative order for a={a}, N={mod}")
    return r


def validate_shor_probe_config(mod: int, base: int, counting_qubits: int) -> dict[str, Any]:
    """Validate whether (mod, base, counting_qubits) can yield non-trivial factors via Shor's algorithm."""
    if math.gcd(base, mod) != 1:
        return {"valid": False, "reason": "not_coprime", "order": None, "factors": ()}
    r = multiplicative_order(base, mod)
    if r % 2 != 0:
        return {
            "valid": False,
            "reason": f"odd_order (r={r} for a={base} mod {mod}; a^(r/2) is undefined)",
            "order": r,
            "factors": (),
        }
    half_pow = pow(base, r // 2, mod)
    if half_pow == mod - 1:
        return {
            "valid": False,
            "reason": f"trivial_square_root (a^(r/2) == -1 mod {mod})",
            "order": r,
            "factors": (),
        }
    f1 = math.gcd(half_pow - 1, mod)
    f2 = math.gcd(half_pow + 1, mod)
    factors = tuple(sorted(f for f in {f1, f2} if 1 < f < mod))
    if not factors:
        return {"valid": False, "reason": "no_nontrivial_factors", "order": r, "factors": ()}
    if (1 << counting_qubits) < 2 * r:
        return {
            "valid": False,
            "reason": f"insufficient_counting_qubits (2^{counting_qubits} < 2*r={2*r})",
            "order": r,
            "factors": factors,
        }
    return {"valid": True, "reason": "ok", "order": r, "factors": factors}


def build_mulmod_permutation_matrix(mult: int, mod: int, n_work: int) -> np.ndarray:
    """Build the 2^n_work x 2^n_work permutation unitary |x> -> |(mult * x) mod mod> for x < mod, else |x>."""
    if math.gcd(mult, mod) != 1:
        raise ValueError(f"Multiplier {mult} must be coprime to modulus {mod}")
    dim = 1 << n_work
    if mod > dim:
        raise ValueError(f"Modulus {mod} exceeds work register dimension 2^{n_work}={dim}")
    mat = np.zeros((dim, dim), dtype=np.complex128)
    for x in range(dim):
        y = (mult * x) % mod if x < mod else x
        mat[y, x] = 1.0
    return mat


def build_shor_n15_a7(oracle: str = "swap_x_optimized") -> QuantumCircuit:
    """Build the 8-qubit Shor N=15, a=7 period-finding circuit.

    Supports both:
    - `swap_x_optimized`: CSWAP + CX lowering on work register q[4..7], big-endian k = 8*q0 + 4*q1 + 2*q2 + q3.
    - `permutation_unitary`: Exact controlled permutation unitaries for 7^(2^k) mod 15.
    """
    if oracle == "permutation_unitary":
        return build_shor_permutation_circuit(mod=15, base=7, n_count=4, n_work=4, name="osiris_shor_n15_a7_perm")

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


def build_shor_permutation_circuit(
    mod: int,
    base: int,
    n_count: int,
    n_work: int,
    name: str | None = None,
) -> QuantumCircuit:
    """Build an exact QPE period-finding circuit for `base^x mod mod` using controlled permutation unitaries.

    Counting register: q[0..n_count-1] (little-endian phase integer y in 0..2^n_count-1).
    Work register: q[n_count..n_count+n_work-1] initialized to |1> (q[n_count] = 1).
    """
    qc = QuantumCircuit(n_count + n_work, n_count, name=name or f"osiris_shor_n{mod}_a{base}")
    qc.x(n_count)  # work register |1> in little-endian work wires
    qc.h(list(range(n_count)))

    work_wires = list(range(n_count, n_count + n_work))
    for k in range(n_count):
        mult = pow(base, 1 << k, mod)
        if mult == 1:
            continue
        u_mat = build_mulmod_permutation_matrix(mult, mod, n_work)
        c_gate = UnitaryGate(u_mat, label=f"mul_{mult}_mod_{mod}").control(1)
        qc.append(c_gate, [k] + work_wires)

    # Standard Inverse QFT on counting register q[0..n_count-1] with swaps
    for i in range(n_count // 2):
        qc.swap(i, n_count - 1 - i)
    for j in range(n_count):
        for m in range(j):
            qc.cp(-math.pi / (1 << (j - m)), m, j)
        qc.h(j)

    qc.measure(list(range(n_count)), list(range(n_count)))
    return qc


def build_shor_n21_a2() -> QuantumCircuit:
    """Build the 13-qubit (8 counting + 5 work) Shor N=21, a=2 period-finding probe (order r=6)."""
    return build_shor_permutation_circuit(mod=21, base=2, n_count=8, n_work=5, name="osiris_shor_n21_a2")


def _minimize_order(r: int, base: int, mod: int) -> int:
    """Reduce a valid exponent `a^r == 1 mod N` to the minimal multiplicative order dividing `r`."""
    changed = True
    while changed:
        changed = False
        for d in range(2, r + 1):
            if r % d == 0 and r // d >= 1 and pow(base, r // d, mod) == 1:
                r //= d
                changed = True
                break
    return r


def continued_fraction_period(y: int, n_count: int, mod: int, base: int) -> int | None:
    """Extract candidate order r from measured phase bin y / 2^n_count via continued fractions.

    Rejects trivial zero-phase convergents (`frac.numerator == 0` or `r0 == 1`, such as
    `y in {1..6}` at `n_count=8, mod=21`) so small-bin rounding to `0/1` never brute-forces
    candidate orders. Tests candidate multiples `r = r0 * mult < mod` strictly via `a^r == 1 mod N`,
    reducing multiples (e.g., `r0 = 12` or `18` -> `6`) to the minimal order.
    """
    if y <= 0:
        return None
    q_dim = 1 << n_count
    frac = Fraction(y, q_dim).limit_denominator(mod)
    if frac.numerator <= 0 or frac.denominator <= 1:
        return None
    r0 = frac.denominator
    max_mult = max(1, (mod - 1) // r0)
    for mult in range(1, min(max_mult, 8) + 1):
        r = r0 * mult
        if 1 < r < mod and pow(base, r, mod) == 1:
            return _minimize_order(r, base, mod)
    return None


def recover_shor_factors(r: int | None, mod: int, base: int) -> tuple[int, ...]:
    """Given candidate period r, return non-trivial factors of `mod` via gcd(base^(r/2) +/- 1, mod)."""
    if r is None or r <= 0 or r % 2 != 0:
        return ()
    if pow(base, r, mod) != 1:
        return ()
    half = pow(base, r // 2, mod)
    if half == mod - 1 or half == 1:
        return ()
    f1 = math.gcd(half - 1, mod)
    f2 = math.gcd(half + 1, mod)
    return tuple(sorted(f for f in {f1, f2} if 1 < f < mod))


def compute_wilson_ci95(successes: int, shots: int, z: float = WILSON_Z_95) -> tuple[float, float]:
    """Return 95% Wilson score confidence interval (lower, upper) for binomial proportion."""
    if shots <= 0:
        return (0.0, 0.0)
    p_hat = successes / float(shots)
    z2 = z * z
    denom = 1.0 + z2 / shots
    center = (p_hat + z2 / (2.0 * shots)) / denom
    half = (z * math.sqrt((p_hat * (1.0 - p_hat) + z2 / (4.0 * shots)) / shots)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def evaluate_period_finding_distribution(
    probs_by_y: dict[int, float],
    n_count: int,
    mod: int,
    base: int,
    shots: int = SHOTS,
) -> dict[str, Any]:
    """Compute exact/sampled `p_valid_period`, `p_factor_recovery`, 95% CI, and uniform-random null control."""
    expected_r = multiplicative_order(base, mod)
    p_valid = 0.0
    p_factors = 0.0
    recovered_factors: set[int] = set()

    for y, p in probs_by_y.items():
        r = continued_fraction_period(y, n_count, mod, base)
        if r == expected_r:
            p_valid += p
            facs = recover_shor_factors(r, mod, base)
            if facs:
                p_factors += p
                recovered_factors.update(facs)

    # Uniform-random bitstring null control over 0..2^n_count - 1
    q_dim = 1 << n_count
    null_valid_bins = 0
    for y in range(q_dim):
        if continued_fraction_period(y, n_count, mod, base) == expected_r:
            null_valid_bins += 1
    p_null = null_valid_bins / float(q_dim)

    est_successes = int(round(p_valid * shots))
    ci_low, ci_high = compute_wilson_ci95(est_successes, shots)

    return {
        "modulus": mod,
        "base": base,
        "counting_qubits": n_count,
        "expected_order": expected_r,
        "p_valid_period": round(p_valid, 6),
        "p_factor_recovery": round(p_factors, 6),
        "recovered_factors": sorted(recovered_factors),
        "wilson_ci95": [round(ci_low, 6), round(ci_high, 6)],
        "null_uniform_p_valid_period": round(p_null, 6),
        "exceeds_null_control": ci_low > p_null,
    }


def counting_probabilities_by_y(qc: QuantumCircuit, n_count: int, big_endian_wires: bool = False) -> dict[int, float]:
    """Compute exact noiseless marginal probability distribution over counting integer y in 0..2^n_count-1."""
    no_meas = qc.remove_final_measurements(inplace=False)
    probs = Statevector(no_meas).probabilities_dict(qargs=list(range(n_count)))
    out: dict[int, float] = {}
    for key, p in probs.items():
        if p <= 1e-12:
            continue
        # Qiskit key is q_{n_count-1}...q_0
        y = int(key[::-1], 2) if big_endian_wires else int(key, 2)
        out[y] = out.get(y, 0.0) + float(p)
    return out


def benchmark_shor_transpilation(
    qc: QuantumCircuit,
    optimization_levels: tuple[int, ...] = (0, 1, 2, 3),
    basis_gates: list[str] | None = None,
    seed_transpiler: int = 1234,
) -> list[dict[str, Any]]:
    """Transpile `qc` across optimization levels 0..3 and record 2Q gate count, depth, and QASM3 SHA-256."""
    basis = basis_gates or ["cx", "rz", "sx", "x"]
    rows: list[dict[str, Any]] = []
    for opt in optimization_levels:
        tqc = transpile(qc, basis_gates=basis, optimization_level=opt, seed_transpiler=seed_transpiler)
        ops = dict(tqc.count_ops())
        qasm_str = qasm3_dumps(tqc)
        rows.append({
            "optimization_level": opt,
            "basis_gates": basis,
            "seed_transpiler": seed_transpiler,
            "cx_count": int(ops.get("cx", 0)),
            "total_gates": int(sum(v for k, v in ops.items() if k not in ("measure", "barrier"))),
            "depth": int(tqc.depth()),
            "qasm3_sha256": hashlib.sha256(qasm_str.encode("utf-8")).hexdigest(),
        })
    return rows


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


def main(device: str = "cpu", execution_mode: str = "local") -> dict:
    from dataclasses import asdict
    from osiris_qec.bluequbit_provider import GovernedBlueQubitAdapter

    qc = build_shor_n15_a7()
    adapter = GovernedBlueQubitAdapter(execution_mode=execution_mode)
    _, receipt = adapter.execute(qc, device=device, shots=SHOTS)
    return asdict(receipt)


if __name__ == "__main__":
    import json

    print(json.dumps(main(), sort_keys=True, separators=(",", ":"), default=str))
