#!/usr/bin/env python3
# OSIRIS-QEC-REP7 ACT-09 — independent evidence reconstruction.
# Deliberately does NOT import rep7_decode; re-derives everything from frozen raw inputs.
import hashlib
import json
import math
import pathlib
import subprocess
import sys

REPO = pathlib.Path("/home/osiris/src/quantum-osiris/osiris-qec")
OUT = pathlib.Path.home() / ".osiris/evidence/qec-rep7/raw"
JOBS = {
    "baseline_data": "dcgoehdq9bcs73a9k6pg",
    "baseline_echo": "dcgoeh2sm80s73dsho3g",
    "dd_data": "dcgoejoo52fc7384b660",
    "dd_echo": "dcgoejtq9bcs73a9k6tg",
}
EXPECTED_REGISTERS = {"data_jobs": {"syn_r0": 6, "data": 7}, "echo_jobs": {"echo": 2}}


def wilson(k, n, z=1.959964):
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def git_head(repo):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          capture_output=True, text=True).stdout.strip()


def main() -> int:
    report = {"checks": [], "classification": {}}
    ok = True

    def check(name, passed, detail=""):
        nonlocal ok
        report["checks"].append({"name": name, "passed": bool(passed), "detail": detail})
        if not passed:
            ok = False

    # 1. commits exist
    head = git_head(REPO)
    check("commit_982d425_present", "982d425" in subprocess.run(
        ["git", "-C", str(REPO), "log", "--oneline"], capture_output=True, text=True).stdout[:2000]
        or subprocess.run(["git", "-C", str(REPO), "cat-file", "-t", "982d425"], capture_output=True, text=True).stdout.strip() == "commit",
        f"HEAD={head}")
    for c in ("982d425", "5d1e01b"):
        t = subprocess.run(["git", "-C", str(REPO), "cat-file", "-t", c],
                           capture_output=True, text=True).stdout.strip()
        check(f"commit_{c}_exists", t == "commit", t)

    # 2. raw artifacts + hashes match receipts
    receipts = [json.loads(l) for l in (OUT.parent / "receipts.jsonl").read_text().splitlines()]
    for r in receipts:
        p = OUT / r["raw_artifact"]
        digest = hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None
        check(f"raw_hash_{r['arm']}", digest == r["raw_artifact_sha256"], digest or "missing")
        check(f"job_id_binding_{r['arm']}", r["job_id"] == JOBS[r["arm"]], r["job_id"])

    # 3-5. reproduce statistics from frozen decoded inputs; verify shot counts + register mappings
    stats = {}
    for label, jid in JOBS.items():
        dec = json.loads((OUT / f"{label}__{jid}__decoded.json").read_text())
        pubs = dec["pubs"]
        exp = EXPECTED_REGISTERS["echo_jobs"] if "echo" in label else EXPECTED_REGISTERS["data_jobs"]
        reg_ok = True
        shots_set = set()
        for pub in pubs:
            for name, width in exp.items():
                if name not in pub:
                    reg_ok = False
                    continue
                if pub[name]["num_bits"] != width:
                    reg_ok = False
                shots_set.add(pub[name]["num_shots"])
                if len(pub[name]["bitstrings"]) != pub[name]["num_shots"]:
                    reg_ok = False
        check(f"register_mapping_{label}", reg_ok, f"regs={exp}")
        check(f"shot_counts_{label}", len(shots_set) == 1, str(shots_set))
        if "echo" not in label:
            tot_err = tot_n = 0
            for pub in pubs:
                bits = pub["data"]["bitstrings"]
                n = len(bits)
                par = [sum(int(c) for c in b) % 2 for b in bits]
                logical = 1 if sum(par) * 2 > n else 0
                tot_err += sum(1 for x in par if x != logical)
                tot_n += n
            stats[label] = {"P_L": tot_err / tot_n, "wilson": list(wilson(tot_err, tot_n)),
                            "shots": tot_n, "pubs": len(pubs)}
        else:
            tot = err = 0
            for pub in pubs:
                for b in pub["echo"]["bitstrings"]:
                    tot += 1
                    if b != "00":
                        err += 1
            stats[label] = {"echo_err": err / tot, "wilson": list(wilson(err, tot)), "shots": tot}

    # 3. reproduce reported statistics
    reported = json.loads((REPO / "reports" / "REP7_ANALYSIS.json").read_text())
    for label in ("baseline_data", "dd_data"):
        rep = reported["arms"][label]["pooled_logical_error"]
        check(f"reproduce_P_L_{label}", abs(rep - stats[label]["P_L"]) < 1e-12,
              f"reported={rep} recomputed={stats[label]['P_L']}")
    for label in ("baseline_echo", "dd_echo"):
        rep = reported["arms"][label]["echo_error_rate"]
        check(f"reproduce_echo_{label}", abs(rep - stats[label]["echo_err"]) < 1e-12,
              f"reported={rep} recomputed={stats[label]['echo_err']}")

    # 6-7. P_L semantics audit
    report["p_l_audit"] = {
        "definition": "P_L here = per-shot probability that terminal data-register parity differs from the per-pub majority parity (uniform prior over logical {0,1}); NOT a full Blossom logical-decode error rate",
        "estimator": "majority-parity error estimator",
        "is_logical_decoding": False,
        "full_graph_decoding": "blocked (no frozen detector graph bound to these job IDs)",
        "outcome": "hardware-measured adverse result (DD arm worse; suppression claim REFUTED; preserved unaltered)",
        "root_cause": "undetermined",
        "classification_of_current_result": "majority-parity error estimator; full graph decoding blocked; hardware-measured adverse result; root cause undetermined",
    }
    report["evidence_ranking"] = {
        "raw_measurements": "provider pickles + decoded bitstrings (frozen, hashed)",
        "derived_statistics": "REP7_ANALYSIS.json recomputed here from raw",
        "retrospective_receipts": "receipts.jsonl (labeled retrospective)",
        "contemporaneous_evidence": "submission/ preregistration locks (sha256 recorded), HARDWARE_EXECUTION_LOG.json",
    }
    report["reproduced_stats"] = stats
    report["overall_pass"] = ok
    out = REPO / "reports" / "REP7_VERIFY.json"
    out.write_text(json.dumps(report, indent=2))
    for c in report["checks"]:
        print(("PASS" if c["passed"] else "FAIL"), c["name"], c["detail"][:90])
    print("overall:", "PASS" if ok else "FAIL", "->", out)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
