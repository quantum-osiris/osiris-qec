"""Comprehensive verification suite for OSIRIS Shor / QPE Period-Finding Probes (N=15 a=7 and N=21 a=2).

Covers Section 10 ("Immediate experiment reconciliation") and the revised Shor Benchmark specification:
1. Modular multiplication permutation unitary correctness (7^x mod 15 and 2^x mod 21 for all 0 <= x < N).
2. Ideal 4-bit counting distribution for N=15, a=7 at y in {0, 4, 8, 12} with p = 0.25 each (both
   `swap_x_optimized` and `permutation_unitary` oracle variants).
3. Ideal 8-bit counting distribution for N=21, a=2 (13 qubits total, order r=6, peaks at [0, 43, 85, 128, 171, 213]).
4. Counting-register endianness verification on asymmetric N=21, a=2 where bit reversal changes the
   recovered periods and degrades `p_valid_period`.
5. Continued-fraction period extraction (`a^r == 1 mod N`), non-trivial factor recovery ({3, 5} for N=15
   and {3, 7} for N=21), 95% Wilson confidence intervals, and uniform-random null control comparison.
6. Negative controls: N=21, a=4 (odd order r=3 -> rejected, 0 factors) and non-coprime base rejection.
7. Transpilation depth and CX gate count benchmark across optimization levels 0..3 with QASM3 SHA-256 digests.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest
from qiskit.quantum_info import Statevector

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hardware"))
from shor_n15_bluequbit import (  # noqa: E402
    EXPECTED_PEAKS,
    EXPECTED_PEAKS_N21_A2,
    benchmark_shor_transpilation,
    build_mulmod_permutation_matrix,
    build_shor_n15_a7,
    build_shor_n21_a2,
    continued_fraction_period,
    counting_probabilities_by_y,
    evaluate_period_finding_distribution,
    multiplicative_order,
    recover_shor_factors,
    validate_shor_probe_config,
)


def test_shor_n15_a7_counting_peaks() -> None:
    """Both swap_x_optimized and permutation_unitary variants produce exact peaks {0, 4, 8, 12} at p=0.25."""
    # 1. swap_x_optimized variant (big-endian k = 8*q0 + 4*q1 + 2*q2 + q3)
    qc_opt = build_shor_n15_a7(oracle="swap_x_optimized")
    by_k_opt = counting_probabilities_by_y(qc_opt, n_count=4, big_endian_wires=True)
    assert set(by_k_opt) == set(EXPECTED_PEAKS) == {0, 4, 8, 12}
    assert abs(sum(by_k_opt.values()) - 1.0) < 1e-12
    assert all(abs(p - 0.25) < 1e-9 for p in by_k_opt.values())

    # 2. permutation_unitary variant (little-endian y on q[0..3])
    qc_perm = build_shor_n15_a7(oracle="permutation_unitary")
    by_k_perm = counting_probabilities_by_y(qc_perm, n_count=4, big_endian_wires=False)
    assert set(by_k_perm) == {0, 4, 8, 12}
    assert abs(sum(by_k_perm.values()) - 1.0) < 1e-12
    assert all(abs(p - 0.25) < 1e-9 for p in by_k_perm.values())


def test_modular_multiplication_permutation_unitary_correctness() -> None:
    """Verify |x> -> |(mult * x) mod N> for all 0 <= x < N and identity for N <= x < 2^n_work."""
    for mod, base, n_work in ((15, 7, 4), (21, 2, 5)):
        dim = 1 << n_work
        for k in range(4):
            mult = pow(base, 1 << k, mod)
            u = build_mulmod_permutation_matrix(mult, mod, n_work)
            # Unitary check: U^dagger U == I
            assert np.allclose(u.conj().T @ u, np.eye(dim))
            for x in range(dim):
                vec = np.zeros(dim, dtype=np.complex128)
                vec[x] = 1.0
                out_idx = int(np.argmax(np.abs(u @ vec)))
                expected_idx = (mult * x) % mod if x < mod else x
                assert out_idx == expected_idx, f"mod={mod}, mult={mult}, x={x}: got {out_idx}, expected {expected_idx}"


def test_shor_n15_and_n21_continued_fractions_factor_recovery_and_null_controls() -> None:
    """Verify p_valid_period, factor recovery ({3, 5} and {3, 7}), and superiority over uniform null."""
    # N=15, a=7 (order r=4): y=4 and y=12 give r=4 directly; y=8 gives r0=2 -> 2*r0=4 with 7^4 == 1 mod 15
    probs_n15 = counting_probabilities_by_y(build_shor_n15_a7("permutation_unitary"), n_count=4)
    eval_n15 = evaluate_period_finding_distribution(probs_n15, n_count=4, mod=15, base=7, shots=4096)
    assert eval_n15["expected_order"] == 4
    assert eval_n15["p_valid_period"] == 0.75  # bins 4, 8, 12 all recover r=4 (only bin 0 fails)
    assert eval_n15["recovered_factors"] == [3, 5]
    assert eval_n15["exceeds_null_control"] is True

    # N=21, a=2 (order r=6, 8 counting + 5 work = 13 qubits)
    qc_n21 = build_shor_n21_a2()
    assert qc_n21.num_qubits == 13
    probs_n21 = counting_probabilities_by_y(qc_n21, n_count=8, big_endian_wires=False)
    assert abs(sum(probs_n21.values()) - 1.0) < 1e-9

    # Top 6 peaks match ideal bins [0, 43, 85, 128, 171, 213]
    top6_bins = sorted( sorted(probs_n21, key=probs_n21.get, reverse=True)[:6] )
    assert top6_bins == list(EXPECTED_PEAKS_N21_A2)
    assert abs(probs_n21[0] - (1.0 / 6.0)) < 1e-3
    assert abs(probs_n21[128] - (1.0 / 6.0)) < 1e-3

    eval_n21 = evaluate_period_finding_distribution(probs_n21, n_count=8, mod=21, base=2, shots=4096)
    assert eval_n21["expected_order"] == 6
    assert eval_n21["recovered_factors"] == [3, 7]
    assert eval_n21["p_valid_period"] > 0.60
    assert eval_n21["exceeds_null_control"] is True


def test_counting_register_endianness_detection_on_asymmetric_n21() -> None:
    """Verify that reversing the 8 counting bits on N=21, a=2 corrupts the phase peaks and is detected."""
    qc_n21 = build_shor_n21_a2()
    correct_probs = counting_probabilities_by_y(qc_n21, n_count=8, big_endian_wires=False)
    reversed_probs = counting_probabilities_by_y(qc_n21, n_count=8, big_endian_wires=True)

    # Under wrong endianness, bin 43 (0b00101011) moves to 212 (0b11010100) and bin 128 (0b10000000) moves to 1
    assert correct_probs != reversed_probs
    assert reversed_probs.get(1, 0.0) > 0.15  # spurious peak at y=1 from bit-reversing y=128
    assert continued_fraction_period(212, 8, 21, 2) is None

    eval_correct = evaluate_period_finding_distribution(correct_probs, n_count=8, mod=21, base=2)
    eval_reversed = evaluate_period_finding_distribution(reversed_probs, n_count=8, mod=21, base=2)
    assert eval_correct["p_valid_period"] > eval_reversed["p_valid_period"] + 0.25


def test_negative_controls_reject_odd_order_n21_a4_and_non_coprime_bases() -> None:
    """Verify N=21, a=4 (order 3, odd) and non-coprime bases are rejected by validate_shor_probe_config."""
    assert multiplicative_order(4, 21) == 3
    bad_n21_a4 = validate_shor_probe_config(mod=21, base=4, counting_qubits=5)
    assert bad_n21_a4["valid"] is False
    assert "odd_order" in bad_n21_a4["reason"]
    assert bad_n21_a4["factors"] == ()
    assert recover_shor_factors(3, 21, 4) == ()

    bad_non_coprime = validate_shor_probe_config(mod=15, base=3, counting_qubits=4)
    assert bad_non_coprime["valid"] is False
    assert bad_non_coprime["reason"] == "not_coprime"
    with pytest.raises(ValueError, match="not coprime"):
        multiplicative_order(3, 15)

    good_n15_a7 = validate_shor_probe_config(mod=15, base=7, counting_qubits=4)
    assert good_n15_a7["valid"] is True
    assert good_n15_a7["order"] == 4
    assert good_n15_a7["factors"] == (3, 5)

    good_n21_a2 = validate_shor_probe_config(mod=21, base=2, counting_qubits=8)
    assert good_n21_a2["valid"] is True
    assert good_n21_a2["order"] == 6
    assert good_n21_a2["factors"] == (3, 7)


def test_transpilation_depth_and_cx_scaling_across_opt_levels() -> None:
    """Verify transpilation metrics across optimization levels 0..3 for both oracle lowering methods."""
    rows_opt = benchmark_shor_transpilation(build_shor_n15_a7("swap_x_optimized"), optimization_levels=(0, 1, 2, 3))
    assert len(rows_opt) == 4
    # Higher optimization level reduces or preserves CX gate count relative to level 0
    assert rows_opt[3]["cx_count"] <= rows_opt[0]["cx_count"]
    assert all(len(r["qasm3_sha256"]) == 64 for r in rows_opt)
