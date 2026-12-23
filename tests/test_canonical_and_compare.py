"""Canonicalisation (dedup identity) + multi-engine comparison tests.

Run: python3 tests/test_canonical_and_compare.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "worker"))
import compare  # noqa: E402
import qasm_tools as qt  # noqa: E402

BELL_QASM2 = """OPENQASM 2.0; include "qelib1.inc"; qreg q[2]; creg c[2];
h q[0]; cx q[0],q[1]; measure q -> c;"""
BELL_QASM3_RENAMED = """// a comment
OPENQASM 3.0; include "stdgates.inc";
qubit[2] qubit; bit[2] meas;
h qubit[0]; barrier qubit; cnot qubit[0], qubit[1];
meas[0] = measure qubit[0]; meas[1] = measure qubit[1];"""


def test_register_names_comments_aliases_absorbed():
    a = qt.analyse(BELL_QASM2)
    b = qt.analyse(BELL_QASM3_RENAMED)
    assert a["content_hash"] == b["content_hash"]
    assert b["metrics"]["canonicalisation"]["aliases_folded"] == 1
    assert b["metrics"]["canonicalisation"]["barriers_removed"] == 1
    assert a["metrics"]["canonicalisation"]["hash_basis"] == "canonical-qasm3"


def test_commuting_order_absorbed_noncommuting_not():
    a = qt.analyse("OPENQASM 3.0; qubit[2] q; h q[0]; x q[1];")
    b = qt.analyse("OPENQASM 3.0; qubit[2] q; x q[1]; h q[0];")
    assert a["content_hash"] == b["content_hash"]  # disjoint qubits
    a = qt.analyse("OPENQASM 3.0; qubit[1] q; h q[0]; x q[0];")
    b = qt.analyse("OPENQASM 3.0; qubit[1] q; x q[0]; h q[0];")
    assert a["content_hash"] != b["content_hash"]  # h,x do not commute
    # Diagonal gates commute on the same qubit.
    a = qt.analyse("OPENQASM 3.0; qubit[1] q; z q[0]; rz(0.3) q[0];")
    b = qt.analyse("OPENQASM 3.0; qubit[1] q; rz(0.3) q[0]; z q[0];")
    assert a["content_hash"] == b["content_hash"]


def test_parameter_expressions_normalised():
    a = qt.analyse("OPENQASM 3.0; qubit[1] q; ry(pi/2) q[0];")
    b = qt.analyse("OPENQASM 3.0; qubit[1] q; ry(1.5707963268) q[0];")
    assert a["content_hash"] == b["content_hash"]
    c = qt.analyse("OPENQASM 3.0; qubit[1] q; ry(0.5) q[0];")
    assert a["content_hash"] != c["content_hash"]


def test_unsupported_falls_back_to_text_hash():
    text = ("OPENQASM 3.0; qubit[1] q; bit[1] c; h q[0]; "
            "c[0] = measure q[0]; if (c[0]) { x q[0]; }")
    r = qt.analyse(text)
    assert r["metrics"]["canonicalisation"]["hash_basis"] == "text-fallback"


def _run(engine, backend, result, config=None, shots=1024):
    return {"id": engine + str(backend), "engine": engine,
            "backend": backend, "shots": shots, "seed": 42,
            "status": result.get("status", "ok"),
            "config": config or {"noise": None}, "result": result}


def test_comparison_fidelity_and_skipped():
    runs = [
        _run("builtin-statevector", "statevector",
             {"status": "ok", "runtime_ms": 0.1,
              "probabilities": {"00": 0.5, "11": 0.5}}),
        _run("qiskit-aer 2.6.3", "aer-simulator",
             {"status": "ok", "runtime_ms": 3.5,
              "counts": {"00": 521, "11": 503}}),
        _run("qiskit-aer 2.6.3", "aer-simulator-noise",
             {"status": "ok", "runtime_ms": 6.7,
              "counts": {"00": 491, "01": 24, "10": 33, "11": 476}},
             config={"noise": {"model": "depolarizing", "p1": 0.001,
                               "p2": 0.01, "readout": 0.02}}),
        _run("stim 1.16.0", "stabilizer",
             {"status": "skipped", "reason": "non-Clifford gates: ['ry']"}),
        _run("cuquantum", "gpu-statevector",
             {"status": "skipped", "reason": "no NVIDIA GPU here"}),
    ]
    out = compare.compare_runs(runs)
    assert out["reference"]["engine"] == "builtin-statevector"
    by_backend = {r["backend"]: r for r in out["runs"]}
    assert by_backend["statevector"]["fidelity_vs_ideal"] == 1.0
    assert by_backend["statevector"]["is_reference"]
    ideal_aer = by_backend["aer-simulator"]["fidelity_vs_ideal"]
    noisy = by_backend["aer-simulator-noise"]
    assert 0.99 < ideal_aer <= 1.0
    assert noisy["fidelity_vs_ideal"] < ideal_aer
    assert noisy["tvd_vs_ideal"] > by_backend["aer-simulator"]["tvd_vs_ideal"]
    assert "depolarizing" in noisy["noise"]
    assert by_backend["stabilizer"]["status"] == "skipped"
    assert by_backend["stabilizer"]["fidelity_vs_ideal"] is None
    assert by_backend["gpu-statevector"]["reason"]


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
