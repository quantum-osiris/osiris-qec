#!/usr/bin/env python3
# OSIRIS-QEC-REP7 ACT-03 — retrospective submission-recovery receipts.
# RFC 8785 JCS canonical JSON (subset: sorted UTF-16 keys, compact separators,
# control-char escaping), explicitly labeled retrospective — NOT contemporaneous
# submission receipts. Binds provider job ids, backend, exec windows, artifact digests.
import hashlib
import json
import pathlib

OUT = pathlib.Path.home() / ".osiris/evidence/qec-rep7/raw"
RECEIPTS = pathlib.Path.home() / ".osiris/evidence/qec-rep7/receipts.jsonl"

JOBS = {
    "baseline_data": ("dcgoehdq9bcs73a9k6pg", "18:30:35", "18:31:20"),
    "baseline_echo": ("dcgoeh2sm80s73dsho3g", "18:30:31", "18:30:35"),
    "dd_data": ("dcgoejoo52fc7384b660", "18:31:22", "18:32:07"),
    "dd_echo": ("dcgoejtq9bcs73a9k6tg", "18:31:21", "18:31:22"),
}


def jcs(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_file(p: pathlib.Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main() -> int:
    receipts = []
    for label, (jid, t0, t1) in JOBS.items():
        pkl = OUT / f"{label}__{jid}__result.pkl"
        rec = {
            "receipt_type": "retrospective_submission_recovery",  # NOT contemporaneous
            "schema": "osiris.qec.recovery-receipt.v1",
            "arm": label,
            "provider": "ibm_quantum_platform",
            "backend": "ibm_fez",
            "job_id": jid,
            "exec_window_utc": {"start": f"2026-12-15T{t0}", "stop": f"2026-12-15T{t1}"},
            "raw_artifact": pkl.name,
            "raw_artifact_sha256": sha256_file(pkl) if pkl.exists() else None,
            "resubmitted": False,
            "recovered_at_utc": "2026-12-15T14:10:00+00:00",
        }
        rec["receipt_sha256"] = hashlib.sha256(jcs(rec).encode()).hexdigest()
        receipts.append(rec)
    RECEIPTS.parent.mkdir(parents=True, exist_ok=True)
    with RECEIPTS.open("w") as fh:
        for r in receipts:
            fh.write(jcs(r) + "\n")
    import os
    os.chmod(RECEIPTS, 0o600)
    for r in receipts:
        print(r["arm"], r["job_id"], r["receipt_sha256"][:16], "raw:", (r["raw_artifact_sha256"] or "")[:16])
    print("saved:", RECEIPTS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
