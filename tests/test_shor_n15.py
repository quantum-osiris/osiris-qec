import sys
from pathlib import Path

from qiskit.quantum_info import Statevector

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hardware"))
from shor_n15_bluequbit import build_shor_n15_a7  # noqa: E402


def test_shor_n15_a7_counting_peaks():
    qc = build_shor_n15_a7().remove_final_measurements(inplace=False)
    probs = Statevector(qc).probabilities_dict(qargs=[0, 1, 2, 3])
    # qiskit keys read q3 q2 q1 q0; big-endian k = 8*q0 + 4*q1 + 2*q2 + q3
    by_k = {int(key[::-1], 2): p for key, p in probs.items() if p > 1e-9}
    assert set(by_k) == {0, 4, 8, 12}
    assert all(abs(p - 0.25) < 1e-9 for p in by_k.values())
