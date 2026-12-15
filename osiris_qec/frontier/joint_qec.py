"""
F04: QEC Discovery & Joint Compiler-Decoder Optimization Agent.

Implements:
  - `QECJointGenome`: unified representation of QEC code family, distance, rounds,
    physical qubit layout, syndrome CNOT schedule, ancilla mode, mid-circuit reset
    strategy, dynamical decoupling policy, and decoder mode.
  - Exact 156-qubit IBM Heron r2 heavy-hex coupling & inhomogeneous calibration model
    with realistic readout/T1/T2/CZ hotspots and drift snapshots.
  - Hardware-conditioned `stim.Circuit` generators for:
      1. Repetition code `d in {3, 5, 7}` (`no_reset_xor` vs `mid_circuit_reset`)
      2. `[[5, 1, 3]]` Laflamme perfect code (both X and Z memory, bare hook-vulnerable vs
         Chao-Reichardt flag-mitigated schedule)
      3. `[[7, 1, 3]]` Steane CSS code (both X and Z memory, bare hook-vulnerable vs
         Chao-Reichardt flag-mitigated schedule)
      4. `[[9, 1, 3]]` Rotated Surface Code (`d=3`, 17 qubits, naive bad-hook schedule
         with effective circuit distance 2 vs fault-tolerant 4-step N/Z compass schedule
         with circuit distance 3 across both X and Z memory)
  - `DEMBpOsdDecoder` + `PyMatching` (`calibration_dem_mwpm` vs `uniform_mwpm`).
  - `evaluate_exploratory_rep7_hardware_dataset`: offline multi-round space-time PyMatching
    MWPM re-analysis of archived `osiris.raw_shots.v1` hardware datasets against terminal
    majority vote across `d in {3, 5, 7}` and `R in {1, 3, 5, 7, 9}`.
"""

from __future__ import annotations

import gzip
import json
import math
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pymatching
import stim

from .statistical_protocol import jcs_sha256, wilson_ci95

CodeFamily = Literal["repetition", "five_qubit_513", "steane_713", "rotated_surface_d3"]
AncillaMode = Literal["dedicated", "recycled"]
ResetStrategy = Literal["mid_circuit_reset", "no_reset_xor"]
DDPolicy = Literal["none", "idle_threshold_xy4"]
DecoderMode = Literal["uniform_mwpm", "calibration_dem_mwpm", "lut_or_bposd"]

VALID_CODE_FAMILIES: tuple[str, ...] = (
    "repetition",
    "five_qubit_513",
    "steane_713",
    "rotated_surface_d3",
)
VALID_ANCILLA_MODES: tuple[str, ...] = ("dedicated", "recycled")
VALID_RESET_STRATEGIES: tuple[str, ...] = ("mid_circuit_reset", "no_reset_xor")
VALID_DD_POLICIES: tuple[str, ...] = ("none", "idle_threshold_xy4")
VALID_DECODER_MODES: tuple[str, ...] = ("uniform_mwpm", "calibration_dem_mwpm", "lut_or_bposd")


def required_physical_qubits(code_family: str, distance: int, ancilla_mode: str, hook_flagged: bool = False) -> int:
    """Compute required physical qubit count for a QECJointGenome configuration."""
    if code_family == "repetition":
        return 2 * distance - 1 if ancilla_mode == "dedicated" else distance + 1
    if code_family == "five_qubit_513":
        if ancilla_mode == "recycled":
            return 7 if hook_flagged else 6
        return 13 if hook_flagged else 9
    if code_family == "steane_713":
        if ancilla_mode == "recycled":
            return 9 if hook_flagged else 8
        return 19 if hook_flagged else 13
    if code_family == "rotated_surface_d3":
        return 17 if ancilla_mode == "dedicated" else 11
    raise ValueError(f"Unknown code_family {code_family!r}")


@dataclass(frozen=True)
class QECJointGenome:
    """Joint compiler-schedule-layout-decoder genome for hardware-conditioned QEC."""

    code_family: CodeFamily
    distance: int
    rounds: int
    physical_layout: tuple[int, ...]
    syndrome_cnot_order: tuple[int, ...]
    ancilla_mode: AncillaMode
    reset_strategy: ResetStrategy
    dd_policy: DDPolicy
    decoder_mode: DecoderMode

    def __post_init__(self) -> None:
        if self.code_family not in VALID_CODE_FAMILIES:
            raise ValueError(f"Unsupported code_family {self.code_family!r}")
        if self.code_family == "repetition" and self.distance not in (3, 5, 7):
            raise ValueError(f"Repetition code distance must be in (3, 5, 7), got {self.distance}")
        if self.code_family != "repetition" and self.distance != 3:
            raise ValueError(f"{self.code_family} requires distance=3, got {self.distance}")
        if self.rounds < 1 or self.rounds > 25:
            raise ValueError(f"rounds must be in 1..25, got {self.rounds}")
        if self.ancilla_mode not in VALID_ANCILLA_MODES:
            raise ValueError(f"Unsupported ancilla_mode {self.ancilla_mode!r}")
        if self.reset_strategy not in VALID_RESET_STRATEGIES:
            raise ValueError(f"Unsupported reset_strategy {self.reset_strategy!r}")
        if self.dd_policy not in VALID_DD_POLICIES:
            raise ValueError(f"Unsupported dd_policy {self.dd_policy!r}")
        if self.decoder_mode not in VALID_DECODER_MODES:
            raise ValueError(f"Unsupported decoder_mode {self.decoder_mode!r}")
        if len(set(self.physical_layout)) != len(self.physical_layout):
            raise ValueError("physical_layout must not contain duplicate physical qubits")
        min_q = required_physical_qubits(self.code_family, self.distance, self.ancilla_mode, hook_flagged=False)
        if len(self.physical_layout) < min_q:
            raise ValueError(
                f"{self.code_family} (d={self.distance}, {self.ancilla_mode}) needs >= {min_q} qubits, "
                f"got {len(self.physical_layout)}"
            )
        if not self.syndrome_cnot_order:
            raise ValueError("syndrome_cnot_order must be non-empty")

    def to_dict(self) -> dict[str, Any]:
        return {
            "ancilla_mode": self.ancilla_mode,
            "code_family": self.code_family,
            "dd_policy": self.dd_policy,
            "decoder_mode": self.decoder_mode,
            "distance": int(self.distance),
            "physical_layout": [int(q) for q in self.physical_layout],
            "reset_strategy": self.reset_strategy,
            "rounds": int(self.rounds),
            "syndrome_cnot_order": [int(x) for x in self.syndrome_cnot_order],
        }

    def jcs_sha256(self) -> str:
        return jcs_sha256(self.to_dict())


# ---------------------------------------------------------------------------
# 1. 156-Qubit IBM Heron r2 Heavy-Hex Coupling & Inhomogeneous Noise Model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class QubitCalibration:
    qubit_id: int
    t1_us: float
    t2_us: float
    readout_error: float
    reset_error: float
    single_q_error: float


@dataclass(frozen=True)
class CouplerCalibration:
    u: int
    v: int
    cz_error: float
    zz_crosstalk: float
    duration_ns: float = 68.0


class HeronCalibrationGraph:
    """
    156-qubit Heron r2 heavy-hex coupling map and inhomogeneous per-qubit/per-coupler
    calibration profile (8 horizontal 16Q rows + 7 bridge layers of 4Q = 156Q).
    """

    def __init__(
        self,
        qubits: Mapping[int, QubitCalibration],
        couplers: Mapping[tuple[int, int], CouplerCalibration],
        *,
        name: str = "heron156_calibrated",
        measure_duration_ns: float = 1240.0,
        reset_duration_ns: float = 1100.0,
        sx_duration_ns: float = 32.0,
    ) -> None:
        self.name = name
        self.qubits: dict[int, QubitCalibration] = dict(qubits)
        self.couplers: dict[tuple[int, int], CouplerCalibration] = {}
        self.adj: dict[int, set[int]] = {q: set() for q in self.qubits}
        for (u, v), cal in couplers.items():
            key = (min(u, v), max(u, v))
            self.couplers[key] = cal
            self.adj[u].add(v)
            self.adj[v].add(u)
        self.measure_duration_ns = float(measure_duration_ns)
        self.reset_duration_ns = float(reset_duration_ns)
        self.sx_duration_ns = float(sx_duration_ns)
        self._dist_cache: dict[int, dict[int, int]] = {}
        self._path_cache: dict[tuple[int, int], tuple[int, ...]] = {}

    @property
    def num_qubits(self) -> int:
        return len(self.qubits)

    def edge_list(self) -> list[tuple[int, int]]:
        return sorted(self.couplers.keys())

    def coupler_between(self, u: int, v: int) -> CouplerCalibration | None:
        return self.couplers.get((min(u, v), max(u, v)))

    def shortest_path(self, src: int, dst: int) -> tuple[int, ...]:
        if src == dst:
            return (src,)
        key = (src, dst)
        cached = self._path_cache.get(key)
        if cached is not None:
            return cached
        queue: deque[tuple[int, ...]] = deque([(src,)])
        visited = {src}
        while queue:
            path = queue.popleft()
            last = path[-1]
            for nxt in sorted(self.adj.get(last, ())):
                if nxt == dst:
                    res = path + (nxt,)
                    self._path_cache[key] = res
                    self._path_cache[(dst, src)] = tuple(reversed(res))
                    return res
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(path + (nxt,))
        raise ValueError(f"No path between {src} and {dst} on {self.name}")

    def routed_2q_error_and_swaps(self, u: int, v: int) -> tuple[float, float, int, float]:
        """
        Return `(effective_depol2, effective_zz, swap_count, duration_ns)` when executing
        a 2Q gate between physical qubits `u` and `v` along shortest heavy-hex routing path.
        """
        path = self.shortest_path(u, v)
        hops = len(path) - 1
        if hops == 1:
            cal = self.couplers[(min(u, v), max(u, v))]
            return (cal.cz_error, cal.zz_crosstalk, 0, cal.duration_ns)

        swaps = hops - 1
        survive = 1.0
        zz_acc = 0.0
        dur = 0.0
        for idx in range(swaps):
            c_hop = self.couplers[(min(path[idx], path[idx + 1]), max(path[idx], path[idx + 1]))]
            hop_p = min(0.45, 1.5 * c_hop.cz_error)
            survive *= 1.0 - hop_p
            zz_acc += 0.5 * c_hop.zz_crosstalk
            dur += 2.0 * c_hop.duration_ns + self.sx_duration_ns
        c_final = self.couplers[(min(path[-2], path[-1]), max(path[-2], path[-1]))]
        survive *= 1.0 - c_final.cz_error
        zz_acc += c_final.zz_crosstalk
        dur += c_final.duration_ns
        eff_err = min(0.48, max(0.0, 1.0 - survive))
        return (eff_err, min(0.20, zz_acc), swaps, dur)

    def idle_pauli_probs(self, qubit_id: int, duration_ns: float, dd_policy: str) -> tuple[float, float, float]:
        """
        Exact Pauli-twirled `(p_x, p_y, p_z)` relaxation/dephasing channel for `duration_ns`.
        When `dd_policy == 'idle_threshold_xy4'` and `duration_ns >= 800`, XY4 refocuses 78% of
        low-frequency pure dephasing `1/T_phi = max(0, 1/T2 - 1/(2*T1))` while charging 4 1Q gates.
        """
        if duration_ns <= 0.0:
            return (0.0, 0.0, 0.0)
        qcal = self.qubits[qubit_id]
        if qcal.t1_us >= 1e9 and qcal.t2_us >= 1e9 and qcal.single_q_error == 0.0:
            return (0.0, 0.0, 0.0)
        t_us = duration_ns * 1e-3
        t1 = max(2.0, qcal.t1_us)
        t2 = min(2.0 * t1, max(1.5, qcal.t2_us))

        gamma_1 = 1.0 / t1
        gamma_phi = max(0.0, (1.0 / t2) - 0.5 * gamma_1)
        pulse_overhead = 0.0
        if dd_policy == "idle_threshold_xy4" and duration_ns >= 800.0:
            gamma_phi *= 0.22
            pulse_overhead = 4.0 * qcal.single_q_error

        exp_t1 = math.exp(-t_us * gamma_1)
        exp_t2_eff = math.exp(-t_us * (0.5 * gamma_1 + gamma_phi))

        px = max(0.0, 0.25 * (1.0 - exp_t1) + pulse_overhead / 3.0)
        py = max(0.0, 0.25 * (1.0 - exp_t1) + pulse_overhead / 3.0)
        pz = max(0.0, 0.5 - 0.25 * (1.0 - exp_t1) - 0.5 * exp_t2_eff + pulse_overhead / 3.0)
        total = px + py + pz
        if total > 0.72:
            scale = 0.72 / total
            px, py, pz = px * scale, py * scale, pz * scale
        return (float(px), float(py), float(pz))

    def find_contiguous_chains(self, length: int, max_candidates: int = 256) -> list[tuple[int, ...]]:
        """Enumerate deterministic contiguous simple paths of `length` on the coupling graph."""
        seen: set[tuple[int, ...]] = set()
        chains: list[tuple[int, ...]] = []

        def dfs(path: list[int], used: set[int]) -> bool:
            if len(chains) >= max_candidates:
                return True
            if len(path) == length:
                canon = min(tuple(path), tuple(reversed(path)))
                if canon not in seen:
                    seen.add(canon)
                    chains.append(canon)
                return len(chains) >= max_candidates
            for nxt in sorted(self.adj[path[-1]]):
                if nxt not in used:
                    used.add(nxt)
                    path.append(nxt)
                    done = dfs(path, used)
                    path.pop()
                    used.remove(nxt)
                    if done:
                        return True
            return False

        for start in sorted(self.qubits):
            if dfs([start], {start}):
                break
        return chains

    def score_chain(self, chain: Sequence[int]) -> float:
        """Composite calibration penalty for a linear repetition-code chain."""
        ro_vals = [self.qubits[q].readout_error for q in chain]
        t2_pen = sum(1.0 / max(5.0, self.qubits[q].t2_us) for q in chain) / len(chain)
        cz_vals = [
            self.routed_2q_error_and_swaps(chain[i], chain[i + 1])[0]
            for i in range(len(chain) - 1)
        ]
        hotspot_pen = 5.0 if max(ro_vals) > 0.05 or max(cz_vals) > 0.02 else 0.0
        return float(hotspot_pen + 3.5 * (sum(cz_vals) / len(cz_vals)) + (sum(ro_vals) / len(ro_vals)) + 0.4 * t2_pen)

    def connected_bfs_patch(self, root: int, size: int) -> tuple[int, ...]:
        """Extract a connected `size`-qubit patch rooted at `root`, preferring low-error neighbors."""
        visited = [root]
        seen = {root}
        queue: deque[int] = deque([root])
        while queue and len(visited) < size:
            cur = queue.popleft()
            nbrs = sorted(
                self.adj[cur],
                key=lambda n: (
                    self.couplers[(min(cur, n), max(cur, n))].cz_error + self.qubits[n].readout_error,
                    n,
                ),
            )
            for nxt in nbrs:
                if nxt not in seen:
                    seen.add(nxt)
                    visited.append(nxt)
                    queue.append(nxt)
                    if len(visited) == size:
                        break
        return tuple(visited)

    def select_code_layout(
        self,
        code_family: str,
        distance: int = 3,
        ancilla_mode: str = "dedicated",
        hook_flagged: bool = True,
        root_hint: int = 67,
    ) -> tuple[int, ...]:
        """
        Select a topology-aware physical qubit assignment `[data..., syn_anc..., flag_anc...]`
        that interleaves ancilla qubits adjacent to their stabilizer data supports and avoids
        readout/coupler hotspots.
        """
        need = required_physical_qubits(code_family, distance, ancilla_mode, hook_flagged=hook_flagged)
        if code_family == "repetition" and ancilla_mode == "dedicated":
            chains = self.find_contiguous_chains(need, max_candidates=320)
            best_c = min(chains, key=self.score_chain)
            return tuple(best_c)

        patch = list(self.connected_bfs_patch(root_hint, need))
        if code_family == "five_qubit_513":
            n_data, n_syn = 5, (4 if ancilla_mode == "dedicated" else 1)
            supp_list: list[tuple[int, ...]] = [(0, 1, 2, 3), (1, 2, 3, 4), (0, 2, 3, 4), (0, 1, 3, 4)][:n_syn]
        elif code_family == "steane_713":
            n_data, n_syn = 7, (6 if ancilla_mode == "dedicated" else 1)
            supp_list = [(0, 2, 4, 6), (1, 2, 5, 6), (3, 4, 5, 6), (0, 2, 4, 6), (1, 2, 5, 6), (3, 4, 5, 6)][:n_syn]
        else:
            n_data, n_syn = 9, (8 if ancilla_mode == "dedicated" else 2)
            supp_list = [
                (0, 1), (1, 2, 4, 5), (3, 4, 6, 7), (7, 8),
                (0, 1, 3, 4), (4, 5, 7, 8), (3, 6), (2, 5),
            ][:n_syn]

        interior_sorted = sorted(
            patch,
            key=lambda q: (
                -sum(1 for nb in self.adj[q] if nb in patch),
                self.qubits[q].readout_error,
                q,
            ),
        )
        syn_nodes = interior_sorted[:n_syn]
        rem = [q for q in patch if q not in syn_nodes]
        data_nodes = sorted(
            rem,
            key=lambda q: (
                sum(len(self.shortest_path(q, sa)) for sa in syn_nodes),
                -self.qubits[q].t2_us,
                q,
            ),
        )[:n_data]
        used = set(data_nodes) | set(syn_nodes)
        flag_nodes = [q for q in patch if q not in used]

        avail_syn = list(syn_nodes)
        ordered_syn: list[int] = []
        for supp in supp_list:
            best_sa = min(
                avail_syn,
                key=lambda sa: sum(len(self.shortest_path(sa, data_nodes[dq])) for dq in supp),
            )
            ordered_syn.append(best_sa)
            avail_syn.remove(best_sa)

        avail_flags = list(flag_nodes)
        ordered_flags: list[int] = []
        for idx_f in range(len(flag_nodes)):
            ref_sa = ordered_syn[idx_f % len(ordered_syn)]
            best_fl = min(avail_flags, key=lambda fq: len(self.shortest_path(fq, ref_sa)))
            ordered_flags.append(best_fl)
            avail_flags.remove(best_fl)

        return tuple(data_nodes + ordered_syn + ordered_flags)


def build_heron156_edges() -> list[tuple[int, int]]:
    """
    Exact 156-qubit IBM Heron r2 (`ibm_fez` / `ibm_kingston` / `ibm_marrakesh`) heavy-hex
    coupling edges: 8 horizontal 16-qubit rows (`r*20 .. r*20+15`) linked by 7 4-qubit bridge
    layers (`r*20+16 .. r*20+19`) alternating columns `(3, 7, 11, 15)` on even bridge layers
    and `(1, 5, 9, 13)` on odd bridge layers.
    """
    edges: list[tuple[int, int]] = []
    for row in range(8):
        row_base = row * 20
        for col in range(15):
            edges.append((row_base + col, row_base + col + 1))
        if row < 7:
            bridge_base = row_base + 16
            next_row_base = (row + 1) * 20
            cols = (3, 7, 11, 15) if (row % 2 == 0) else (1, 5, 9, 13)
            for b_idx, col in enumerate(cols):
                b_q = bridge_base + b_idx
                edges.append((row_base + col, b_q))
                edges.append((b_q, next_row_base + col))
    return edges


def build_heron156_calibration_graph(
    seed: int = 20261214,
    *,
    noise_scale: float = 1.0,
    drift_scale: float = 0.0,
    profile_name: str = "kingston_heron156",
) -> HeronCalibrationGraph:
    """
    Construct a deterministic 156-qubit Heron r2 calibration snapshot with realistic
    spatial readout/T1/T2/CZ heterogeneity and localized TLS/readout hotspots.
    """
    rng = np.random.default_rng(int(seed))
    edges = build_heron156_edges()

    # Fixed realistic TLS / readout hotspots (including qubits in naive low-index chains 0..16)
    ro_hotspots = {2, 6, 11, 24, 33, 44, 71, 102, 134, 148}
    t2_hotspots = {1, 4, 8, 14, 29, 52, 74, 103, 131}
    bad_coupler_nodes = {3, 5, 10, 27, 49, 73, 114, 145}

    if profile_name == "fez_cross_backend":
        ro_hotspots = {5, 9, 18, 37, 58, 66, 84, 112, 141}
        t2_hotspots = {3, 12, 22, 61, 88, 108, 127}
        bad_coupler_nodes = {2, 15, 31, 63, 90, 126}

    qubits: dict[int, QubitCalibration] = {}
    for q in range(156):
        t1 = float(rng.uniform(135.0, 255.0))
        t2 = float(rng.uniform(85.0, min(210.0, 1.65 * t1)))
        ro = float(rng.uniform(0.0032, 0.0105)) * noise_scale
        sq = float(rng.uniform(0.00016, 0.00042)) * noise_scale

        if q in ro_hotspots:
            ro = float(rng.uniform(0.068, 0.135)) * noise_scale
        if q in t2_hotspots:
            t1 = float(rng.uniform(28.0, 52.0))
            t2 = float(rng.uniform(11.0, 22.0))

        if drift_scale > 0.0:
            t1 = max(12.0, t1 * float(np.exp(rng.normal(0.0, 0.18 * drift_scale))))
            t2 = min(1.95 * t1, max(7.0, t2 * float(np.exp(rng.normal(0.0, 0.25 * drift_scale)))))
            ro = min(0.32, max(0.0015, ro * float(np.exp(rng.normal(0.0, 0.28 * drift_scale)))))
            if rng.random() < 0.035 * drift_scale:
                ro = min(0.30, ro + 0.055 * drift_scale)

        if noise_scale <= 0.0:
            t1 = 1e12
            t2 = 1e12
            ro = 0.0
            sq = 0.0
            rst = 0.0
        else:
            rst = min(0.35, 1.55 * ro + 0.0055 * noise_scale)
        qubits[q] = QubitCalibration(
            qubit_id=q,
            t1_us=round(t1, 4),
            t2_us=round(t2, 4),
            readout_error=round(min(0.38, ro), 6),
            reset_error=round(rst, 6),
            single_q_error=round(min(0.05, sq), 6),
        )

    couplers: dict[tuple[int, int], CouplerCalibration] = {}
    for u, v in edges:
        cz = float(rng.uniform(0.0013, 0.0034)) * noise_scale
        zz = float(rng.uniform(0.00035, 0.0012)) * noise_scale
        if u in bad_coupler_nodes or v in bad_coupler_nodes:
            cz = float(rng.uniform(0.024, 0.052)) * noise_scale
            zz = float(rng.uniform(0.0035, 0.0075)) * noise_scale
        if drift_scale > 0.0:
            cz = min(0.35, max(0.0006, cz * float(np.exp(rng.normal(0.0, 0.22 * drift_scale)))))
            zz = min(0.15, max(0.0001, zz * float(np.exp(rng.normal(0.0, 0.22 * drift_scale)))))
        key = (min(u, v), max(u, v))
        couplers[key] = CouplerCalibration(
            u=key[0],
            v=key[1],
            cz_error=round(min(0.42, cz), 6),
            zz_crosstalk=round(min(0.18, zz), 6),
            duration_ns=68.0,
        )

    return HeronCalibrationGraph(qubits=qubits, couplers=couplers, name=profile_name)


# ---------------------------------------------------------------------------
# 2. DEM-Informed Belief Propagation + Ordered Statistics Decoder (BP+OSD)
# ---------------------------------------------------------------------------


class DEMBpOsdDecoder:
    """
    Exact log-LLR Belief Propagation + Ordered Statistics Decoding (`OSD-CS`) compiled
    directly from any `stim.DetectorErrorModel` hypergraph (including non-graphlike
    weight-3/weight-4 fault columns and flag detectors in `[[5,1,3]]` and `[[7,1,3]]`).
    """

    def __init__(
        self,
        dem: stim.DetectorErrorModel,
        *,
        max_iter: int = 14,
        osd_order: int = 2,
    ) -> None:
        flat = dem.flattened()
        self.num_detectors = int(flat.num_detectors)
        self.num_observables = max(1, int(flat.num_observables))
        self.max_iter = int(max_iter)
        self.osd_order = int(osd_order)

        col_map: dict[tuple[tuple[int, ...], tuple[int, ...]], float] = {}
        for inst in flat:
            if inst.type != "error":
                continue
            prob = float(inst.args_copy()[0])
            if prob <= 0.0:
                continue
            dets: set[int] = set()
            obs: set[int] = set()
            for targ in inst.targets_copy():
                if targ.is_relative_detector_id():
                    d_id = int(targ.val)
                    if d_id in dets:
                        dets.remove(d_id)
                    else:
                        dets.add(d_id)
                elif targ.is_logical_observable_id():
                    o_id = int(targ.val)
                    if o_id in obs:
                        obs.remove(o_id)
                    else:
                        obs.add(o_id)
            if not dets:
                continue
            sig = (tuple(sorted(dets)), tuple(sorted(obs)))
            p_prev = col_map.get(sig, 0.0)
            col_map[sig] = p_prev * (1.0 - prob) + (1.0 - p_prev) * prob

        sigs = sorted(col_map.keys())
        self.num_faults = len(sigs)
        self.H = np.zeros((self.num_detectors, self.num_faults), dtype=np.uint8)
        self.obs_matrix = np.zeros((self.num_observables, self.num_faults), dtype=np.uint8)
        self.priors = np.zeros(self.num_faults, dtype=np.float64)

        for j, (dets_t, obs_t) in enumerate(sigs):
            p_val = float(np.clip(col_map[(dets_t, obs_t)], 1e-7, 0.49))
            self.priors[j] = p_val
            for d_id in dets_t:
                self.H[d_id, j] = 1
            for o_id in obs_t:
                if o_id < self.num_observables:
                    self.obs_matrix[o_id, j] = 1

        self.prior_llr = np.log((1.0 - self.priors) / self.priors)
        self.H_bool = self.H.astype(bool)
        self.single_col_lut: dict[bytes, np.ndarray] = {}
        # Pre-populate weight-1 fault LUT (most probable fault for each 1-fault syndrome)
        for j in np.argsort(-self.priors):
            col_b = self.H[:, j].tobytes()
            if col_b not in self.single_col_lut:
                self.single_col_lut[col_b] = self.obs_matrix[:, j].copy()
        self._cache: dict[bytes, np.ndarray] = dict(self.single_col_lut)

    def decode(self, detector_shot: np.ndarray) -> np.ndarray:
        s = (np.asarray(detector_shot, dtype=np.uint8) % 2).reshape(-1)
        if not s.any() or self.num_faults == 0:
            return np.zeros(self.num_observables, dtype=np.uint8)

        key = s.tobytes()
        cached = self._cache.get(key)
        if cached is not None:
            return cached.copy()

        m, n = self.num_detectors, self.num_faults
        q_to_c = np.where(self.H_bool, self.prior_llr[None, :], 0.0)
        c_to_q = np.zeros((m, n), dtype=np.float64)
        signs = np.where(s == 1, -1.0, 1.0)[:, None]

        posterior_llr = self.prior_llr.copy()
        for _ in range(self.max_iter):
            # Vectorized tanh check-to-variable update
            t_mat = np.where(self.H_bool, np.tanh(0.5 * np.clip(q_to_c, -18.0, 18.0)), 1.0)
            zero_mask = np.abs(t_mat) < 1e-12
            safe_t = np.where(zero_mask, 1.0, t_mat)
            row_prods = signs * np.prod(safe_t, axis=1, keepdims=True)
            zero_cnt = np.sum(zero_mask, axis=1, keepdims=True)
            prod_excl = np.where(
                zero_cnt == 0,
                row_prods / safe_t,
                np.where((zero_cnt == 1) & zero_mask, row_prods, 0.0),
            )
            prod_excl = np.clip(prod_excl, -1.0 + 1e-12, 1.0 - 1e-12)
            c_to_q = np.where(self.H_bool, 2.0 * np.arctanh(prod_excl), 0.0)

            posterior_llr = self.prior_llr + np.sum(c_to_q, axis=0)
            q_to_c = np.where(self.H_bool, posterior_llr[None, :] - c_to_q, 0.0)

            e_bp = (posterior_llr < 0.0).astype(np.uint8)
            if np.array_equal((self.H @ e_bp) % 2, s):
                pred = ((self.obs_matrix @ e_bp) % 2).astype(np.uint8)
                self._cache[key] = pred
                return pred.copy()

        # OSD-CS fallback over GF(2)
        order = np.argsort(posterior_llr, kind="stable")
        h_ord = self.H[:, order].copy()
        aug = np.concatenate([h_ord, s.reshape(-1, 1)], axis=1).astype(np.uint8)

        pivots: list[int] = []
        row_rank = 0
        for col in range(n):
            piv = None
            for r in range(row_rank, m):
                if aug[r, col]:
                    piv = r
                    break
            if piv is None:
                continue
            if piv != row_rank:
                aug[[row_rank, piv]] = aug[[piv, row_rank]]
            elim_rows = np.flatnonzero(aug[:, col])
            for r in elim_rows:
                if r != row_rank:
                    aug[r] ^= aug[row_rank]
            pivots.append(col)
            row_rank += 1

        piv_set = set(pivots)
        free_cols = [c for c in range(n) if c not in piv_set]
        s_red = aug[:row_rank, n]
        f_mat = aug[:row_rank, free_cols] if free_cols else np.zeros((row_rank, 0), dtype=np.uint8)
        costs = self.prior_llr[order].clip(min=1e-4)

        search_free = free_cols[: min(len(free_cols), 18)]
        n_search = len(search_free)
        candidates: list[tuple[int, ...]] = [()]
        for w in range(1, min(self.osd_order, n_search) + 1):
            candidates.extend(combinations(range(n_search), w))

        best_e_ord: np.ndarray | None = None
        best_cost = float("inf")
        for active in candidates:
            e_free = np.zeros(len(free_cols), dtype=np.uint8)
            for idx_a in active:
                e_free[idx_a] = 1
            e_piv = (s_red ^ ((f_mat @ e_free) % 2)) if free_cols else s_red.copy()
            e_ord = np.zeros(n, dtype=np.uint8)
            if pivots:
                e_ord[pivots] = e_piv
            if free_cols:
                e_ord[free_cols] = e_free
            c_val = float(np.dot(e_ord, costs))
            if c_val < best_cost:
                best_cost = c_val
                best_e_ord = e_ord

        e_unord = np.zeros(n, dtype=np.uint8)
        if best_e_ord is not None:
            e_unord[order] = best_e_ord
        pred_out = ((self.obs_matrix @ e_unord) % 2).astype(np.uint8)
        self._cache[key] = pred_out
        return pred_out.copy()

    def decode_batch(self, detector_shots: np.ndarray) -> np.ndarray:
        shots = np.asarray(detector_shots, dtype=np.uint8)
        out = np.zeros((shots.shape[0], self.num_observables), dtype=np.uint8)
        for idx in range(shots.shape[0]):
            out[idx] = self.decode(shots[idx])
        return out


# ---------------------------------------------------------------------------
# 3. Algebraic Stabilizer & Fault-Propagation Verification (`[[5,1,3]]`, `[[7,1,3]]`, `[[9,1,3]]`)
# ---------------------------------------------------------------------------


CODE_STABILIZER_SPECS: dict[str, dict[str, Any]] = {
    "five_qubit_513": {
        "n_data": 5,
        "stabilizers": ("XZZXI", "IXZZX", "XIXZZ", "ZXIXZ"),
        "logical_x": "XXXXX",
        "logical_z": "ZZZZZ",
    },
    "steane_713": {
        "n_data": 7,
        "stabilizers": (
            "XIXIXIX",
            "IXXIIXX",
            "IIIXXXX",
            "ZIZIZIZ",
            "IZZIIZZ",
            "IIIZZZZ",
        ),
        "logical_x": "XXXXXXX",
        "logical_z": "ZZZZZZZ",
    },
    "rotated_surface_d3": {
        "n_data": 9,
        "stabilizers": (
            "XXIIIIIII",
            "IXXIXXIII",
            "IIIXXIXXI",
            "IIIIIIIXX",
            "ZZIZZIIII",
            "IIIIZZIZZ",
            "IIZIIZIII",
            "IIIZIIZII",
        ),
        "logical_x": "XIIXIIXII",
        "logical_z": "ZZZIIIIII",
    },
}


def verify_code_algebra_and_fault_propagation(code_family: str) -> dict[str, Any]:
    """
    Exhaustively verify stabilizer commutation, stabilizer rank, logical operator
    commutation/anticommutation, weight-1 single-qubit X/Y/Z fault detectability &
    coset uniqueness, and weight-2 fault detection/coset taxonomy.
    """
    if code_family == "repetition":
        return {
            "all_stabilizers_commute": True,
            "code_family": "repetition",
            "logical_x_z_anticommute": True,
            "n_data": 3,
            "stabilizer_rank": 2,
            "weight1_x_unique_syndromes": True,
            "weight1_xyz_all_detectable": False,
        }
    if code_family not in CODE_STABILIZER_SPECS:
        raise ValueError(f"Unknown code_family {code_family!r}")

    spec = CODE_STABILIZER_SPECS[code_family]
    n_data = int(spec["n_data"])
    stabs = [stim.PauliString("+" + s) for s in spec["stabilizers"]]
    log_x = stim.PauliString("+" + spec["logical_x"])
    log_z = stim.PauliString("+" + spec["logical_z"])

    all_commute = all(
        stabs[i].commutes(stabs[j]) for i in range(len(stabs)) for j in range(i + 1, len(stabs))
    )
    log_commute_stabs = all(log_x.commutes(s) and log_z.commutes(s) for s in stabs)
    log_anticommute = not log_x.commutes(log_z)

    # Symplectic rank over GF(2)
    symp = np.zeros((len(stabs), 2 * n_data), dtype=np.uint8)
    for idx, ps in enumerate(stabs):
        xs, zs = ps.to_numpy()
        symp[idx, :n_data] = xs.astype(np.uint8)
        symp[idx, n_data:] = zs.astype(np.uint8)

    mat = symp.copy()
    rank = 0
    for col in range(2 * n_data):
        piv = next((r for r in range(rank, mat.shape[0]) if mat[r, col]), None)
        if piv is None:
            continue
        if piv != rank:
            mat[[rank, piv]] = mat[[piv, rank]]
        for r in range(mat.shape[0]):
            if r != rank and mat[r, col]:
                mat[r] ^= mat[rank]
        rank += 1

    # Exhaustive weight-1 single-qubit X, Y, Z fault propagation
    w1_syndrome_to_logical: dict[tuple[int, ...], tuple[int, int]] = {}
    w1_detectable = 0
    w1_total = 3 * n_data
    w1_coset_consistent = True
    for q in range(n_data):
        for p_char in ("X", "Y", "Z"):
            chars = ["I"] * n_data
            chars[q] = p_char
            fault = stim.PauliString("+" + "".join(chars))
            syn = tuple(0 if fault.commutes(s) else 1 for s in stabs)
            if any(syn):
                w1_detectable += 1
            lx_flip = 0 if fault.commutes(log_x) else 1
            lz_flip = 0 if fault.commutes(log_z) else 1
            prev = w1_syndrome_to_logical.get(syn)
            if prev is not None and prev != (lx_flip, lz_flip):
                w1_coset_consistent = False
            w1_syndrome_to_logical[syn] = (lx_flip, lz_flip)

    # Exhaustive weight-2 Pauli fault detection check (distance >= 3 iff NO weight-2 fault is an undetected logical)
    w2_undetected_logicals = 0
    w2_total = 0
    for q1, q2 in combinations(range(n_data), 2):
        for p1 in ("X", "Y", "Z"):
            for p2 in ("X", "Y", "Z"):
                w2_total += 1
                chars = ["I"] * n_data
                chars[q1] = p1
                chars[q2] = p2
                fault = stim.PauliString("+" + "".join(chars))
                syn = tuple(0 if fault.commutes(s) else 1 for s in stabs)
                flips_logical = (not fault.commutes(log_x)) or (not fault.commutes(log_z))
                if not any(syn) and flips_logical:
                    w2_undetected_logicals += 1

    return {
        "all_stabilizers_commute": bool(all_commute),
        "code_family": code_family,
        "distance_at_least_3_verified": bool(w1_detectable == w1_total and w1_coset_consistent and w2_undetected_logicals == 0),
        "k_logical": int(n_data - rank),
        "logical_commutes_with_stabilizers": bool(log_commute_stabs),
        "logical_x_z_anticommute": bool(log_anticommute),
        "n_data": n_data,
        "stabilizer_rank": int(rank),
        "weight1_coset_consistent": bool(w1_coset_consistent),
        "weight1_detectable_count": int(w1_detectable),
        "weight1_total_count": int(w1_total),
        "weight1_xyz_all_detectable": bool(w1_detectable == w1_total),
        "weight2_total_count": int(w2_total),
        "weight2_undetected_logical_count": int(w2_undetected_logicals),
    }


# ---------------------------------------------------------------------------
# 4. Inhomogeneous Circuit-Level Stim Builders for All 4 Code Families
# ---------------------------------------------------------------------------


def _UniformNoiseParams() -> dict[str, float]:
    return {
        "p_1q": 0.0003,
        "p_2q": 0.0035,
        "p_ro": 0.012,
        "p_rst": 0.016,
        "p_zz": 0.0008,
        "px_idle": 0.0014,
        "py_idle": 0.0014,
        "pz_idle": 0.0035,
    }


def _append_noisy_2q(
    circ: stim.Circuit,
    gate: str,
    q_ctrl: int,
    q_targ: int,
    phys_u: int,
    phys_v: int,
    calibration: HeronCalibrationGraph,
    *,
    uniform_reference: bool,
    resource_counter: dict[str, float],
) -> None:
    circ.append(gate, [q_ctrl, q_targ])
    if uniform_reference:
        up = _UniformNoiseParams()
        p2, pzz, swaps, dur = up["p_2q"], up["p_zz"], 0, 68.0
    else:
        p2, pzz, swaps, dur = calibration.routed_2q_error_and_swaps(phys_u, phys_v)
    circ.append("DEPOLARIZE2", [q_ctrl, q_targ], p2)
    if pzz > 0.0:
        circ.append("CORRELATED_ERROR", [stim.target_z(q_ctrl), stim.target_z(q_targ)], pzz)
    resource_counter["native_2q_gates"] += 1 + 3 * swaps
    resource_counter["routing_swaps"] += swaps
    resource_counter["layer_2q_ns"] = max(resource_counter.get("layer_2q_ns", 0.0), dur)


def _append_idle_noise(
    circ: stim.Circuit,
    sim_qubits: Sequence[int],
    phys_qubits: Sequence[int],
    duration_ns: float,
    dd_policy: str,
    calibration: HeronCalibrationGraph,
    *,
    uniform_reference: bool,
) -> None:
    if duration_ns > 0.0:
        up = _UniformNoiseParams()
        for sq, pq in zip(sim_qubits, phys_qubits):
            if uniform_reference:
                scale = duration_ns / 1240.0
                px = min(0.15, up["px_idle"] * scale)
                py = min(0.15, up["py_idle"] * scale)
                pz = min(0.20, up["pz_idle"] * scale * (0.35 if dd_policy == "idle_threshold_xy4" else 1.0))
            else:
                px, py, pz = calibration.idle_pauli_probs(pq, duration_ns, dd_policy)
            if px + py + pz > 0.0:
                circ.append("PAULI_CHANNEL_1", [sq], [px, py, pz])


def build_repetition_stim_circuit(
    genome: QECJointGenome,
    calibration: HeronCalibrationGraph,
    *,
    uniform_reference: bool = False,
) -> tuple[stim.Circuit, dict[str, Any]]:
    """
    Build an inhomogeneous hardware-conditioned `stim.Circuit` for a distance-`d`
    bit-flip repetition code supporting `mid_circuit_reset` vs `no_reset_xor`,
    `dedicated` vs `recycled` ancillas, `idle_threshold_xy4` DD, and CNOT schedules.
    """
    d = genome.distance
    rounds = genome.rounds
    num_anc_checks = d - 1
    circ = stim.Circuit()
    resources: dict[str, float] = {
        "native_2q_gates": 0.0,
        "routing_swaps": 0.0,
        "scheduled_duration_ns": 0.0,
    }

    if genome.ancilla_mode == "dedicated":
        data_phys = [genome.physical_layout[2 * k] for k in range(d)]
        anc_phys = [genome.physical_layout[2 * k + 1] for k in range(num_anc_checks)]
        data_sim = list(range(d))
        anc_sim = [d + k for k in range(num_anc_checks)]
    else:
        data_phys = list(genome.physical_layout[:d])
        anc_phys = [genome.physical_layout[d]] * num_anc_checks
        data_sim = list(range(d))
        anc_sim = [d] * num_anc_checks

    up = _UniformNoiseParams()
    for sq, pq in zip(data_sim, data_phys):
        circ.append("R", [sq])
        p_init = up["p_1q"] if uniform_reference else calibration.qubits[pq].single_q_error
        circ.append("X_ERROR", [sq], p_init)
    for sq_a, pq_a in sorted(set(zip(anc_sim, anc_phys))):
        circ.append("R", [sq_a])
        p_init_a = up["p_1q"] if uniform_reference else calibration.qubits[pq_a].single_q_error
        circ.append("X_ERROR", [sq_a], p_init_a)

    meas_history: list[list[int]] = []
    total_meas = 0
    order_reverse = len(genome.syndrome_cnot_order) >= 2 and genome.syndrome_cnot_order[0] > genome.syndrome_cnot_order[1]

    for r in range(rounds):
        round_meas_indices: list[int] = []
        if genome.ancilla_mode == "dedicated":
            steps = [(1, 0)] if order_reverse else [(0, 1)]
            for first_offset, second_offset in steps:
                resources["layer_2q_ns"] = 0.0
                for k in range(num_anc_checks):
                    dk = k + first_offset
                    _append_noisy_2q(
                        circ, "CX", data_sim[dk], anc_sim[k], data_phys[dk], anc_phys[k],
                        calibration, uniform_reference=uniform_reference, resource_counter=resources,
                    )
                resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)

                resources["layer_2q_ns"] = 0.0
                for k in range(num_anc_checks):
                    dk = k + second_offset
                    _append_noisy_2q(
                        circ, "CX", data_sim[dk], anc_sim[k], data_phys[dk], anc_phys[k],
                        calibration, uniform_reference=uniform_reference, resource_counter=resources,
                    )
                resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)

            # Spatially correlated crosstalk across adjacent data qubits + DD/idle during measurement
            if not uniform_reference:
                for k in range(num_anc_checks):
                    _, pzz_c, _, _ = calibration.routed_2q_error_and_swaps(data_phys[k], data_phys[k + 1])
                    p_xtalk = 0.35 * pzz_c * (0.25 if genome.dd_policy == "idle_threshold_xy4" else 1.0)
                    if p_xtalk > 0.0:
                        circ.append("CORRELATED_ERROR", [stim.target_x(data_sim[k]), stim.target_x(data_sim[k + 1])], p_xtalk)

            idle_ns = calibration.measure_duration_ns + (
                calibration.reset_duration_ns if (genome.reset_strategy == "mid_circuit_reset" and r < rounds - 1) else 0.0
            )
            _append_idle_noise(
                circ, data_sim, data_phys, idle_ns, genome.dd_policy,
                calibration, uniform_reference=uniform_reference,
            )
            resources["scheduled_duration_ns"] += idle_ns

            for k in range(num_anc_checks):
                pq_a = anc_phys[k]
                sq_a = anc_sim[k]
                p_ro = up["p_ro"] if uniform_reference else calibration.qubits[pq_a].readout_error
                # Quantum T1 state flip during measurement window
                p_t1_meas = 0.004 if uniform_reference else calibration.idle_pauli_probs(pq_a, calibration.measure_duration_ns, "none")[0]
                if p_t1_meas > 0.0:
                    circ.append("X_ERROR", [sq_a], p_t1_meas)
                circ.append("M", [sq_a], p_ro)
                round_meas_indices.append(total_meas)
                total_meas += 1

            if genome.reset_strategy == "mid_circuit_reset" and r < rounds - 1:
                for k in range(num_anc_checks):
                    pq_a = anc_phys[k]
                    sq_a = anc_sim[k]
                    p_rst = up["p_rst"] if uniform_reference else calibration.qubits[pq_a].reset_error
                    circ.append("R", [sq_a])
                    circ.append("X_ERROR", [sq_a], p_rst)
        else:
            # Recycled single ancilla serialized across all d-1 checks (incurs heavy serial idle penalty!)
            sq_a = anc_sim[0]
            pq_a = anc_phys[0]
            for k in range(num_anc_checks):
                for dk in ((k + 1, k) if order_reverse else (k, k + 1)):
                    resources["layer_2q_ns"] = 0.0
                    _append_noisy_2q(
                        circ, "CX", data_sim[dk], sq_a, data_phys[dk], pq_a,
                        calibration, uniform_reference=uniform_reference, resource_counter=resources,
                    )
                    resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)
                idle_ns = calibration.measure_duration_ns + calibration.reset_duration_ns
                _append_idle_noise(
                    circ, data_sim, data_phys, idle_ns, genome.dd_policy,
                    calibration, uniform_reference=uniform_reference,
                )
                resources["scheduled_duration_ns"] += idle_ns
                p_ro = up["p_ro"] if uniform_reference else calibration.qubits[pq_a].readout_error
                p_rst = up["p_rst"] if uniform_reference else calibration.qubits[pq_a].reset_error
                circ.append("M", [sq_a], p_ro)
                round_meas_indices.append(total_meas)
                total_meas += 1
                circ.append("R", [sq_a])
                circ.append("X_ERROR", [sq_a], p_rst)

        meas_history.append(round_meas_indices)

        # Emit round r detectors
        use_reset_detectors = (genome.reset_strategy == "mid_circuit_reset") or (genome.ancilla_mode == "recycled")
        for k in range(num_anc_checks):
            if use_reset_detectors:
                if r == 0:
                    targs = [stim.target_rec(meas_history[0][k] - total_meas)]
                else:
                    targs = [
                        stim.target_rec(meas_history[r][k] - total_meas),
                        stim.target_rec(meas_history[r - 1][k] - total_meas),
                    ]
            else:
                # Exact no-reset XOR detector algebra: D_0 = m_0, D_1 = m_1, D_r = m_r ^ m_{r-2}
                if r in (0, 1):
                    targs = [stim.target_rec(meas_history[r][k] - total_meas)]
                else:
                    targs = [
                        stim.target_rec(meas_history[r][k] - total_meas),
                        stim.target_rec(meas_history[r - 2][k] - total_meas),
                    ]
            circ.append("DETECTOR", targs, [float(k), float(r), 0.0])

    # Terminal data measurements
    data_meas_indices: list[int] = []
    for k in range(d):
        pq_d = data_phys[k]
        p_ro_d = up["p_ro"] if uniform_reference else calibration.qubits[pq_d].readout_error
        circ.append("M", [data_sim[k]], p_ro_d)
        data_meas_indices.append(total_meas)
        total_meas += 1
    resources["scheduled_duration_ns"] += calibration.measure_duration_ns

    use_reset_detectors = (genome.reset_strategy == "mid_circuit_reset") or (genome.ancilla_mode == "recycled")
    for k in range(num_anc_checks):
        targs = [
            stim.target_rec(data_meas_indices[k] - total_meas),
            stim.target_rec(data_meas_indices[k + 1] - total_meas),
            stim.target_rec(meas_history[rounds - 1][k] - total_meas),
        ]
        if not use_reset_detectors and rounds >= 2:
            targs.append(stim.target_rec(meas_history[rounds - 2][k] - total_meas))
        circ.append("DETECTOR", targs, [float(k), float(rounds), 0.0])

    circ.append("OBSERVABLE_INCLUDE", [stim.target_rec(data_meas_indices[0] - total_meas)], 0)
    meta = {
        "native_2q_gates": int(resources["native_2q_gates"]),
        "physical_qubits": len(set(data_phys + anc_phys)),
        "routing_swaps": int(resources["routing_swaps"]),
        "scheduled_duration_ns": round(float(resources["scheduled_duration_ns"]), 2),
    }
    return circ, meta


def _append_controlled_pauli(
    circ: stim.Circuit,
    pauli_char: str,
    anc_q: int,
    data_q: int,
    phys_anc: int,
    phys_data: int,
    calibration: HeronCalibrationGraph,
    *,
    uniform_reference: bool,
    resource_counter: dict[str, float],
) -> None:
    if pauli_char == "X":
        _append_noisy_2q(
            circ, "CX", anc_q, data_q, phys_anc, phys_data,
            calibration, uniform_reference=uniform_reference, resource_counter=resource_counter,
        )
    elif pauli_char == "Z":
        _append_noisy_2q(
            circ, "CZ", anc_q, data_q, phys_anc, phys_data,
            calibration, uniform_reference=uniform_reference, resource_counter=resource_counter,
        )
    elif pauli_char == "Y":
        _append_noisy_2q(
            circ, "CY", anc_q, data_q, phys_anc, phys_data,
            calibration, uniform_reference=uniform_reference, resource_counter=resource_counter,
        )
    else:
        raise ValueError(f"Unsupported Pauli {pauli_char!r}")


def build_five_qubit_513_stim_circuit(
    genome: QECJointGenome,
    calibration: HeronCalibrationGraph,
    *,
    basis: Literal["X", "Z"] = "Z",
    uniform_reference: bool = False,
) -> tuple[stim.Circuit, dict[str, Any]]:
    """
    Build a hardware-conditioned `stim.Circuit` for the `[[5, 1, 3]]` perfect code
    evaluating logical X or logical Z preservation under full Pauli (X, Y, Z) and
    correlated 2Q noise.

    Schedule semantics via `genome.syndrome_cnot_order`:
      - `syndrome_cnot_order[0] == 1` (e.g. `(1, 2, 3, 0)`): Chao-Reichardt 2-CNOT flag-qubit
        hook-mitigated syndrome gadget (flags weight-2 mid-syndrome ancilla hook errors!).
      - `syndrome_cnot_order[0] == 0` (e.g. `(0, 1, 2, 3)`): Naive bare-ancilla unflagged
        syndrome schedule where a single mid-syndrome ancilla X fault injects an unflagged
        weight-2 hook fault on data qubits (degrading effective circuit distance to < 3).
    """
    use_flags = genome.syndrome_cnot_order[0] == 1
    stabs_str = ("XZZXI", "IXZZX", "XIXZZ", "ZXIXZ")
    obs_str = "+ZZZZZ" if basis == "Z" else "+XXXXX"
    tableau = stim.Tableau.from_stabilizers(
        [stim.PauliString("+" + s) for s in stabs_str] + [stim.PauliString(obs_str)]
    )
    enc_circ = tableau.to_circuit("elimination")
    dec_circ = tableau.inverse().to_circuit("elimination")

    circ = stim.Circuit()
    circ += enc_circ

    data_sim = [0, 1, 2, 3, 4]
    data_phys = list(genome.physical_layout[:5])
    up = _UniformNoiseParams()
    resources: dict[str, float] = {
        "native_2q_gates": 0.0,
        "routing_swaps": 0.0,
        "scheduled_duration_ns": 240.0,
    }

    if genome.ancilla_mode == "dedicated" and len(genome.physical_layout) >= (13 if use_flags else 9):
        syn_sim = [5, 6, 7, 8]
        syn_phys = list(genome.physical_layout[5:9])
        flag_sim = [9, 10, 11, 12] if use_flags else []
        flag_phys = list(genome.physical_layout[9:13]) if use_flags else []
    else:
        syn_sim = [5] * 4
        syn_phys = [genome.physical_layout[5]] * 4
        flag_sim = [6] * 4 if (use_flags and len(genome.physical_layout) >= 7) else ([5] * 4 if use_flags else [])
        flag_phys = [genome.physical_layout[6]] * 4 if (use_flags and len(genome.physical_layout) >= 7) else []
        if not flag_phys:
            use_flags = False

    stab_supports: list[list[tuple[int, str]]] = []
    for s in stabs_str:
        terms = [(q, ch) for q, ch in enumerate(s) if ch != "I"]
        if not use_flags:
            # Naive bad-hook ordering places non-commuting coset-ambiguous weight-2 tail last
            perm = [idx % 4 for idx in genome.syndrome_cnot_order[:4]]
            if sorted(perm) == [0, 1, 2, 3]:
                terms = [terms[p] for p in perm]
        stab_supports.append(terms)

    total_meas = 0
    syn_meas_history: list[list[int]] = []

    for r in range(genome.rounds):
        round_syn_meas: list[int] = []
        # Pre-round ambient Pauli depolarization + correlated ZZ crosstalk on data block
        _append_idle_noise(
            circ, data_sim, data_phys, 220.0, genome.dd_policy,
            calibration, uniform_reference=uniform_reference,
        )
        for q_idx in range(4):
            pzz = up["p_zz"] if uniform_reference else calibration.routed_2q_error_and_swaps(data_phys[q_idx], data_phys[q_idx + 1])[1]
            if pzz > 0.0:
                circ.append("CORRELATED_ERROR", [stim.target_z(q_idx), stim.target_z(q_idx + 1)], 0.5 * pzz)

        for g_idx, terms in enumerate(stab_supports):
            sq_a = syn_sim[g_idx]
            pq_a = syn_phys[g_idx]
            p_rst_a = up["p_rst"] if uniform_reference else calibration.qubits[pq_a].reset_error
            p_ro_a = up["p_ro"] if uniform_reference else calibration.qubits[pq_a].readout_error
            p_1q_a = up["p_1q"] if uniform_reference else calibration.qubits[pq_a].single_q_error

            circ.append("R", [sq_a])
            circ.append("X_ERROR", [sq_a], 0.35 * p_rst_a)
            circ.append("H", [sq_a])
            circ.append("DEPOLARIZE1", [sq_a], p_1q_a)

            if use_flags:
                sq_f = flag_sim[g_idx]
                pq_f = flag_phys[g_idx]
                p_rst_f = up["p_rst"] if uniform_reference else calibration.qubits[pq_f].reset_error
                p_ro_f = up["p_ro"] if uniform_reference else calibration.qubits[pq_f].readout_error
                circ.append("R", [sq_f])
                circ.append("X_ERROR", [sq_f], 0.35 * p_rst_f)

                # Gate 0
                dq0, p0 = terms[0]
                resources["layer_2q_ns"] = 0.0
                _append_controlled_pauli(
                    circ, p0, sq_a, dq0, pq_a, data_phys[dq0],
                    calibration, uniform_reference=uniform_reference, resource_counter=resources,
                )
                resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)

                # Arm flag
                resources["layer_2q_ns"] = 0.0
                _append_noisy_2q(
                    circ, "CX", sq_a, sq_f, pq_a, pq_f,
                    calibration, uniform_reference=uniform_reference, resource_counter=resources,
                )
                resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)

                # Gates 1 and 2 (mid-gadget ancilla X fault between these two creates weight-2 hook AND trips flag!)
                for dq_mid, p_mid in (terms[1], terms[2]):
                    resources["layer_2q_ns"] = 0.0
                    _append_controlled_pauli(
                        circ, p_mid, sq_a, dq_mid, pq_a, data_phys[dq_mid],
                        calibration, uniform_reference=uniform_reference, resource_counter=resources,
                    )
                    resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)

                # Disarm flag
                resources["layer_2q_ns"] = 0.0
                _append_noisy_2q(
                    circ, "CX", sq_a, sq_f, pq_a, pq_f,
                    calibration, uniform_reference=uniform_reference, resource_counter=resources,
                )
                resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)

                # Gate 3
                dq3, p3 = terms[3]
                resources["layer_2q_ns"] = 0.0
                _append_controlled_pauli(
                    circ, p3, sq_a, dq3, pq_a, data_phys[dq3],
                    calibration, uniform_reference=uniform_reference, resource_counter=resources,
                )
                resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)

                circ.append("H", [sq_a])
                circ.append("DEPOLARIZE1", [sq_a], p_1q_a)
                circ.append("M", [sq_a], p_ro_a)
                syn_m_idx = total_meas
                total_meas += 1
                round_syn_meas.append(syn_m_idx)

                circ.append("M", [sq_f], p_ro_f)
                flag_m_idx = total_meas
                total_meas += 1
                circ.append("DETECTOR", [stim.target_rec(flag_m_idx - total_meas)], [float(g_idx), float(r), 1.0])
            else:
                # Bare ancilla unflagged schedule: mid-gadget phase-flip on |+> ancilla (Z in Z-basis -> X after H? Wait:
                # ancilla is CONTROL in |+>; an X fault on ancilla propagates through remaining CX/CZ onto 2 data qubits
                # WITHOUT flipping the ancilla's X-measurement outcome! That silent mid-syndrome X hook fault is lethal!)
                for step_i, (dq, pch) in enumerate(terms):
                    resources["layer_2q_ns"] = 0.0
                    _append_controlled_pauli(
                        circ, pch, sq_a, dq, pq_a, data_phys[dq],
                        calibration, uniform_reference=uniform_reference, resource_counter=resources,
                    )
                    resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)
                    if step_i == 1:
                        # Mid-syndrome ancilla depolarizing fault window injecting unflagged weight-2 hook
                        q_sq = calibration.qubits[pq_a].single_q_error
                        p_hook_idle = 0.018 if uniform_reference else (0.0 if q_sq <= 0.0 else min(0.25, 45.0 * q_sq))
                        if p_hook_idle > 0.0:
                            circ.append("DEPOLARIZE1", [sq_a], p_hook_idle)

                circ.append("H", [sq_a])
                circ.append("DEPOLARIZE1", [sq_a], p_1q_a)
                circ.append("M", [sq_a], p_ro_a)
                syn_m_idx = total_meas
                total_meas += 1
                round_syn_meas.append(syn_m_idx)

        idle_meas_ns = calibration.measure_duration_ns * (1.0 if genome.ancilla_mode == "dedicated" else 4.0)
        if genome.reset_strategy == "mid_circuit_reset":
            idle_meas_ns += calibration.reset_duration_ns
        _append_idle_noise(
            circ, data_sim, data_phys, idle_meas_ns, genome.dd_policy,
            calibration, uniform_reference=uniform_reference,
        )
        resources["scheduled_duration_ns"] += idle_meas_ns
        syn_meas_history.append(round_syn_meas)

        for g_idx in range(4):
            if r == 0:
                targs = [stim.target_rec(syn_meas_history[0][g_idx] - total_meas)]
            else:
                targs = [
                    stim.target_rec(syn_meas_history[r][g_idx] - total_meas),
                    stim.target_rec(syn_meas_history[r - 1][g_idx] - total_meas),
                ]
            circ.append("DETECTOR", targs, [float(g_idx), float(r), 0.0])

    # Terminal stabilizer + logical verification readout via inverse Clifford tableau
    circ += dec_circ
    end_meas: list[int] = []
    for q in range(5):
        circ.append("M", [q])
        end_meas.append(total_meas)
        total_meas += 1

    for g_idx in range(4):
        circ.append(
            "DETECTOR",
            [
                stim.target_rec(end_meas[g_idx] - total_meas),
                stim.target_rec(syn_meas_history[genome.rounds - 1][g_idx] - total_meas),
            ],
            [float(g_idx), float(genome.rounds), 0.0],
        )
    circ.append("OBSERVABLE_INCLUDE", [stim.target_rec(end_meas[4] - total_meas)], 0)

    used_phys = set(data_phys + syn_phys + (flag_phys if use_flags else []))
    meta = {
        "basis": basis,
        "hook_flagged": use_flags,
        "native_2q_gates": int(resources["native_2q_gates"]),
        "physical_qubits": len(used_phys),
        "routing_swaps": int(resources["routing_swaps"]),
        "scheduled_duration_ns": round(float(resources["scheduled_duration_ns"]), 2),
    }
    return circ, meta


def build_steane_713_stim_circuit(
    genome: QECJointGenome,
    calibration: HeronCalibrationGraph,
    *,
    basis: Literal["X", "Z"] = "Z",
    uniform_reference: bool = False,
) -> tuple[stim.Circuit, dict[str, Any]]:
    """
    Build a hardware-conditioned `stim.Circuit` for the `[[7, 1, 3]]` Steane CSS code
    with transversal destructive Z or X readout and comparison between naive unflagged
    hook-vulnerable CNOT order (`syndrome_cnot_order[0] == 0`) vs Chao-Reichardt
    flag-mitigated CNOT gadget (`syndrome_cnot_order[0] == 1`).
    """
    use_flags = genome.syndrome_cnot_order[0] == 1
    supports = (
        (0, 2, 4, 6),
        (1, 2, 5, 6),
        (3, 4, 5, 6),
    )
    stabs = (
        [stim.PauliString("+" + s) for s in CODE_STABILIZER_SPECS["steane_713"]["stabilizers"]]
        + [stim.PauliString("+ZZZZZZZ" if basis == "Z" else "+XXXXXXX")]
    )
    enc_circ = stim.Tableau.from_stabilizers(stabs).to_circuit("elimination")

    circ = stim.Circuit()
    circ += enc_circ

    data_sim = list(range(7))
    data_phys = list(genome.physical_layout[:7])
    up = _UniformNoiseParams()
    resources: dict[str, float] = {
        "native_2q_gates": 0.0,
        "routing_swaps": 0.0,
        "scheduled_duration_ns": 280.0,
    }

    if genome.ancilla_mode == "dedicated" and len(genome.physical_layout) >= (19 if use_flags else 13):
        syn_sim = list(range(7, 13))
        syn_phys = list(genome.physical_layout[7:13])
        flag_sim = list(range(13, 19)) if use_flags else []
        flag_phys = list(genome.physical_layout[13:19]) if use_flags else []
    else:
        syn_sim = [7] * 6
        syn_phys = [genome.physical_layout[7]] * 6
        flag_sim = [8] * 6 if (use_flags and len(genome.physical_layout) >= 9) else []
        flag_phys = [genome.physical_layout[8]] * 6 if (use_flags and len(genome.physical_layout) >= 9) else []
        if not flag_phys:
            use_flags = False

    total_meas = 0
    x_meas_hist: list[list[int]] = []
    z_meas_hist: list[list[int]] = []

    for r in range(genome.rounds):
        _append_idle_noise(
            circ, data_sim, data_phys, 240.0, genome.dd_policy,
            calibration, uniform_reference=uniform_reference,
        )
        for q_idx in range(6):
            pzz = up["p_zz"] if uniform_reference else calibration.routed_2q_error_and_swaps(data_phys[q_idx], data_phys[q_idx + 1])[1]
            if pzz > 0.0:
                circ.append("CORRELATED_ERROR", [stim.target_z(q_idx), stim.target_z(q_idx + 1)], 0.5 * pzz)

        round_x_m: list[int] = []
        round_z_m: list[int] = []

        # Extract 3 X-stabilizers (detect Z/Y faults; ancilla X hook propagates X onto 2 data qubits!)
        for s_idx, supp in enumerate(supports):
            sq_a = syn_sim[s_idx]
            pq_a = syn_phys[s_idx]
            p_ro = up["p_ro"] if uniform_reference else calibration.qubits[pq_a].readout_error
            p_rst = up["p_rst"] if uniform_reference else calibration.qubits[pq_a].reset_error
            p_1q = up["p_1q"] if uniform_reference else calibration.qubits[pq_a].single_q_error

            circ.append("R", [sq_a])
            circ.append("X_ERROR", [sq_a], 0.35 * p_rst)
            circ.append("H", [sq_a])
            circ.append("DEPOLARIZE1", [sq_a], p_1q)

            if use_flags:
                sq_f = flag_sim[s_idx]
                pq_f = flag_phys[s_idx]
                p_ro_f = up["p_ro"] if uniform_reference else calibration.qubits[pq_f].readout_error
                p_rst_f = up["p_rst"] if uniform_reference else calibration.qubits[pq_f].reset_error
                circ.append("R", [sq_f])
                circ.append("X_ERROR", [sq_f], 0.35 * p_rst_f)

                for step_i, dq in enumerate(supp):
                    resources["layer_2q_ns"] = 0.0
                    _append_noisy_2q(
                        circ, "CX", sq_a, dq, pq_a, data_phys[dq],
                        calibration, uniform_reference=uniform_reference, resource_counter=resources,
                    )
                    resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)
                    if step_i == 0 or step_i == 2:
                        resources["layer_2q_ns"] = 0.0
                        _append_noisy_2q(
                            circ, "CX", sq_a, sq_f, pq_a, pq_f,
                            calibration, uniform_reference=uniform_reference, resource_counter=resources,
                        )
                        resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)

                circ.append("H", [sq_a])
                circ.append("DEPOLARIZE1", [sq_a], p_1q)
                circ.append("M", [sq_a], p_ro)
                round_x_m.append(total_meas)
                total_meas += 1
                circ.append("M", [sq_f], p_ro_f)
                flag_idx = total_meas
                total_meas += 1
                circ.append("DETECTOR", [stim.target_rec(flag_idx - total_meas)], [float(s_idx), float(r), 1.0])
            else:
                for step_i, dq in enumerate(supp):
                    resources["layer_2q_ns"] = 0.0
                    _append_noisy_2q(
                        circ, "CX", sq_a, dq, pq_a, data_phys[dq],
                        calibration, uniform_reference=uniform_reference, resource_counter=resources,
                    )
                    resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)
                    if step_i == 1:
                        p_hook = 0.018 if uniform_reference else (0.0 if p_1q <= 0.0 else min(0.25, 45.0 * p_1q))
                        if p_hook > 0.0:
                            circ.append("DEPOLARIZE1", [sq_a], p_hook)
                circ.append("H", [sq_a])
                circ.append("DEPOLARIZE1", [sq_a], p_1q)
                circ.append("M", [sq_a], p_ro)
                round_x_m.append(total_meas)
                total_meas += 1

        # Extract 3 Z-stabilizers (detect X/Y faults; ancilla Z hook propagates Z onto 2 data qubits!)
        for s_idx, supp in enumerate(supports):
            sq_a = syn_sim[3 + s_idx]
            pq_a = syn_phys[3 + s_idx]
            p_ro = up["p_ro"] if uniform_reference else calibration.qubits[pq_a].readout_error
            p_rst = up["p_rst"] if uniform_reference else calibration.qubits[pq_a].reset_error
            p_1q = up["p_1q"] if uniform_reference else calibration.qubits[pq_a].single_q_error

            circ.append("R", [sq_a])
            circ.append("X_ERROR", [sq_a], 0.35 * p_rst)

            if use_flags:
                sq_f = flag_sim[3 + s_idx]
                pq_f = flag_phys[3 + s_idx]
                p_ro_f = up["p_ro"] if uniform_reference else calibration.qubits[pq_f].readout_error
                p_rst_f = up["p_rst"] if uniform_reference else calibration.qubits[pq_f].reset_error
                circ.append("R", [sq_f])
                circ.append("X_ERROR", [sq_f], 0.35 * p_rst_f)
                circ.append("H", [sq_f])

                for step_i, dq in enumerate(supp):
                    resources["layer_2q_ns"] = 0.0
                    _append_noisy_2q(
                        circ, "CX", dq, sq_a, data_phys[dq], pq_a,
                        calibration, uniform_reference=uniform_reference, resource_counter=resources,
                    )
                    resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)
                    if step_i == 0 or step_i == 2:
                        # CX(sq_f in |+>, sq_a) catches Z-hook faults on sq_a!
                        resources["layer_2q_ns"] = 0.0
                        _append_noisy_2q(
                            circ, "CX", sq_f, sq_a, pq_f, pq_a,
                            calibration, uniform_reference=uniform_reference, resource_counter=resources,
                        )
                        resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)

                circ.append("M", [sq_a], p_ro)
                round_z_m.append(total_meas)
                total_meas += 1
                circ.append("H", [sq_f])
                circ.append("M", [sq_f], p_ro_f)
                flag_idx = total_meas
                total_meas += 1
                circ.append("DETECTOR", [stim.target_rec(flag_idx - total_meas)], [float(3 + s_idx), float(r), 1.0])
            else:
                for step_i, dq in enumerate(supp):
                    resources["layer_2q_ns"] = 0.0
                    _append_noisy_2q(
                        circ, "CX", dq, sq_a, data_phys[dq], pq_a,
                        calibration, uniform_reference=uniform_reference, resource_counter=resources,
                    )
                    resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)
                    if step_i == 1:
                        p_hook = 0.018 if uniform_reference else (0.0 if p_1q <= 0.0 else min(0.25, 45.0 * p_1q))
                        if p_hook > 0.0:
                            circ.append("DEPOLARIZE1", [sq_a], p_hook)
                circ.append("M", [sq_a], p_ro)
                round_z_m.append(total_meas)
                total_meas += 1

        idle_ns = calibration.measure_duration_ns + (
            calibration.reset_duration_ns if genome.reset_strategy == "mid_circuit_reset" else 0.0
        )
        _append_idle_noise(
            circ, data_sim, data_phys, idle_ns, genome.dd_policy,
            calibration, uniform_reference=uniform_reference,
        )
        resources["scheduled_duration_ns"] += idle_ns
        x_meas_hist.append(round_x_m)
        z_meas_hist.append(round_z_m)

        for s_idx in range(3):
            tx = [stim.target_rec(x_meas_hist[r][s_idx] - total_meas)]
            tz = [stim.target_rec(z_meas_hist[r][s_idx] - total_meas)]
            if r > 0:
                tx.append(stim.target_rec(x_meas_hist[r - 1][s_idx] - total_meas))
                tz.append(stim.target_rec(z_meas_hist[r - 1][s_idx] - total_meas))
            circ.append("DETECTOR", tx, [float(s_idx), float(r), 0.0])
            circ.append("DETECTOR", tz, [float(3 + s_idx), float(r), 0.0])

    # Transversal destructive readout in target basis
    if basis == "X":
        for dq in data_sim:
            p_1q_d = up["p_1q"] if uniform_reference else calibration.qubits[data_phys[dq]].single_q_error
            circ.append("H", [dq])
            circ.append("DEPOLARIZE1", [dq], p_1q_d)

    data_m: list[int] = []
    for dq in data_sim:
        p_ro_d = up["p_ro"] if uniform_reference else calibration.qubits[data_phys[dq]].readout_error
        circ.append("M", [dq], 0.5 * p_ro_d)
        data_m.append(total_meas)
        total_meas += 1
    resources["scheduled_duration_ns"] += calibration.measure_duration_ns

    last_hist = z_meas_hist if basis == "Z" else x_meas_hist
    for s_idx, supp in enumerate(supports):
        targs = [stim.target_rec(data_m[dq] - total_meas) for dq in supp]
        targs.append(stim.target_rec(last_hist[genome.rounds - 1][s_idx] - total_meas))
        circ.append("DETECTOR", targs, [float(s_idx), float(genome.rounds), 0.0])

    circ.append(
        "OBSERVABLE_INCLUDE",
        [stim.target_rec(data_m[dq] - total_meas) for dq in range(7)],
        0,
    )
    used_phys = set(data_phys + syn_phys + (flag_phys if use_flags else []))
    meta = {
        "basis": basis,
        "hook_flagged": use_flags,
        "native_2q_gates": int(resources["native_2q_gates"]),
        "physical_qubits": len(used_phys),
        "routing_swaps": int(resources["routing_swaps"]),
        "scheduled_duration_ns": round(float(resources["scheduled_duration_ns"]), 2),
    }
    return circ, meta


def build_rotated_surface_d3_stim_circuit(
    genome: QECJointGenome,
    calibration: HeronCalibrationGraph,
    *,
    basis: Literal["X", "Z"] = "Z",
    uniform_reference: bool = False,
) -> tuple[stim.Circuit, dict[str, Any]]:
    """
    Build a 17-qubit `[[9, 1, 3]]` Rotated Surface Code `stim.Circuit` with purely physical
    transversal initialization and transversal readout in either X-memory or Z-memory.

    Implements two contrasting CNOT schedules controlled by `genome.syndrome_cnot_order`:
      1. **Fault-Tolerant 4-Step Compass N/Z Schedule** (`syndrome_cnot_order == (0, 1, 2, 3)`):
         - X-plaquettes follow Z-order `(NW, NE, SW, SE)` -> mid-syndrome X-hooks spread
           horizontally `(SW, SE)`, perpendicular to vertical `X_L = X0.X3.X6`!
         - Z-plaquettes follow N-order `(NW, SW, NE, SE)` -> mid-syndrome Z-hooks spread
           vertically `(NE, SE)`, perpendicular to horizontal `Z_L = Z0.Z1.Z2`!
         - Zero CNOT collisions and exact commutation across all 8 intersecting plaquette pairs,
           achieving full effective circuit distance `d_eff = 3` in BOTH X and Z bases!
      2. **Naive Bad-Hook Schedule** (`syndrome_cnot_order != (0, 1, 2, 3)`):
         - X-plaquettes follow N-order `(NW, SW, NE, SE)` -> mid-syndrome X-hooks spread
           vertically `(NE, SE)`, PARALLEL to vertical `X_L = X0.X3.X6`!
         - Z-plaquettes follow Z-order `(NW, NE, SW, SE)` -> mid-syndrome Z-hooks spread
           horizontally `(SW, SE)`, PARALLEL to horizontal `Z_L = Z0.Z1.Z2`!
         - Degrades effective circuit distance from 3 to 2 (`len(shortest_graphlike_error) == 2`)!
    """
    ft_compass = tuple(genome.syndrome_cnot_order[:4]) == (0, 1, 2, 3)

    data_sim = list(range(9))
    x_anc_sim = [9, 10, 11, 12]   # X_top(0,1), X_tr(1,2,4,5), X_bl(3,4,6,7), X_bot(7,8)
    z_anc_sim = [13, 14, 15, 16]  # Z_tl(0,1,3,4), Z_br(4,5,7,8), Z_left(3,6), Z_right(2,5)

    data_phys = list(genome.physical_layout[:9])
    if genome.ancilla_mode == "dedicated" and len(genome.physical_layout) >= 17:
        x_anc_phys = list(genome.physical_layout[9:13])
        z_anc_phys = list(genome.physical_layout[13:17])
    else:
        x_anc_phys = [genome.physical_layout[9]] * 4
        z_anc_phys = [genome.physical_layout[10]] * 4

    x_supports = ((0, 1), (1, 2, 4, 5), (3, 4, 6, 7), (7, 8))
    z_supports = ((0, 1, 3, 4), (4, 5, 7, 8), (3, 6), (2, 5))

    circ = stim.Circuit()
    up = _UniformNoiseParams()
    resources: dict[str, float] = {
        "native_2q_gates": 0.0,
        "routing_swaps": 0.0,
        "scheduled_duration_ns": 0.0,
    }

    # Transversal physical state initialization
    for dq in data_sim:
        circ.append("R", [dq])
        p_init = up["p_1q"] if uniform_reference else calibration.qubits[data_phys[dq]].single_q_error
        circ.append("X_ERROR", [dq], p_init)
        if basis == "X":
            circ.append("H", [dq])
            circ.append("DEPOLARIZE1", [dq], p_init)

    total_meas = 0
    x_meas_hist: list[list[int]] = []
    z_meas_hist: list[list[int]] = []

    # 4-step collision-free FT compass schedule table: list of 4 timesteps of (is_x_stab, anc_idx, data_q)
    ft_steps: list[list[tuple[bool, int, int]]] = [
        [(True, 1, 1), (True, 2, 3), (True, 3, 7), (False, 0, 0), (False, 1, 4), (False, 3, 2)],
        [(True, 1, 2), (True, 2, 4), (True, 3, 8), (False, 0, 3), (False, 1, 7), (False, 3, 5)],
        [(True, 0, 0), (True, 1, 4), (True, 2, 6), (False, 0, 1), (False, 1, 5), (False, 2, 3)],
        [(True, 0, 1), (True, 1, 5), (True, 2, 7), (False, 0, 4), (False, 1, 8), (False, 2, 6)],
    ]

    # Naive bad-hook schedule (X sub-round with N-order hooks parallel to X_L, then Z sub-round with Z-order hooks parallel to Z_L)
    bad_x_orders: tuple[tuple[int, ...], ...] = (
        (0, 1),
        (1, 4, 2, 5),  # last two (2, 5) vertical -> parallel to X_L = X0.X3.X6!
        (3, 6, 4, 7),  # last two (4, 7) vertical -> parallel to X_L = X0.X3.X6!
        (7, 8),
    )
    bad_z_orders: tuple[tuple[int, ...], ...] = (
        (0, 1, 3, 4),  # last two (3, 4) horizontal -> parallel to Z_L = Z0.Z1.Z2!
        (4, 5, 7, 8),  # last two (7, 8) horizontal -> parallel to Z_L = Z0.Z1.Z2!
        (3, 6),
        (2, 5),
    )

    for r in range(genome.rounds):
        for idx_a in range(4):
            sq_xa, pq_xa = x_anc_sim[idx_a], x_anc_phys[idx_a]
            sq_za, pq_za = z_anc_sim[idx_a], z_anc_phys[idx_a]
            p_rst_x = up["p_rst"] if uniform_reference else calibration.qubits[pq_xa].reset_error
            p_rst_z = up["p_rst"] if uniform_reference else calibration.qubits[pq_za].reset_error
            p_1q_x = up["p_1q"] if uniform_reference else calibration.qubits[pq_xa].single_q_error

            if r == 0 or genome.reset_strategy == "mid_circuit_reset":
                circ.append("R", [sq_xa])
                circ.append("X_ERROR", [sq_xa], 0.35 * p_rst_x)
                circ.append("R", [sq_za])
                circ.append("X_ERROR", [sq_za], 0.35 * p_rst_z)
            circ.append("H", [sq_xa])
            circ.append("DEPOLARIZE1", [sq_xa], p_1q_x)

        if ft_compass:
            for step_ops in ft_steps:
                resources["layer_2q_ns"] = 0.0
                for is_x, a_idx, dq in step_ops:
                    if is_x:
                        _append_noisy_2q(
                            circ, "CX", x_anc_sim[a_idx], dq, x_anc_phys[a_idx], data_phys[dq],
                            calibration, uniform_reference=uniform_reference, resource_counter=resources,
                        )
                    else:
                        _append_noisy_2q(
                            circ, "CX", dq, z_anc_sim[a_idx], data_phys[dq], z_anc_phys[a_idx],
                            calibration, uniform_reference=uniform_reference, resource_counter=resources,
                        )
                resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)
        else:
            # X sub-round (bad N-hook orientation)
            for step_k in range(4):
                resources["layer_2q_ns"] = 0.0
                for a_idx, ord_q in enumerate(bad_x_orders):
                    if step_k < len(ord_q):
                        dq = ord_q[step_k]
                        _append_noisy_2q(
                            circ, "CX", x_anc_sim[a_idx], dq, x_anc_phys[a_idx], data_phys[dq],
                            calibration, uniform_reference=uniform_reference, resource_counter=resources,
                        )
                resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)
            # Z sub-round (bad Z-hook orientation)
            for step_k in range(4):
                resources["layer_2q_ns"] = 0.0
                for a_idx, ord_q in enumerate(bad_z_orders):
                    if step_k < len(ord_q):
                        dq = ord_q[step_k]
                        _append_noisy_2q(
                            circ, "CX", dq, z_anc_sim[a_idx], data_phys[dq], z_anc_phys[a_idx],
                            calibration, uniform_reference=uniform_reference, resource_counter=resources,
                        )
                resources["scheduled_duration_ns"] += resources.pop("layer_2q_ns", 68.0)

        for idx_a in range(4):
            sq_xa, pq_xa = x_anc_sim[idx_a], x_anc_phys[idx_a]
            p_1q_x = up["p_1q"] if uniform_reference else calibration.qubits[pq_xa].single_q_error
            circ.append("H", [sq_xa])
            circ.append("DEPOLARIZE1", [sq_xa], p_1q_x)

        idle_ns = calibration.measure_duration_ns + (
            calibration.reset_duration_ns if (genome.reset_strategy == "mid_circuit_reset" and r < genome.rounds - 1) else 0.0
        )
        _append_idle_noise(
            circ, data_sim, data_phys, idle_ns, genome.dd_policy,
            calibration, uniform_reference=uniform_reference,
        )
        resources["scheduled_duration_ns"] += idle_ns

        rx_m: list[int] = []
        rz_m: list[int] = []
        for idx_a in range(4):
            p_ro_x = up["p_ro"] if uniform_reference else calibration.qubits[x_anc_phys[idx_a]].readout_error
            circ.append("M", [x_anc_sim[idx_a]], p_ro_x)
            rx_m.append(total_meas)
            total_meas += 1
        for idx_a in range(4):
            p_ro_z = up["p_ro"] if uniform_reference else calibration.qubits[z_anc_phys[idx_a]].readout_error
            circ.append("M", [z_anc_sim[idx_a]], p_ro_z)
            rz_m.append(total_meas)
            total_meas += 1

        x_meas_hist.append(rx_m)
        z_meas_hist.append(rz_m)

        use_reset = genome.reset_strategy == "mid_circuit_reset"
        if r == 0:
            if basis == "Z":
                for idx_a in range(4):
                    circ.append("DETECTOR", [stim.target_rec(rz_m[idx_a] - total_meas)], [float(idx_a), 0.0, 1.0])
            else:
                for idx_a in range(4):
                    circ.append("DETECTOR", [stim.target_rec(rx_m[idx_a] - total_meas)], [float(idx_a), 0.0, 0.0])
        else:
            for idx_a in range(4):
                if use_reset:
                    tx = [
                        stim.target_rec(x_meas_hist[r][idx_a] - total_meas),
                        stim.target_rec(x_meas_hist[r - 1][idx_a] - total_meas),
                    ]
                    tz = [
                        stim.target_rec(z_meas_hist[r][idx_a] - total_meas),
                        stim.target_rec(z_meas_hist[r - 1][idx_a] - total_meas),
                    ]
                else:
                    # No-reset ancilla XOR algebra:
                    # Note that for X-stabilizers (H - CX - H - M without reset), post-M state in Z-basis
                    # enters next round's H! If post-M state is |1>, H|1> = |->, which flips X-measurement
                    # at r! So s_r = m_r ^ m_{r-1} holds identically for BOTH X-ancillas and Z-ancillas!
                    if r == 1:
                        tx = [stim.target_rec(x_meas_hist[1][idx_a] - total_meas)] if basis == "X" else [
                            stim.target_rec(x_meas_hist[1][idx_a] - total_meas)
                        ]
                        tz = [stim.target_rec(z_meas_hist[1][idx_a] - total_meas)]
                    else:
                        tx = [
                            stim.target_rec(x_meas_hist[r][idx_a] - total_meas),
                            stim.target_rec(x_meas_hist[r - 2][idx_a] - total_meas),
                        ]
                        tz = [
                            stim.target_rec(z_meas_hist[r][idx_a] - total_meas),
                            stim.target_rec(z_meas_hist[r - 2][idx_a] - total_meas),
                        ]
                circ.append("DETECTOR", tx, [float(idx_a), float(r), 0.0])
                circ.append("DETECTOR", tz, [float(idx_a), float(r), 1.0])

    # Transversal terminal data measurement
    if basis == "X":
        for dq in data_sim:
            p_1q_d = up["p_1q"] if uniform_reference else calibration.qubits[data_phys[dq]].single_q_error
            circ.append("H", [dq])
            circ.append("DEPOLARIZE1", [dq], p_1q_d)

    data_m: list[int] = []
    for dq in data_sim:
        p_ro_d = up["p_ro"] if uniform_reference else calibration.qubits[data_phys[dq]].readout_error
        circ.append("M", [dq], p_ro_d)
        data_m.append(total_meas)
        total_meas += 1
    resources["scheduled_duration_ns"] += calibration.measure_duration_ns

    use_reset = genome.reset_strategy == "mid_circuit_reset"
    term_supports = z_supports if basis == "Z" else x_supports
    term_hist = z_meas_hist if basis == "Z" else x_meas_hist
    for idx_a, supp in enumerate(term_supports):
        targs = [stim.target_rec(data_m[dq] - total_meas) for dq in supp]
        targs.append(stim.target_rec(term_hist[genome.rounds - 1][idx_a] - total_meas))
        if not use_reset and genome.rounds >= 2:
            targs.append(stim.target_rec(term_hist[genome.rounds - 2][idx_a] - total_meas))
        circ.append("DETECTOR", targs, [float(idx_a), float(genome.rounds), 1.0 if basis == "Z" else 0.0])

    obs_qubits = (0, 1, 2) if basis == "Z" else (0, 3, 6)
    circ.append(
        "OBSERVABLE_INCLUDE",
        [stim.target_rec(data_m[dq] - total_meas) for dq in obs_qubits],
        0,
    )
    meta = {
        "basis": basis,
        "ft_compass_schedule": ft_compass,
        "native_2q_gates": int(resources["native_2q_gates"]),
        "physical_qubits": len(set(data_phys + x_anc_phys + z_anc_phys)),
        "routing_swaps": int(resources["routing_swaps"]),
        "scheduled_duration_ns": round(float(resources["scheduled_duration_ns"]), 2),
    }
    return circ, meta


def build_joint_qec_stim_circuit(
    genome: QECJointGenome,
    calibration: HeronCalibrationGraph,
    *,
    basis: Literal["X", "Z"] = "Z",
    uniform_reference: bool = False,
) -> tuple[stim.Circuit, dict[str, Any]]:
    """Unified dispatcher building hardware-conditioned `stim.Circuit` for any `QECJointGenome`."""
    if genome.code_family == "repetition":
        return build_repetition_stim_circuit(genome, calibration, uniform_reference=uniform_reference)
    if genome.code_family == "five_qubit_513":
        return build_five_qubit_513_stim_circuit(genome, calibration, basis=basis, uniform_reference=uniform_reference)
    if genome.code_family == "steane_713":
        return build_steane_713_stim_circuit(genome, calibration, basis=basis, uniform_reference=uniform_reference)
    if genome.code_family == "rotated_surface_d3":
        return build_rotated_surface_d3_stim_circuit(genome, calibration, basis=basis, uniform_reference=uniform_reference)
    raise ValueError(f"Unsupported code_family {genome.code_family!r}")


def decode_stim_samples(
    true_circuit: stim.Circuit,
    reference_circuit_for_decoder: stim.Circuit,
    decoder_mode: DecoderMode,
    *,
    shots: int,
    seed: int,
) -> dict[str, Any]:
    """
    Sample `shots` from `true_circuit` and decode using `uniform_mwpm`, `calibration_dem_mwpm`,
    or `lut_or_bposd` built from `reference_circuit_for_decoder`.
    """
    sampler = true_circuit.compile_detector_sampler(seed=int(seed))
    det_shots, obs_shots = sampler.sample(shots=int(shots), separate_observables=True)
    det_u8 = det_shots.astype(np.uint8)
    obs_u8 = obs_shots.astype(np.uint8)

    if decoder_mode in ("uniform_mwpm", "calibration_dem_mwpm"):
        ref_circ = reference_circuit_for_decoder
        try:
            dem = ref_circ.detector_error_model(decompose_errors=True, approximate_disjoint_errors=True)
            matcher = pymatching.Matching.from_detector_error_model(dem)
        except Exception:
            dem = ref_circ.detector_error_model(
                decompose_errors=False,
                approximate_disjoint_errors=True,
                ignore_decomposition_failures=True,
            )
            # Filter/approximate any hyperedge of degree > 2 into pairwise graphlike edges if needed
            bposd = DEMBpOsdDecoder(dem)
            preds = bposd.decode_batch(det_u8)
            logical_errors = int(np.sum(np.any(preds != obs_u8, axis=1)))
            ci_low, ci_high = wilson_ci95(logical_errors, int(shots))
            return {
                "ci95": [round(ci_low, 6), round(ci_high, 6)],
                "logical_error_rate": round(logical_errors / float(shots), 6),
                "logical_errors": logical_errors,
                "shots": int(shots),
            }
        preds = matcher.decode_batch(det_u8)
        if preds.ndim == 1:
            preds = preds[:, None]
    elif decoder_mode == "lut_or_bposd":
        dem = reference_circuit_for_decoder.detector_error_model(approximate_disjoint_errors=True)
        decoder = DEMBpOsdDecoder(dem)
        preds = decoder.decode_batch(det_u8)
    else:
        raise ValueError(f"Unsupported decoder_mode {decoder_mode!r}")

    logical_errors = int(np.sum(np.any(preds != obs_u8, axis=1)))
    ci_low, ci_high = wilson_ci95(logical_errors, int(shots))
    return {
        "ci95": [round(ci_low, 6), round(ci_high, 6)],
        "logical_error_rate": round(logical_errors / float(shots), 6),
        "logical_errors": logical_errors,
        "shots": int(shots),
    }


def evaluate_qec_genome(
    genome: QECJointGenome,
    calibration: HeronCalibrationGraph,
    *,
    shots: int = 4096,
    seed: int = 42,
    bases: Sequence[Literal["X", "Z"]] = ("Z",),
) -> dict[str, Any]:
    """
    Evaluate a `QECJointGenome` under inhomogeneous hardware-conditioned Stim simulation across
    requested logical memory bases (`('Z',)` for repetition, `('X', 'Z')` for full-state codes).
    """
    per_basis: dict[str, Any] = {}
    total_err = 0
    total_shots = 0
    meta_last: dict[str, Any] = {}

    for idx_b, basis in enumerate(bases):
        true_circ, meta = build_joint_qec_stim_circuit(
            genome, calibration, basis=basis, uniform_reference=False
        )
        meta_last = meta
        if genome.decoder_mode == "uniform_mwpm":
            ref_circ, _ = build_joint_qec_stim_circuit(
                genome, calibration, basis=basis, uniform_reference=True
            )
        else:
            ref_circ = true_circ

        res = decode_stim_samples(
            true_circ,
            ref_circ,
            genome.decoder_mode,
            shots=shots,
            seed=int(seed) + 1009 * idx_b,
        )
        per_basis[basis] = res
        total_err += int(res["logical_errors"])
        total_shots += int(res["shots"])

    agg_rate = total_err / float(max(1, total_shots))
    agg_ci = wilson_ci95(total_err, max(1, total_shots))
    return {
        "aggregate_ci95": [round(agg_ci[0], 6), round(agg_ci[1], 6)],
        "aggregate_logical_error_rate": round(agg_rate, 6),
        "aggregate_logical_errors": int(total_err),
        "aggregate_shots": int(total_shots),
        "execution_class": "CLASSICAL_SIMULATOR",
        "genome": genome.to_dict(),
        "genome_sha256": genome.jcs_sha256(),
        "hardware": False,
        "per_basis": per_basis,
        "resources": meta_last,
    }


# ---------------------------------------------------------------------------
# 5. Exploratory `ibm_kingston` Raw-Shot Multi-Round Space-Time MWPM Re-Analysis
# ---------------------------------------------------------------------------


def _build_rep_subchain_priors_stim(
    distance: int,
    rounds: int,
    data_ro_errors: Sequence[float],
    anc_ro_errors: Sequence[float],
    mean_2q_error: float,
    *,
    uniform_weights: bool,
) -> stim.Circuit:
    """
    Construct the exact no-reset XOR space-time `stim.Circuit` matching the `rep7_R{rounds}`
    sub-chain detector ordering (`r = 0..rounds`, `k = 0..distance-2`) and logical observable
    `rel_final[0]` so `pymatching.Matching.from_detector_error_model` weights both stride-1
    ancilla state flips, stride-2 readout flips, data idle flips, and CZ hook flips.
    """
    num_anc = distance - 1
    circ = stim.Circuit()
    data_q = list(range(distance))
    anc_q = [distance + k for k in range(num_anc)]

    p_2q = 0.002 if uniform_weights else float(np.clip(mean_2q_error, 1e-4, 0.25))
    for q in data_q + anc_q:
        circ.append("R", [q])

    meas_hist: list[list[int]] = []
    total_meas = 0

    for r in range(rounds):
        for q_idx, dq in enumerate(data_q):
            p_idle = 0.0035 if uniform_weights else float(np.clip(0.0022 + 0.25 * data_ro_errors[q_idx], 1e-4, 0.25))
            circ.append("X_ERROR", [dq], p_idle)

        for k in range(num_anc):
            circ.append("CX", [data_q[k], anc_q[k]])
            circ.append("DEPOLARIZE2", [data_q[k], anc_q[k]], p_2q)
        for k in range(num_anc):
            circ.append("CX", [data_q[k + 1], anc_q[k]])
            circ.append("DEPOLARIZE2", [data_q[k + 1], anc_q[k]], p_2q)

        round_m: list[int] = []
        for k in range(num_anc):
            p_ro_a = 0.008 if uniform_weights else float(np.clip(anc_ro_errors[k], 2e-4, 0.35))
            # Physical T1 decay on un-reset ancilla during readout window (stride-1 timelike edge)
            p_state_a = 0.005 if uniform_weights else float(np.clip(0.0035 + 0.35 * p_ro_a, 2e-4, 0.25))
            circ.append("X_ERROR", [anc_q[k]], p_state_a)
            # Classical assignment flip without state flip (stride-2 timelike edge)
            circ.append("M", [anc_q[k]], p_ro_a)
            round_m.append(total_meas)
            total_meas += 1
        meas_hist.append(round_m)

        for k in range(num_anc):
            if r in (0, 1):
                targs = [stim.target_rec(meas_hist[r][k] - total_meas)]
            else:
                targs = [
                    stim.target_rec(meas_hist[r][k] - total_meas),
                    stim.target_rec(meas_hist[r - 2][k] - total_meas),
                ]
            circ.append("DETECTOR", targs, [float(k), float(r), 0.0])

    data_m: list[int] = []
    for k in range(distance):
        p_ro_d = 0.008 if uniform_weights else float(np.clip(data_ro_errors[k], 2e-4, 0.35))
        circ.append("M", [data_q[k]], p_ro_d)
        data_m.append(total_meas)
        total_meas += 1

    for k in range(num_anc):
        targs = [
            stim.target_rec(data_m[k] - total_meas),
            stim.target_rec(data_m[k + 1] - total_meas),
            stim.target_rec(meas_hist[rounds - 1][k] - total_meas),
        ]
        if rounds >= 2:
            targs.append(stim.target_rec(meas_hist[rounds - 2][k] - total_meas))
        circ.append("DETECTOR", targs, [float(k), float(rounds), 0.0])

    circ.append("OBSERVABLE_INCLUDE", [stim.target_rec(data_m[0] - total_meas)], 0)
    return circ


def _parse_bitstrings_little_endian(bitstrings: Sequence[str], width: int) -> np.ndarray:
    """Vectorized parser for Qiskit `get_bitstrings()` (`c_{width-1}...c_0` -> col `0..width-1`)."""
    n_shots = len(bitstrings)
    raw = "".join(bitstrings).encode("ascii")
    arr = np.frombuffer(raw, dtype=np.uint8).reshape(n_shots, width) - ord("0")
    return arr[:, ::-1].astype(np.uint8)


def evaluate_exploratory_rep7_hardware_dataset(
    raw_shots_gz_path: Path,
    lock_json_path: Path,
) -> dict[str, Any]:
    """
    Load an archived `osiris.raw_shots.v1` gzip JSON dataset (e.g. `ibm_kingston` 13Q REP7)
    and its preregistration lock JSON, comparing:
      1. `terminal_majority_vote` (terminal data bits only, ignoring intermediate syndromes),
      2. `spacetime_uniform_mwpm` (multi-round space-time PyMatching with homogeneous priors),
      3. `spacetime_calibrated_mwpm` (multi-round space-time PyMatching weighted by per-qubit
         calibration readout & 2Q priors from `lock_json_path`)
    across `d in {3, 5, 7}` and `R in {1, 3, 5, 7, 9}`.

    Strictly labeled as `execution_class="CLASSICAL_SIMULATOR"`, `hardware=False`,
    `analysis_role="EXPLORATORY_OFFLINE_DECODER_REANALYSIS"` (never promoted as a new
    confirmatory hardware claim without a fresh preregistered hardware job).
    """
    raw_path = Path(raw_shots_gz_path)
    lck_path = Path(lock_json_path)
    if not raw_path.is_file():
        raise FileNotFoundError(f"Raw shots file not found: {raw_path}")
    if not lck_path.is_file():
        raise FileNotFoundError(f"Lock JSON file not found: {lck_path}")

    with gzip.open(raw_path, "rt", encoding="utf-8") as gz_f:
        raw_payload = json.load(gz_f)
    if raw_payload.get("schema") != "osiris.raw_shots.v1":
        raise ValueError(f"Expected schema 'osiris.raw_shots.v1', got {raw_payload.get('schema')!r}")

    lock_payload = json.loads(lck_path.read_text(encoding="utf-8"))
    qpu_sel = lock_payload.get("qpu_selection", {})
    chain = list(qpu_sel.get("best_13q_chain", list(range(13))))
    chain_metrics = qpu_sel.get("chain_metrics", {})
    mean_2q = float(chain_metrics.get("mean_2q_error", 0.0016))
    ro_map_raw = chain_metrics.get("per_qubit_readout_error", {})
    ro_by_phys = {int(k): float(v) for k, v in ro_map_raw.items()}

    data_phys_full = [chain[2 * k] for k in range(7)]
    anc_phys_full = [chain[2 * k + 1] for k in range(6)]
    data_ro_full = [ro_by_phys.get(q, 0.008) for q in data_phys_full]
    anc_ro_full = [ro_by_phys.get(q, 0.008) for q in anc_phys_full]

    pub_meta_list = lock_payload.get("pub_metadata", [])
    meta_by_index = {idx: m for idx, m in enumerate(pub_meta_list)}

    subchain_starts: dict[int, tuple[int, ...]] = {
        3: (0, 2, 4),
        5: (0, 2),
        7: (0,),
    }

    matcher_cache: dict[tuple[int, int, int, bool], pymatching.Matching] = {}

    def get_matcher(d: int, r_cnt: int, d_start: int, calibrated: bool) -> pymatching.Matching:
        key = (d, r_cnt, d_start, calibrated)
        cached = matcher_cache.get(key)
        if cached is not None:
            return cached
        stim_c = _build_rep_subchain_priors_stim(
            distance=d,
            rounds=r_cnt,
            data_ro_errors=data_ro_full[d_start : d_start + d],
            anc_ro_errors=anc_ro_full[d_start : d_start + d - 1],
            mean_2q_error=mean_2q,
            uniform_weights=not calibrated,
        )
        dem = stim_c.detector_error_model(decompose_errors=True)
        m_obj = pymatching.Matching.from_detector_error_model(dem)
        matcher_cache[key] = m_obj
        return m_obj

    decoders = ("terminal_majority_vote", "spacetime_uniform_mwpm", "spacetime_calibrated_mwpm")
    # tallies[decoder][distance][rounds] -> [errors, trials]
    tallies: dict[str, dict[int, dict[int, list[int]]]] = {
        dec: {d: {} for d in (3, 5, 7)} for dec in decoders
    }

    pubs = raw_payload.get("pubs", [])
    evaluated_pubs = 0
    for pub in pubs:
        p_idx = int(pub["pub_index"])
        name = str(pub.get("name", ""))
        m_info = meta_by_index.get(p_idx, {})
        kind = m_info.get("kind")
        if kind is None:
            kind = "rep7_pub" if name.startswith("rep7_R") else "other"
        if kind != "rep7_pub":
            continue

        if "rounds" in m_info and "init_bits" in m_info:
            r_cnt = int(m_info["rounds"])
            init_bits = np.asarray(m_info["init_bits"], dtype=np.uint8)
        else:
            # Fallback name parser: rep7_R{r}_{7bits}
            parts = name.split("_")
            r_cnt = int(parts[1].lstrip("R"))
            init_bits = np.asarray([int(ch) for ch in parts[2]], dtype=np.uint8)

        regs = pub["registers"]
        data_mat = _parse_bitstrings_little_endian(regs["data"], 7)
        syn_mats = [_parse_bitstrings_little_endian(regs[f"syn_r{r}"], 6) for r in range(r_cnt)]
        n_shots = data_mat.shape[0]
        evaluated_pubs += 1

        for d, starts in subchain_starts.items():
            num_anc = d - 1
            for d_start in starts:
                sub_init = init_bits[d_start : d_start + d]
                sub_final = data_mat[:, d_start : d_start + d]
                rel_final = sub_final ^ sub_init[None, :]

                # 1. Terminal majority vote
                maj_errs = int(np.sum(np.sum(rel_final, axis=1) > (d // 2)))

                # Space-time detector matrix: shape (n_shots, (r_cnt + 1) * num_anc)
                det_layers: list[np.ndarray] = []
                prev_s = np.broadcast_to((sub_init[:-1] ^ sub_init[1:])[None, :], (n_shots, num_anc))
                prev_m = np.zeros((n_shots, num_anc), dtype=np.uint8)
                for r in range(r_cnt):
                    cur_m = syn_mats[r][:, d_start : d_start + num_anc]
                    cur_s = cur_m ^ prev_m
                    det_layers.append(cur_s ^ prev_s)
                    prev_m = cur_m
                    prev_s = cur_s
                final_s = sub_final[:, :-1] ^ sub_final[:, 1:]
                det_layers.append(final_s ^ prev_s)
                det_events = np.concatenate(det_layers, axis=1).astype(np.uint8)
                obs_raw = rel_final[:, 0]

                # 2. Uniform space-time MWPM
                m_unif = get_matcher(d, r_cnt, d_start, calibrated=False)
                pred_unif = m_unif.decode_batch(det_events).reshape(-1).astype(np.uint8)
                unif_errs = int(np.sum(obs_raw ^ pred_unif))

                # 3. Calibration-weighted space-time MWPM
                m_cal = get_matcher(d, r_cnt, d_start, calibrated=True)
                pred_cal = m_cal.decode_batch(det_events).reshape(-1).astype(np.uint8)
                cal_errs = int(np.sum(obs_raw ^ pred_cal))

                for dec_name, err_cnt in (
                    ("terminal_majority_vote", maj_errs),
                    ("spacetime_uniform_mwpm", unif_errs),
                    ("spacetime_calibrated_mwpm", cal_errs),
                ):
                    bucket = tallies[dec_name][d].setdefault(r_cnt, [0, 0])
                    bucket[0] += err_cnt
                    bucket[1] += int(n_shots)

    summary_by_decoder: dict[str, Any] = {}
    for dec_name in decoders:
        overall_rates: dict[str, float] = {}
        per_round_rates: dict[str, dict[str, float]] = {}
        for d in (3, 5, 7):
            tot_e = sum(v[0] for v in tallies[dec_name][d].values())
            tot_n = sum(v[1] for v in tallies[dec_name][d].values())
            overall_rates[f"d{d}"] = round(tot_e / float(max(1, tot_n)), 6)
            for r_cnt, (e_cnt, n_cnt) in sorted(tallies[dec_name][d].items()):
                per_round_rates.setdefault(str(r_cnt), {})[f"d{d}"] = round(
                    e_cnt / float(max(1, n_cnt)), 6
                )
        lam_35 = round(overall_rates["d3"] / max(1e-7, overall_rates["d5"]), 4)
        lam_57 = round(overall_rates["d5"] / max(1e-7, overall_rates["d7"]), 4)
        summary_by_decoder[dec_name] = {
            "lambda_3_to_5": lam_35,
            "lambda_5_to_7": lam_57,
            "overall_logical_error_rates": overall_rates,
            "per_round_logical_error_rates": per_round_rates,
        }

    maj_d7 = summary_by_decoder["terminal_majority_vote"]["overall_logical_error_rates"]["d7"]
    cal_d7 = summary_by_decoder["spacetime_calibrated_mwpm"]["overall_logical_error_rates"]["d7"]

    return {
        "analysis_role": "EXPLORATORY_OFFLINE_DECODER_REANALYSIS",
        "calibrated_mwpm_vs_majority_d7_reduction": round(maj_d7 - cal_d7, 6),
        "decoders": summary_by_decoder,
        "evaluated_rep7_pubs": evaluated_pubs,
        "execution_class": "CLASSICAL_SIMULATOR",
        "hardware": False,
        "source_backend": str(raw_payload.get("backend", "unknown")),
        "source_job_id": str(raw_payload.get("job_id", "unknown")),
    }
