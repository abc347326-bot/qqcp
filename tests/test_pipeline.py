"""Run: python3 -m pytest tests/ -q   (or plain python3 tests/test_pipeline.py)"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "worker"))
import extractor  # noqa: E402
import qasm_tools  # noqa: E402

SAMPLES = Path(__file__).parent.parent / "worker" / "samples"


def test_bell_metrics_and_probabilities():
    r = qasm_tools.analyse((SAMPLES / "bell.qasm").read_text(), "bell")
    m = r["metrics"]
    assert (m["num_qubits"], m["gate_count"], m["depth"], m["two_qubit_gates"]) == (2, 4, 3, 1)
    assert r["openqasm3"].startswith("OPENQASM 3.0;")
    assert "<svg" in r["svg"] and "q[1]" in r["svg"]
    sim = r["simulation"]
    if sim["engine"] == "builtin-statevector":
        assert sim["probabilities"] == {"00": 0.5, "11": 0.5}
    else:  # Aer sampled counts: only 00/11, roughly half each
        assert set(sim["counts"]) <= {"00", "11"}
        assert all(350 < v < 700 for v in sim["counts"].values())


def test_ghz4_openqasm3_input():
    r = qasm_tools.analyse((SAMPLES / "ghz4.qasm").read_text(), "ghz")
    assert r["metrics"]["num_qubits"] == 4
    assert r["metrics"]["source_qasm_version"] == "3.0"
    if r["simulation"]["engine"] == "builtin-statevector":
        assert r["simulation"]["probabilities"] == {"0000": 0.5, "1111": 0.5}


def test_variational_parameters():
    r = qasm_tools.analyse((SAMPLES / "variational.qasm").read_text(), "var")
    assert r["metrics"]["gate_counts"]["ry"] == 3
    assert r["simulation"]["status"] == "ok"


def test_unsupported_constructs_are_recorded_not_guessed():
    qasm = """OPENQASM 2.0; include "qelib1.inc"; qreg q[1]; creg c[1];
              gate mygate a { h a; } mygate q[0]; measure q[0] -> c[0];"""
    c = qasm_tools.parse_qasm(qasm)
    assert any("custom gate" in u for u in c.unsupported)


def test_ast_scan_never_executes(tmp_path=None):
    import tempfile
    root = Path(tempfile.mkdtemp())
    (root / "evil.py").write_text(
        "import os; os.system('touch PWNED')\n"
        "from qiskit import QuantumCircuit\n"
        "qc = QuantumCircuit(2); qc.h(0); qc.cx(0, 1)\n")
    (root / "c.qasm").write_text((SAMPLES / "bell.qasm").read_text())
    result = extractor.scan_tree(root)
    assert [f["path"] for f in result["qasm_files"]] == ["c.qasm"]
    cand = result["python_candidates"][0]
    assert cand["quantum_circuit_calls"] == 1 and cand["gate_method_calls"] == 2
    assert not (root / "PWNED").exists() and not Path("PWNED").exists()


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
