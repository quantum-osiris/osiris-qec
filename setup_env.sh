#!/usr/bin/env bash
# Provision the OSIRIS venv, verify pins, and run the osiris-qec tests.
set -euo pipefail

VENV="${OSIRIS_VENV:-$HOME/.venvs/osiris}"
cd "$(dirname "$0")"

[ -d "$VENV" ] || python3 -m venv "$VENV"
"$VENV/bin/pip" install --quiet --upgrade pip
"$VENV/bin/pip" install --quiet --pre \
  "qiskit==2.6.2" "qiskit-aer==0.18.4" "rfc8785==0.1.4" \
  "bluequbit==0.19.1b1" "numpy>=2.0.0" "pytket>=2.18.0" \
  "pytket-qiskit>=0.79.0" "pytest>=9"
"$VENV/bin/pip" install --quiet -e . --no-deps

"$VENV/bin/python" - <<'PY'
import importlib.metadata as m
pins = {"rfc8785": "0.1.4", "bluequbit": "0.19.1b1"}
for pkg, want in pins.items():
    got = m.version(pkg)
    assert got == want, f"{pkg}: expected {want}, got {got}"
print("pins OK:", pins)
PY

"$VENV/bin/python" -m pytest -q
