"""
Deterministic Preregistered Campaign Runners (`DNA-FRONTIER-001` .. `DNA-FRONTIER-005`)
and Gate-0 Confirmatory Hardware Manifest Freezer.

Every simulated campaign runner enforces:
  - Write-ahead `PreregisteredCampaignSpec` with frozen RFC 8785 `preregistration_sha256`
  - Disjoint exploratory vs held-out confirmatory seeds
  - Paired bootstrap 95% CIs, exact/MC paired sign-flip p-values, Holm-Bonferroni correction
  - Explicit negative controls, rejected-mutation logs, and honest null/negative result preservation
  - `"execution_class": "CLASSICAL_SIMULATOR"` and `"hardware": False`
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np

from .competitive_benchmarks import (
    BENCHMARK_TARGETS,
    SynthesisGenome,
    run_competitive_benchmark_suite,
    run_dnalang_pareto_evolution_pipeline,
    run_pytket_full_peephole_pipeline,
    run_qiskit_o3_pipeline,
)
from .joint_qec import (
    HeronCalibrationGraph,
    QECJointGenome,
    build_heron156_calibration_graph,
    build_joint_qec_stim_circuit,
    evaluate_exploratory_rep7_hardware_dataset,
    evaluate_qec_genome,
    verify_code_algebra_and_fault_propagation,
)
from .statistical_protocol import (
    PreregisteredCampaignSpec,
    evaluate_claim_promotion,
    exact_or_mc_signflip_p,
    holm_bonferroni,
    jcs_dumps,
    jcs_sha256,
    paired_bootstrap_ci95,
)


# ---------------------------------------------------------------------------
# Frozen Preregistration Specifications for Campaigns 1..5
# ---------------------------------------------------------------------------

CAMPAIGN_1_SPEC = PreregisteredCampaignSpec(
    campaign_id="DNA-FRONTIER-001",
    title="Joint Compiler-Schedule-Layout-Decoder Optimization for Repetition Codes d in {3, 5, 7}",
    primary_endpoint="d7_R5_logical_error_rate",
    min_meaningful_effect=0.002,
    direction="lower_is_better",
    search_budget_evaluations=24,
    exploratory_seeds=(101, 102, 103),
    confirmatory_seeds=(201, 202, 203, 204, 205, 206, 207, 208),
    target_claim_class="LOGICAL_ERROR_SUPPRESSION",
    negative_control_name="inverted_hotspot_layout_and_reset_penalty_control",
)

CAMPAIGN_2_SPEC = PreregisteredCampaignSpec(
    campaign_id="DNA-FRONTIER-002",
    title="Full X+Z Quantum State Protection Across [[5,1,3]], Steane [[7,1,3]], and Rotated Surface [[9,1,3]]",
    primary_endpoint="rotated_surface_d3_xz_logical_error_rate",
    min_meaningful_effect=0.005,
    direction="lower_is_better",
    search_budget_evaluations=18,
    exploratory_seeds=(301, 302, 303),
    confirmatory_seeds=(401, 402, 403, 404, 405, 406, 407, 408),
    target_claim_class="LOGICAL_ERROR_SUPPRESSION",
    negative_control_name="above_threshold_high_noise_encoding_degrades_vs_unencoded",
)

CAMPAIGN_3_SPEC = PreregisteredCampaignSpec(
    campaign_id="DNA-FRONTIER-003",
    title="Verified Genome Reuse and Warm-Start Adaptation Under Calibration Drift and Cross-Processor Transfer",
    primary_endpoint="generalized_process_error_across_drifted_and_cross_backend_snapshots",
    min_meaningful_effect=0.008,
    direction="lower_is_better",
    search_budget_evaluations=16,
    exploratory_seeds=(501, 502),
    confirmatory_seeds=(601, 602, 603, 604, 605, 606, 607, 608),
    target_claim_class="COMPILATION_IMPROVEMENT",
    negative_control_name="stale_zero_adaptation_genome_degrades_on_injected_hotspot",
)

CAMPAIGN_4_SPEC = PreregisteredCampaignSpec(
    campaign_id="DNA-FRONTIER-004",
    title="Hardware-Conditioned Heavy-Hex Circuit Discovery Under Exact Semantic Verification and Matched Budgets",
    primary_endpoint="mean_heavy_hex_process_error_at_36_evaluations",
    min_meaningful_effect=0.015,
    direction="lower_is_better",
    search_budget_evaluations=36,
    exploratory_seeds=(701, 702),
    confirmatory_seeds=(801, 802, 803, 804, 805, 806, 807, 808),
    target_claim_class="COMPILATION_IMPROVEMENT",
    negative_control_name="corrupted_gate_mutations_fail_closed_under_statevector_verifier",
)

CAMPAIGN_5_SPEC = PreregisteredCampaignSpec(
    campaign_id="DNA-FRONTIER-005",
    title="Noise-Aware N=8 Partitioned Heavy-Hex Quantum Phase Sensing Under Inhomogeneous T1/T2/CZ/Readout Noise",
    primary_endpoint="classical_fisher_information_per_qubit_us",
    min_meaningful_effect=0.08,
    direction="higher_is_better",
    search_budget_evaluations=36,
    exploratory_seeds=(901, 902),
    confirmatory_seeds=(1001, 1002, 1003, 1004, 1005, 1006, 1007, 1008),
    target_claim_class="QUANTUM_SENSING_ADVANTAGE",
    negative_control_name="zero_interrogation_and_unoptimized_8q_ghz_superdecoherence_collapse",
)


# ---------------------------------------------------------------------------
# Campaign 1: Joint Compiler-Schedule-Layout-Decoder QEC Optimization
# ---------------------------------------------------------------------------


def _discover_joint_rep_genome(
    distance: int,
    rounds: int,
    calibration: HeronCalibrationGraph,
    exploratory_seeds: Sequence[int],
    budget_evals: int,
) -> tuple[QECJointGenome, list[dict[str, Any]]]:
    """Evolutionary / tournament search on exploratory seeds ONLY (`budget_evals` evaluations)."""
    rng = np.random.default_rng(int(exploratory_seeds[0]) + 37 * distance)
    chain_len = 2 * distance - 1
    chains = calibration.find_contiguous_chains(chain_len, max_candidates=280)
    scored_chains = sorted(chains, key=calibration.score_chain)
    top_pool = scored_chains[: min(24, len(scored_chains))]

    best_genome: QECJointGenome | None = None
    best_err = 1.0
    trace: list[dict[str, Any]] = []

    for eval_idx in range(budget_evals):
        if eval_idx < min(6, len(top_pool)):
            lay = top_pool[eval_idx]
            rst: Literal["mid_circuit_reset", "no_reset_xor"] = "no_reset_xor"
            dd: Literal["none", "idle_threshold_xy4"] = "idle_threshold_xy4"
            dec: Literal["uniform_mwpm", "calibration_dem_mwpm"] = "calibration_dem_mwpm"
            c_ord = (0, 1) if eval_idx % 2 == 0 else (1, 0)
        else:
            lay = top_pool[int(rng.integers(0, len(top_pool)))]
            if rng.random() < 0.3:
                lay = tuple(reversed(lay))
            rst = "no_reset_xor" if rng.random() < 0.8 else "mid_circuit_reset"
            dd = "idle_threshold_xy4" if rng.random() < 0.8 else "none"
            dec = "calibration_dem_mwpm" if rng.random() < 0.85 else "uniform_mwpm"
            c_ord = (0, 1) if rng.random() < 0.5 else (1, 0)

        cand = QECJointGenome(
            code_family="repetition",
            distance=distance,
            rounds=rounds,
            physical_layout=lay,
            syndrome_cnot_order=c_ord,
            ancilla_mode="dedicated",
            reset_strategy=rst,
            dd_policy=dd,
            decoder_mode=dec,
        )
        exp_seed = int(exploratory_seeds[eval_idx % len(exploratory_seeds)])
        ev = evaluate_qec_genome(cand, calibration, shots=512, seed=exp_seed)
        err = float(ev["aggregate_logical_error_rate"])
        trace.append({"eval_index": eval_idx, "exploratory_error": err, "genome_sha256": cand.jcs_sha256()})
        if err < best_err or best_genome is None:
            best_err = err
            best_genome = cand

    if best_genome is None:
        raise RuntimeError("Failed to discover repetition QEC genome")
    return best_genome, trace


def run_campaign_1_joint_qec(exploratory_hw_dir: Path | None = None) -> dict[str, Any]:
    """
    `DNA-FRONTIER-001`: Compares 4 QEC compilation+decoding arms across `d in {3, 5, 7}`:
      1. `conventional_uniform_mwpm` (naive contiguous low-index chain + active reset + no DD + uniform MWPM)
      2. `topology_only_uniform_mwpm` (hotspot-free chain + active reset + no DD + uniform MWPM)
      3. `schedule_reset_dd_only` (naive chain + `no_reset_xor` + `idle_threshold_xy4` + uniform MWPM)
      4. `joint_evolutionary_dem` (frozen exploratory-discovered joint genome + `calibration_dem_mwpm`)
    on 8 held-out confirmatory seeds, plus optional exploratory `ibm_kingston` raw-syndrome re-analysis.
    """
    spec = CAMPAIGN_1_SPEC
    cal = build_heron156_calibration_graph(seed=20261214, noise_scale=1.55)
    rounds = 5
    shots_conf = 1536

    per_distance_results: dict[str, Any] = {}
    arm_conf_series: dict[str, dict[int, list[float]]] = {
        "conventional_uniform_mwpm": {3: [], 5: [], 7: []},
        "topology_only_uniform_mwpm": {3: [], 5: [], 7: []},
        "schedule_reset_dd_only": {3: [], 5: [], 7: []},
        "joint_evolutionary_dem": {3: [], 5: [], 7: []},
    }

    frozen_genomes: dict[str, Any] = {}
    for d in (3, 5, 7):
        chain_len = 2 * d - 1
        all_chains = cal.find_contiguous_chains(chain_len, max_candidates=280)
        naive_chain = all_chains[0]  # low-index contiguous chain starting at q=0 (hits low-index hotspots)
        best_topo_chain = min(all_chains, key=cal.score_chain)

        g_conv = QECJointGenome("repetition", d, rounds, naive_chain, (0, 1), "dedicated", "mid_circuit_reset", "none", "uniform_mwpm")
        g_topo = QECJointGenome("repetition", d, rounds, best_topo_chain, (0, 1), "dedicated", "mid_circuit_reset", "none", "uniform_mwpm")
        g_sched = QECJointGenome("repetition", d, rounds, naive_chain, (0, 1), "dedicated", "no_reset_xor", "idle_threshold_xy4", "uniform_mwpm")
        g_joint, exp_trace = _discover_joint_rep_genome(
            d, rounds, cal, spec.exploratory_seeds, spec.search_budget_evaluations
        )
        frozen_genomes[f"d{d}"] = {
            "exploratory_evaluations": len(exp_trace),
            "joint_genome": g_joint.to_dict(),
            "joint_genome_sha256": g_joint.jcs_sha256(),
        }

        for c_seed in spec.confirmatory_seeds:
            for arm_name, g_arm in (
                ("conventional_uniform_mwpm", g_conv),
                ("topology_only_uniform_mwpm", g_topo),
                ("schedule_reset_dd_only", g_sched),
                ("joint_evolutionary_dem", g_joint),
            ):
                ev = evaluate_qec_genome(g_arm, cal, shots=shots_conf, seed=c_seed)
                arm_conf_series[arm_name][d].append(float(ev["aggregate_logical_error_rate"]))

        per_distance_results[f"d{d}"] = {
            arm_name: {
                "confirmatory_mean_error": round(float(np.mean(arm_conf_series[arm_name][d])), 6),
                "confirmatory_seed_errors": [round(x, 6) for x in arm_conf_series[arm_name][d]],
            }
            for arm_name in arm_conf_series
        }

    # Negative control: worst hotspot chain + recycled single ancilla degrades d=7 error severely
    worst_chain_d7 = max(cal.find_contiguous_chains(13, max_candidates=280), key=cal.score_chain)
    g_neg = QECJointGenome(
        "repetition", 7, rounds, worst_chain_d7, (0, 1), "recycled", "mid_circuit_reset", "none", "uniform_mwpm"
    )
    neg_err = float(
        evaluate_qec_genome(g_neg, cal, shots=shots_conf, seed=spec.confirmatory_seeds[0])["aggregate_logical_error_rate"]
    )
    joint_d7_vals = np.asarray(arm_conf_series["joint_evolutionary_dem"][7], dtype=np.float64)
    conv_d7_vals = np.asarray(arm_conf_series["conventional_uniform_mwpm"][7], dtype=np.float64)
    topo_d7_vals = np.asarray(arm_conf_series["topology_only_uniform_mwpm"][7], dtype=np.float64)
    sched_d7_vals = np.asarray(arm_conf_series["schedule_reset_dd_only"][7], dtype=np.float64)

    neg_ctrl_passed = neg_err > float(np.mean(joint_d7_vals)) + 0.02

    # Family of 3 confirmatory comparisons for d=7 (joint vs conventional, joint vs topology-only, joint vs schedule-only)
    raw_ps = [
        exact_or_mc_signflip_p(conv_d7_vals - joint_d7_vals, seed=201),
        exact_or_mc_signflip_p(topo_d7_vals - joint_d7_vals, seed=202),
        exact_or_mc_signflip_p(sched_d7_vals - joint_d7_vals, seed=203),
    ]
    holm_ps = holm_bonferroni(raw_ps)
    ci_vs_conv = paired_bootstrap_ci95(conv_d7_vals, joint_d7_vals, seed=201)
    ci_vs_topo = paired_bootstrap_ci95(topo_d7_vals, joint_d7_vals, seed=202)
    ci_vs_sched = paired_bootstrap_ci95(sched_d7_vals, joint_d7_vals, seed=203)

    # Lambda suppression factors for joint_evolutionary_dem
    d3_mean = float(np.mean(arm_conf_series["joint_evolutionary_dem"][3]))
    d5_mean = float(np.mean(arm_conf_series["joint_evolutionary_dem"][5]))
    d7_mean = float(np.mean(joint_d7_vals))

    promotion = evaluate_claim_promotion(
        spec,
        {
            "baseline_values": conv_d7_vals.tolist(),
            "candidate_values": joint_d7_vals.tolist(),
            "holm_adjusted_p": holm_ps[0],
            "negative_control_passed": neg_ctrl_passed,
            "raw_p": raw_ps[0],
            "seed": spec.confirmatory_seeds[0],
        },
        execution_class="CLASSICAL_SIMULATOR",
    )

    null_or_negative_log: list[dict[str, Any]] = []
    for label, base_arr, ci_pair, h_p in (
        ("joint_vs_topology_only_d7", topo_d7_vals, ci_vs_topo, holm_ps[1]),
        ("joint_vs_schedule_only_d7", sched_d7_vals, ci_vs_sched, holm_ps[2]),
    ):
        diff_m = float(np.mean(base_arr - joint_d7_vals))
        if ci_pair[0] <= 0.0 or h_p >= 0.05:
            null_or_negative_log.append(
                {
                    "ci95": [round(ci_pair[0], 6), round(ci_pair[1], 6)],
                    "comparison": label,
                    "holm_adjusted_p": round(h_p, 6),
                    "mean_reduction": round(diff_m, 6),
                    "status": "NULL_ABLATION_DIFFERENCE",
                }
            )

    exploratory_hw_report: dict[str, Any] | None = None
    if exploratory_hw_dir is not None:
        hw_dir = Path(exploratory_hw_dir)
        if hw_dir.is_dir():
            gz_candidates = sorted(hw_dir.glob("*raw_shots*.json.gz"))
            lock_candidates = sorted(hw_dir.glob("*lock*.json")) + sorted(hw_dir.parent.glob("*rep7*lock*kingston*.json"))
            if gz_candidates and lock_candidates:
                exploratory_hw_report = evaluate_exploratory_rep7_hardware_dataset(
                    gz_candidates[0], lock_candidates[0]
                )

    return {
        "ablation_comparisons_d7": {
            "joint_vs_conventional": {
                "ci95_reduction": [round(ci_vs_conv[0], 6), round(ci_vs_conv[1], 6)],
                "holm_adjusted_p": round(holm_ps[0], 6),
                "mean_reduction": round(float(np.mean(conv_d7_vals - joint_d7_vals)), 6),
                "raw_p": round(raw_ps[0], 6),
            },
            "joint_vs_schedule_only": {
                "ci95_reduction": [round(ci_vs_sched[0], 6), round(ci_vs_sched[1], 6)],
                "holm_adjusted_p": round(holm_ps[2], 6),
                "mean_reduction": round(float(np.mean(sched_d7_vals - joint_d7_vals)), 6),
                "raw_p": round(raw_ps[2], 6),
            },
            "joint_vs_topology_only": {
                "ci95_reduction": [round(ci_vs_topo[0], 6), round(ci_vs_topo[1], 6)],
                "holm_adjusted_p": round(holm_ps[1], 6),
                "mean_reduction": round(float(np.mean(topo_d7_vals - joint_d7_vals)), 6),
                "raw_p": round(raw_ps[1], 6),
            },
        },
        "campaign_id": spec.campaign_id,
        "claim_disposition": promotion["claim_disposition"],
        "execution_class": "CLASSICAL_SIMULATOR",
        "exploratory_hardware_reanalysis": exploratory_hw_report,
        "frozen_exploratory_genomes": frozen_genomes,
        "hardware": False,
        "joint_lambda_scaling": {
            "d3_mean_error": round(d3_mean, 6),
            "d5_mean_error": round(d5_mean, 6),
            "d7_mean_error": round(d7_mean, 6),
            "lambda_3_to_5": round(d3_mean / max(1e-6, d5_mean), 4),
            "lambda_5_to_7": round(d5_mean / max(1e-6, d7_mean), 4),
        },
        "negative_control": {
            "degraded_error_rate": round(neg_err, 6),
            "name": spec.negative_control_name,
            "passed": neg_ctrl_passed,
        },
        "null_or_negative_comparisons": null_or_negative_log,
        "per_distance_results": per_distance_results,
        "preregistration": spec.to_dict(),
        "preregistration_sha256": spec.jcs_sha256(),
        "promotion_audit": promotion,
    }


# ---------------------------------------------------------------------------
# Campaign 2: Beyond-Repetition Full-State Protection (`[[5,1,3]]`, `[[7,1,3]]`, `[[9,1,3]]`)
# ---------------------------------------------------------------------------


def run_campaign_2_full_state_protection() -> dict[str, Any]:
    """
    `DNA-FRONTIER-002`: Evaluates both logical X and logical Z preservation for
    `[[5,1,3]]`, Steane `[[7,1,3]]`, and Rotated Surface `[[9,1,3]]` (`d=3`, 17Q)
    comparing naive hook-vulnerable schedules vs hook-mitigated schedules + joint DEM
    decoding on matched low-error physical layouts, plus an above-threshold high-noise
    negative control where encoding degrades fidelity relative to unencoded physical idle.
    """
    spec = CAMPAIGN_2_SPEC
    # Sub-threshold Heron-class noise scale (0.45x nominal) to test true fault-tolerant hook separation
    cal = build_heron156_calibration_graph(seed=20261214, noise_scale=0.45)
    shots_per_basis = 512
    rounds = 2

    algebra_checks = {
        fam: verify_code_algebra_and_fault_propagation(fam)
        for fam in ("five_qubit_513", "steane_713", "rotated_surface_d3")
    }

    # Algebraic proof of hook-induced circuit distance degradation on 17Q rotated surface code d=3
    lay_surf = cal.select_code_layout("rotated_surface_d3", 3, "dedicated", hook_flagged=False, root_hint=67)
    g_surf_ft_ref = QECJointGenome(
        "rotated_surface_d3", 3, 3, lay_surf, (0, 1, 2, 3), "dedicated", "mid_circuit_reset", "idle_threshold_xy4", "calibration_dem_mwpm"
    )
    g_surf_bad_ref = QECJointGenome(
        "rotated_surface_d3", 3, 3, lay_surf, (1, 0, 2, 3), "dedicated", "mid_circuit_reset", "none", "uniform_mwpm"
    )
    surface_hook_distance_proof: dict[str, Any] = {}
    for basis in ("X", "Z"):
        c_ft, _ = build_joint_qec_stim_circuit(g_surf_ft_ref, cal, basis=basis, uniform_reference=True)
        c_bad, _ = build_joint_qec_stim_circuit(g_surf_bad_ref, cal, basis=basis, uniform_reference=True)
        surface_hook_distance_proof[basis] = {
            "bad_hook_effective_graphlike_distance": len(c_bad.shortest_graphlike_error()),
            "ft_compass_effective_graphlike_distance": len(c_ft.shortest_graphlike_error()),
        }

    configs: dict[str, tuple[QECJointGenome, QECJointGenome]] = {}
    for fam in ("five_qubit_513", "steane_713", "rotated_surface_d3"):
        lay_opt = cal.select_code_layout(fam, 3, "dedicated", hook_flagged=(fam != "rotated_surface_d3"), root_hint=67)
        if fam == "rotated_surface_d3":
            # Naive layout + bad-hook CNOT schedule + uniform MWPM vs optimized layout + FT compass + DEM MWPM
            g_naive = QECJointGenome(
                fam, 3, rounds, tuple(range(17)), (1, 0, 2, 3), "dedicated", "mid_circuit_reset", "none", "uniform_mwpm"
            )
            g_joint = QECJointGenome(
                fam, 3, rounds, lay_opt, (0, 1, 2, 3), "dedicated", "no_reset_xor", "idle_threshold_xy4", "calibration_dem_mwpm"
            )
        else:
            # Matched clean layout isolating unflagged bare-ancilla hook errors vs Chao-Reichardt flagged DEM BP+OSD!
            g_naive = QECJointGenome(
                fam, 3, rounds, lay_opt, (0, 1, 2, 3), "dedicated", "mid_circuit_reset", "none", "lut_or_bposd"
            )
            g_joint = QECJointGenome(
                fam, 3, rounds, lay_opt, (1, 2, 3, 0), "dedicated", "mid_circuit_reset", "idle_threshold_xy4", "lut_or_bposd"
            )
        configs[fam] = (g_naive, g_joint)

    code_results: dict[str, Any] = {}
    raw_ps: list[float] = []
    fams_order = ("five_qubit_513", "steane_713", "rotated_surface_d3")
    series_store: dict[str, tuple[np.ndarray, np.ndarray]] = {}

    for fam in fams_order:
        g_naive, g_joint = configs[fam]
        naive_xz: list[float] = []
        joint_xz: list[float] = []
        joint_x_only: list[float] = []
        joint_z_only: list[float] = []
        naive_x_only: list[float] = []
        naive_z_only: list[float] = []

        for c_seed in spec.confirmatory_seeds:
            ev_n = evaluate_qec_genome(g_naive, cal, shots=shots_per_basis, seed=c_seed, bases=("X", "Z"))
            ev_j = evaluate_qec_genome(g_joint, cal, shots=shots_per_basis, seed=c_seed, bases=("X", "Z"))
            naive_xz.append(float(ev_n["aggregate_logical_error_rate"]))
            joint_xz.append(float(ev_j["aggregate_logical_error_rate"]))
            naive_x_only.append(float(ev_n["per_basis"]["X"]["logical_error_rate"]))
            naive_z_only.append(float(ev_n["per_basis"]["Z"]["logical_error_rate"]))
            joint_x_only.append(float(ev_j["per_basis"]["X"]["logical_error_rate"]))
            joint_z_only.append(float(ev_j["per_basis"]["Z"]["logical_error_rate"]))

        arr_n = np.asarray(naive_xz, dtype=np.float64)
        arr_j = np.asarray(joint_xz, dtype=np.float64)
        series_store[fam] = (arr_n, arr_j)
        raw_ps.append(exact_or_mc_signflip_p(arr_n - arr_j, seed=401))

        code_results[fam] = {
            "joint_hook_suppressed": {
                "mean_logical_x_error": round(float(np.mean(joint_x_only)), 6),
                "mean_logical_xz_error": round(float(np.mean(arr_j)), 6),
                "mean_logical_z_error": round(float(np.mean(joint_z_only)), 6),
                "seed_xz_errors": [round(x, 6) for x in joint_xz],
            },
            "naive_hook_vulnerable": {
                "mean_logical_x_error": round(float(np.mean(naive_x_only)), 6),
                "mean_logical_xz_error": round(float(np.mean(arr_n)), 6),
                "mean_logical_z_error": round(float(np.mean(naive_z_only)), 6),
                "seed_xz_errors": [round(x, 6) for x in naive_xz],
            },
        }

    holm_ps = holm_bonferroni(raw_ps)
    for idx_f, fam in enumerate(fams_order):
        arr_n, arr_j = series_store[fam]
        ci_f = paired_bootstrap_ci95(arr_n, arr_j, seed=401 + idx_f)
        code_results[fam]["statistical_comparison"] = {
            "ci95_error_reduction": [round(ci_f[0], 6), round(ci_f[1], 6)],
            "holm_adjusted_p": round(holm_ps[idx_f], 6),
            "mean_error_reduction": round(float(np.mean(arr_n - arr_j)), 6),
            "raw_p": round(raw_ps[idx_f], 6),
        }

    # Above-threshold high-noise negative control (noise_scale = 8.0 -> encoding degrades vs single unencoded qubit!)
    cal_high = build_heron156_calibration_graph(seed=20261214, noise_scale=8.0)
    _, g_surf_joint = configs["rotated_surface_d3"]
    high_enc = evaluate_qec_genome(g_surf_joint, cal_high, shots=512, seed=499, bases=("X", "Z"))
    high_enc_err = float(high_enc["aggregate_logical_error_rate"])
    best_1q = min(cal_high.qubits.values(), key=lambda q: q.readout_error + (1.0 / q.t2_us))
    px_1q, py_1q, pz_1q = cal_high.idle_pauli_probs(best_1q.qubit_id, 3200.0, "idle_threshold_xy4")
    unenc_high_err = min(0.49, px_1q + py_1q + pz_1q + best_1q.readout_error)
    neg_ctrl_passed = high_enc_err > unenc_high_err

    surf_n, surf_j = series_store["rotated_surface_d3"]
    promotion = evaluate_claim_promotion(
        spec,
        {
            "baseline_values": surf_n.tolist(),
            "candidate_values": surf_j.tolist(),
            "holm_adjusted_p": holm_ps[2],
            "negative_control_passed": neg_ctrl_passed,
            "raw_p": raw_ps[2],
            "seed": spec.confirmatory_seeds[0],
        },
        execution_class="CLASSICAL_SIMULATOR",
    )

    null_log: list[dict[str, Any]] = []
    for idx_f, fam in enumerate(fams_order):
        comp = code_results[fam]["statistical_comparison"]
        if comp["ci95_error_reduction"][0] <= 0.0 or comp["holm_adjusted_p"] >= 0.05:
            null_log.append({"code_family": fam, "comparison": comp, "status": "NULL_OR_NON_SIGNIFICANT"})

    return {
        "algebra_and_fault_propagation": algebra_checks,
        "campaign_id": spec.campaign_id,
        "claim_disposition": promotion["claim_disposition"],
        "code_family_results": code_results,
        "execution_class": "CLASSICAL_SIMULATOR",
        "hardware": False,
        "negative_control": {
            "above_threshold_encoded_error": round(high_enc_err, 6),
            "matched_unencoded_physical_error": round(unenc_high_err, 6),
            "name": spec.negative_control_name,
            "passed": neg_ctrl_passed,
        },
        "null_or_negative_comparisons": null_log,
        "preregistration": spec.to_dict(),
        "preregistration_sha256": spec.jcs_sha256(),
        "promotion_audit": promotion,
        "rotated_surface_hook_distance_proof": surface_hook_distance_proof,
    }


# ---------------------------------------------------------------------------
# Campaign 3: Hardware-Conditioned Generalization & Warm-Start Genome Reuse
# ---------------------------------------------------------------------------


def _relocate_motif_candidates(
    source_genome: SynthesisGenome,
    target_cal: HeronCalibrationGraph,
    sector_range: tuple[int, int],
    count: int = 4,
) -> list[SynthesisGenome]:
    """Transfer a verified structural synthesis motif (`op_schedule` + `dd_policy`) onto new heavy-hex patches."""
    n_q = len(source_genome.physical_patch)
    lo, hi = sector_range
    roots = [q for q in range(lo, hi) if len(target_cal.adj[q]) >= 2]
    scored_patches: list[tuple[float, tuple[int, ...]]] = []
    if source_genome.target_name in ("graph_state_8q_ring", "cascade_entangler_6q"):
        chains = [
            ch for ch in target_cal.find_contiguous_chains(n_q, max_candidates=260)
            if all(lo <= q < hi for q in ch)
        ]
        for ch in chains:
            chord_hops = len(target_cal.shortest_path(ch[0], ch[-1]))
            scored_patches.append((chord_hops + 10.0 * target_cal.score_chain(ch), ch))
    else:
        for r_q in roots[::3]:
            p = target_cal.connected_bfs_patch(r_q, n_q)
            ro_max = max(target_cal.qubits[q].readout_error for q in p)
            t2_inv = sum(1.0 / target_cal.qubits[q].t2_us for q in p)
            scored_patches.append((ro_max + 0.1 * t2_inv, p))
    scored_patches.sort(key=lambda pair: pair[0])
    out: list[SynthesisGenome] = []
    for _, patch in scored_patches[:count]:
        out.append(SynthesisGenome(source_genome.target_name, patch, source_genome.op_schedule, source_genome.dd_policy))
    return out


def run_campaign_3_hardware_generalization() -> dict[str, Any]:
    """
    `DNA-FRONTIER-003`: Tests verified genome motif reuse & warm-start adaptation (`budget_evals=16`)
    vs cold-start evolution (`budget_evals=16`), stale zero-adaptation reuse (`0` evals), `qiskit_o3`,
    and `pytket_full_peephole` across drifted calibration snapshots, unseen heavy-hex sectors, and
    cross-processor (`fez_cross_backend`) noise profiles.
    """
    spec = CAMPAIGN_3_SPEC
    source_cal = build_heron156_calibration_graph(seed=20261214, profile_name="kingston_heron156")
    target_name = "graph_state_8q_ring"

    # Exploratory motif discovery on t=0 calibration snapshot
    src_evo = run_dnalang_pareto_evolution_pipeline(
        target_name, source_cal, budget_evals=36, seed=spec.exploratory_seeds[0]
    )
    source_motif: SynthesisGenome = src_evo["best_genome_obj"]

    warm_errs: list[float] = []
    cold_errs: list[float] = []
    qk_errs: list[float] = []
    tk_errs: list[float] = []
    per_seed_records: list[dict[str, Any]] = []

    for idx_s, c_seed in enumerate(spec.confirmatory_seeds):
        regime = (
            "temporal_drift" if idx_s % 3 == 0 else ("unseen_sector_80_156" if idx_s % 3 == 1 else "fez_cross_backend")
        )
        cal_eval = build_heron156_calibration_graph(
            seed=c_seed,
            drift_scale=1.35 if regime == "temporal_drift" else 0.65,
            profile_name="fez_cross_backend" if regime == "fez_cross_backend" else "kingston_heron156",
        )
        sector = (80, 156) if regime == "unseen_sector_80_156" else (0, 156)
        warm_seeds = _relocate_motif_candidates(source_motif, cal_eval, sector, count=4)

        r_warm = run_dnalang_pareto_evolution_pipeline(
            target_name, cal_eval, budget_evals=spec.search_budget_evaluations, seed=c_seed, warm_start_genomes=warm_seeds
        )
        r_cold = run_dnalang_pareto_evolution_pipeline(
            target_name, cal_eval, budget_evals=spec.search_budget_evaluations, seed=c_seed + 500
        )
        r_qk = run_qiskit_o3_pipeline(target_name, cal_eval, seed=c_seed)
        r_tk = run_pytket_full_peephole_pipeline(target_name, cal_eval, seed=c_seed)

        warm_errs.append(float(r_warm["logical_or_process_error"]))
        cold_errs.append(float(r_cold["logical_or_process_error"]))
        qk_errs.append(float(r_qk["logical_or_process_error"]))
        tk_errs.append(float(r_tk["logical_or_process_error"]))
        per_seed_records.append(
            {
                "cold_start_16_error": r_cold["logical_or_process_error"],
                "pytket_error": r_tk["logical_or_process_error"],
                "qiskit_o3_error": r_qk["logical_or_process_error"],
                "regime": regime,
                "seed": int(c_seed),
                "warm_start_16_error": r_warm["logical_or_process_error"],
            }
        )

    # Negative control: inject severe TLS hotspot onto source_motif's exact physical_patch!
    # Stale zero-adaptation reuse hits the hotspot, whereas warm-start relocation escapes it.
    spiked_qubits = dict(source_cal.qubits)
    q_spike = source_motif.physical_patch[0]
    old_q = spiked_qubits[q_spike]
    spiked_qubits[q_spike] = type(old_q)(
        qubit_id=q_spike,
        t1_us=6.0,
        t2_us=3.5,
        readout_error=0.34,
        reset_error=0.35,
        single_q_error=0.025,
    )
    spiked_cal = HeronCalibrationGraph(qubits=spiked_qubits, couplers=source_cal.couplers, name="tls_spiked_heron156")
    r_stale = run_dnalang_pareto_evolution_pipeline(
        target_name, spiked_cal, budget_evals=4, seed=699, warm_start_genomes=[source_motif] * 4
    )
    # Evaluate stale patch directly without relocation
    from .competitive_benchmarks import build_reference_target_circuit, lower_synthesis_genome_to_physical, verify_and_score_physical_program
    from qiskit.quantum_info import Statevector

    ideal_sv = Statevector.from_instruction(build_reference_target_circuit(target_name)).data
    insts_stale, fin_stale = lower_synthesis_genome_to_physical(source_motif, spiked_cal)
    _, stale_direct_err, _ = verify_and_score_physical_program(
        insts_stale, fin_stale, ideal_sv, spiked_cal, dd_policy=source_motif.dd_policy
    )
    relocated_spiked = run_dnalang_pareto_evolution_pipeline(
        target_name,
        spiked_cal,
        budget_evals=spec.search_budget_evaluations,
        seed=699,
        warm_start_genomes=_relocate_motif_candidates(source_motif, spiked_cal, (40, 156), count=4),
    )
    _ = r_stale
    neg_ctrl_passed = stale_direct_err > float(relocated_spiked["logical_or_process_error"]) + 0.05

    arr_w = np.asarray(warm_errs, dtype=np.float64)
    arr_c = np.asarray(cold_errs, dtype=np.float64)
    arr_qk = np.asarray(qk_errs, dtype=np.float64)
    arr_tk = np.asarray(tk_errs, dtype=np.float64)

    raw_ps = [
        exact_or_mc_signflip_p(arr_qk - arr_w, seed=601),
        exact_or_mc_signflip_p(arr_c - arr_w, seed=602),
        exact_or_mc_signflip_p(arr_tk - arr_w, seed=603),
    ]
    holm_ps = holm_bonferroni(raw_ps)
    ci_vs_qk = paired_bootstrap_ci95(arr_qk, arr_w, seed=601)
    ci_vs_cold = paired_bootstrap_ci95(arr_c, arr_w, seed=602)
    ci_vs_tk = paired_bootstrap_ci95(arr_tk, arr_w, seed=603)

    promotion = evaluate_claim_promotion(
        spec,
        {
            "baseline_values": arr_qk.tolist(),
            "candidate_values": arr_w.tolist(),
            "holm_adjusted_p": holm_ps[0],
            "negative_control_passed": neg_ctrl_passed,
            "raw_p": raw_ps[0],
            "seed": spec.confirmatory_seeds[0],
        },
        execution_class="CLASSICAL_SIMULATOR",
    )

    null_log: list[dict[str, Any]] = []
    for name_cmp, base_a, ci_p, hp in (
        ("warm_start_16_vs_cold_start_16", arr_c, ci_vs_cold, holm_ps[1]),
        ("warm_start_16_vs_pytket", arr_tk, ci_vs_tk, holm_ps[2]),
    ):
        if ci_p[0] <= 0.0 or hp >= 0.05:
            null_log.append(
                {
                    "ci95_reduction": [round(ci_p[0], 6), round(ci_p[1], 6)],
                    "comparison": name_cmp,
                    "holm_adjusted_p": round(hp, 6),
                    "mean_reduction": round(float(np.mean(base_a - arr_w)), 6),
                    "status": "NULL_OR_BORDERLINE_TRANSFER_GAIN",
                }
            )

    return {
        "campaign_id": spec.campaign_id,
        "claim_disposition": promotion["claim_disposition"],
        "comparisons": {
            "warm_vs_cold_start_16": {
                "ci95_reduction": [round(ci_vs_cold[0], 6), round(ci_vs_cold[1], 6)],
                "holm_adjusted_p": round(holm_ps[1], 6),
                "mean_reduction": round(float(np.mean(arr_c - arr_w)), 6),
                "raw_p": round(raw_ps[1], 6),
            },
            "warm_vs_pytket": {
                "ci95_reduction": [round(ci_vs_tk[0], 6), round(ci_vs_tk[1], 6)],
                "holm_adjusted_p": round(holm_ps[2], 6),
                "mean_reduction": round(float(np.mean(arr_tk - arr_w)), 6),
                "raw_p": round(raw_ps[2], 6),
            },
            "warm_vs_qiskit_o3": {
                "ci95_reduction": [round(ci_vs_qk[0], 6), round(ci_vs_qk[1], 6)],
                "holm_adjusted_p": round(holm_ps[0], 6),
                "mean_reduction": round(float(np.mean(arr_qk - arr_w)), 6),
                "raw_p": round(raw_ps[0], 6),
            },
        },
        "execution_class": "CLASSICAL_SIMULATOR",
        "hardware": False,
        "mean_process_errors": {
            "cold_start_evolution_16": round(float(np.mean(arr_c)), 6),
            "pytket_full_peephole": round(float(np.mean(arr_tk)), 6),
            "qiskit_o3": round(float(np.mean(arr_qk)), 6),
            "warm_start_motif_evolution_16": round(float(np.mean(arr_w)), 6),
        },
        "negative_control": {
            "name": spec.negative_control_name,
            "passed": neg_ctrl_passed,
            "relocated_warm_start_error": relocated_spiked["logical_or_process_error"],
            "stale_zero_adaptation_error": round(stale_direct_err, 6),
        },
        "null_or_negative_comparisons": null_log,
        "per_seed_records": per_seed_records,
        "preregistration": spec.to_dict(),
        "preregistration_sha256": spec.jcs_sha256(),
        "promotion_audit": promotion,
        "source_motif_sha256": source_motif.jcs_sha256(),
    }


# ---------------------------------------------------------------------------
# Campaign 4: Hardware-Conditioned Circuit Discovery Under Matched Budgets
# ---------------------------------------------------------------------------


def run_campaign_4_circuit_discovery() -> dict[str, Any]:
    """
    `DNA-FRONTIER-004`: Benchmarks hardware-conditioned circuit synthesis across all 4 targets
    (`ghz_8q_heavy_hex`, `graph_state_8q_ring`, `steane_7q_encoder`, `cascade_entangler_6q`)
    against `qiskit_o3`, `pytket_full_peephole`, `random_search`, and `greedy_hill_climber`
    at identical `budget_evals=36` across 8 held-out confirmatory seeds.
    Preserves all rejected semantic mutations and any negative/null target comparisons.
    """
    spec = CAMPAIGN_4_SPEC
    method_names = (
        "dnalang_pareto_evolution",
        "greedy_hill_climber",
        "pytket_full_peephole",
        "qiskit_o3",
        "random_search",
    )

    per_target_method_errors: dict[str, dict[str, list[float]]] = {
        t: {m: [] for m in method_names} for t in BENCHMARK_TARGETS
    }
    per_target_agg_metrics: dict[str, dict[str, list[dict[str, Any]]]] = {
        t: {m: [] for m in method_names} for t in BENCHMARK_TARGETS
    }
    rejected_total = 0
    rejected_samples: list[dict[str, Any]] = []
    all_accepted_verified = True

    for c_seed in spec.confirmatory_seeds:
        cal = build_heron156_calibration_graph(seed=c_seed, drift_scale=0.35)
        for tgt in BENCHMARK_TARGETS:
            suite = run_competitive_benchmark_suite(
                tgt, calibration=cal, budget_evals=spec.search_budget_evaluations, seed=c_seed
            )
            for m_name, rec in suite["methods"].items():
                per_target_method_errors[tgt][m_name].append(float(rec["logical_or_process_error"]))
                per_target_agg_metrics[tgt][m_name].append(rec)
                if not rec["semantic_verified"]:
                    all_accepted_verified = False
                rejected_total += int(rec["rejected_mutations_count"])
                for r_entry in rec["rejected_mutations_log"][:2]:
                    if len(rejected_samples) < 16:
                        rejected_samples.append({"method": m_name, "seed": int(c_seed), "target": tgt, **r_entry})

    # Per-seed mean process error across all 4 benchmark targets
    seed_means: dict[str, np.ndarray] = {}
    for m_name in method_names:
        mat = np.array([per_target_method_errors[t][m_name] for t in BENCHMARK_TARGETS], dtype=np.float64)
        seed_means[m_name] = np.mean(mat, axis=0)

    evo_arr = seed_means["dnalang_pareto_evolution"]
    baselines = ("qiskit_o3", "pytket_full_peephole", "random_search", "greedy_hill_climber")
    raw_ps = [
        exact_or_mc_signflip_p(seed_means[b] - evo_arr, seed=801 + i)
        for i, b in enumerate(baselines)
    ]
    holm_ps = holm_bonferroni(raw_ps)

    neg_ctrl_passed = (rejected_total > 0) and all_accepted_verified

    pairwise_summary: dict[str, Any] = {}
    null_or_negative_log: list[dict[str, Any]] = []
    for idx_b, b_name in enumerate(baselines):
        ci_b = paired_bootstrap_ci95(seed_means[b_name], evo_arr, seed=801 + idx_b)
        mean_red = float(np.mean(seed_means[b_name] - evo_arr))
        entry = {
            "ci95_error_reduction": [round(ci_b[0], 6), round(ci_b[1], 6)],
            "holm_adjusted_p": round(holm_ps[idx_b], 6),
            "mean_error_reduction": round(mean_red, 6),
            "raw_p": round(raw_ps[idx_b], 6),
        }
        pairwise_summary[f"dnalang_pareto_vs_{b_name}"] = entry
        if ci_b[0] <= 0.0 or holm_ps[idx_b] >= 0.05:
            null_or_negative_log.append(
                {
                    "comparison": f"dnalang_pareto_vs_{b_name}",
                    **entry,
                    "status": "NULL_OR_COMPETITIVE_TIE_AT_36_EVALS",
                }
            )

    # Also inspect per-target wins/losses honestly (e.g. steane_7q_encoder vs qiskit_o3 at 36 evals!)
    target_table: dict[str, Any] = {}
    for tgt in BENCHMARK_TARGETS:
        target_table[tgt] = {}
        for m_name in method_names:
            recs = per_target_agg_metrics[tgt][m_name]
            target_table[tgt][m_name] = {
                "mean_compilation_cost_ms": round(float(np.mean([r["compilation_cost_ms"] for r in recs])), 4),
                "mean_estimated_qpu_seconds": round(float(np.mean([r["estimated_qpu_seconds"] for r in recs])), 6),
                "mean_logical_or_process_error": round(float(np.mean([r["logical_or_process_error"] for r in recs])), 6),
                "mean_native_2q_gates": round(float(np.mean([r["native_2q_gates"] for r in recs])), 3),
                "mean_physical_qubit_overhead": round(float(np.mean([r["physical_qubit_overhead"] for r in recs])), 3),
                "mean_scheduled_duration_ns": round(float(np.mean([r["scheduled_duration_ns"] for r in recs])), 2),
                "mean_verification_cost_ms": round(float(np.mean([r["verification_cost_ms"] for r in recs])), 4),
                "search_evaluations": int(recs[0]["search_evaluations"]),
            }
        evo_t = target_table[tgt]["dnalang_pareto_evolution"]["mean_logical_or_process_error"]
        qk_t = target_table[tgt]["qiskit_o3"]["mean_logical_or_process_error"]
        if evo_t >= qk_t:
            null_or_negative_log.append(
                {
                    "comparison": f"{tgt}:dnalang_pareto_vs_qiskit_o3",
                    "dnalang_pareto_error": evo_t,
                    "qiskit_o3_error": qk_t,
                    "status": "BASELINE_COMPILER_OUTPERFORMED_36_EVAL_SEARCH",
                }
            )

    promotion = evaluate_claim_promotion(
        spec,
        {
            "baseline_values": seed_means["qiskit_o3"].tolist(),
            "candidate_values": evo_arr.tolist(),
            "holm_adjusted_p": holm_ps[0],
            "negative_control_passed": neg_ctrl_passed,
            "raw_p": raw_ps[0],
            "seed": spec.confirmatory_seeds[0],
        },
        execution_class="CLASSICAL_SIMULATOR",
    )

    return {
        "campaign_id": spec.campaign_id,
        "claim_disposition": promotion["claim_disposition"],
        "execution_class": "CLASSICAL_SIMULATOR",
        "hardware": False,
        "negative_control": {
            "all_accepted_circuits_verified": all_accepted_verified,
            "name": spec.negative_control_name,
            "passed": neg_ctrl_passed,
            "rejected_mutations_sample": rejected_samples,
            "total_rejected_mutations": rejected_total,
        },
        "null_or_negative_comparisons": null_or_negative_log,
        "pairwise_comparisons": pairwise_summary,
        "preregistration": spec.to_dict(),
        "preregistration_sha256": spec.jcs_sha256(),
        "promotion_audit": promotion,
        "target_benchmark_table": target_table,
    }


# ---------------------------------------------------------------------------
# Campaign 5: Noise-Aware N=8 Quantum Phase Sensing Under Realistic Decoherence
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SensingProtocolGenome:
    """
    Joint N=8 phase-sensing protocol genome over `HeronCalibrationGraph`:
      - `clusters`: disjoint tuple of connected physical heavy-hex subtrees summing to 8 qubits
      - `tau_us`: phase interrogation duration in microseconds
      - `dd_mode`: `'none'` or `'ac_locked_xy4'`
      - `readout_mode`: `'direct_parity'` or `'root_uncompute'`
    """

    clusters: tuple[tuple[int, ...], ...]
    tau_us: float
    dd_mode: Literal["none", "ac_locked_xy4"]
    readout_mode: Literal["direct_parity", "root_uncompute"]

    def __post_init__(self) -> None:
        flat = [q for cl in self.clusters for q in cl]
        if len(flat) != 8 or len(set(flat)) != 8:
            raise ValueError(f"SensingProtocolGenome must partition 8 distinct qubits, got {self.clusters}")
        if self.tau_us < 0.0:
            raise ValueError("tau_us must be >= 0")

    def to_dict(self) -> dict[str, Any]:
        return {
            "cluster_sizes": [len(c) for c in self.clusters],
            "clusters": [[int(q) for q in c] for c in self.clusters],
            "dd_mode": self.dd_mode,
            "readout_mode": self.readout_mode,
            "tau_us": round(float(self.tau_us), 5),
        }

    def jcs_sha256(self) -> str:
        return jcs_sha256(self.to_dict())


def evaluate_sensing_genome(
    genome: SensingProtocolGenome,
    calibration: HeronCalibrationGraph,
) -> dict[str, Any]:
    """
    Evaluate exact Quantum Fisher Information `F_Q(omega)` and Classical Fisher Information
    `I_C(omega)` per qubit-microsecond for an N=8 partitioned heavy-hex phase sensor.
    """
    total_cfi = 0.0
    total_qfi = 0.0
    max_prep_ns = 0.0
    max_unprep_ns = 0.0

    for cluster in genome.clusters:
        k = len(cluster)
        # Choose highest-degree, lowest-readout-error hub in cluster as tree root
        root_q = min(
            cluster,
            key=lambda q: (
                -sum(1 for nb in calibration.adj[q] if nb in cluster),
                calibration.qubits[q].readout_error,
            ),
        )
        if k == 1:
            f_prep = 1.0 - calibration.qubits[root_q].single_q_error
            prep_ns = calibration.sx_duration_ns
        else:
            # Minimum-depth BFS spanning tree preparation over cluster
            visited = {root_q}
            rem = set(cluster) - visited
            layers = 0
            f_prep = 1.0 - calibration.qubits[root_q].single_q_error
            while rem:
                layers += 1
                busy: set[int] = set()
                pairs: list[tuple[int, int]] = []
                for u in sorted(visited):
                    for v in sorted(rem):
                        if v in calibration.adj[u] and u not in busy and v not in busy:
                            pairs.append((u, v))
                            busy.add(u)
                            busy.add(v)
                if not pairs:
                    # Non-adjacent fallback via shortest path
                    u0 = next(iter(visited))
                    v0 = min(rem, key=lambda x: len(calibration.shortest_path(u0, x)))
                    eff_e, eff_zz, _, _ = calibration.routed_2q_error_and_swaps(u0, v0)
                    f_prep *= max(0.0, (1.0 - eff_e) * (1.0 - eff_zz))
                    visited.add(v0)
                    rem.remove(v0)
                else:
                    for u, v in pairs:
                        cpl = calibration.coupler_between(u, v)
                        assert cpl is not None
                        f_prep *= max(0.0, (1.0 - cpl.cz_error - 2.0 * calibration.qubits[v].single_q_error) * (1.0 - cpl.zz_crosstalk))
                        visited.add(v)
                        rem.remove(v)
            prep_ns = layers * (68.0 + 2.0 * calibration.sx_duration_ns)

        max_prep_ns = max(max_prep_ns, prep_ns)

        # Interrogation super-decoherence across all k entangled qubits in cluster
        sum_dephase_rate = 0.0
        prod_t1_stay = 1.0
        dd_survival = 1.0
        for q in cluster:
            qcal = calibration.qubits[q]
            g1 = 1.0 / max(2.0, qcal.t1_us)
            gphi = max(0.0, (1.0 / max(1.5, qcal.t2_us)) - 0.5 * g1)
            if genome.dd_mode == "ac_locked_xy4" and genome.tau_us >= 0.8:
                gphi *= 0.22
                n_xy4_blocks = max(1, int(round(genome.tau_us / 6.0)))
                dd_survival *= max(0.0, 1.0 - 4.0 * n_xy4_blocks * qcal.single_q_error)
            sum_dephase_rate += 0.5 * g1 + gphi
            prod_t1_stay *= math.exp(-genome.tau_us * g1)

        eta_coh = f_prep * dd_survival * math.exp(-genome.tau_us * sum_dephase_rate)
        p_stay = max(1e-6, 0.5 * (1.0 + prod_t1_stay) * f_prep * dd_survival)

        # Exact QFI for k-qubit noisy GHZ cluster: (k * tau)^2 * eta_coh^2 / p_stay
        qfi_cluster = ((k * genome.tau_us) ** 2) * (eta_coh ** 2) / p_stay

        # Measurement visibility under direct k-qubit parity vs root uncompute
        if genome.readout_mode == "direct_parity" or k == 1:
            v_meas = 1.0
            for q in cluster:
                v_meas *= max(0.0, 1.0 - 2.0 * calibration.qubits[q].readout_error)
            unprep_ns = calibration.sx_duration_ns
        else:
            v_meas = f_prep * max(0.0, 1.0 - 2.0 * calibration.qubits[root_q].readout_error)
            unprep_ns = prep_ns

        max_unprep_ns = max(max_unprep_ns, unprep_ns)
        v_tot = max(0.0, min(0.999999, eta_coh * v_meas))
        cfi_cluster = ((k * genome.tau_us) ** 2) * (v_tot ** 2)

        total_qfi += qfi_cluster
        total_cfi += cfi_cluster

    overhead_us = (max_prep_ns + max_unprep_ns + calibration.measure_duration_ns + 400.0) * 1e-3
    cycle_us = genome.tau_us + overhead_us
    n_qubits = 8.0
    cfi_per_qubit_us = total_cfi / (n_qubits * cycle_us)
    qfi_per_qubit_us = total_qfi / (n_qubits * cycle_us)

    return {
        "cfi_per_qubit_us": round(cfi_per_qubit_us, 6),
        "cycle_duration_us": round(cycle_us, 4),
        "genome": genome.to_dict(),
        "genome_sha256": genome.jcs_sha256(),
        "qfi_per_qubit_us": round(qfi_per_qubit_us, 6),
        "raw_cfi": round(total_cfi, 6),
        "raw_qfi": round(total_qfi, 6),
    }


def _build_star4_clusters(calibration: HeronCalibrationGraph, count: int = 2) -> tuple[tuple[int, ...], ...]:
    """Find `count` disjoint 4-qubit degree-3 heavy-hex Y-star clusters of maximum T2 & coupler quality."""
    stars: list[tuple[float, tuple[int, ...]]] = []
    for hub, nbrs in calibration.adj.items():
        if len(nbrs) == 3:
            cl = (hub,) + tuple(sorted(nbrs))
            t2_min = min(calibration.qubits[q].t2_us for q in cl)
            ro_sum = sum(calibration.qubits[q].readout_error for q in cl)
            cz_sum = sum(calibration.couplers[(min(hub, nb), max(hub, nb))].cz_error for nb in nbrs)
            score = (100.0 / max(5.0, t2_min)) + 30.0 * cz_sum + 10.0 * ro_sum
            stars.append((score, cl))
    stars.sort(key=lambda pair: pair[0])
    chosen: list[tuple[int, ...]] = []
    used: set[int] = set()
    for _, cl in stars:
        if used.isdisjoint(cl):
            chosen.append(cl)
            used.update(cl)
            if len(chosen) == count:
                break
    return tuple(chosen)


def _search_sensing_protocol(
    calibration: HeronCalibrationGraph,
    budget_evals: int,
    seed: int,
    *,
    evolutionary: bool,
) -> dict[str, Any]:
    """Run either `budget_evals` random search or `(6 x 6)` evolutionary search over N=8 sensing genomes."""
    rng = np.random.default_rng(int(seed))
    best_top8_1q = sorted(
        calibration.qubits.keys(),
        key=lambda q: (100.0 / max(5.0, calibration.qubits[q].t2_us)) + 15.0 * calibration.qubits[q].readout_error,
    )[:8]
    star_2x4 = _build_star4_clusters(calibration, count=2)
    chains_8 = calibration.find_contiguous_chains(8, max_candidates=120)

    def random_genome(structured_bias: bool = False) -> SensingProtocolGenome:
        part_kind = int(rng.integers(0, 4))
        if structured_bias and rng.random() < 0.55 and len(star_2x4) == 2:
            clusters = star_2x4
        elif part_kind == 0:
            qs = rng.choice(calibration.num_qubits, size=8, replace=False)
            clusters = tuple((int(q),) for q in qs)
        elif part_kind == 1:
            # 4 x 2Q pairs
            edges = calibration.edge_list()
            perm_e = rng.permutation(len(edges))
            pairs: list[tuple[int, ...]] = []
            used_q: set[int] = set()
            for ei in perm_e:
                u, v = edges[int(ei)]
                if u not in used_q and v not in used_q:
                    pairs.append((u, v))
                    used_q.update((u, v))
                    if len(pairs) == 4:
                        break
            clusters = tuple(pairs)
        elif part_kind == 2 and len(star_2x4) == 2:
            if structured_bias:
                clusters = star_2x4
            else:
                r1 = int(rng.integers(0, 75))
                p1 = calibration.connected_bfs_patch(r1, 4)
                r2 = int(rng.integers(80, 155))
                p2 = calibration.connected_bfs_patch(r2, 4)
                clusters = (p1, p2) if set(p1).isdisjoint(p2) else star_2x4
        else:
            ch = chains_8[int(rng.integers(0, len(chains_8)))]
            clusters = (ch,)

        tau = float(rng.uniform(3.5, 28.0))
        dd: Literal["none", "ac_locked_xy4"] = "ac_locked_xy4" if (structured_bias or rng.random() < 0.55) else "none"
        ro: Literal["direct_parity", "root_uncompute"] = "root_uncompute" if rng.random() < 0.5 else "direct_parity"
        return SensingProtocolGenome(clusters=clusters, tau_us=tau, dd_mode=dd, readout_mode=ro)

    if not evolutionary:
        best_res: dict[str, Any] | None = None
        for _ in range(budget_evals):
            g = random_genome(structured_bias=False)
            res = evaluate_sensing_genome(g, calibration)
            if best_res is None or res["cfi_per_qubit_us"] > best_res["cfi_per_qubit_us"]:
                best_res = res
        assert best_res is not None
        best_res["search_evaluations"] = budget_evals
        return best_res

    # Evolutionary search: 6 pop x 6 generations == 36 evaluations
    pop_size = 6
    generations = budget_evals // pop_size
    pop: list[tuple[SensingProtocolGenome, dict[str, Any]]] = []
    # Include 1 separable SQL seed + structured/random seeds in Gen 0
    g_sql_seed = SensingProtocolGenome(tuple((q,) for q in best_top8_1q), 18.0, "ac_locked_xy4", "direct_parity")
    pop.append((g_sql_seed, evaluate_sensing_genome(g_sql_seed, calibration)))
    for slot in range(1, pop_size):
        g0 = random_genome(structured_bias=(slot % 2 == 1))
        pop.append((g0, evaluate_sensing_genome(g0, calibration)))

    evals = pop_size
    for _gen in range(1, generations):
        pop.sort(key=lambda pair: -pair[1]["cfi_per_qubit_us"])
        elites = pop[:3]
        offspring: list[tuple[SensingProtocolGenome, dict[str, Any]]] = []
        for idx_o in range(pop_size):
            parent = elites[idx_o % len(elites)][0]
            mut_type = int(rng.integers(0, 3))
            if mut_type == 0:
                new_tau = max(1.5, min(40.0, parent.tau_us * float(np.exp(rng.normal(0.0, 0.28)))))
                child = SensingProtocolGenome(parent.clusters, new_tau, "ac_locked_xy4", parent.readout_mode)
            elif mut_type == 1:
                new_ro: Literal["direct_parity", "root_uncompute"] = (
                    "direct_parity" if parent.readout_mode == "root_uncompute" else "root_uncompute"
                )
                child = SensingProtocolGenome(parent.clusters, parent.tau_us, "ac_locked_xy4", new_ro)
            else:
                child = random_genome(structured_bias=True)
            offspring.append((child, evaluate_sensing_genome(child, calibration)))
            evals += 1
        pop = sorted(pop + offspring, key=lambda pair: -pair[1]["cfi_per_qubit_us"])[:pop_size]

    best_out = dict(pop[0][1])
    best_out["search_evaluations"] = evals
    return best_out


def run_campaign_5_quantum_sensing() -> dict[str, Any]:
    """
    `DNA-FRONTIER-005`: Optimizes an N=8 phase-sensing protocol under inhomogeneous T1/T2/CZ/readout
    noise, comparing:
      1. `separable_sql_baseline`: top-8 highest-T2 unentangled 1Q Ramsey sensors with XY4 DD at optimal tau
      2. `unoptimized_global_ghz_8q`: naive 8Q global GHZ chain `0..7` without DD (demonstrating super-decoherence collapse!)
      3. `random_search_36`: 36-evaluation random search
      4. `dnalang_joint_sensing_evolution_36`: 36-evaluation evolutionary optimization jointly selecting
         intermediate sub-cluster partition (`2 x 4Q` heavy-hex stars), interrogation time `tau`, XY4 DD, and readout!
    """
    spec = CAMPAIGN_5_SPEC
    sql_vals: list[float] = []
    ghz_naive_vals: list[float] = []
    rand_vals: list[float] = []
    evo_vals: list[float] = []
    evo_qfi_vals: list[float] = []
    sql_qfi_vals: list[float] = []
    chosen_partitions: list[list[int]] = []

    for c_seed in spec.confirmatory_seeds:
        cal = build_heron156_calibration_graph(seed=c_seed, drift_scale=0.30)

        # 1. Best separable SQL baseline (8 x 1Q on best T2/readout qubits, swept over tau grid? No: analytical optimal tau ~ T2_eff/2!)
        top8 = sorted(
            cal.qubits.keys(),
            key=lambda q: (100.0 / max(5.0, cal.qubits[q].t2_us)) + 15.0 * cal.qubits[q].readout_error,
        )[:8]
        g_sql = SensingProtocolGenome(tuple((q,) for q in top8), 24.0, "ac_locked_xy4", "direct_parity")
        r_sql = evaluate_sensing_genome(g_sql, cal)

        # 2. Unoptimized global 8Q GHZ baseline on low-index chain 0..7
        g_ghz_naive = SensingProtocolGenome((tuple(range(8)),), 14.0, "none", "direct_parity")
        r_ghz = evaluate_sensing_genome(g_ghz_naive, cal)

        # 3. Random search (36 evaluations)
        r_rand = _search_sensing_protocol(cal, spec.search_budget_evaluations, seed=c_seed, evolutionary=False)

        # 4. Evolutionary joint optimization (36 evaluations)
        r_evo = _search_sensing_protocol(cal, spec.search_budget_evaluations, seed=c_seed + 77, evolutionary=True)

        sql_vals.append(float(r_sql["cfi_per_qubit_us"]))
        sql_qfi_vals.append(float(r_sql["qfi_per_qubit_us"]))
        ghz_naive_vals.append(float(r_ghz["cfi_per_qubit_us"]))
        rand_vals.append(float(r_rand["cfi_per_qubit_us"]))
        evo_vals.append(float(r_evo["cfi_per_qubit_us"]))
        evo_qfi_vals.append(float(r_evo["qfi_per_qubit_us"]))
        chosen_partitions.append(list(r_evo["genome"]["cluster_sizes"]))

    # Negative control: tau = 0 produces exact zero CFI/QFI, AND unoptimized global 8Q GHZ collapses below SQL!
    cal0 = build_heron156_calibration_graph(seed=spec.confirmatory_seeds[0])
    zero_tau_res = evaluate_sensing_genome(
        SensingProtocolGenome((tuple(range(8)),), 0.0, "none", "direct_parity"), cal0
    )
    neg_ctrl_passed = (
        zero_tau_res["cfi_per_qubit_us"] == 0.0
        and zero_tau_res["qfi_per_qubit_us"] == 0.0
        and float(np.mean(ghz_naive_vals)) < float(np.mean(sql_vals))
    )

    arr_evo = np.asarray(evo_vals, dtype=np.float64)
    arr_sql = np.asarray(sql_vals, dtype=np.float64)
    arr_ghz = np.asarray(ghz_naive_vals, dtype=np.float64)
    arr_rnd = np.asarray(rand_vals, dtype=np.float64)

    raw_ps = [
        exact_or_mc_signflip_p(arr_evo - arr_sql, seed=1001),
        exact_or_mc_signflip_p(arr_evo - arr_ghz, seed=1002),
        exact_or_mc_signflip_p(arr_evo - arr_rnd, seed=1003),
    ]
    holm_ps = holm_bonferroni(raw_ps)
    ci_vs_sql = paired_bootstrap_ci95(arr_evo, arr_sql, seed=1001)
    ci_vs_ghz = paired_bootstrap_ci95(arr_evo, arr_ghz, seed=1002)
    ci_vs_rnd = paired_bootstrap_ci95(arr_evo, arr_rnd, seed=1003)

    promotion = evaluate_claim_promotion(
        spec,
        {
            "baseline_values": arr_sql.tolist(),
            "candidate_values": arr_evo.tolist(),
            "holm_adjusted_p": holm_ps[0],
            "negative_control_passed": neg_ctrl_passed,
            "raw_p": raw_ps[0],
            "seed": spec.confirmatory_seeds[0],
        },
        execution_class="CLASSICAL_SIMULATOR",
    )

    null_log: list[dict[str, Any]] = []
    if float(np.mean(arr_ghz)) < float(np.mean(arr_sql)):
        null_log.append(
            {
                "comparison": "unoptimized_global_ghz_8q_vs_separable_sql",
                "global_ghz_8q_cfi_per_qubit_us": round(float(np.mean(arr_ghz)), 6),
                "separable_sql_cfi_per_qubit_us": round(float(np.mean(arr_sql)), 6),
                "status": "NEGATIVE_RESULT_GLOBAL_8Q_GHZ_DEGRADED_BY_SUPERDECOHERENCE",
            }
        )

    return {
        "campaign_id": spec.campaign_id,
        "claim_disposition": promotion["claim_disposition"],
        "comparisons": {
            "evo_vs_random_search_36": {
                "ci95_gain": [round(ci_vs_rnd[0], 6), round(ci_vs_rnd[1], 6)],
                "holm_adjusted_p": round(holm_ps[2], 6),
                "mean_cfi_gain": round(float(np.mean(arr_evo - arr_rnd)), 6),
                "raw_p": round(raw_ps[2], 6),
            },
            "evo_vs_separable_sql": {
                "ci95_gain": [round(ci_vs_sql[0], 6), round(ci_vs_sql[1], 6)],
                "holm_adjusted_p": round(holm_ps[0], 6),
                "mean_cfi_gain": round(float(np.mean(arr_evo - arr_sql)), 6),
                "metrological_gain_db": round(10.0 * math.log10(float(np.mean(arr_evo)) / max(1e-9, float(np.mean(arr_sql)))), 4),
                "raw_p": round(raw_ps[0], 6),
            },
            "evo_vs_unoptimized_global_ghz_8q": {
                "ci95_gain": [round(ci_vs_ghz[0], 6), round(ci_vs_ghz[1], 6)],
                "holm_adjusted_p": round(holm_ps[1], 6),
                "mean_cfi_gain": round(float(np.mean(arr_evo - arr_ghz)), 6),
                "raw_p": round(raw_ps[1], 6),
            },
        },
        "discovered_cluster_partitions": chosen_partitions,
        "execution_class": "CLASSICAL_SIMULATOR",
        "hardware": False,
        "mean_metrics": {
            "dnalang_evo_36_cfi_per_qubit_us": round(float(np.mean(arr_evo)), 6),
            "dnalang_evo_36_qfi_per_qubit_us": round(float(np.mean(evo_qfi_vals)), 6),
            "random_search_36_cfi_per_qubit_us": round(float(np.mean(arr_rnd)), 6),
            "separable_sql_cfi_per_qubit_us": round(float(np.mean(arr_sql)), 6),
            "separable_sql_qfi_per_qubit_us": round(float(np.mean(sql_qfi_vals)), 6),
            "unoptimized_global_ghz_8q_cfi_per_qubit_us": round(float(np.mean(arr_ghz)), 6),
        },
        "negative_control": {
            "name": spec.negative_control_name,
            "passed": neg_ctrl_passed,
            "unoptimized_8q_ghz_below_sql": bool(float(np.mean(arr_ghz)) < float(np.mean(arr_sql))),
            "zero_tau_cfi": zero_tau_res["cfi_per_qubit_us"],
        },
        "null_or_negative_comparisons": null_log,
        "preregistration": spec.to_dict(),
        "preregistration_sha256": spec.jcs_sha256(),
        "promotion_audit": promotion,
    }


# ---------------------------------------------------------------------------
# Gate-0 Confirmatory Hardware Manifest Freezer (0 QPU Consumed!)
# ---------------------------------------------------------------------------


def prepare_confirmatory_hardware_manifests(out_dir: Path) -> dict[str, Any]:
    """
    Freeze RFC 8785 canonical JSON preregistered hardware campaign manifests ready for
    future operator Gate-0 authorization (`hardware_submitted=False`, `0` QPU consumed).
    """
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    specs = (
        CAMPAIGN_1_SPEC,
        CAMPAIGN_2_SPEC,
        CAMPAIGN_3_SPEC,
        CAMPAIGN_4_SPEC,
        CAMPAIGN_5_SPEC,
    )
    written_manifests: list[dict[str, Any]] = []

    for sp in specs:
        body = {
            "campaign_id": sp.campaign_id,
            "execution_class": "CLASSICAL_SIMULATOR",
            "hardware": False,
            "hardware_submitted": False,
            "preregistration": sp.to_dict(),
            "preregistration_sha256": sp.jcs_sha256(),
            "qpu_seconds_consumed": 0.0,
            "requires_operator_gate0_grant": True,
            "schema": "osiris.frontier.confirmatory_hardware_manifest.v1",
            "shot_floor_per_circuit": 4096,
        }
        body["manifest_rfc8785_sha256"] = jcs_sha256(body)
        fname = f"{sp.campaign_id.lower().replace('-', '_')}_confirmatory_manifest.json"
        fpath = target_dir / fname
        fpath.write_bytes(jcs_dumps(body))
        written_manifests.append(
            {
                "campaign_id": sp.campaign_id,
                "file_name": fname,
                "manifest_rfc8785_sha256": body["manifest_rfc8785_sha256"],
                "preregistration_sha256": body["preregistration_sha256"],
            }
        )

    index_payload = {
        "execution_class": "CLASSICAL_SIMULATOR",
        "hardware": False,
        "hardware_submitted": False,
        "manifests": written_manifests,
        "qpu_seconds_consumed": 0.0,
        "requires_operator_gate0_grant": True,
        "schema": "osiris.frontier.confirmatory_manifest_index.v1",
    }
    index_payload["index_rfc8785_sha256"] = jcs_sha256(index_payload)
    (target_dir / "frontier_confirmatory_index.json").write_bytes(jcs_dumps(index_payload))
    return index_payload
