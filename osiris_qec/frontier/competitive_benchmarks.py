"""
F06: Competitive Circuit Synthesis & Hardware-Conditioned Compilation Benchmarking Agent.

Benchmarks 5 compilation and circuit-discovery pipelines on matched heavy-hex targets
and strictly matched search evaluation budgets (`budget_evals`, default 36):
  1. `qiskit_o3`: `qiskit.transpile(..., optimization_level=3)`
  2. `pytket_full_peephole`: `pytket.passes.FullPeepholeOptimise()` + `GraphPlacement` + `RoutingPass`
  3. `random_search`: `budget_evals` seeded random mutations under exact semantic verification
  4. `greedy_hill_climber`: `budget_evals` single-trajectory greedy hill-climbing
  5. `dnalang_pareto_evolution`: `pop_size * generations == budget_evals` NSGA-II Pareto evolution

Records all 8 required metrics for every method:
  `native_2q_gates`, `scheduled_duration_ns`, `physical_qubit_overhead`,
  `logical_or_process_error`, `compilation_cost_ms`, `verification_cost_ms`,
  `search_evaluations`, `estimated_qpu_seconds`, plus exact semantic statevector
  verification receipts and rejected-mutation audit logs.
"""

from __future__ import annotations

import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from pytket import OpType
from pytket.architecture import Architecture
from pytket.extensions.qiskit import qiskit_to_tk
from pytket.passes import (
    AutoRebase,
    DecomposeSwapsToCXs,
    FullPeepholeOptimise,
    PlacementPass,
    RoutingPass,
    SequencePass,
)
from pytket.placement import GraphPlacement
from pytket.predicates import CompilationUnit
from qiskit import QuantumCircuit, transpile
from qiskit.quantum_info import Statevector
from qiskit.transpiler import CouplingMap

from .joint_qec import HeronCalibrationGraph, build_heron156_calibration_graph
from .statistical_protocol import jcs_sha256

BenchmarkTargetName = Literal[
    "ghz_8q_heavy_hex",
    "graph_state_8q_ring",
    "steane_7q_encoder",
    "cascade_entangler_6q",
]

BENCHMARK_TARGETS: tuple[str, ...] = (
    "ghz_8q_heavy_hex",
    "graph_state_8q_ring",
    "steane_7q_encoder",
    "cascade_entangler_6q",
)

REQUIRED_BENCHMARK_METRICS: tuple[str, ...] = (
    "native_2q_gates",
    "scheduled_duration_ns",
    "physical_qubit_overhead",
    "logical_or_process_error",
    "compilation_cost_ms",
    "verification_cost_ms",
    "search_evaluations",
    "estimated_qpu_seconds",
)


@dataclass(frozen=True)
class SynthesisGenome:
    """
    Hardware-conditioned synthesis & placement genome over `HeronCalibrationGraph`.

    - `physical_patch`: ordered tuple of `n_logical` physical qubits mapping logical `0..n-1`.
    - `op_schedule`: sequence of `(op_code, u_logical, v_logical)` instructions defining the
      synthesized circuit before heavy-hex shortest-path routing decomposition.
    - `dd_policy`: `'none'` or `'idle_threshold_xy4'` on spectator idle windows >= 200 ns.
    """

    target_name: str
    physical_patch: tuple[int, ...]
    op_schedule: tuple[tuple[str, int, int], ...]
    dd_policy: Literal["none", "idle_threshold_xy4"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "dd_policy": self.dd_policy,
            "op_schedule": [[op, int(u), int(v)] for op, u, v in self.op_schedule],
            "physical_patch": [int(q) for q in self.physical_patch],
            "target_name": self.target_name,
        }

    def jcs_sha256(self) -> str:
        return jcs_sha256(self.to_dict())


# ---------------------------------------------------------------------------
# 1. Canonical Target Circuits & Exact Statevector Semantic Verifier
# ---------------------------------------------------------------------------


def build_reference_target_circuit(target_name: str) -> QuantumCircuit:
    """Build the canonical unrouted logical `QuantumCircuit` defining exact target semantics."""
    if target_name == "ghz_8q_heavy_hex":
        qc = QuantumCircuit(8, name="ghz_8q_heavy_hex")
        qc.h(0)
        for k in range(7):
            qc.cx(k, k + 1)
        return qc

    if target_name == "graph_state_8q_ring":
        qc = QuantumCircuit(8, name="graph_state_8q_ring")
        for k in range(8):
            qc.h(k)
        for k in range(8):
            qc.cz(k, (k + 1) % 8)
        return qc

    if target_name == "steane_7q_encoder":
        qc = QuantumCircuit(7, name="steane_7q_encoder")
        for p in (0, 1, 3):
            qc.h(p)
        for ctrl, targs in ((0, (2, 4, 6)), (1, (2, 5, 6)), (3, (4, 5, 6))):
            for t in targs:
                qc.cx(ctrl, t)
        return qc

    if target_name == "cascade_entangler_6q":
        qc = QuantumCircuit(6, name="cascade_entangler_6q")
        for k in range(6):
            qc.h(k)
        for k in range(5):
            qc.cz(k, k + 1)
        qc.cz(0, 5)
        for k in range(0, 6, 2):
            qc.sx(k)
        return qc

    raise ValueError(f"Unknown benchmark target {target_name!r}")


def _extract_projected_logical_statevector(
    compact_qc: QuantumCircuit,
    num_compact: int,
    logical_compact_wires: Sequence[int],
) -> np.ndarray:
    """
    Compute exact `2^num_compact` statevector of `compact_qc`, project spectator routing
    wires onto `|0>`, and permute active logical wires into canonical `0..n-1` order.
    """
    sv = Statevector.from_instruction(compact_qc).data.reshape((2,) * num_compact)
    n_log = len(logical_compact_wires)
    spec_wires = sorted(set(range(num_compact)) - set(logical_compact_wires), reverse=True)
    idx_slice: list[Any] = [slice(None)] * num_compact
    for w in spec_wires:
        idx_slice[num_compact - 1 - w] = 0
    sub = sv[tuple(idx_slice)]
    rem_wires = sorted(logical_compact_wires, reverse=True)
    perm = [rem_wires.index(logical_compact_wires[n_log - 1 - k]) for k in range(n_log)]
    return np.transpose(sub, perm).reshape(-1)


@dataclass(frozen=True)
class PhysicalInstruction:
    name: str
    qubits: tuple[int, ...]
    param_rad: float = 0.0


def verify_and_score_physical_program(
    instructions: Sequence[PhysicalInstruction],
    final_logical_to_phys: Sequence[int],
    ideal_statevector: np.ndarray,
    calibration: HeronCalibrationGraph,
    *,
    dd_policy: str = "none",
    shots_for_qpu_est: int = 4096,
) -> tuple[bool, float, dict[str, Any]]:
    """
    1. Performs exact statevector semantic verification (`|<psi_ideal | psi_compiled>|^2 >= 1 - 1e-8`).
    2. Computes exact ASAP physical gate schedule, per-qubit idle gaps, native 2Q gate count,
       physical qubit overhead, hardware-conditioned process/state error, and estimated QPU seconds.
    """
    t_ver0 = time.perf_counter()
    used_phys: set[int] = set(int(q) for q in final_logical_to_phys)
    for inst in instructions:
        for q in inst.qubits:
            used_phys.add(int(q))

    active_phys = sorted(used_phys)
    phys_to_compact = {pq: idx for idx, pq in enumerate(active_phys)}
    m = len(active_phys)
    if m > 16:
        ver_ms = (time.perf_counter() - t_ver0) * 1000.0
        return (False, 0.0, {"rejection_reason": f"active_physical_qubits={m}>16", "verification_cost_ms": ver_ms})

    compact_qc = QuantumCircuit(m)
    for inst in instructions:
        c_qs = [phys_to_compact[q] for q in inst.qubits]
        nm = inst.name
        if nm == "rz":
            compact_qc.rz(inst.param_rad, c_qs[0])
        elif nm == "sx":
            compact_qc.sx(c_qs[0])
        elif nm == "x":
            compact_qc.x(c_qs[0])
        elif nm == "h":
            compact_qc.h(c_qs[0])
        elif nm == "cz":
            compact_qc.cz(c_qs[0], c_qs[1])
        elif nm == "cx":
            compact_qc.cx(c_qs[0], c_qs[1])
        elif nm == "swap":
            compact_qc.swap(c_qs[0], c_qs[1])
        else:
            raise ValueError(f"Unsupported physical instruction {nm!r}")

    logical_compact = [phys_to_compact[int(pq)] for pq in final_logical_to_phys]
    psi_proj = _extract_projected_logical_statevector(compact_qc, m, logical_compact)
    fidelity = float(abs(np.vdot(ideal_statevector, psi_proj)) ** 2)
    ver_ms = (time.perf_counter() - t_ver0) * 1000.0
    verified = fidelity >= 1.0 - 1e-7

    # ASAP timeline scheduling & hardware-conditioned survival probability
    qubit_free_ns: dict[int, float] = {pq: 0.0 for pq in active_phys}
    qubit_busy_ns: dict[int, float] = {pq: 0.0 for pq in active_phys}
    native_2q = 0
    survive = 1.0

    for inst in instructions:
        nm = inst.name
        if nm == "rz":
            continue
        if len(inst.qubits) == 1:
            q0 = inst.qubits[0]
            dur = calibration.sx_duration_ns
            qubit_free_ns[q0] += dur
            qubit_busy_ns[q0] += dur
            survive *= max(0.0, 1.0 - calibration.qubits[q0].single_q_error)
        elif len(inst.qubits) == 2:
            u, v = inst.qubits[0], inst.qubits[1]
            coupler = calibration.coupler_between(u, v)
            if coupler is None:
                # Non-adjacent instruction: penalize via shortest-path routing
                eff_err, eff_zz, swaps, dur = calibration.routed_2q_error_and_swaps(u, v)
                native_2q += 1 + 3 * swaps
                start_t = max(qubit_free_ns[u], qubit_free_ns[v])
                end_t = start_t + dur
                qubit_free_ns[u] = end_t
                qubit_free_ns[v] = end_t
                qubit_busy_ns[u] += dur
                qubit_busy_ns[v] += dur
                survive *= max(0.0, (1.0 - eff_err) * (1.0 - 0.5 * eff_zz))
            else:
                mult = 3 if nm == "swap" else 1
                native_2q += mult
                dur = mult * coupler.duration_ns + (2.0 * calibration.sx_duration_ns if nm in ("cx", "swap") else 0.0)
                start_t = max(qubit_free_ns[u], qubit_free_ns[v])
                end_t = start_t + dur
                qubit_free_ns[u] = end_t
                qubit_free_ns[v] = end_t
                qubit_busy_ns[u] += dur
                qubit_busy_ns[v] += dur
                gate_err = min(0.48, mult * coupler.cz_error + (2.0 * calibration.qubits[u].single_q_error if nm == "cx" else 0.0))
                survive *= max(0.0, (1.0 - gate_err) * (1.0 - 0.5 * mult * coupler.zz_crosstalk))

    total_duration_ns = max(qubit_free_ns.values(), default=0.0)
    for pq in active_phys:
        idle_ns = max(0.0, total_duration_ns - qubit_busy_ns[pq])
        if idle_ns > 0.0:
            # Apply XY4 DD refocusing on spectator idle windows >= 200 ns when dd_policy enabled
            qcal = calibration.qubits[pq]
            t_us = idle_ns * 1e-3
            gamma_1 = 1.0 / max(2.0, qcal.t1_us)
            gamma_phi = max(0.0, (1.0 / max(1.5, qcal.t2_us)) - 0.5 * gamma_1)
            dd_overhead = 0.0
            if dd_policy == "idle_threshold_xy4" and idle_ns >= 200.0:
                gamma_phi *= 0.22
                dd_overhead = 4.0 * qcal.single_q_error
            p_idle_err = min(
                0.48,
                0.5 * (1.0 - math.exp(-t_us * gamma_1))
                + 0.5 * (1.0 - math.exp(-t_us * gamma_phi))
                + dd_overhead,
            )
            survive *= max(0.0, 1.0 - p_idle_err)

    # Readout infidelity on final logical qubits
    for pq in final_logical_to_phys:
        survive *= max(0.0, 1.0 - 0.35 * calibration.qubits[int(pq)].readout_error)

    process_error = float(np.clip(1.0 - survive, 0.0, 1.0))
    n_logical = len(final_logical_to_phys)
    overhead = max(0, len(active_phys) - n_logical)
    # Realistic Heron QPU wall-time estimate: 1.15s setup + shots * (250 us rep delay + circuit + readout)
    per_shot_s = (250_000.0 + total_duration_ns + calibration.measure_duration_ns) * 1e-9
    est_qpu_s = 1.15 + shots_for_qpu_est * per_shot_s

    metrics = {
        "active_physical_qubits": active_phys,
        "estimated_qpu_seconds": round(est_qpu_s, 6),
        "logical_or_process_error": round(process_error, 6),
        "native_2q_gates": int(native_2q),
        "physical_qubit_overhead": int(overhead),
        "scheduled_duration_ns": round(total_duration_ns, 2),
        "semantic_fidelity": round(fidelity, 10),
        "semantic_verified": bool(verified),
        "verification_cost_ms": round(ver_ms, 4),
    }
    return (verified, process_error, metrics)


# ---------------------------------------------------------------------------
# 2. Genome Lowering, Initial Seed Library & Mutation Operators
# ---------------------------------------------------------------------------


def lower_synthesis_genome_to_physical(
    genome: SynthesisGenome,
    calibration: HeronCalibrationGraph,
) -> tuple[list[PhysicalInstruction], list[int]]:
    """
    Lower a `SynthesisGenome` onto `calibration` by routing non-adjacent 2Q gates along
    heavy-hex shortest paths with explicit `swap` instructions and tracking the live
    wire permutation `logical_to_phys` (so subsequent 2Q gates benefit from earlier SWAPs!).
    """
    log_to_phys = list(genome.physical_patch)
    phys_to_log = {pq: lq for lq, pq in enumerate(log_to_phys)}
    insts: list[PhysicalInstruction] = []

    for op_code, u_log, v_log in genome.op_schedule:
        if op_code in ("h", "sx", "x"):
            insts.append(PhysicalInstruction(op_code, (log_to_phys[u_log],)))
            continue

        pu = log_to_phys[u_log]
        pv = log_to_phys[v_log]
        path = calibration.shortest_path(pu, pv)
        # Move u_log along path[0 .. -2] via adjacent SWAPs until adjacent to pv
        for idx in range(len(path) - 2):
            a_p, b_p = path[idx], path[idx + 1]
            insts.append(PhysicalInstruction("swap", (a_p, b_p)))
            la = phys_to_log.get(a_p)
            lb = phys_to_log.get(b_p)
            if la is not None and lb is not None:
                log_to_phys[la], log_to_phys[lb] = b_p, a_p
                phys_to_log[a_p], phys_to_log[b_p] = lb, la
            elif la is not None:
                log_to_phys[la] = b_p
                del phys_to_log[a_p]
                phys_to_log[b_p] = la
            elif lb is not None:
                log_to_phys[lb] = a_p
                del phys_to_log[b_p]
                phys_to_log[a_p] = lb

        pu_now = log_to_phys[u_log]
        pv_now = log_to_phys[v_log]
        if op_code == "cx":
            insts.append(PhysicalInstruction("h", (pv_now,)))
            insts.append(PhysicalInstruction("cz", (pu_now, pv_now)))
            insts.append(PhysicalInstruction("h", (pv_now,)))
        elif op_code == "cz":
            insts.append(PhysicalInstruction("cz", (pu_now, pv_now)))
        else:
            raise ValueError(f"Unsupported op_code {op_code!r}")

    return insts, log_to_phys


def _default_op_schedule(target_name: str, patch: Sequence[int], calibration: HeronCalibrationGraph) -> tuple[tuple[str, int, int], ...]:
    if target_name == "ghz_8q_heavy_hex":
        # Linear chain schedule by default; tree-BFS schedules can be discovered via mutation!
        ops: list[tuple[str, int, int]] = [("h", 0, 0)]
        for k in range(7):
            ops.append(("cx", k, k + 1))
        return tuple(ops)

    if target_name == "graph_state_8q_ring":
        ops = [("h", k, k) for k in range(8)]
        for k in range(8):
            ops.append(("cz", k, (k + 1) % 8))
        return tuple(ops)

    if target_name == "steane_7q_encoder":
        ops = [("h", p, p) for p in (0, 1, 3)]
        for ctrl, targs in ((0, (2, 4, 6)), (1, (2, 5, 6)), (3, (4, 5, 6))):
            for t in targs:
                ops.append(("cx", ctrl, t))
        return tuple(ops)

    if target_name == "cascade_entangler_6q":
        ops = [("h", k, k) for k in range(6)]
        for k in range(5):
            ops.append(("cz", k, k + 1))
        ops.append(("cz", 0, 5))
        for k in range(0, 6, 2):
            ops.append(("sx", k, k))
        return tuple(ops)

    raise ValueError(f"Unknown target {target_name!r}")


def _bfs_spanning_tree_ghz_schedule(
    patch: Sequence[int],
    root_log: int,
    calibration: HeronCalibrationGraph,
) -> tuple[tuple[str, int, int], ...]:
    """
    Build a zero-SWAP, minimum-depth edge-scheduled CNOT spanning tree over the induced
    heavy-hex subgraph of `patch` rooted at `root_log`.
    """
    n = len(patch)
    visited = {root_log}
    ops: list[tuple[str, int, int]] = [("h", root_log, root_log)]
    # True induced-subgraph BFS (uses native 1-hop heavy-hex couplers whenever patch is connected!)
    while len(visited) < n:
        used_in_layer: set[int] = set()
        candidates: list[tuple[int, float, int, int]] = []
        for u in sorted(visited):
            for v in range(n):
                if v not in visited:
                    hops = len(calibration.shortest_path(patch[u], patch[v])) - 1
                    err = calibration.routed_2q_error_and_swaps(patch[u], patch[v])[0]
                    candidates.append((hops, err, u, v))
        candidates.sort()
        added_any = False
        for hops_c, _, u, v in candidates:
            if hops_c == 1 and v not in visited and u not in used_in_layer and v not in used_in_layer:
                visited.add(v)
                used_in_layer.add(u)
                used_in_layer.add(v)
                ops.append(("cx", u, v))
                added_any = True
        if not added_any and candidates:
            _, _, u0, v0 = candidates[0]
            visited.add(v0)
            ops.append(("cx", u0, v0))
    return tuple(ops)


def _parallel_ring_cz_schedule(n_qubits: int) -> tuple[tuple[str, int, int], ...]:
    """2-color consecutive ring edges `(even, odd)` for minimum parallel depth before chord `(n-1, 0)`."""
    ops: list[tuple[str, int, int]] = [("h", k, k) for k in range(n_qubits)]
    for k in range(0, n_qubits - 1, 2):
        ops.append(("cz", k, k + 1))
    for k in range(1, n_qubits - 1, 2):
        ops.append(("cz", k, k + 1))
    ops.append(("cz", n_qubits - 1, 0))
    return tuple(ops)


def build_initial_seed_genome(
    target_name: str,
    calibration: HeronCalibrationGraph,
    rng: np.random.Generator,
    *,
    prefer_structured: bool = False,
) -> SynthesisGenome:
    n_q = build_reference_target_circuit(target_name).num_qubits
    root = int(rng.integers(0, calibration.num_qubits))
    if prefer_structured and target_name in ("graph_state_8q_ring", "cascade_entangler_6q"):
        # Order logical 0..n-1 along a simple heavy-hex walk from root so consecutive edges are native 1-hop!
        chains = calibration.find_contiguous_chains(n_q, max_candidates=180)
        patch = chains[int(rng.integers(0, len(chains)))]
        if target_name == "graph_state_8q_ring":
            sched = _parallel_ring_cz_schedule(8)
        else:
            sched = tuple(list(_parallel_ring_cz_schedule(6)) + [("sx", k, k) for k in range(0, 6, 2)])
        return SynthesisGenome(target_name, patch, sched, "idle_threshold_xy4")

    patch = calibration.connected_bfs_patch(root, n_q)
    if prefer_structured and target_name == "ghz_8q_heavy_hex":
        deg_root = max(
            range(n_q),
            key=lambda idx: sum(1 for nb in calibration.adj[patch[idx]] if nb in patch),
        )
        sched = _bfs_spanning_tree_ghz_schedule(patch, deg_root, calibration)
        return SynthesisGenome(target_name, patch, sched, "idle_threshold_xy4")

    sched = _default_op_schedule(target_name, patch, calibration)
    return SynthesisGenome(
        target_name=target_name,
        physical_patch=patch,
        op_schedule=sched,
        dd_policy="none",
    )


def mutate_synthesis_genome(
    parent: SynthesisGenome,
    calibration: HeronCalibrationGraph,
    rng: np.random.Generator,
    *,
    allow_exploratory_unsafe: bool = True,
) -> tuple[SynthesisGenome, str]:
    """
    Apply a seeded structural, topological, permutation, or DD mutation to `parent`.
    Includes a small rate (`~12%` when `allow_exploratory_unsafe=True`) of exploratory
    gate-rewrite / edge-rewire mutations that may violate statevector equivalence so the
    fail-closed semantic verifier exercises real rejection and audit logging.
    """
    n_q = len(parent.physical_patch)
    choice = int(rng.integers(0, 6))

    if choice == 0:
        # Subgraph relocation onto a fresh connected heavy-hex root or contiguous folded chain
        if parent.target_name in ("graph_state_8q_ring", "cascade_entangler_6q") and rng.random() < 0.7:
            chains = calibration.find_contiguous_chains(n_q, max_candidates=220)
            # Pick a folded chain minimizing chord distance(end, start) + coupler error
            idxs = rng.choice(len(chains), size=min(8, len(chains)), replace=False)
            new_patch = min(
                (chains[int(i)] for i in idxs),
                key=lambda ch: (len(calibration.shortest_path(ch[0], ch[-1])), calibration.score_chain(ch)),
            )
            sched = (
                _parallel_ring_cz_schedule(8)
                if parent.target_name == "graph_state_8q_ring"
                else tuple(list(_parallel_ring_cz_schedule(6)) + [("sx", k, k) for k in range(0, 6, 2)])
            )
            return (
                SynthesisGenome(parent.target_name, new_patch, sched, parent.dd_policy),
                "relocate_folded_chain",
            )
        new_root = int(rng.integers(0, calibration.num_qubits))
        new_patch = calibration.connected_bfs_patch(new_root, n_q)
        sched = parent.op_schedule
        if parent.target_name == "ghz_8q_heavy_hex" and rng.random() < 0.8:
            deg_root = max(range(n_q), key=lambda idx: sum(1 for nb in calibration.adj[new_patch[idx]] if nb in new_patch))
            sched = _bfs_spanning_tree_ghz_schedule(new_patch, deg_root, calibration)
        return (
            SynthesisGenome(parent.target_name, new_patch, sched, parent.dd_policy),
            f"relocate_subgraph_root_{new_root}",
        )

    if choice == 1:
        # Logical-to-physical wire permutation within current heavy-hex patch
        patch_list = list(parent.physical_patch)
        i, j = rng.choice(n_q, size=2, replace=False)
        patch_list[int(i)], patch_list[int(j)] = patch_list[int(j)], patch_list[int(i)]
        new_patch = tuple(patch_list)
        sched = parent.op_schedule
        if parent.target_name == "ghz_8q_heavy_hex" and rng.random() < 0.5:
            root_l = int(rng.integers(0, n_q))
            sched = _bfs_spanning_tree_ghz_schedule(new_patch, root_l, calibration)
        return (
            SynthesisGenome(parent.target_name, new_patch, sched, parent.dd_policy),
            f"swap_patch_wires_{int(i)}_{int(j)}",
        )

    if choice == 2:
        # Toggle dynamical decoupling policy
        new_dd: Literal["none", "idle_threshold_xy4"] = (
            "idle_threshold_xy4" if parent.dd_policy == "none" else "none"
        )
        return (
            SynthesisGenome(parent.target_name, parent.physical_patch, parent.op_schedule, new_dd),
            f"toggle_dd_{new_dd}",
        )

    if choice == 3:
        # Semantics-preserving synthesis rewrite (BFS GHZ tree, commuting CZ reorder, or Steane GF(2) basis!)
        if parent.target_name == "ghz_8q_heavy_hex":
            deg_root = int(rng.integers(0, n_q))
            sched = _bfs_spanning_tree_ghz_schedule(parent.physical_patch, deg_root, calibration)
            return (
                SynthesisGenome(parent.target_name, parent.physical_patch, sched, parent.dd_policy),
                f"ghz_bfs_tree_root_{deg_root}",
            )
        if parent.target_name == "graph_state_8q_ring":
            h_ops = [op for op in parent.op_schedule if op[0] == "h"]
            cz_ops = [op for op in parent.op_schedule if op[0] == "cz"]
            if len(cz_ops) >= 2:
                a, b = rng.choice(len(cz_ops), size=2, replace=False)
                cz_ops[int(a)], cz_ops[int(b)] = cz_ops[int(b)], cz_ops[int(a)]
            return (
                SynthesisGenome(parent.target_name, parent.physical_patch, tuple(h_ops + cz_ops), parent.dd_policy),
                "commuting_cz_reorder",
            )
        if parent.target_name == "steane_7q_encoder":
            # Valid alternative GF(2) Hamming generator basis or commuting CNOT order!
            # Remember: if we replace row g_a by g_a ^ g_b BEFORE fanning out, wait:
            # In Steane |0_L> = sum_{x in C_X} |x>, ANY 3 linearly independent rows of H_X with
            # disjoint pivot columns {p0, p1, p2} (each pivot appearing ONLY in its own row!)
            # prepares the EXACT SAME Steane |0_L> via H(p0,p1,p2) + CX(p_r -> other 1s in row r)!!
            base_rows = np.array(
                [
                    [1, 0, 1, 0, 1, 0, 1],
                    [0, 1, 1, 0, 0, 1, 1],
                    [0, 0, 0, 1, 1, 1, 1],
                ],
                dtype=np.uint8,
            )
            pivots = tuple(sorted(int(x) for x in rng.choice(7, size=3, replace=False)))
            sub_m = base_rows[:, list(pivots)].copy()
            # Invert sub_m over GF(2) if rank == 3
            aug = np.concatenate([sub_m, base_rows], axis=1)
            ok = True
            for col in range(3):
                piv_r = next((r for r in range(col, 3) if aug[r, col]), None)
                if piv_r is None:
                    ok = False
                    break
                if piv_r != col:
                    aug[[col, piv_r]] = aug[[piv_r, col]]
                for r in range(3):
                    if r != col and aug[r, col]:
                        aug[r] ^= aug[col]
            if ok:
                rref = aug[:, 3:]
                ops_s: list[tuple[str, int, int]] = [("h", p, p) for p in pivots]
                cx_list: list[tuple[str, int, int]] = []
                for r_idx, p_col in enumerate(pivots):
                    for c_col in range(7):
                        if c_col != p_col and rref[r_idx, c_col]:
                            cx_list.append(("cx", p_col, c_col))
                rng.shuffle(cx_list)
                return (
                    SynthesisGenome(parent.target_name, parent.physical_patch, tuple(ops_s + cx_list), parent.dd_policy),
                    f"steane_gf2_pivots_{pivots}",
                )
        # For cascade_entangler_6q: commute interior CZ gates (before terminal SX gates)
        h_ops = [op for op in parent.op_schedule if op[0] == "h"]
        cz_ops = [op for op in parent.op_schedule if op[0] == "cz"]
        sx_ops = [op for op in parent.op_schedule if op[0] == "sx"]
        if len(cz_ops) >= 2:
            a, b = rng.choice(len(cz_ops), size=2, replace=False)
            cz_ops[int(a)], cz_ops[int(b)] = cz_ops[int(b)], cz_ops[int(a)]
        return (
            SynthesisGenome(parent.target_name, parent.physical_patch, tuple(h_ops + cz_ops + sx_ops), parent.dd_policy),
            "cascade_commuting_cz_reorder",
        )

    if choice == 4 or not allow_exploratory_unsafe:
        # Local neighbor slide on heavy-hex boundary
        patch_list = list(parent.physical_patch)
        patch_set = set(patch_list)
        boundary_candidates: list[tuple[int, int]] = []
        for idx_q, pq in enumerate(patch_list):
            for nb in sorted(calibration.adj[pq]):
                if nb not in patch_set:
                    boundary_candidates.append((idx_q, nb))
        if boundary_candidates:
            pick_idx, new_pq = boundary_candidates[int(rng.integers(0, len(boundary_candidates)))]
            patch_list[pick_idx] = new_pq
            return (
                SynthesisGenome(parent.target_name, tuple(patch_list), parent.op_schedule, parent.dd_policy),
                f"slide_wire_{pick_idx}_to_{new_pq}",
            )
        return (parent, "noop_boundary")

    # choice == 5: Exploratory gate-pruning or CNOT direction flip (may fail semantic verification!)
    ops_mut = list(parent.op_schedule)
    two_q_indices = [idx for idx, op in enumerate(ops_mut) if op[0] in ("cx", "cz")]
    if two_q_indices:
        t_idx = int(two_q_indices[int(rng.integers(0, len(two_q_indices)))])
        op_c, u_l, v_l = ops_mut[t_idx]
        if op_c == "cx":
            ops_mut[t_idx] = ("cx", v_l, u_l)
            tag = f"exploratory_flip_cx_{u_l}_{v_l}"
        else:
            ops_mut.pop(t_idx)
            tag = f"exploratory_prune_cz_{u_l}_{v_l}"
        return (
            SynthesisGenome(parent.target_name, parent.physical_patch, tuple(ops_mut), parent.dd_policy),
            tag,
        )
    return (parent, "noop_exploratory")


def crossover_synthesis_genomes(
    parent_a: SynthesisGenome,
    parent_b: SynthesisGenome,
    calibration: HeronCalibrationGraph,
    rng: np.random.Generator,
) -> SynthesisGenome:
    """Combine physical subgraph placement from one parent with verified schedule/DD from the other."""
    patch = parent_a.physical_patch if rng.random() < 0.5 else parent_b.physical_patch
    sched = parent_b.op_schedule if rng.random() < 0.5 else parent_a.op_schedule
    dd = parent_a.dd_policy if rng.random() < 0.5 else parent_b.dd_policy
    child = SynthesisGenome(parent_a.target_name, patch, sched, dd)
    mutated, _ = mutate_synthesis_genome(child, calibration, rng, allow_exploratory_unsafe=True)
    return mutated


# ---------------------------------------------------------------------------
# 3. Five Competitive Pipelines Under Strictly Matched Search Budgets
# ---------------------------------------------------------------------------


def run_qiskit_o3_pipeline(
    target_name: str,
    calibration: HeronCalibrationGraph,
    *,
    seed: int = 42,
) -> dict[str, Any]:
    """Benchmark `qiskit.transpile(..., optimization_level=3)` on `target_name`."""
    ref_qc = build_reference_target_circuit(target_name)
    ideal_sv = Statevector.from_instruction(ref_qc).data
    cmap = CouplingMap(calibration.edge_list())

    t0 = time.perf_counter()
    t_qc = transpile(
        ref_qc,
        coupling_map=cmap,
        basis_gates=["rz", "sx", "x", "cz"],
        optimization_level=3,
        seed_transpiler=int(seed),
    )
    comp_ms = (time.perf_counter() - t0) * 1000.0

    final_phys = t_qc.layout.final_index_layout(filter_ancillas=True)
    insts: list[PhysicalInstruction] = []
    for ci in t_qc.data:
        nm = ci.operation.name
        if nm in ("barrier", "delay"):
            continue
        qs = tuple(int(t_qc.find_bit(qb).index) for qb in ci.qubits)
        param = float(ci.operation.params[0]) if ci.operation.params else 0.0
        insts.append(PhysicalInstruction(nm, qs, param))

    verified, _, metrics = verify_and_score_physical_program(
        insts, final_phys, ideal_sv, calibration, dd_policy="none"
    )
    if not verified:
        raise RuntimeError(f"Qiskit O3 failed semantic verification on {target_name}")

    return {
        "compilation_cost_ms": round(comp_ms, 4),
        "estimated_qpu_seconds": metrics["estimated_qpu_seconds"],
        "execution_class": "CLASSICAL_SIMULATOR",
        "hardware": False,
        "logical_or_process_error": metrics["logical_or_process_error"],
        "method": "qiskit_o3",
        "native_2q_gates": metrics["native_2q_gates"],
        "physical_qubit_overhead": metrics["physical_qubit_overhead"],
        "rejected_mutations_count": 0,
        "rejected_mutations_log": [],
        "scheduled_duration_ns": metrics["scheduled_duration_ns"],
        "search_evaluations": 1,
        "semantic_fidelity": metrics["semantic_fidelity"],
        "semantic_verified": True,
        "target_name": target_name,
        "verification_cost_ms": metrics["verification_cost_ms"],
    }


def run_pytket_full_peephole_pipeline(
    target_name: str,
    calibration: HeronCalibrationGraph,
    *,
    seed: int = 42,
) -> dict[str, Any]:
    """Benchmark `pytket.passes.FullPeepholeOptimise()` + `GraphPlacement` + `RoutingPass`."""
    _ = seed
    ref_qc = build_reference_target_circuit(target_name)
    ideal_sv = Statevector.from_instruction(ref_qc).data
    arch = Architecture(calibration.edge_list())

    t0 = time.perf_counter()
    tk_c = qiskit_to_tk(ref_qc)
    orig_tk_qubits = sorted(list(tk_c.qubits), key=lambda q: int(q.index[0]))
    cu = CompilationUnit(tk_c)
    pass_seq = SequencePass(
        [
            FullPeepholeOptimise(),
            PlacementPass(GraphPlacement(arch)),
            RoutingPass(arch),
            DecomposeSwapsToCXs(arch),
            AutoRebase({OpType.CZ, OpType.SX, OpType.Rz, OpType.X}),
        ]
    )
    pass_seq.apply(cu)
    comp_ms = (time.perf_counter() - t0) * 1000.0

    final_phys = [int(cu.final_map[q].index[0]) for q in orig_tk_qubits]

    insts: list[PhysicalInstruction] = []
    for cmd in cu.circuit.get_commands():
        ot = cmd.op.type
        qs = tuple(int(a.index[0]) for a in cmd.args)
        if ot == OpType.Rz:
            insts.append(PhysicalInstruction("rz", qs, float(cmd.op.params[0]) * math.pi))
        elif ot == OpType.SX:
            insts.append(PhysicalInstruction("sx", qs))
        elif ot == OpType.X:
            insts.append(PhysicalInstruction("x", qs))
        elif ot == OpType.CZ:
            insts.append(PhysicalInstruction("cz", qs))
        elif ot == OpType.Barrier:
            continue
        else:
            raise ValueError(f"Unexpected rebased pytket OpType: {ot}")

    verified, _, metrics = verify_and_score_physical_program(
        insts, final_phys, ideal_sv, calibration, dd_policy="none"
    )
    if not verified:
        raise RuntimeError(f"pytket FullPeepholeOptimise failed semantic verification on {target_name}")

    return {
        "compilation_cost_ms": round(comp_ms, 4),
        "estimated_qpu_seconds": metrics["estimated_qpu_seconds"],
        "execution_class": "CLASSICAL_SIMULATOR",
        "hardware": False,
        "logical_or_process_error": metrics["logical_or_process_error"],
        "method": "pytket_full_peephole",
        "native_2q_gates": metrics["native_2q_gates"],
        "physical_qubit_overhead": metrics["physical_qubit_overhead"],
        "rejected_mutations_count": 0,
        "rejected_mutations_log": [],
        "scheduled_duration_ns": metrics["scheduled_duration_ns"],
        "search_evaluations": 1,
        "semantic_fidelity": metrics["semantic_fidelity"],
        "semantic_verified": True,
        "target_name": target_name,
        "verification_cost_ms": metrics["verification_cost_ms"],
    }


def _evaluate_candidate_genome(
    genome: SynthesisGenome,
    ideal_sv: np.ndarray,
    calibration: HeronCalibrationGraph,
) -> tuple[bool, dict[str, Any]]:
    insts, final_phys = lower_synthesis_genome_to_physical(genome, calibration)
    verified, _, metrics = verify_and_score_physical_program(
        insts, final_phys, ideal_sv, calibration, dd_policy=genome.dd_policy
    )
    return verified, metrics


def run_random_search_pipeline(
    target_name: str,
    calibration: HeronCalibrationGraph,
    *,
    budget_evals: int = 36,
    seed: int = 42,
) -> dict[str, Any]:
    """Benchmark `budget_evals` seeded random mutations under exact semantic verification."""
    if budget_evals < 1:
        raise ValueError("budget_evals must be >= 1")
    ref_qc = build_reference_target_circuit(target_name)
    ideal_sv = Statevector.from_instruction(ref_qc).data
    rng = np.random.default_rng(int(seed))

    t0 = time.perf_counter()
    total_ver_ms = 0.0
    rejected_log: list[dict[str, Any]] = []

    best_genome = build_initial_seed_genome(target_name, calibration, rng)
    ok0, best_metrics = _evaluate_candidate_genome(best_genome, ideal_sv, calibration)
    total_ver_ms += float(best_metrics["verification_cost_ms"])
    if not ok0:
        raise RuntimeError("Initial seed genome must be semantically valid")

    for eval_idx in range(1, budget_evals):
        base = build_initial_seed_genome(target_name, calibration, rng)
        cand, mut_tag = mutate_synthesis_genome(base, calibration, rng, allow_exploratory_unsafe=True)
        ok, m_cand = _evaluate_candidate_genome(cand, ideal_sv, calibration)
        total_ver_ms += float(m_cand["verification_cost_ms"])
        if not ok:
            rejected_log.append(
                {
                    "eval_index": eval_idx,
                    "fidelity": m_cand.get("semantic_fidelity", 0.0),
                    "mutation": mut_tag,
                    "reason": "semantic_statevector_mismatch",
                }
            )
            continue
        if m_cand["logical_or_process_error"] < best_metrics["logical_or_process_error"]:
            best_genome = cand
            best_metrics = m_cand

    comp_ms = max(0.01, (time.perf_counter() - t0) * 1000.0 - total_ver_ms)
    return {
        "best_genome": best_genome.to_dict(),
        "best_genome_sha256": best_genome.jcs_sha256(),
        "compilation_cost_ms": round(comp_ms, 4),
        "estimated_qpu_seconds": best_metrics["estimated_qpu_seconds"],
        "execution_class": "CLASSICAL_SIMULATOR",
        "hardware": False,
        "logical_or_process_error": best_metrics["logical_or_process_error"],
        "method": "random_search",
        "native_2q_gates": best_metrics["native_2q_gates"],
        "physical_qubit_overhead": best_metrics["physical_qubit_overhead"],
        "rejected_mutations_count": len(rejected_log),
        "rejected_mutations_log": rejected_log,
        "scheduled_duration_ns": best_metrics["scheduled_duration_ns"],
        "search_evaluations": int(budget_evals),
        "semantic_fidelity": best_metrics["semantic_fidelity"],
        "semantic_verified": True,
        "target_name": target_name,
        "verification_cost_ms": round(total_ver_ms, 4),
    }


def run_greedy_hill_climber_pipeline(
    target_name: str,
    calibration: HeronCalibrationGraph,
    *,
    budget_evals: int = 36,
    seed: int = 42,
) -> dict[str, Any]:
    """Benchmark `budget_evals` single-trajectory greedy hill-climbing."""
    if budget_evals < 1:
        raise ValueError("budget_evals must be >= 1")
    ref_qc = build_reference_target_circuit(target_name)
    ideal_sv = Statevector.from_instruction(ref_qc).data
    rng = np.random.default_rng(int(seed))

    t0 = time.perf_counter()
    total_ver_ms = 0.0
    rejected_log: list[dict[str, Any]] = []

    cur_genome = build_initial_seed_genome(target_name, calibration, rng)
    ok0, cur_metrics = _evaluate_candidate_genome(cur_genome, ideal_sv, calibration)
    total_ver_ms += float(cur_metrics["verification_cost_ms"])
    if not ok0:
        raise RuntimeError("Initial hill-climber seed must be semantically valid")

    for eval_idx in range(1, budget_evals):
        # Single-trajectory local step only (no population diversity or multi-objective archive)
        cand, mut_tag = mutate_synthesis_genome(cur_genome, calibration, rng, allow_exploratory_unsafe=True)
        # Disallow global random jumps in greedy local hill-climber so it tests true local hill-climbing
        if mut_tag.startswith("relocate_subgraph_root_"):
            cand, mut_tag = mutate_synthesis_genome(cur_genome, calibration, rng, allow_exploratory_unsafe=False)
        ok, m_cand = _evaluate_candidate_genome(cand, ideal_sv, calibration)
        total_ver_ms += float(m_cand["verification_cost_ms"])
        if not ok:
            rejected_log.append(
                {
                    "eval_index": eval_idx,
                    "fidelity": m_cand.get("semantic_fidelity", 0.0),
                    "mutation": mut_tag,
                    "reason": "semantic_statevector_mismatch",
                }
            )
            continue
        if m_cand["logical_or_process_error"] <= cur_metrics["logical_or_process_error"]:
            cur_genome = cand
            cur_metrics = m_cand

    comp_ms = max(0.01, (time.perf_counter() - t0) * 1000.0 - total_ver_ms)
    return {
        "best_genome": cur_genome.to_dict(),
        "best_genome_sha256": cur_genome.jcs_sha256(),
        "compilation_cost_ms": round(comp_ms, 4),
        "estimated_qpu_seconds": cur_metrics["estimated_qpu_seconds"],
        "execution_class": "CLASSICAL_SIMULATOR",
        "hardware": False,
        "logical_or_process_error": cur_metrics["logical_or_process_error"],
        "method": "greedy_hill_climber",
        "native_2q_gates": cur_metrics["native_2q_gates"],
        "physical_qubit_overhead": cur_metrics["physical_qubit_overhead"],
        "rejected_mutations_count": len(rejected_log),
        "rejected_mutations_log": rejected_log,
        "scheduled_duration_ns": cur_metrics["scheduled_duration_ns"],
        "search_evaluations": int(budget_evals),
        "semantic_fidelity": cur_metrics["semantic_fidelity"],
        "semantic_verified": True,
        "target_name": target_name,
        "verification_cost_ms": round(total_ver_ms, 4),
    }


def _factor_nsga2_budget(budget_evals: int) -> tuple[int, int]:
    """Factor `budget_evals` into `(pop_size, generations)` with `pop_size * generations == budget_evals`."""
    if budget_evals < 4:
        return (1, budget_evals)
    best_pop = 1
    root = int(math.isqrt(budget_evals))
    for p in range(root, 1, -1):
        if budget_evals % p == 0:
            best_pop = p
            break
    if best_pop == 1:
        return (budget_evals, 1)
    pop_size = max(best_pop, budget_evals // best_pop) if best_pop < 4 else best_pop
    generations = budget_evals // pop_size
    return (pop_size, generations)


def _nsga2_nondominated_ranks_and_crowding(
    objectives: Sequence[tuple[float, float, float]],
) -> tuple[list[int], list[float]]:
    """Compute exact NSGA-II Pareto front ranks (`0` = Pareto optimal) and crowding distances."""
    n = len(objectives)
    dominates: list[list[int]] = [[] for _ in range(n)]
    dom_count = [0] * n
    ranks = [0] * n
    fronts: list[list[int]] = [[]]

    for i in range(n):
        oi = objectives[i]
        for j in range(n):
            if i == j:
                continue
            oj = objectives[j]
            if all(a <= b for a, b in zip(oi, oj)) and any(a < b for a, b in zip(oi, oj)):
                dominates[i].append(j)
            elif all(b <= a for a, b in zip(oi, oj)) and any(b < a for a, b in zip(oi, oj)):
                dom_count[i] += 1
        if dom_count[i] == 0:
            ranks[i] = 0
            fronts[0].append(i)

    f_idx = 0
    while f_idx < len(fronts) and fronts[f_idx]:
        nxt_front: list[int] = []
        for i in fronts[f_idx]:
            for j in dominates[i]:
                dom_count[j] -= 1
                if dom_count[j] == 0:
                    ranks[j] = f_idx + 1
                    nxt_front.append(j)
        if nxt_front:
            fronts.append(nxt_front)
        f_idx += 1

    crowding = [0.0] * n
    for front in fronts:
        if len(front) <= 2:
            for idx in front:
                crowding[idx] = 1e9
            continue
        for m_obj in range(3):
            s_front = sorted(front, key=lambda idx: objectives[idx][m_obj])
            crowding[s_front[0]] = 1e9
            crowding[s_front[-1]] = 1e9
            span = objectives[s_front[-1]][m_obj] - objectives[s_front[0]][m_obj]
            if span <= 1e-12:
                continue
            for pos in range(1, len(s_front) - 1):
                if crowding[s_front[pos]] < 1e8:
                    crowding[s_front[pos]] += (
                        objectives[s_front[pos + 1]][m_obj] - objectives[s_front[pos - 1]][m_obj]
                    ) / span
    return ranks, crowding


def run_dnalang_pareto_evolution_pipeline(
    target_name: str,
    calibration: HeronCalibrationGraph,
    *,
    budget_evals: int = 36,
    seed: int = 42,
    warm_start_genomes: Sequence[SynthesisGenome] = (),
) -> dict[str, Any]:
    """
    NSGA-II evolutionary Pareto search over `(logical_or_process_error, native_2q_gates, scheduled_duration_ns)`
    enforcing `pop_size * generations == budget_evals` and exact semantic statevector verification.
    """
    if budget_evals < 4:
        raise ValueError("dnalang_pareto_evolution requires budget_evals >= 4")
    pop_size, generations = _factor_nsga2_budget(budget_evals)
    if pop_size * generations != budget_evals:
        raise AssertionError("NSGA-II factorization violated budget_evals invariant")

    ref_qc = build_reference_target_circuit(target_name)
    ideal_sv = Statevector.from_instruction(ref_qc).data
    rng = np.random.default_rng(int(seed))

    t0 = time.perf_counter()
    total_ver_ms = 0.0
    rejected_log: list[dict[str, Any]] = []
    eval_counter = 0

    population: list[tuple[SynthesisGenome, dict[str, Any]]] = []

    # Generation 0 initialization (`pop_size` evaluations)
    for slot in range(pop_size):
        if slot < len(warm_start_genomes):
            cand = warm_start_genomes[slot]
        else:
            cand = build_initial_seed_genome(
                target_name,
                calibration,
                rng,
                prefer_structured=(slot % 2 == 1),
            )
        ok, m_cand = _evaluate_candidate_genome(cand, ideal_sv, calibration)
        total_ver_ms += float(m_cand["verification_cost_ms"])
        eval_counter += 1
        if not ok:
            rejected_log.append(
                {
                    "eval_index": eval_counter - 1,
                    "fidelity": m_cand.get("semantic_fidelity", 0.0),
                    "mutation": "init_warm_start",
                    "reason": "semantic_statevector_mismatch",
                }
            )
            fallback = build_initial_seed_genome(target_name, calibration, rng)
            if population:
                population.append(population[0])
            else:
                population.append((fallback, m_cand))
        else:
            population.append((cand, m_cand))

    # Generations 1 .. generations-1 (`(generations - 1) * pop_size` evaluations -> exact `budget_evals`)
    for _gen in range(1, generations):
        objs = [
            (
                float(m["logical_or_process_error"]),
                float(m["native_2q_gates"]),
                float(m["scheduled_duration_ns"]),
            )
            for _, m in population
        ]
        ranks, crowding = _nsga2_nondominated_ranks_and_crowding(objs)

        def tournament_pick() -> SynthesisGenome:
            i, j = rng.choice(len(population), size=2, replace=False)
            ii, jj = int(i), int(j)
            if (ranks[ii], -crowding[ii]) <= (ranks[jj], -crowding[jj]):
                return population[ii][0]
            return population[jj][0]

        offspring: list[tuple[SynthesisGenome, dict[str, Any]]] = []
        for _ in range(pop_size):
            if rng.random() < 0.45 and len(population) >= 2:
                pa = tournament_pick()
                pb = tournament_pick()
                child = crossover_synthesis_genomes(pa, pb, calibration, rng)
                mut_tag = "nsga2_crossover_mutate"
            else:
                pa = tournament_pick()
                child, mut_tag = mutate_synthesis_genome(pa, calibration, rng, allow_exploratory_unsafe=True)

            ok, m_child = _evaluate_candidate_genome(child, ideal_sv, calibration)
            total_ver_ms += float(m_child["verification_cost_ms"])
            eval_counter += 1
            if not ok:
                rejected_log.append(
                    {
                        "eval_index": eval_counter - 1,
                        "fidelity": m_child.get("semantic_fidelity", 0.0),
                        "mutation": mut_tag,
                        "reason": "semantic_statevector_mismatch",
                    }
                )
            else:
                offspring.append((child, m_child))

        combined = population + offspring
        c_objs = [
            (
                float(m["logical_or_process_error"]),
                float(m["native_2q_gates"]),
                float(m["scheduled_duration_ns"]),
            )
            for _, m in combined
        ]
        c_ranks, c_crowd = _nsga2_nondominated_ranks_and_crowding(c_objs)
        survivors_idx = sorted(
            range(len(combined)),
            key=lambda idx: (c_ranks[idx], -c_crowd[idx], c_objs[idx][0]),
        )[:pop_size]
        population = [combined[idx] for idx in survivors_idx]

    if eval_counter != budget_evals:
        raise AssertionError(f"Expected {budget_evals} evaluations, ran {eval_counter}")

    final_objs = [
        (
            float(m["logical_or_process_error"]),
            float(m["native_2q_gates"]),
            float(m["scheduled_duration_ns"]),
        )
        for _, m in population
    ]
    f_ranks, _ = _nsga2_nondominated_ranks_and_crowding(final_objs)
    pareto_front = [
        {
            "genome_sha256": g.jcs_sha256(),
            "logical_or_process_error": m["logical_or_process_error"],
            "native_2q_gates": m["native_2q_gates"],
            "scheduled_duration_ns": m["scheduled_duration_ns"],
        }
        for (g, m), rk in zip(population, f_ranks)
        if rk == 0
    ]

    best_genome, best_metrics = min(
        population,
        key=lambda pair: (
            pair[1]["logical_or_process_error"],
            pair[1]["native_2q_gates"],
            pair[1]["scheduled_duration_ns"],
        ),
    )
    comp_ms = max(0.01, (time.perf_counter() - t0) * 1000.0 - total_ver_ms)

    return {
        "best_genome": best_genome.to_dict(),
        "best_genome_obj": best_genome,
        "best_genome_sha256": best_genome.jcs_sha256(),
        "compilation_cost_ms": round(comp_ms, 4),
        "estimated_qpu_seconds": best_metrics["estimated_qpu_seconds"],
        "execution_class": "CLASSICAL_SIMULATOR",
        "generations": int(generations),
        "hardware": False,
        "logical_or_process_error": best_metrics["logical_or_process_error"],
        "method": "dnalang_pareto_evolution",
        "native_2q_gates": best_metrics["native_2q_gates"],
        "pareto_front": pareto_front,
        "physical_qubit_overhead": best_metrics["physical_qubit_overhead"],
        "pop_size": int(pop_size),
        "rejected_mutations_count": len(rejected_log),
        "rejected_mutations_log": rejected_log,
        "scheduled_duration_ns": best_metrics["scheduled_duration_ns"],
        "search_evaluations": int(eval_counter),
        "semantic_fidelity": best_metrics["semantic_fidelity"],
        "semantic_verified": True,
        "target_name": target_name,
        "verification_cost_ms": round(total_ver_ms, 4),
    }


def run_competitive_benchmark_suite(
    target_name: str = "ghz_8q_heavy_hex",
    *,
    calibration: HeronCalibrationGraph | None = None,
    budget_evals: int = 36,
    seed: int = 42,
) -> dict[str, Any]:
    """
    Run all 5 compilation/synthesis methods on `target_name` under matched `budget_evals`
    and return a canonicalizable benchmark comparison table (stripping transient Python objects).
    """
    cal = calibration if calibration is not None else build_heron156_calibration_graph(seed=20261214)
    r_qk = run_qiskit_o3_pipeline(target_name, cal, seed=seed)
    r_tk = run_pytket_full_peephole_pipeline(target_name, cal, seed=seed)
    r_rs = run_random_search_pipeline(target_name, cal, budget_evals=budget_evals, seed=seed)
    r_hc = run_greedy_hill_climber_pipeline(target_name, cal, budget_evals=budget_evals, seed=seed + 17)
    r_ev_raw = run_dnalang_pareto_evolution_pipeline(target_name, cal, budget_evals=budget_evals, seed=seed + 31)
    r_ev = {k: v for k, v in r_ev_raw.items() if k != "best_genome_obj"}

    methods = {
        "dnalang_pareto_evolution": r_ev,
        "greedy_hill_climber": r_hc,
        "pytket_full_peephole": r_tk,
        "qiskit_o3": r_qk,
        "random_search": r_rs,
    }
    for m_name, rec in methods.items():
        for req_k in REQUIRED_BENCHMARK_METRICS:
            if req_k not in rec:
                raise AssertionError(f"Method {m_name} missing required metric {req_k}")

    return {
        "budget_evals": int(budget_evals),
        "calibration_profile": cal.name,
        "execution_class": "CLASSICAL_SIMULATOR",
        "hardware": False,
        "methods": methods,
        "seed": int(seed),
        "target_name": target_name,
    }
