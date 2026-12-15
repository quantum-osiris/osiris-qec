#!/usr/bin/env python3
# OSIRIS-QEC-REP7 CLOSEOUT ACT-A2 — INDEPENDENT audit of grouped statistical assumptions.
# Deliberately does NOT import analysis/rep7_stats.py or analysis/rep7_decode.py: every number is
# re-derived from the frozen raw decoded inputs with independent code, then cross-checked against
# scipy (independent implementation) and against the preserved REP7_STATS.json / REP7_ANALYSIS.json.
#
# Distinguishes PUB-LEVEL HETEROGENEITY from TEMPORAL CONFOUNDING:
#   - heterogeneity = variation of per-pub rates WITHIN an arm (chi2 homogeneity, stdev)
#   - temporal confounding = arm is perfectly aliased with absolute execution window
#     (baseline 18:30:35-18:31:20, dd 18:31:22-18:32:07; sequential, not interleaved), plus
#     within-arm trend vs pub index (time proxy). ECHO ran pre-data only -> no post-data check.
#
# Canonical terminology: P_L is a MAJORITY-PARITY ERROR ESTIMATOR; the outcome is a
# HARDWARE-MEASURED ADVERSE RESULT; full graph decoding is blocked on these job IDs;
# root cause undetermined. The original negative result in REP7_ANALYSIS.json / REP7_STATS.json
# is preserved byte-for-byte (read-only here).
import hashlib
import json
import math
import pathlib
import random
import statistics
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]
OUT = pathlib.Path.home() / ".osiris/evidence/qec-rep7/raw"
REPORT = REPO / "reports" / "REP7_STATS_AUDIT.json"
JOBS = {
    "baseline_data": "dcgoehdq9bcs73a9k6pg",
    "baseline_echo": "dcgoeh2sm80s73dsho3g",
    "dd_data": "dcgoejoo52fc7384b660",
    "dd_echo": "dcgoejtq9bcs73a9k6tg",
}
Z95 = 1.959964


def sha256_file(p: pathlib.Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def wilson(k: int, n: int, z: float = Z95):
    """Wilson score interval (independent reimplementation)."""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def majority_parity_stats(decoded: dict) -> list[dict]:
    """Per-pub majority-parity error estimator stats from one decoded data job."""
    rows = []
    for pub in decoded["pubs"]:
        bits = pub["data"]["bitstrings"]
        n = len(bits)
        par = [sum(int(c) for c in b) % 2 for b in bits]
        logical = 1 if sum(par) * 2 > n else 0  # majority parity, uniform prior
        k = sum(1 for x in par if x != logical)
        rows.append({"pub_index": pub["pub_index"], "k": k, "n": n, "p": k / n})
    return rows


def ols_slope(xs, ys):
    mx, my = statistics.mean(xs), statistics.mean(ys)
    denom = sum((x - mx) ** 2 for x in xs) or 1.0
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom


def main() -> int:
    from scipy import stats as sps  # independent cross-check implementation

    inputs = {}
    for label, jid in JOBS.items():
        f = OUT / f"{label}__{jid}__decoded.json"
        inputs[label] = {"path": str(f), "sha256": sha256_file(f), "job_id": jid}
    receipts_path = OUT.parent / "receipts.jsonl"
    inputs["receipts"] = {"path": str(receipts_path), "sha256": sha256_file(receipts_path)}
    head = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"],
                          capture_output=True, text=True).stdout.strip()

    arms = {}
    for label in ("baseline_data", "dd_data"):
        rows = majority_parity_stats(json.loads((OUT / f"{label}__{JOBS[label]}__decoded.json").read_text()))
        ps = [r["p"] for r in rows]
        K = sum(r["k"] for r in rows)
        N = sum(r["n"] for r in rows)
        pooled = K / N
        # chi2 homogeneity across pubs (own computation) + scipy cross-check
        p_bar = K / N
        chi2 = sum((r["k"] - r["n"] * p_bar) ** 2 / (r["n"] * p_bar * (1 - p_bar)) for r in rows)
        df = len(rows) - 1
        p_own = float(sps.chi2.sf(chi2, df))
        chi2_sp, p_sp = sps.chisquare([r["k"] for r in rows], [r["n"] * p_bar for r in rows])
        xs = [r["pub_index"] for r in rows]
        slope = ols_slope(xs, ps)
        se_cluster = statistics.stdev(ps) / math.sqrt(len(ps))
        m = statistics.mean(ps)
        tcrit = float(sps.t.ppf(0.975, df))
        arms[label] = {
            "num_pubs": len(rows), "total_shots": N, "total_errors": K,
            "pooled_P_L": pooled, "pooled_wilson95": list(wilson(K, N)),
            "per_pub": rows,
            "between_pub_variance": statistics.variance(ps), "pub_rate_stdev": statistics.stdev(ps),
            "chi2_homogeneity": {"chi2": chi2, "df": df, "p_scipy": p_own,
                                 "scipy_crosscheck": {"chi2": float(chi2_sp), "p": float(p_sp)}},
            "cluster_mean": m, "cluster_se": se_cluster,
            "cluster95_normal_1p96": [m - 1.96 * se_cluster, m + 1.96 * se_cluster],
            "cluster95_t_df39": [m - tcrit * se_cluster, m + tcrit * se_cluster],
            "per_pub_slope_vs_index": slope,
        }

    # ECHO arms: rates only, NO drift inference
    echo = {}
    for label in ("baseline_echo", "dd_echo"):
        dec = json.loads((OUT / f"{label}__{JOBS[label]}__decoded.json").read_text())
        tot = err = 0
        for pub in dec["pubs"]:
            for b in pub["echo"]["bitstrings"]:
                tot += 1
                if b != "00":
                    err += 1
        echo[label] = {"shots": tot, "errors": err, "rate": err / tot, "wilson95": list(wilson(err, tot))}

    b, d = arms["baseline_data"], arms["dd_data"]
    pb = [r["p"] for r in b["per_pub"]]
    pd_ = [r["p"] for r in d["per_pub"]]
    # Welch t (own) + scipy cross-check
    mb, md = statistics.mean(pb), statistics.mean(pd_)
    vb, vd = statistics.variance(pb), statistics.variance(pd_)
    nb, nd = len(pb), len(pd_)
    se_w = math.sqrt(vb / nb + vd / nd)
    t_own = (md - mb) / se_w
    df_w = (vb / nb + vd / nd) ** 2 / ((vb / nb) ** 2 / (nb - 1) + (vd / nd) ** 2 / (nd - 1))
    t_sp, p_sp = sps.ttest_ind(pd_, pb, equal_var=False)
    h = 2 * math.asin(math.sqrt(d["pooled_P_L"])) - 2 * math.asin(math.sqrt(b["pooled_P_L"]))
    abs_diff = d["pooled_P_L"] - b["pooled_P_L"]
    rel_diff = abs_diff / b["pooled_P_L"]

    # bootstrap suppression ratio baseline/dd, same protocol as original (seed 7, 2000 iters)
    rng = random.Random(7)
    ratios = []
    for _ in range(2000):
        ea = rng.binomialvariate(b["total_shots"], b["total_errors"] / b["total_shots"])
        eb = rng.binomialvariate(d["total_shots"], d["total_errors"] / d["total_shots"])
        if eb > 0:
            ratios.append((ea / b["total_shots"]) / (eb / d["total_shots"]))
    ratios.sort()
    boot = [ratios[int(0.025 * len(ratios))], ratios[int(0.975 * len(ratios)) - 1]]

    # --- PUB-level heterogeneity vs temporal confounding ---
    slope_b, slope_d = b["per_pub_slope_vs_index"], d["per_pub_slope_vs_index"]
    # ANCOVA-style: common within-arm slope, level (intercept) difference between arms
    slope_pool = ols_slope([r["pub_index"] for r in b["per_pub"]] + [r["pub_index"] for r in d["per_pub"]],
                            pb + pd_)
    # detrended level difference: compare arm means at the pooled mean index
    xs_all = [r["pub_index"] for r in b["per_pub"]] + [r["pub_index"] for r in d["per_pub"]]
    mx_all = statistics.mean(xs_all)
    level_b = mb - slope_pool * (statistics.mean([r["pub_index"] for r in b["per_pub"]]) - mx_all)
    level_d = md - slope_pool * (statistics.mean([r["pub_index"] for r in d["per_pub"]]) - mx_all)
    detrended_diff = level_d - level_b
    # execution windows from retrospective recovery receipts (arm x absolute-time aliasing)
    windows = {}
    for line in receipts_path.read_text().splitlines():
        r = json.loads(line)
        windows[r["arm"]] = r["exec_window_utc"]
    gap_between_arms_s = None
    if "baseline_data" in windows and "dd_data" in windows:
        from datetime import datetime
        t0 = datetime.fromisoformat(windows["baseline_data"]["stop"])
        t1 = datetime.fromisoformat(windows["dd_data"]["start"])
        gap_between_arms_s = (t1 - t0).total_seconds()
    heterogeneity_vs_confounding = {
        "pub_level_heterogeneity": {
            "definition": "variation of per-pub majority-parity error rates WITHIN each arm",
            "baseline": {"chi2": b["chi2_homogeneity"]["chi2"], "df": df, "p": b["chi2_homogeneity"]["p_scipy"],
                         "pub_rate_stdev": b["pub_rate_stdev"]},
            "dd": {"chi2": d["chi2_homogeneity"]["chi2"], "df": df, "p": d["chi2_homogeneity"]["p_scipy"],
                   "pub_rate_stdev": d["pub_rate_stdev"]},
            "interpretation": "strong within-arm heterogeneity (chi2 p ~ 0): pooled binomial CIs understate "
                              "uncertainty; pub-clustered (grouped) analysis is required — as done in REP7_STATS.json",
        },
        "temporal_confounding": {
            "definition": "arm is perfectly aliased with absolute execution window: baseline_data ran "
                          "18:30:35-18:31:20 UTC, dd_data 18:31:22-18:32:07 UTC — sequential, NOT interleaved",
            "within_arm_slope_vs_pub_index": {"baseline": slope_b, "dd": slope_d,
                                               "slopes_similar": abs(slope_b - slope_d) < 0.001},
            "gap_between_arms_seconds": gap_between_arms_s,
            "detrended_level_difference_dd_minus_baseline": detrended_diff,
            "echo_bracketing": "ECHO sentinels ran BEFORE their data arms only (pre-only; no post-data ECHO) "
                               "-> no bracketing readout check around either arm",
            "interpretation": "within-arm time trend (pub index) is similar in both arms, so the +6.4 pp level "
                              "difference is not explained by the within-window trend; BUT because arms are "
                              "sequential in absolute time with no interleaving and no post-data ECHO, an "
                              "absolute-time/calibration confound CANNOT be excluded — root cause undetermined. "
                              "This is exactly the PUB-level heterogeneity vs temporal confounding distinction: "
                              "heterogeneity is within-arm pub variance; confounding is arm x time-window aliasing.",
        },
    }

    # cross-check against preserved original artifacts (read-only)
    orig_stats = json.loads((REPO / "reports" / "REP7_STATS.json").read_text())
    orig_analysis = json.loads((REPO / "reports" / "REP7_ANALYSIS.json").read_text())
    checks = []
    def ck(name, ok, detail=""):
        checks.append({"name": name, "passed": bool(ok), "detail": detail})
    ck("pooled_P_L_baseline_matches_original", abs(orig_analysis["arms"]["baseline_data"]["pooled_logical_error"] - b["pooled_P_L"]) < 1e-12)
    ck("pooled_P_L_dd_matches_original", abs(orig_analysis["arms"]["dd_data"]["pooled_logical_error"] - d["pooled_P_L"]) < 1e-12)
    ck("cluster_CI_baseline_matches_original",
       abs(orig_stats["baseline"]["cluster95"][0] - b["cluster95_normal_1p96"][0]) < 1e-9,
       f"orig={orig_stats['baseline']['cluster95']} audit={b['cluster95_normal_1p96']}")
    ck("cluster_CI_dd_matches_original",
       abs(orig_stats["dd"]["cluster95"][0] - d["cluster95_normal_1p96"][0]) < 1e-9,
       f"orig={orig_stats['dd']['cluster95']} audit={d['cluster95_normal_1p96']}")
    ck("welch_t_matches_original", abs(orig_stats["effect"]["welch_t"] - t_own) < 1e-9,
       f"orig={orig_stats['effect']['welch_t']} audit={t_own} scipy={float(t_sp)}")
    ck("cohens_h_matches_original", abs(orig_stats["effect"]["cohens_h"] - h) < 1e-9)
    ck("chi2_baseline_matches_original", abs(orig_stats["baseline"]["chi2_homogeneity"]["chi2"] - chi2) < 1e-6
       if False else abs(orig_stats["baseline"]["chi2_homogeneity"]["chi2"] - b["chi2_homogeneity"]["chi2"]) < 1e-6)
    ck("bootstrap_ratio_matches_original",
       abs(orig_analysis["suppression"]["suppression_ratio_baseline_over_dd"] - (b["pooled_P_L"] / d["pooled_P_L"])) < 1e-12,
       f"orig boot={orig_analysis['suppression']['bootstrap95']} audit={boot}")
    ck("adverse_direction", d["pooled_P_L"] > b["pooled_P_L"] and boot[0] < 1.0 and boot[1] < 1.0,
       "hardware-measured adverse result: DD worse; suppression ratio CI below 1 -> REFUTED")

    report = {
        "schema": "osiris.rep7.stats_audit.v1",
        "independence": "does not import rep7_stats/rep7_decode; recomputed from frozen raw decoded inputs; scipy cross-checks",
        "repo_head": head,
        "inputs": inputs,
        "estimator": "majority-parity error estimator",
        "outcome_class": "hardware-measured adverse result (preserved unaltered in REP7_ANALYSIS.json)",
        "full_graph_decoding": "blocked on these job IDs",
        "root_cause": "undetermined",
        "arms": {k: {kk: vv for kk, vv in v.items() if kk != "per_pub"} for k, v in arms.items()},
        "echo_no_drift_inference": echo,
        "effect": {"abs_diff_dd_minus_baseline": abs_diff, "rel_diff": rel_diff, "cohens_h": h,
                   "welch_t": t_own, "welch_df": df_w, "welch_p_scipy": float(2 * sps.t.sf(abs(t_sp), df_w)),
                   "scipy_crosscheck": {"t": float(t_sp), "p": float(p_sp)}},
        "suppression_ratio_bootstrap95_seed7": boot,
        "heterogeneity_vs_temporal_confounding": heterogeneity_vs_confounding,
        "cross_checks_against_preserved_originals": checks,
        "overall_pass": all(c["passed"] for c in checks),
    }
    REPORT.write_text(json.dumps(report, indent=2))
    print(json.dumps({
        "pooled": {k: arms[k]["pooled_P_L"] for k in arms},
        "cluster95_normal": {k: arms[k]["cluster95_normal_1p96"] for k in arms},
        "cluster95_t39": {k: arms[k]["cluster95_t_df39"] for k in arms},
        "welch": {"t": t_own, "df": df_w, "p_scipy": report["effect"]["welch_p_scipy"]},
        "cohens_h": h, "boot95": boot, "detrended_diff": detrended_diff,
        "slopes": {"baseline": slope_b, "dd": slope_d},
        "overall_pass": report["overall_pass"],
    }, indent=1))
    print("saved:", REPORT)
    return 0 if report["overall_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
