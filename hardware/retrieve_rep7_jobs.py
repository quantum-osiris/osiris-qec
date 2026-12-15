#!/usr/bin/env python3
# OSIRIS-QEC-REP7 ACT-02 — read-only retrieval of four existing IBM Quantum jobs.
# Preserves raw artifacts (pickle + JSON dump) BEFORE any decoding. Never prints the credential.
# Qualified interpreter: /home/osiris/.venvs/osiris/bin/python
import json
import os
import pathlib
import pickle
import sys

OUT = pathlib.Path(os.environ.get("QEC_REP7_OUT", str(pathlib.Path.home() / ".osiris/evidence/qec-rep7/raw")))
OUT.mkdir(parents=True, exist_ok=True)
os.chmod(OUT.parent, 0o700)

JOBS = {
    "baseline_data": "dcgoehdq9bcs73a9k6pg",
    "baseline_echo": "dcgoeh2sm80s73dsho3g",
    "dd_data": "dcgoejoo52fc7384b660",
    "dd_echo": "dcgoejtq9bcs73a9k6tg",
}


def _clean(tok: str) -> str:
    return tok.strip().strip('"').strip("'").strip("{}").strip()


def load_token() -> str:
    tok = _clean(os.environ.get("IBM_QUANTUM_TOKEN", ""))
    if tok:
        return tok
    envf = pathlib.Path("/home/osiris/src/quantum-osiris/.env.local")
    for line in envf.read_text().splitlines():
        if line.startswith("IBM_QUANTUM_TOKEN="):
            return _clean(line.split("=", 1)[1])
    raise SystemExit("no credential available (expected in env or chmod-600 .env.local)")


def dump_result(result) -> dict:
    """Structural dump of a PrimitiveResult without decoding physics."""
    out = {"type": type(result).__name__, "experiments": []}
    for i, exp in enumerate(getattr(result, "results", []) or []):
        rec = {
            "index": i,
            "metadata": getattr(exp, "metadata", None),
            "shots": getattr(exp, "shots", None),
            "device_components": [str(c) for c in getattr(exp, "device_components", []) or []],
            "data_keys": list(exp.data.to_dict().keys()) if hasattr(exp, "data") else None,
            "data": exp.data.to_dict() if hasattr(exp, "data") else None,
        }
        out["experiments"].append(rec)
    out["metadata"] = getattr(result, "metadata", None)
    return out


def main() -> int:
    from qiskit_ibm_runtime import QiskitRuntimeService

    service = QiskitRuntimeService(channel="ibm_quantum_platform", token=load_token())
    summary = {"service_channel": "ibm_quantum_platform", "jobs": {}}
    for label, jid in JOBS.items():
        rec = {"job_id": jid, "label": label}
        try:
            job = service.job(jid)
            rec["status"] = str(job.status())
            rec["backend"] = str(job.backend())
            # job-level metadata / timestamps / usage
            for attr in ("metadata", "usage", "tags", "run_config", "inputs", "params"):
                try:
                    v = getattr(job, attr, None)
                    if callable(v):
                        v = v()
                    rec[f"job_{attr}"] = v
                except Exception as exc:
                    rec[f"job_{attr}_error"] = type(exc).__name__
            for attr in ("created", "started", "finished", "running"):
                try:
                    v = getattr(job, attr, None)
                    if callable(v):
                        v = v()
                    rec[attr] = str(v)
                except Exception:
                    rec[attr] = None
            try:
                rec["circuit_metadata"] = job.circuit_metadata
            except Exception as exc:
                rec["circuit_metadata_error"] = type(exc).__name__
            # RAW result preserved first (pickle + structural JSON)
            try:
                result = job.result()
                raw_pkl = OUT / f"{label}__{jid}__result.pkl"
                raw_pkl.write_bytes(pickle.dumps(result))
                os.chmod(raw_pkl, 0o600)
                rec["result_raw_pickle"] = str(raw_pkl)
                dump = dump_result(result)
                raw_json = OUT / f"{label}__{jid}__result_raw.json"
                raw_json.write_text(json.dumps(dump, default=str))
                os.chmod(raw_json, 0o600)
                rec["result_raw_json"] = str(raw_json)
                rec["num_experiments"] = len(dump.get("experiments", []))
                rec["data_keys"] = dump.get("experiments", [{}])[0].get("data_keys") if dump.get("experiments") else None
                try:
                    rec["counts"] = result.get_counts()
                except Exception:
                    pass
                try:
                    first = result.results[0]
                    mem = first.data.to_dict().get("memory")
                    if mem is not None:
                        p = OUT / f"{label}__{jid}__memory.txt"
                        p.write_text("".join(mem) if isinstance(mem, list) else str(mem))
                        os.chmod(p, 0o600)
                        rec["memory_saved"] = str(p)
                        rec["memory_shots"] = len(mem) if isinstance(mem, list) else None
                except Exception:
                    pass
            except Exception as exc:
                rec["result_error"] = f"{type(exc).__name__}: {exc}"[:300]
        except Exception as exc:
            rec["error"] = f"{type(exc).__name__}: {exc}"[:300]
        summary["jobs"][label] = rec
        print(label, jid, "->", rec.get("status", rec.get("error", "?")),
              "| usage:", (rec.get("job_usage") or {}).get("quantum_seconds", "?") if isinstance(rec.get("job_usage"), dict) else rec.get("job_usage"),
              "| exps:", rec.get("num_experiments"), flush=True)
    s = OUT / "retrieval_summary.json"
    s.write_text(json.dumps(summary, indent=2, default=str))
    os.chmod(s, 0o600)
    print("saved:", s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
