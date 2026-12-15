"""
Comprehensive verification suite for OSIRIS-QEC Frontier Modules (F04, F06, F07)
and Preregistered Campaigns 1-5 (`DNA-FRONTIER-001` .. `DNA-FRONTIER-005`).
"""

from __future__ import annotations

import ast
import gzip
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rfc8785

from osiris_qec.frontier import (
    BENCHMARK_TARGETS,
    CAMPAIGN_1_SPEC,
    CAMPAIGN_2_SPEC,
    CAMPAIGN_3_SPEC,
    CAMPAIGN_4_SPEC,
    CAMPAIGN_5_SPEC,
    CLAIM_CLASSIFICATIONS,
    QECJointGenome,
    REQUIRED_BENCHMARK_METRICS,
    PreregisteredCampaignSpec,
    SensingProtocolGenome,
    build_heron156_calibration_graph,
    build_joint_qec_stim_circuit,
    evaluate_claim_promotion,
    evaluate_exploratory_rep7_hardware_dataset,
    evaluate_qec_genome,
    evaluate_sensing_genome,
    exact_or_mc_signflip_p,
    holm_bonferroni,
    jcs_dumps,
    jcs_sha256,
    paired_bootstrap_ci95,
    prepare_confirmatory_hardware_manifests,
    run_campaign_1_joint_qec,
    run_campaign_2_full_state_protection,
    run_campaign_3_hardware_generalization,
    run_campaign_4_circuit_discovery,
    run_campaign_5_quantum_sensing,
    run_competitive_benchmark_suite,
    verify_code_algebra_and_fault_propagation,
    wilson_ci95,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
FRONTIER_DIR = REPO_ROOT / "osiris_qec" / "frontier"


# ---------------------------------------------------------------------------
# Module-scoped cached campaign runs (keeps full suite crisp and deterministic)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def campaign_1_report() -> dict[str, Any]:
    return run_campaign_1_joint_qec(exploratory_hw_dir=None)


@pytest.fixture(scope="module")
def campaign_2_report() -> dict[str, Any]:
    return run_campaign_2_full_state_protection()


@pytest.fixture(scope="module")
def campaign_3_report() -> dict[str, Any]:
    return run_campaign_3_hardware_generalization()


@pytest.fixture(scope="module")
def campaign_4_report() -> dict[str, Any]:
    return run_campaign_4_circuit_discovery()


@pytest.fixture(scope="module")
def campaign_5_report() -> dict[str, Any]:
    return run_campaign_5_quantum_sensing()


# ===========================================================================
# 1. Gate-0 AST Firewall & Hygiene Checks on `osiris_qec/frontier/`
# ===========================================================================


def test_frontier_ast_zero_stubs_zero_eval_zero_hardcoded_home() -> None:
    """Enforce zero stubs (pass, ..., NotImplementedError, bare return None), no eval/exec/utcnow, no hardcoded /home."""
    py_files = sorted(FRONTIER_DIR.glob("*.py"))
    assert len(py_files) == 5

    forbidden_home = "/" + "home" + "/"
    forbidden_utcnow = "datetime." + "utcnow"

    for py_path in py_files:
        source = py_path.read_text(encoding="utf-8")
        assert forbidden_home not in source, f"Hardcoded home path in {py_path.name}"
        assert forbidden_utcnow not in source, f"Deprecated utcnow in {py_path.name}"
        tree = ast.parse(source, filename=str(py_path))

        for node in ast.walk(tree):
            if isinstance(node, ast.Pass):
                raise AssertionError(f"Stub `pass` statement in {py_path.name}:{node.lineno}")
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and node.value.value is Ellipsis:
                raise AssertionError(f"Ellipsis `...` stub in {py_path.name}:{node.lineno}")
            if isinstance(node, ast.Return):
                if node.value is None:
                    raise AssertionError(f"Bare `return` in {py_path.name}:{node.lineno}")
                if isinstance(node.value, ast.Constant) and (node.value.value is None or node.value.value is Ellipsis):
                    raise AssertionError(f"`return None/...` placeholder in {py_path.name}:{node.lineno}")
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id in ("eval", "exec"):
                    raise AssertionError(f"Forbidden `{node.func.id}` in {py_path.name}:{node.lineno}")
                if node.func.id == "NotImplementedError":
                    raise AssertionError(f"NotImplementedError stub in {py_path.name}:{node.lineno}")


# ===========================================================================
# 2. F07 Statistical Protocol & Claim Promotion Firewall Tests
# ===========================================================================


def test_claim_classifications_and_preregistration_invariants() -> None:
    assert CLAIM_CLASSIFICATIONS == (
        "COMPILATION_IMPROVEMENT",
        "HARDWARE_EXECUTION_IMPROVEMENT",
        "LOGICAL_ERROR_SUPPRESSION",
        "RESOURCE_ADVANTAGE",
        "VERIFIED_NOVEL_CONSTRUCTION",
        "QUANTUM_SENSING_ADVANTAGE",
        "ALGORITHMIC_QUANTUM_ADVANTAGE",
    )

    spec_a = PreregisteredCampaignSpec(
        campaign_id="TEST-001",
        title="Test Preregistration",
        primary_endpoint="logical_error_rate",
        min_meaningful_effect=0.01,
        direction="lower_is_better",
        search_budget_evaluations=16,
        exploratory_seeds=(1, 2),
        confirmatory_seeds=(3, 4, 5, 6, 7, 8),
        target_claim_class="LOGICAL_ERROR_SUPPRESSION",
        negative_control_name="scrambled_decoder_control",
    )
    assert len(spec_a.jcs_sha256()) == 64
    assert spec_a.jcs_sha256() == jcs_sha256(spec_a.to_dict())

    # Overlapping exploratory and confirmatory seeds MUST fail closed
    with pytest.raises(ValueError, match="disjoint"):
        PreregisteredCampaignSpec(
            campaign_id="TEST-BAD",
            title="Overlapping Seeds",
            primary_endpoint="err",
            min_meaningful_effect=0.01,
            direction="lower_is_better",
            search_budget_evaluations=8,
            exploratory_seeds=(1, 2, 3),
            confirmatory_seeds=(3, 4, 5),
            target_claim_class="LOGICAL_ERROR_SUPPRESSION",
            negative_control_name="ctrl",
        )

    with pytest.raises(ValueError):
        jcs_dumps({"nan_val": float("nan")})
    with pytest.raises(TypeError):
        jcs_dumps({123: "non_string_key"})  # type: ignore[dict-item]


def test_wilson_bootstrap_signflip_and_holm_bonferroni() -> None:
    lo, hi = wilson_ci95(5, 1000)
    assert 0.0 < lo < 0.005 < hi < 0.02
    lo0, hi0 = wilson_ci95(0, 1000)
    assert lo0 == 0.0 and 0.0 < hi0 < 0.005
    with pytest.raises(TypeError):
        wilson_ci95(True, 10)

    a = [0.12, 0.14, 0.11, 0.13, 0.15, 0.12, 0.14, 0.13]
    b = [0.03, 0.04, 0.02, 0.03, 0.05, 0.03, 0.04, 0.03]
    ci_lo, ci_hi = paired_bootstrap_ci95(a, b, seed=42, n_boot=2000)
    assert ci_lo > 0.08 and ci_hi < 0.11
    assert paired_bootstrap_ci95(a, b, seed=42) == (ci_lo, ci_hi)

    # Exact sign-flip on 8 strictly positive differences -> 2 / 256 = 0.0078125
    diffs_pos = [x - y for x, y in zip(a, b)]
    p_exact = exact_or_mc_signflip_p(diffs_pos, seed=7)
    assert abs(p_exact - (2.0 / 256.0)) < 1e-12
    assert exact_or_mc_signflip_p([0.0, 0.0, 0.0, 0.0], seed=7) == 1.0

    # Monte Carlo sign-flip branch (n = 20 > 16)
    p_mc = exact_or_mc_signflip_p([0.1] * 20, seed=99, mc_samples=4000)
    assert p_mc < 0.005

    # Step-down Holm-Bonferroni preserves input order and enforces monotonicity
    adj = holm_bonferroni([0.04, 0.005, 0.02, 0.50])
    # Sorted: 0.005*4=0.02, 0.02*3=0.06, 0.04*2=0.08, 0.50*1=0.50 -> back to [0.08, 0.02, 0.06, 0.50]
    assert np.allclose(adj, [0.08, 0.02, 0.06, 0.50])


def test_claim_promotion_blocks_forbidden_simulator_claims_and_nulls() -> None:
    strong_metrics = {
        "baseline_values": [0.30, 0.31, 0.29, 0.32, 0.30, 0.31, 0.28, 0.30],
        "candidate_values": [0.05, 0.04, 0.05, 0.06, 0.04, 0.05, 0.04, 0.05],
        "holm_adjusted_p": 0.0078125,
        "negative_control_passed": True,
        "seed": 11,
    }

    for forbidden_cls in ("HARDWARE_EXECUTION_IMPROVEMENT", "ALGORITHMIC_QUANTUM_ADVANTAGE"):
        spec_forbid = PreregisteredCampaignSpec(
            campaign_id=f"FORBID-{forbidden_cls[:4]}",
            title="Simulator Forbidden Promotion Check",
            primary_endpoint="metric",
            min_meaningful_effect=0.01,
            direction="lower_is_better",
            search_budget_evaluations=16,
            exploratory_seeds=(1, 2),
            confirmatory_seeds=(11, 12, 13, 14, 15, 16, 17, 18),
            target_claim_class=forbidden_cls,
            negative_control_name="ctrl",
        )
        verdict = evaluate_claim_promotion(spec_forbid, strong_metrics, execution_class="CLASSICAL_SIMULATOR")
        assert verdict["claim_disposition"] == "NULL_OR_INSUFFICIENT_EVIDENCE"
        assert verdict["blocked_by_execution_class"] is True
        assert verdict["hardware"] is False

    # Eligible simulator claim promotes ONLY when CI, effect size, Holm p, and negative control ALL pass
    spec_ok = PreregisteredCampaignSpec(
        campaign_id="SIM-OK",
        title="Eligible Simulator Claim",
        primary_endpoint="metric",
        min_meaningful_effect=0.10,
        direction="lower_is_better",
        search_budget_evaluations=16,
        exploratory_seeds=(1, 2),
        confirmatory_seeds=(11, 12, 13, 14, 15, 16, 17, 18),
        target_claim_class="COMPILATION_IMPROVEMENT",
        negative_control_name="ctrl",
    )
    v_ok = evaluate_claim_promotion(spec_ok, strong_metrics, execution_class="CLASSICAL_SIMULATOR")
    assert v_ok["claim_disposition"] == "SIMULATION_SUPPORTED:COMPILATION_IMPROVEMENT"

    # Failing negative control or non-significant Holm p drops to NULL_OR_INSUFFICIENT_EVIDENCE
    v_bad_nc = evaluate_claim_promotion(
        spec_ok, {**strong_metrics, "negative_control_passed": False}, execution_class="CLASSICAL_SIMULATOR"
    )
    assert v_bad_nc["claim_disposition"] == "NULL_OR_INSUFFICIENT_EVIDENCE"

    v_bad_p = evaluate_claim_promotion(
        spec_ok, {**strong_metrics, "holm_adjusted_p": 0.08}, execution_class="CLASSICAL_SIMULATOR"
    )
    assert v_bad_p["claim_disposition"] == "NULL_OR_INSUFFICIENT_EVIDENCE"


# ===========================================================================
# 3. F04 QEC Discovery (`joint_qec.py`) Tests Across All 4 Code Families
# ===========================================================================


def test_heron156_topology_and_noiseless_invariance_all_4_codes() -> None:
    cal_zero = build_heron156_calibration_graph(seed=20261214, noise_scale=0.0)
    assert cal_zero.num_qubits == 156
    assert len(cal_zero.edge_list()) == 176

    # Real ibm_kingston 13Q chain must be a valid contiguous 1-hop path on HeronCalibrationGraph
    kingston_13q = (57, 67, 68, 69, 78, 89, 88, 87, 97, 107, 106, 105, 117)
    for idx in range(len(kingston_13q) - 1):
        assert cal_zero.coupler_between(kingston_13q[idx], kingston_13q[idx + 1]) is not None

    genomes = [
        QECJointGenome("repetition", 3, 4, kingston_13q[:5], (0, 1), "dedicated", "no_reset_xor", "idle_threshold_xy4", "calibration_dem_mwpm"),
        QECJointGenome("repetition", 5, 4, kingston_13q[:9], (1, 0), "dedicated", "mid_circuit_reset", "none", "uniform_mwpm"),
        QECJointGenome("five_qubit_513", 3, 2, cal_zero.select_code_layout("five_qubit_513", 3, "dedicated", True), (1, 2, 3, 0), "dedicated", "mid_circuit_reset", "idle_threshold_xy4", "lut_or_bposd"),
        QECJointGenome("steane_713", 3, 2, cal_zero.select_code_layout("steane_713", 3, "dedicated", True), (1, 2, 3, 0), "dedicated", "mid_circuit_reset", "idle_threshold_xy4", "lut_or_bposd"),
        QECJointGenome("rotated_surface_d3", 3, 3, cal_zero.select_code_layout("rotated_surface_d3", 3, "dedicated", False), (0, 1, 2, 3), "dedicated", "no_reset_xor", "idle_threshold_xy4", "calibration_dem_mwpm"),
    ]
    for g in genomes:
        bases = ("Z",) if g.code_family == "repetition" else ("X", "Z")
        for b in bases:
            circ, _ = build_joint_qec_stim_circuit(g, cal_zero, basis=b, uniform_reference=False)
            det_s, obs_s = circ.compile_detector_sampler(seed=13).sample(64, separate_observables=True)
            assert int(np.sum(det_s)) == 0, f"Non-zero noiseless detector on {g.code_family} basis={b}"
            assert int(np.sum(obs_s)) == 0, f"Non-zero noiseless logical flip on {g.code_family} basis={b}"


def test_algebra_and_rotated_surface_hook_distance_separation() -> None:
    for fam, expected_rank, expected_n in (
        ("five_qubit_513", 4, 5),
        ("steane_713", 6, 7),
        ("rotated_surface_d3", 8, 9),
    ):
        alg = verify_code_algebra_and_fault_propagation(fam)
        assert alg["all_stabilizers_commute"] is True
        assert alg["logical_commutes_with_stabilizers"] is True
        assert alg["logical_x_z_anticommute"] is True
        assert alg["stabilizer_rank"] == expected_rank
        assert alg["n_data"] == expected_n
        assert alg["k_logical"] == 1
        assert alg["weight1_xyz_all_detectable"] is True
        assert alg["weight2_undetected_logical_count"] == 0
        assert alg["distance_at_least_3_verified"] is True

    cal = build_heron156_calibration_graph(seed=20261214)
    lay17 = cal.select_code_layout("rotated_surface_d3", 3, "dedicated", False)
    g_compass = QECJointGenome(
        "rotated_surface_d3", 3, 3, lay17, (0, 1, 2, 3), "dedicated", "mid_circuit_reset", "idle_threshold_xy4", "calibration_dem_mwpm"
    )
    g_bad_hook = QECJointGenome(
        "rotated_surface_d3", 3, 3, lay17, (1, 0, 2, 3), "dedicated", "mid_circuit_reset", "none", "uniform_mwpm"
    )
    for basis in ("X", "Z"):
        c_ft, _ = build_joint_qec_stim_circuit(g_compass, cal, basis=basis, uniform_reference=True)
        c_bad, _ = build_joint_qec_stim_circuit(g_bad_hook, cal, basis=basis, uniform_reference=True)
        assert len(c_ft.shortest_graphlike_error()) == 3
        assert len(c_bad.shortest_graphlike_error()) == 2


def test_exploratory_rep7_raw_shots_spacetime_mwpm_beats_majority_vote(tmp_path: Path) -> None:
    """
    Construct a deterministic `osiris.raw_shots.v1` gzip dataset with split-round bit flips
    (e.g. d[0] flips in round 0, d[1] readout flips at terminal measurement on d=3 subchain):
    terminal majority vote sees 2 flips on d=3 and fails, whereas multi-round space-time
    PyMatching MWPM separates the round-0 syndrome defect from the round-3 readout defect!
    """
    chain = [57, 67, 68, 69, 78, 89, 88, 87, 97, 107, 106, 105, 117]
    lock_payload = {
        "pub_metadata": [
            {
                "block": 0,
                "init_bits": [0, 0, 0, 0, 0, 0, 0],
                "kind": "rep7_pub",
                "logical_seed": 0,
                "name": "rep7_R3_0000000",
                "rounds": 3,
                "shots": 64,
            }
        ],
        "qpu_selection": {
            "backend_name": "ibm_kingston_synthetic_fixture",
            "best_13q_chain": chain,
            "chain_metrics": {
                "mean_2q_error": 0.0016,
                "per_qubit_readout_error": {str(q): (0.045 if q == 68 else 0.004) for q in chain},
            },
        },
    }

    # Build 64 shots: 48 clean shots + 16 split-time 2-flip shots:
    # d[0] flips before r=0 -> s_0=[1,0,0,0,0,0], s_1=[1,0,0,0,0,0], s_2=[1,0,0,0,0,0]
    # In no-reset XOR: m_0=[1,0,0,0,0,0], m_1=s_1^m_0=[0,0,0,0,0,0], m_2=s_2^m_1=[1,0,0,0,0,0]
    # Then terminal readout flips noisy qubit d[1] (phys 68, ro=0.045) -> final data = [1,1,0,0,0,0,0]!
    # Remember Qiskit get_bitstrings() little-endian string formatting: reverse bit order!
    syn_r0 = ["000000"] * 48 + ["000001"] * 16
    syn_r1 = ["000000"] * 48 + ["000000"] * 16
    syn_r2 = ["000000"] * 48 + ["000001"] * 16
    data_b = ["0000000"] * 48 + ["0000011"] * 16

    raw_payload = {
        "backend": "ibm_kingston_synthetic_fixture",
        "job_id": "synthetic_job_001",
        "pubs": [
            {
                "name": "rep7_R3_0000000",
                "pub_index": 0,
                "registers": {
                    "data": data_b,
                    "syn_r0": syn_r0,
                    "syn_r1": syn_r1,
                    "syn_r2": syn_r2,
                },
            }
        ],
        "schema": "osiris.raw_shots.v1",
    }

    gz_path = tmp_path / "synthetic_raw_shots.json.gz"
    lock_path = tmp_path / "synthetic_lock.json"
    with gzip.open(gz_path, "wt", encoding="utf-8") as f_gz:
        json.dump(raw_payload, f_gz)
    lock_path.write_text(json.dumps(lock_payload), encoding="utf-8")

    report = evaluate_exploratory_rep7_hardware_dataset(gz_path, lock_path)
    assert report["execution_class"] == "CLASSICAL_SIMULATOR"
    assert report["hardware"] is False
    maj_d3 = report["decoders"]["terminal_majority_vote"]["overall_logical_error_rates"]["d3"]
    cal_d3 = report["decoders"]["spacetime_calibrated_mwpm"]["overall_logical_error_rates"]["d3"]
    assert maj_d3 > 0.05
    assert cal_d3 < maj_d3


# ===========================================================================
# 4. F06 Competitive Benchmarking (`competitive_benchmarks.py`) Tests
# ===========================================================================


def test_competitive_benchmarks_matched_budgets_and_all_8_metrics() -> None:
    cal = build_heron156_calibration_graph(seed=20261214)
    budget = 16
    for tgt in ("ghz_8q_heavy_hex", "graph_state_8q_ring"):
        suite = run_competitive_benchmark_suite(tgt, calibration=cal, budget_evals=budget, seed=55)
        assert suite["execution_class"] == "CLASSICAL_SIMULATOR"
        assert suite["hardware"] is False
        assert len(jcs_dumps(suite)) > 100

        methods = suite["methods"]
        assert set(methods.keys()) == {
            "qiskit_o3",
            "pytket_full_peephole",
            "random_search",
            "greedy_hill_climber",
            "dnalang_pareto_evolution",
        }
        for m_name, rec in methods.items():
            for req_metric in REQUIRED_BENCHMARK_METRICS:
                assert req_metric in rec, f"{m_name} missing {req_metric}"
            assert rec["semantic_verified"] is True
            assert rec["semantic_fidelity"] >= 1.0 - 1e-7

        assert methods["qiskit_o3"]["search_evaluations"] == 1
        assert methods["pytket_full_peephole"]["search_evaluations"] == 1
        assert methods["random_search"]["search_evaluations"] == budget
        assert methods["greedy_hill_climber"]["search_evaluations"] == budget
        assert methods["dnalang_pareto_evolution"]["search_evaluations"] == budget
        assert (
            methods["dnalang_pareto_evolution"]["pop_size"]
            * methods["dnalang_pareto_evolution"]["generations"]
            == budget
        )


# ===========================================================================
# 5. Campaigns 1-5 (`DNA-FRONTIER-001` .. `005`) & Gate-0 Hardware Manifests
# ===========================================================================


def test_campaign_1_joint_qec(campaign_1_report: dict[str, Any]) -> None:
    assert campaign_1_report["campaign_id"] == "DNA-FRONTIER-001"
    assert campaign_1_report["execution_class"] == "CLASSICAL_SIMULATOR"
    assert campaign_1_report["hardware"] is False
    assert campaign_1_report["preregistration_sha256"] == CAMPAIGN_1_SPEC.jcs_sha256()
    assert len(rfc8785.dumps(campaign_1_report)) > 200
    assert campaign_1_report["negative_control"]["passed"] is True
    assert campaign_1_report["claim_disposition"] == "SIMULATION_SUPPORTED:LOGICAL_ERROR_SUPPRESSION"
    scaling = campaign_1_report["joint_lambda_scaling"]
    assert scaling["lambda_3_to_5"] > 1.5
    assert scaling["d7_mean_error"] < scaling["d5_mean_error"] < scaling["d3_mean_error"]


def test_campaign_2_full_state_protection(campaign_2_report: dict[str, Any]) -> None:
    assert campaign_2_report["campaign_id"] == "DNA-FRONTIER-002"
    assert campaign_2_report["execution_class"] == "CLASSICAL_SIMULATOR"
    assert campaign_2_report["hardware"] is False
    assert campaign_2_report["preregistration_sha256"] == CAMPAIGN_2_SPEC.jcs_sha256()
    assert len(rfc8785.dumps(campaign_2_report)) > 200
    assert campaign_2_report["negative_control"]["passed"] is True
    assert campaign_2_report["claim_disposition"] == "SIMULATION_SUPPORTED:LOGICAL_ERROR_SUPPRESSION"

    for fam in ("five_qubit_513", "steane_713", "rotated_surface_d3"):
        res = campaign_2_report["code_family_results"][fam]
        assert res["joint_hook_suppressed"]["mean_logical_xz_error"] < res["naive_hook_vulnerable"]["mean_logical_xz_error"]


def test_campaign_3_hardware_generalization(campaign_3_report: dict[str, Any]) -> None:
    assert campaign_3_report["campaign_id"] == "DNA-FRONTIER-003"
    assert campaign_3_report["execution_class"] == "CLASSICAL_SIMULATOR"
    assert campaign_3_report["hardware"] is False
    assert campaign_3_report["preregistration_sha256"] == CAMPAIGN_3_SPEC.jcs_sha256()
    assert len(rfc8785.dumps(campaign_3_report)) > 200
    assert campaign_3_report["negative_control"]["passed"] is True
    assert campaign_3_report["claim_disposition"] == "SIMULATION_SUPPORTED:COMPILATION_IMPROVEMENT"
    means = campaign_3_report["mean_process_errors"]
    assert means["warm_start_motif_evolution_16"] < means["cold_start_evolution_16"]
    assert means["warm_start_motif_evolution_16"] < means["qiskit_o3"]


def test_campaign_4_circuit_discovery(campaign_4_report: dict[str, Any]) -> None:
    assert campaign_4_report["campaign_id"] == "DNA-FRONTIER-004"
    assert campaign_4_report["execution_class"] == "CLASSICAL_SIMULATOR"
    assert campaign_4_report["hardware"] is False
    assert campaign_4_report["preregistration_sha256"] == CAMPAIGN_4_SPEC.jcs_sha256()
    assert len(rfc8785.dumps(campaign_4_report)) > 200
    assert campaign_4_report["negative_control"]["passed"] is True
    assert campaign_4_report["negative_control"]["total_rejected_mutations"] > 0
    assert campaign_4_report["claim_disposition"] == "SIMULATION_SUPPORTED:COMPILATION_IMPROVEMENT"
    assert set(campaign_4_report["target_benchmark_table"].keys()) == set(BENCHMARK_TARGETS)
    # Null/negative comparisons must be explicitly preserved rather than suppressed
    assert isinstance(campaign_4_report["null_or_negative_comparisons"], list)
    assert len(campaign_4_report["null_or_negative_comparisons"]) >= 1


def test_campaign_5_quantum_sensing(campaign_5_report: dict[str, Any]) -> None:
    assert campaign_5_report["campaign_id"] == "DNA-FRONTIER-005"
    assert campaign_5_report["execution_class"] == "CLASSICAL_SIMULATOR"
    assert campaign_5_report["hardware"] is False
    assert campaign_5_report["preregistration_sha256"] == CAMPAIGN_5_SPEC.jcs_sha256()
    assert len(rfc8785.dumps(campaign_5_report)) > 200
    assert campaign_5_report["negative_control"]["passed"] is True
    assert campaign_5_report["claim_disposition"] == "SIMULATION_SUPPORTED:QUANTUM_SENSING_ADVANTAGE"

    m = campaign_5_report["mean_metrics"]
    assert m["dnalang_evo_36_cfi_per_qubit_us"] > m["separable_sql_cfi_per_qubit_us"]
    assert m["dnalang_evo_36_cfi_per_qubit_us"] > m["unoptimized_global_ghz_8q_cfi_per_qubit_us"]
    assert m["unoptimized_global_ghz_8q_cfi_per_qubit_us"] < m["separable_sql_cfi_per_qubit_us"]

    # Direct physical sanity check on SensingProtocolGenome
    cal = build_heron156_calibration_graph(seed=1001)
    g_zero = SensingProtocolGenome((tuple(range(8)),), 0.0, "none", "direct_parity")
    assert evaluate_sensing_genome(g_zero, cal)["cfi_per_qubit_us"] == 0.0


def test_prepare_confirmatory_hardware_manifests_gate0_locked(tmp_path: Path) -> None:
    out_dir = tmp_path / "staged_manifests"
    idx = prepare_confirmatory_hardware_manifests(out_dir)
    assert idx["hardware_submitted"] is False
    assert idx["hardware"] is False
    assert idx["requires_operator_gate0_grant"] is True
    assert idx["qpu_seconds_consumed"] == 0.0
    assert len(idx["manifests"]) == 5

    idx_bytes = (out_dir / "frontier_confirmatory_index.json").read_bytes()
    assert rfc8785.dumps(json.loads(idx_bytes.decode("utf-8"))) == idx_bytes

    for item in idx["manifests"]:
        m_bytes = (out_dir / item["file_name"]).read_bytes()
        m_obj = json.loads(m_bytes.decode("utf-8"))
        assert rfc8785.dumps(m_obj) == m_bytes
        assert m_obj["hardware_submitted"] is False
        assert m_obj["requires_operator_gate0_grant"] is True
        assert m_obj["qpu_seconds_consumed"] == 0.0
