"""
F07: Statistical Protocol, Preregistration Hashing & Scientific Promotion Policy.

Implements:
  - 7-tier `CLAIM_CLASSIFICATIONS` taxonomy and `CLASSICAL_SIMULATOR` promotion firewall.
  - `PreregisteredCampaignSpec` with disjoint exploratory/confirmatory seeds and RFC 8785 JCS SHA-256.
  - Exact/Wilson binomial CIs, paired bootstrap CIs, exact/Monte-Carlo paired sign-flip tests,
    Holm-Bonferroni step-down multiple-testing correction, and fail-closed claim disposition.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
import rfc8785

CLAIM_CLASSIFICATIONS: tuple[str, ...] = (
    "COMPILATION_IMPROVEMENT",
    "HARDWARE_EXECUTION_IMPROVEMENT",
    "LOGICAL_ERROR_SUPPRESSION",
    "RESOURCE_ADVANTAGE",
    "VERIFIED_NOVEL_CONSTRUCTION",
    "QUANTUM_SENSING_ADVANTAGE",
    "ALGORITHMIC_QUANTUM_ADVANTAGE",
)

VALID_EXECUTION_CLASSES: tuple[str, ...] = (
    "EDGE_MOBILE",
    "CLASSICAL_SIMULATOR",
    "HARDWARE_EMULATOR",
    "PHYSICAL_QPU",
)

SIMULATION_FORBIDDEN_CLAIM_CLASSES: frozenset[str] = frozenset(
    {
        "HARDWARE_EXECUTION_IMPROVEMENT",
        "ALGORITHMIC_QUANTUM_ADVANTAGE",
    }
)

IEEE754_MAX_SAFE_INT: int = (1 << 53) - 1
WILSON_Z_95: float = 1.959963984540054


def sanitize_for_jcs(value: Any) -> Any:
    """Validate and normalize Python objects for strict RFC 8785 serialization."""
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, (int, np.integer)):
        iv = int(value)
        if abs(iv) > IEEE754_MAX_SAFE_INT:
            raise ValueError(f"Integer {iv} exceeds IEEE-754 safe bound ({IEEE754_MAX_SAFE_INT})")
        return iv
    if isinstance(value, (float, np.floating)):
        fv = float(value)
        if not math.isfinite(fv):
            raise ValueError(f"Non-finite float {fv!r} rejected for RFC 8785 canonicalization")
        return 0.0 if fv == 0.0 else fv
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise TypeError(f"RFC 8785 object keys must be strings, got {type(k).__name__}: {k!r}")
            out[k] = sanitize_for_jcs(v)
        return out
    if isinstance(value, (list, tuple)):
        return [sanitize_for_jcs(item) for item in value]
    if isinstance(value, np.ndarray):
        return [sanitize_for_jcs(item) for item in value.tolist()]
    raise TypeError(f"Unsupported type for RFC 8785 serialization: {type(value).__name__}")


def jcs_dumps(payload: Mapping[str, Any]) -> bytes:
    """Serialize a mapping to canonical IETF RFC 8785 UTF-8 bytes."""
    if not isinstance(payload, Mapping):
        raise TypeError(f"Expected Mapping for JCS serialization, got {type(payload).__name__}")
    clean = sanitize_for_jcs(payload)
    return rfc8785.dumps(clean)


def jcs_sha256(payload: Mapping[str, Any]) -> str:
    """Compute SHA-256 hex digest over RFC 8785 canonical bytes."""
    return hashlib.sha256(jcs_dumps(payload)).hexdigest()


@dataclass(frozen=True)
class PreregisteredCampaignSpec:
    """Frozen write-ahead preregistration contract for a frontier experimental campaign."""

    campaign_id: str
    title: str
    primary_endpoint: str
    min_meaningful_effect: float
    direction: Literal["lower_is_better", "higher_is_better"]
    search_budget_evaluations: int
    exploratory_seeds: tuple[int, ...]
    confirmatory_seeds: tuple[int, ...]
    target_claim_class: str
    negative_control_name: str

    def __post_init__(self) -> None:
        if not self.campaign_id or not isinstance(self.campaign_id, str):
            raise ValueError("campaign_id must be a non-empty string")
        if not self.title or not isinstance(self.title, str):
            raise ValueError("title must be a non-empty string")
        if not self.primary_endpoint or not isinstance(self.primary_endpoint, str):
            raise ValueError("primary_endpoint must be a non-empty string")
        if not math.isfinite(self.min_meaningful_effect) or self.min_meaningful_effect < 0.0:
            raise ValueError(f"min_meaningful_effect must be finite and >= 0, got {self.min_meaningful_effect}")
        if self.direction not in ("lower_is_better", "higher_is_better"):
            raise ValueError(f"Invalid direction {self.direction!r}")
        if isinstance(self.search_budget_evaluations, bool) or self.search_budget_evaluations < 0:
            raise ValueError("search_budget_evaluations must be a non-negative integer")
        if not self.exploratory_seeds or not self.confirmatory_seeds:
            raise ValueError("exploratory_seeds and confirmatory_seeds must both be non-empty")
        exp_set = set(int(s) for s in self.exploratory_seeds)
        conf_set = set(int(s) for s in self.confirmatory_seeds)
        if not exp_set.isdisjoint(conf_set):
            overlap = sorted(exp_set & conf_set)
            raise ValueError(f"Exploratory and confirmatory seed sets must be disjoint; overlap={overlap}")
        if self.target_claim_class not in CLAIM_CLASSIFICATIONS:
            raise ValueError(
                f"target_claim_class {self.target_claim_class!r} not in CLAIM_CLASSIFICATIONS"
            )
        if not self.negative_control_name or not isinstance(self.negative_control_name, str):
            raise ValueError("negative_control_name must be a non-empty string")

    def to_dict(self) -> dict[str, Any]:
        return {
            "campaign_id": self.campaign_id,
            "confirmatory_seeds": [int(s) for s in self.confirmatory_seeds],
            "direction": self.direction,
            "exploratory_seeds": [int(s) for s in self.exploratory_seeds],
            "min_meaningful_effect": float(self.min_meaningful_effect),
            "negative_control_name": self.negative_control_name,
            "primary_endpoint": self.primary_endpoint,
            "schema": "osiris.frontier.preregistration.v1",
            "search_budget_evaluations": int(self.search_budget_evaluations),
            "target_claim_class": self.target_claim_class,
            "title": self.title,
        }

    def jcs_sha256(self) -> str:
        return jcs_sha256(self.to_dict())


def wilson_ci95(k: int, n: int) -> tuple[float, float]:
    """Return 95% Wilson score confidence interval `(low, high)` for `k` events in `n` trials."""
    if isinstance(k, bool) or isinstance(n, bool) or not isinstance(k, (int, np.integer)) or not isinstance(n, (int, np.integer)):
        raise TypeError("wilson_ci95 requires integer k and n")
    ki = int(k)
    ni = int(n)
    if ni <= 0:
        raise ValueError(f"n must be positive, got {ni}")
    if ki < 0 or ki > ni:
        raise ValueError(f"k ({ki}) must satisfy 0 <= k <= n ({ni})")
    p_hat = ki / float(ni)
    z2 = WILSON_Z_95 * WILSON_Z_95
    denom = 1.0 + z2 / float(ni)
    center = (p_hat + z2 / (2.0 * float(ni))) / denom
    half = (WILSON_Z_95 * math.sqrt((p_hat * (1.0 - p_hat) + z2 / (4.0 * float(ni))) / float(ni))) / denom
    low = 0.0 if ki == 0 else max(0.0, min(1.0, center - half))
    high = 1.0 if ki == ni else max(0.0, min(1.0, center + half))
    return (float(low), float(high))


def paired_bootstrap_ci95(
    a: Sequence[float],
    b: Sequence[float],
    seed: int,
    n_boot: int = 2000,
) -> tuple[float, float]:
    """
    Compute 95% percentile paired bootstrap CI `(low, high)` for `mean(a - b)`.
    """
    arr_a = np.asarray(a, dtype=np.float64).reshape(-1)
    arr_b = np.asarray(b, dtype=np.float64).reshape(-1)
    if arr_a.shape != arr_b.shape:
        raise ValueError(f"Paired arrays must have equal length, got {arr_a.shape[0]} vs {arr_b.shape[0]}")
    if arr_a.shape[0] < 2:
        raise ValueError("paired_bootstrap_ci95 requires at least 2 paired observations")
    if not (np.all(np.isfinite(arr_a)) and np.all(np.isfinite(arr_b))):
        raise ValueError("Input observations must be finite")
    if n_boot < 100:
        raise ValueError(f"n_boot must be >= 100, got {n_boot}")

    diffs = arr_a - arr_b
    n = diffs.shape[0]
    rng = np.random.default_rng(int(seed))
    boot_idx = rng.integers(0, n, size=(int(n_boot), n))
    boot_means = np.mean(diffs[boot_idx], axis=1)
    low, high = np.percentile(boot_means, [2.5, 97.5])
    return (float(low), float(high))


def exact_or_mc_signflip_p(
    diffs: Sequence[float],
    seed: int,
    mc_samples: int = 20000,
) -> float:
    """
    Two-sided paired randomization sign-flip p-value testing `H0: symmetric mean(diffs) == 0`.
    Uses exact enumeration of all `2^n` sign assignments for `n <= 16` and seeded Monte Carlo
    with +1 finite-sample correction for `n > 16`.
    """
    arr = np.asarray(diffs, dtype=np.float64).reshape(-1)
    if arr.shape[0] < 1:
        raise ValueError("exact_or_mc_signflip_p requires at least 1 difference")
    if not np.all(np.isfinite(arr)):
        raise ValueError("diffs must be finite")

    obs = abs(float(np.mean(arr)))
    if obs == 0.0:
        return 1.0

    n = arr.shape[0]
    tol = 1e-15
    if n <= 16:
        total = 1 << n
        bits = ((np.arange(total, dtype=np.uint32)[:, None] >> np.arange(n, dtype=np.uint32)[None, :]) & 1)
        signs = np.where(bits == 1, 1.0, -1.0)
        means = np.abs((signs @ arr) / float(n))
        extreme = int(np.sum(means >= obs - tol))
        return float(min(1.0, max(0.0, extreme / float(total))))

    rng = np.random.default_rng(int(seed))
    signs_mc = rng.choice(np.array([-1.0, 1.0], dtype=np.float64), size=(int(mc_samples), n))
    means_mc = np.abs((signs_mc @ arr) / float(n))
    extreme_mc = int(np.sum(means_mc >= obs - tol))
    return float(min(1.0, (extreme_mc + 1.0) / float(int(mc_samples) + 1.0)))


def holm_bonferroni(p_values: Sequence[float]) -> list[float]:
    """
    Step-down Holm-Bonferroni family-wise error rate adjustment returning adjusted p-values
    in the original input order.
    """
    m = len(p_values)
    if m == 0:
        return []
    raw = [float(p) for p in p_values]
    for p in raw:
        if not math.isfinite(p) or p < 0.0 or p > 1.0:
            raise ValueError(f"Invalid p-value {p!r}; expected finite value in [0, 1]")

    indexed = sorted(enumerate(raw), key=lambda pair: (pair[1], pair[0]))
    adjusted = [0.0] * m
    running_max = 0.0
    for rank_idx, (orig_idx, p_val) in enumerate(indexed):
        scaled = (m - rank_idx) * p_val
        running_max = max(running_max, scaled)
        adjusted[orig_idx] = float(min(1.0, running_max))
    return adjusted


def evaluate_claim_promotion(
    spec: PreregisteredCampaignSpec,
    result_metrics: Mapping[str, Any],
    execution_class: str = "CLASSICAL_SIMULATOR",
    alpha: float = 0.05,
) -> dict[str, Any]:
    """
    Evaluate preregistered promotion criteria under strict OSIRIS execution-class boundaries.

    `result_metrics` supports either:
      - paired confirmatory observations `candidate_values` & `baseline_values`
        (plus optional `holm_adjusted_p`, `negative_control_passed`, `seed`), OR
      - precomputed `improvement_effect`, `improvement_ci95` (`[low, high]` oriented so >0 is improvement),
        `holm_adjusted_p`, and `negative_control_passed`.

    Enforces:
      1. `CLASSICAL_SIMULATOR` (and any non-`PHYSICAL_QPU` class) NEVER promotes
         `HARDWARE_EXECUTION_IMPROVEMENT` or `ALGORITHMIC_QUANTUM_ADVANTAGE`.
      2. Grants `SIMULATION_SUPPORTED:<CLAIM_CLASS>` iff:
         - held-out confirmatory 95% CI excludes null (`ci_low > 0` in improvement orientation),
         - point improvement >= `spec.min_meaningful_effect`,
         - `holm_adjusted_p < alpha` (`0.05`), and
         - `negative_control_passed` is True.
      3. Otherwise returns `NULL_OR_INSUFFICIENT_EVIDENCE` with explicit failed gate reasons.
    """
    if execution_class not in VALID_EXECUTION_CLASSES:
        raise ValueError(f"Unknown execution_class {execution_class!r}")

    seed = int(result_metrics.get("seed", spec.confirmatory_seeds[0]))
    if "candidate_values" in result_metrics and "baseline_values" in result_metrics:
        cand = np.asarray(result_metrics["candidate_values"], dtype=np.float64).reshape(-1)
        base = np.asarray(result_metrics["baseline_values"], dtype=np.float64).reshape(-1)
        if spec.direction == "lower_is_better":
            imp_first, imp_second = base, cand
        else:
            imp_first, imp_second = cand, base
        imp_diffs = imp_first - imp_second
        improvement_effect = float(np.mean(imp_diffs))
        ci_low, ci_high = paired_bootstrap_ci95(imp_first, imp_second, seed=seed)
        raw_p = float(result_metrics.get("raw_p", exact_or_mc_signflip_p(imp_diffs, seed=seed)))
    else:
        improvement_effect = float(result_metrics["improvement_effect"])
        ci_seq = result_metrics["improvement_ci95"]
        if len(ci_seq) != 2:
            raise ValueError("improvement_ci95 must have length 2")
        ci_low, ci_high = float(ci_seq[0]), float(ci_seq[1])
        raw_p = float(result_metrics.get("raw_p", result_metrics.get("holm_adjusted_p", 1.0)))

    holm_p = float(result_metrics.get("holm_adjusted_p", raw_p))
    neg_ctrl_ok = bool(result_metrics.get("negative_control_passed", False))

    failed_gates: list[str] = []
    blocked_by_exec_class = False

    if execution_class != "PHYSICAL_QPU" and spec.target_claim_class in SIMULATION_FORBIDDEN_CLAIM_CLASSES:
        blocked_by_exec_class = True
        failed_gates.append(
            f"execution_class={execution_class} cannot promote {spec.target_claim_class}"
        )

    ci_excludes_null = ci_low > 0.0
    if not ci_excludes_null:
        failed_gates.append(f"confirmatory_ci95_includes_or_below_null ([{ci_low:.6g}, {ci_high:.6g}])")

    meets_min_effect = improvement_effect >= spec.min_meaningful_effect
    if not meets_min_effect:
        failed_gates.append(
            f"effect_below_min_meaningful ({improvement_effect:.6g} < {spec.min_meaningful_effect:.6g})"
        )

    holm_significant = holm_p < float(alpha)
    if not holm_significant:
        failed_gates.append(f"holm_adjusted_p_not_significant ({holm_p:.6g} >= {alpha:.6g})")

    if not neg_ctrl_ok:
        failed_gates.append(f"negative_control_failed ({spec.negative_control_name})")

    if not failed_gates:
        if execution_class == "CLASSICAL_SIMULATOR":
            disposition = f"SIMULATION_SUPPORTED:{spec.target_claim_class}"
        elif execution_class == "PHYSICAL_QPU":
            if bool(result_metrics.get("hardware_attested", False)):
                disposition = f"HARDWARE_SUPPORTED:{spec.target_claim_class}"
            else:
                failed_gates.append("missing_hardware_attestation_for_PHYSICAL_QPU")
                disposition = "NULL_OR_INSUFFICIENT_EVIDENCE"
        else:
            failed_gates.append(f"execution_class={execution_class}_not_promotable")
            disposition = "NULL_OR_INSUFFICIENT_EVIDENCE"
    else:
        disposition = "NULL_OR_INSUFFICIENT_EVIDENCE"

    return {
        "alpha": float(alpha),
        "blocked_by_execution_class": blocked_by_exec_class,
        "campaign_id": spec.campaign_id,
        "ci_excludes_null": ci_excludes_null,
        "claim_disposition": disposition,
        "direction": spec.direction,
        "execution_class": execution_class,
        "failed_gates": failed_gates,
        "hardware": False if execution_class != "PHYSICAL_QPU" else bool(result_metrics.get("hardware_attested", False)),
        "holm_adjusted_p": round(holm_p, 8),
        "holm_significant": holm_significant,
        "improvement_ci95": [round(ci_low, 8), round(ci_high, 8)],
        "improvement_effect": round(improvement_effect, 8),
        "meets_min_meaningful_effect": meets_min_effect,
        "min_meaningful_effect": float(spec.min_meaningful_effect),
        "negative_control_name": spec.negative_control_name,
        "negative_control_passed": neg_ctrl_ok,
        "preregistration_sha256": spec.jcs_sha256(),
        "raw_p": round(raw_p, 8),
        "target_claim_class": spec.target_claim_class,
    }
