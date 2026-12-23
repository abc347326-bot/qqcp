"""Multi-engine benchmark runners for one circuit body.

Each runner returns a simulation dict in the benchmark_runs shape:
engine / backend / status / shots / seed / counts|probabilities /
runtime_ms / config (noise model etc.).  Engines that cannot run here
return status="skipped" with a reason -- never fabricated numbers:

  builtin-statevector  always available (exact probabilities, <=20q)
  qiskit-aer           ideal + depolarizing-noise Aer when installed
  stim                 Clifford circuits only, when installed
  cuquantum            needs an NVIDIA GPU + cuquantum package
  real-device          needs device credentials (IBM/Braket) in env

Fidelity is not computed here; the comparison API derives it from each
run's distribution against the ideal reference run, so historical runs
stay comparable when the metric definition improves.
"""
from __future__ import annotations

import os
import time

try:
    from . import qasm_tools
    from .qasm_tools import Circuit
except ImportError:
    import qasm_tools
    from qasm_tools import Circuit

CLIFFORD = {"h", "x", "y", "z", "s", "sdg", "cx", "cz", "swap", "id",
            "measure", "barrier", "reset"}
STIM_GATES = {"h": "H", "x": "X", "y": "Y", "z": "Z", "s": "S",
              "sdg": "S_DAG", "cx": "CX", "cz": "CZ", "swap": "SWAP",
              "id": "I", "reset": "R"}


def _timed(fn) -> tuple[dict, float]:
    start = time.perf_counter()
    result = fn()
    return result, round((time.perf_counter() - start) * 1000, 3)


def run_builtin(c: Circuit, shots: int, seed: int) -> dict:
    result, ms = _timed(lambda: qasm_tools._fallback_simulate(c, shots))
    result["runtime_ms"] = ms
    result["config"] = {"noise": None}
    return result


def run_aer(qasm_text: str, c: Circuit, shots: int, seed: int,
            noise_p1: float = 0.001, noise_p2: float = 0.01,
            readout: float = 0.02) -> list[dict]:
    try:
        import qiskit
        from qiskit import QuantumCircuit
        from qiskit_aer import AerSimulator
        from qiskit_aer.noise import (NoiseModel, ReadoutError,
                                      depolarizing_error)
    except ImportError:
        return [{"engine": "qiskit-aer", "backend": "aer-simulator",
                 "status": "skipped", "reason": "qiskit-aer not installed",
                 "config": {"noise": None}}]
    # Load via our normalised OpenQASM 2 export: avoids the optional
    # qiskit_qasm3_import dependency and feeds Aer the canonical circuit.
    try:
        qc = QuantumCircuit.from_qasm_str(qasm_tools.to_openqasm2(c))
    except Exception as exc:
        return [{"engine": f"qiskit-aer {qiskit.__version__}",
                 "backend": "aer-simulator", "status": "error",
                 "reason": f"{type(exc).__name__}: {exc}",
                 "config": {"noise": None}}]
    if not any(inst.operation.name == "measure" for inst in qc.data):
        qc.measure_all()

    def ideal():
        counts = AerSimulator(seed_simulator=seed).run(
            qc, shots=shots).result().get_counts()
        return {"engine": f"qiskit-aer {qiskit.__version__}",
                "backend": "aer-simulator", "status": "ok",
                "shots": shots, "seed": seed,
                "counts": dict(sorted(counts.items())),
                "config": {"noise": None}}

    noise_model = NoiseModel()
    noise_model.add_all_qubit_quantum_error(
        depolarizing_error(noise_p1, 1),
        ["h", "x", "y", "z", "s", "sdg", "t", "tdg", "rx", "ry", "rz", "p", "u", "sx"])
    noise_model.add_all_qubit_quantum_error(
        depolarizing_error(noise_p2, 2), ["cx", "cz", "swap", "ecr"])
    noise_model.add_all_qubit_readout_error(
        ReadoutError([[1 - readout, readout], [readout, 1 - readout]]))

    def noisy():
        counts = AerSimulator(noise_model=noise_model,
                              seed_simulator=seed).run(
            qc, shots=shots).result().get_counts()
        return {"engine": f"qiskit-aer {qiskit.__version__}",
                "backend": "aer-simulator-noise", "status": "ok",
                "shots": shots, "seed": seed,
                "counts": dict(sorted(counts.items())),
                "config": {"noise": {"model": "depolarizing",
                                     "p1": noise_p1, "p2": noise_p2,
                                     "readout": readout}}}
    runs = []
    for fn in (ideal, noisy):
        try:
            result, ms = _timed(fn)
            result["runtime_ms"] = ms
        except Exception as exc:
            result = {"engine": f"qiskit-aer {qiskit.__version__}",
                      "backend": "aer-simulator", "status": "error",
                      "reason": f"{type(exc).__name__}: {exc}",
                      "config": {"noise": None}}
        runs.append(result)
    return runs


def run_stim(c: Circuit, shots: int, seed: int,
             noise_p: float = 0.001) -> list[dict]:
    try:
        import stim
    except ImportError:
        return [{"engine": "stim", "backend": "stabilizer",
                 "status": "skipped", "reason": "stim not installed",
                 "config": {"noise": None}}]
    non_clifford = sorted({g.name for g in c.gates} - CLIFFORD)
    if non_clifford:
        return [{"engine": f"stim {stim.__version__}",
                 "backend": "stabilizer", "status": "skipped",
                 "reason": f"non-Clifford gates: {non_clifford}",
                 "config": {"noise": None}}]

    def build(noisy: bool):
        circuit = stim.Circuit()
        measured = []
        for g in c.gates:
            if g.name == "barrier":
                continue
            if g.name == "measure":
                circuit.append("M", g.qubits)
                measured.append(g.clbits[0] if g.clbits else len(measured))
                continue
            circuit.append(STIM_GATES[g.name], g.qubits)
            if noisy:
                for q in g.qubits:
                    circuit.append("DEPOLARIZE1", [q], noise_p)
        if not measured:
            circuit.append("M", list(range(c.num_qubits)))
            measured = list(range(c.num_qubits))
        return circuit, measured

    runs = []
    for noisy in (False, True):
        def sample(noisy=noisy):
            circuit, measured = build(noisy)
            sampler = circuit.compile_sampler(seed=seed)
            rows = sampler.sample(shots=shots)
            counts: dict[str, int] = {}
            width = max(measured) + 1 if measured else c.num_qubits
            # rows columns follow measurement order; map back to clbit
            # positions so bitstrings match the other engines.
            order = sorted(range(len(measured)), key=lambda i: measured[i])
            for row in rows:
                bits = ["0"] * width
                for col, clbit in enumerate(measured):
                    bits[width - 1 - clbit] = "1" if row[col] else "0"
                key = "".join(bits)
                counts[key] = counts.get(key, 0) + 1
            return {"engine": f"stim {stim.__version__}",
                    "backend": "stabilizer-noise" if noisy else "stabilizer",
                    "status": "ok", "shots": shots, "seed": seed,
                    "counts": dict(sorted(counts.items())),
                    "config": {"noise": ({"model": "depolarizing1",
                                          "p": noise_p} if noisy else None)}}
        result, ms = _timed(sample)
        result["runtime_ms"] = ms
        runs.append(result)
    return runs


def run_cuquantum(c: Circuit, shots: int, seed: int) -> dict:
    try:
        import cuquantum  # noqa: F401
    except ImportError:
        return {"engine": "cuquantum", "backend": "gpu-statevector",
                "status": "skipped",
                "reason": "cuquantum not installed / no NVIDIA GPU here",
                "config": {"noise": None}}
    return {"engine": "cuquantum", "backend": "gpu-statevector",
            "status": "skipped",
            "reason": "cuquantum present but runner not wired in prototype",
            "config": {"noise": None}}


def run_real_device(c: Circuit, shots: int, seed: int) -> dict:
    if not (os.environ.get("IBM_QUANTUM_TOKEN")
            or os.environ.get("AWS_BRAKET_DEVICE_ARN")):
        return {"engine": "real-device", "backend": None,
                "status": "skipped",
                "reason": "no device credentials configured "
                          "(IBM_QUANTUM_TOKEN / AWS_BRAKET_DEVICE_ARN)",
                "config": {"noise": "device-native"}}
    return {"engine": "real-device", "backend": None, "status": "skipped",
            "reason": "credentials present but submission/polling runner "
                      "not wired in prototype",
            "config": {"noise": "device-native"}}


def run_all_engines(qasm_text: str, c: Circuit, shots: int = 1024,
                    seed: int = 42) -> list[dict]:
    runs = [run_builtin(c, shots, seed)]
    runs += run_aer(qasm_text, c, shots, seed)
    runs += run_stim(c, shots, seed)
    runs.append(run_cuquantum(c, shots, seed))
    runs.append(run_real_device(c, shots, seed))
    return runs
