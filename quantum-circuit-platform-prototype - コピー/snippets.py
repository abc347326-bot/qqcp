"""One-click framework snippets for a circuit detail page.

Each snippet fetches the circuit's OpenQASM from this platform and loads
it with the framework's own importer -- no conversion service needed.
Dialects differ per framework, which is why the API serves both
OpenQASM 3.0 and 2.0:

  Qiskit    qiskit.qasm3.loads          (OpenQASM 3; needs the
                                         qiskit[qasm3-import] extra)
  Cirq      cirq.contrib.qasm_import    (OpenQASM 2/3 subset; needs ply)
  PennyLane pennylane.from_qasm         (OpenQASM 2 via pennylane-qiskit;
                                         from_qasm3 exists in newer
                                         versions with a qubit mapping)
  Braket    braket.circuits.Circuit.from_ir / braket.ir.openqasm.Program
                                         (OpenQASM 3)

Templates live in snippets.json (single source of truth);
tools/sync_snippets.py generates web/functions/_snippets.js for the
edge from it, and a test fails on drift.  Snippets were executed
against the sample circuits with the real frameworks (see README).
"""
from __future__ import annotations

import json
from pathlib import Path

TEMPLATES = json.loads(
    (Path(__file__).parent / "snippets.json").read_text())


def framework_snippets(base_url: str, circuit_id: str,
                       num_qubits: int = 0) -> dict:
    base = base_url.rstrip("/")
    values = {
        "qasm3": f"{base}/api/circuits/{circuit_id}/qasm?format=3",
        "qasm2": f"{base}/api/circuits/{circuit_id}/qasm?format=2",
        "braket": f"{base}/api/circuits/{circuit_id}/qasm?format=braket",
        "wires": max(num_qubits, 1),
    }
    return {key: {**tpl, "code": tpl["code"].format(**values)}
            for key, tpl in TEMPLATES.items()}
