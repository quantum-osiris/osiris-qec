"""
OSIRIS-QEC Frontier Discovery, Competitive Benchmarking & Statistical Protocol Subpackage.

Provides:
  - F04 (`joint_qec`): Joint compiler-schedule-layout-decoder QEC optimization across
    repetition `d in {3, 5, 7}`, `[[5, 1, 3]]`, Steane `[[7, 1, 3]]`, and `[[9, 1, 3]]`
    Rotated Surface Code (`d=3`), plus offline space-time MWPM re-analysis of archived
    `osiris.raw_shots.v1` datasets.
  - F06 (`competitive_benchmarks`): Matched-budget circuit synthesis & compilation
    benchmarks against `qiskit_o3`, `pytket_full_peephole`, `random_search`,
    `greedy_hill_climber`, and `dnalang_pareto_evolution` under exact semantic verification.
  - F07 (`statistical_protocol`): Preregistration JCS hashing, Wilson/bootstrap CIs,
    exact/MC paired sign-flip randomization tests, Holm-Bonferroni correction, and
    fail-closed 7-tier `CLAIM_CLASSIFICATIONS` promotion firewall.
  - Campaigns 1..5 (`campaigns`): `DNA-FRONTIER-001` through `DNA-FRONTIER-005` and
    `prepare_confirmatory_hardware_manifests`.
"""

from __future__ import annotations

from .campaigns import (
    CAMPAIGN_1_SPEC,
    CAMPAIGN_2_SPEC,
    CAMPAIGN_3_SPEC,
    CAMPAIGN_4_SPEC,
    CAMPAIGN_5_SPEC,
    SensingProtocolGenome,
    evaluate_sensing_genome,
    prepare_confirmatory_hardware_manifests,
    run_campaign_1_joint_qec,
    run_campaign_2_full_state_protection,
    run_campaign_3_hardware_generalization,
    run_campaign_4_circuit_discovery,
    run_campaign_5_quantum_sensing,
)
from .competitive_benchmarks import (
    BENCHMARK_TARGETS,
    REQUIRED_BENCHMARK_METRICS,
    SynthesisGenome,
    build_reference_target_circuit,
    run_competitive_benchmark_suite,
    run_dnalang_pareto_evolution_pipeline,
    run_greedy_hill_climber_pipeline,
    run_pytket_full_peephole_pipeline,
    run_qiskit_o3_pipeline,
    run_random_search_pipeline,
)
from .joint_qec import (
    DEMBpOsdDecoder,
    HeronCalibrationGraph,
    QECJointGenome,
    build_five_qubit_513_stim_circuit,
    build_heron156_calibration_graph,
    build_heron156_edges,
    build_joint_qec_stim_circuit,
    build_repetition_stim_circuit,
    build_rotated_surface_d3_stim_circuit,
    build_steane_713_stim_circuit,
    evaluate_exploratory_rep7_hardware_dataset,
    evaluate_qec_genome,
    verify_code_algebra_and_fault_propagation,
)
from .statistical_protocol import (
    CLAIM_CLASSIFICATIONS,
    SIMULATION_FORBIDDEN_CLAIM_CLASSES,
    VALID_EXECUTION_CLASSES,
    PreregisteredCampaignSpec,
    evaluate_claim_promotion,
    exact_or_mc_signflip_p,
    holm_bonferroni,
    jcs_dumps,
    jcs_sha256,
    paired_bootstrap_ci95,
    sanitize_for_jcs,
    wilson_ci95,
)

__all__ = [
    "BENCHMARK_TARGETS",
    "CAMPAIGN_1_SPEC",
    "CAMPAIGN_2_SPEC",
    "CAMPAIGN_3_SPEC",
    "CAMPAIGN_4_SPEC",
    "CAMPAIGN_5_SPEC",
    "CLAIM_CLASSIFICATIONS",
    "DEMBpOsdDecoder",
    "HeronCalibrationGraph",
    "PreregisteredCampaignSpec",
    "QECJointGenome",
    "REQUIRED_BENCHMARK_METRICS",
    "SIMULATION_FORBIDDEN_CLAIM_CLASSES",
    "SensingProtocolGenome",
    "SynthesisGenome",
    "VALID_EXECUTION_CLASSES",
    "build_five_qubit_513_stim_circuit",
    "build_heron156_calibration_graph",
    "build_heron156_edges",
    "build_joint_qec_stim_circuit",
    "build_reference_target_circuit",
    "build_repetition_stim_circuit",
    "build_rotated_surface_d3_stim_circuit",
    "build_steane_713_stim_circuit",
    "evaluate_claim_promotion",
    "evaluate_exploratory_rep7_hardware_dataset",
    "evaluate_qec_genome",
    "evaluate_sensing_genome",
    "exact_or_mc_signflip_p",
    "holm_bonferroni",
    "jcs_dumps",
    "jcs_sha256",
    "paired_bootstrap_ci95",
    "prepare_confirmatory_hardware_manifests",
    "run_campaign_1_joint_qec",
    "run_campaign_2_full_state_protection",
    "run_campaign_3_hardware_generalization",
    "run_campaign_4_circuit_discovery",
    "run_campaign_5_quantum_sensing",
    "run_competitive_benchmark_suite",
    "run_dnalang_pareto_evolution_pipeline",
    "run_greedy_hill_climber_pipeline",
    "run_pytket_full_peephole_pipeline",
    "run_qiskit_o3_pipeline",
    "run_random_search_pipeline",
    "sanitize_for_jcs",
    "verify_code_algebra_and_fault_propagation",
    "wilson_ci95",
]
