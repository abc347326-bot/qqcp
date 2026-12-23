"""One-line circuit loading: qc = qcp.load("circuit_id", framework="qiskit").

Fetches the circuit (and, by default, its hosted optimal parameters /
weights) from the platform API and returns a ready-to-run object in
the requested framework.  The point is that the expensive artefacts
-- hours of VQE/QAOA optimisation, real-device measurement data --
come along with the circuit in the same call, instead of being
separate downloads nobody bothers with.

    import qcp
    qc = qcp.load("1d09f51ff9a768af")                      # Qiskit
    qc = qcp.load("1d09f51ff9a768af", framework="cirq")
    bundle = qcp.load("1d09f51ff9a768af", framework="qiskit",
                      with_data=True)  # + parameters/weights/benchmarks

API base URL: QCP_API_URL env or api_url= argument.
"""
from __future__ import annotations

import base64
import json
import os
import urllib.request


def _base(api_url: str | None) -> str:
    return (api_url or os.environ.get("QCP_API_URL")
            or os.environ.get("PLATFORM_API_URL")
            or "https://quantum-circuits.pages.dev").rstrip("/")


def _get_json(url: str):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "quantum-circuits/0.2.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def _get_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "quantum-circuits/0.2.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode()


def search(query: str = "", api_url: str | None = None) -> list[dict]:
    from urllib.parse import quote
    return _get_json(f"{_base(api_url)}/api/circuits?q={quote(query)}")


def dataset(circuit_id: str, api_url: str | None = None) -> dict:
    """Full reproducibility bundle: QASM + parameters + weights +
    benchmark runs + citation, in one JSON document."""
    return _get_json(f"{_base(api_url)}/api/circuits/{circuit_id}/dataset")


def load(circuit_id: str, framework: str = "qiskit",
         api_url: str | None = None, with_data: bool = False,
         bind_parameters: bool = True):
    """Load a circuit as a framework object in one line.

    framework: qiskit | cirq | pennylane | braket | qasm
    bind_parameters: when hosted optimal parameters exist, bind them
    so the returned circuit is immediately runnable at the optimum.
    with_data: return {"circuit":..., "parameters":..., "weights":...,
    "benchmarks":..., "citation":...} instead of just the circuit.
    """
    base = _base(api_url)
    detail = _get_json(f"{base}/api/circuits/{circuit_id}")
    parameters = (detail.get("parameters") or {}).get("values") or {}
    fw = framework.lower()
    if fw == "qasm":
        circuit = detail["openqasm3"]
    elif fw == "qiskit":
        from qiskit import QuantumCircuit
        try:
            from qiskit import qasm3
            circuit = qasm3.loads(detail["openqasm3"])
        except ImportError:
            circuit = QuantumCircuit.from_qasm_str(detail["openqasm2"])
        if bind_parameters and parameters and circuit.parameters:
            binding = {p: parameters[p.name] for p in circuit.parameters
                       if p.name in parameters}
            if binding:
                circuit = circuit.assign_parameters(binding)
    elif fw == "cirq":
        from cirq.contrib.qasm_import import circuit_from_qasm
        circuit = circuit_from_qasm(detail["openqasm2"])
    elif fw == "pennylane":
        import pennylane as qml
        n = detail["num_qubits"]
        circuit = qml.from_qasm(detail["openqasm2"], measurements=[])(
            wires=range(n))
    elif fw == "braket":
        from braket.circuits import Circuit
        qasm = _get_text(f"{base}/api/circuits/{circuit_id}/qasm?format=braket")
        circuit = Circuit.from_ir(qasm)
    else:
        raise ValueError(f"unknown framework: {framework} "
                         "(qiskit|cirq|pennylane|braket|qasm)")
    if not with_data:
        return circuit
    bundle = dataset(circuit_id, api_url=api_url)
    weights = None
    if bundle.get("weights"):
        from worker import weights as weights_mod
        raw = base64.b64decode(bundle["weights"]["data_base64"])
        weights = weights_mod.load_weights(
            raw, bundle["weights"]["meta"]["filename"])
    return {"circuit": circuit, "parameters": detail.get("parameters"),
            "weights": weights, "benchmarks": bundle.get("benchmarks", []),
            "observables": detail.get("observables", []),
            "citation": bundle.get("citation")}
