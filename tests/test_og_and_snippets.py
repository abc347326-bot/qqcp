"""OGP image + framework snippet tests.

Run: python3 tests/test_og_and_snippets.py
Executing the snippets with the real frameworks is a separate manual
check (heavy installs); see README for the verified versions.
"""
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "worker"))
import og_image  # noqa: E402
import qasm_tools  # noqa: E402
import snippets  # noqa: E402
from svg_sanitize import sanitize_svg  # noqa: E402


def test_og_png_dimensions_and_magic():
    result = qasm_tools.analyse(
        (ROOT / "worker/samples/ghz4.qasm").read_text(), title="ghz4.qasm")
    clean, _ = sanitize_svg(result["svg"])
    png = og_image.make_og_png(
        clean, title="量子回路のベンチマークに関する長いタイトル" * 2,
        subtitle="4 qubits · depth 5 · 8 gates",
        footer="arXiv:2612.00002 · ghz4.qasm")
    assert png is not None, "Pillow required for this test"
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    width, height = struct.unpack(">II", png[16:24])  # IHDR
    assert (width, height) == (1200, 630)


def test_openqasm2_export():
    result = qasm_tools.analyse(
        (ROOT / "worker/samples/bell.qasm").read_text(), title="bell")
    qasm2 = result["openqasm2"]
    assert qasm2.startswith("OPENQASM 2.0;")
    assert "qreg q[2];" in qasm2 and "measure q[0] -> c[0];" in qasm2
    # Round-trips through our own parser with identical metrics.
    again = qasm_tools.analyse(qasm2, title="bell2")
    assert again["metrics"]["num_qubits"] == result["metrics"]["num_qubits"]
    assert again["metrics"]["depth"] == result["metrics"]["depth"]


def test_snippets_cover_frameworks_and_dialects():
    snips = snippets.framework_snippets("https://example.com/", "abc123", 4)
    assert set(snips) == {"qiskit", "cirq", "pennylane", "braket"}
    assert "qasm3.loads" in snips["qiskit"]["code"]
    assert "format=3" in snips["qiskit"]["code"]
    assert "circuit_from_qasm" in snips["cirq"]["code"]
    assert "format=2" in snips["cirq"]["code"]
    assert "qml.from_qasm" in snips["pennylane"]["code"]
    assert "wires=4" in snips["pennylane"]["code"]
    assert "Circuit.from_ir" in snips["braket"]["code"]
    assert "format=braket" in snips["braket"]["code"]
    assert "measurements=[]" in snips["pennylane"]["code"]
    for snip in snips.values():
        assert "abc123" in snip["code"] and snip["install"].startswith("pip install")
        compile(snip["code"], "<snippet>", "exec")  # syntactically valid Python


def test_braket_dialect():
    result = qasm_tools.analyse(
        (ROOT / "worker/samples/bell.qasm").read_text(), title="bell")
    braket = qasm_tools.to_braket_qasm(result["openqasm3"])
    assert "include" not in braket
    assert "cnot q[0], q[1];" in braket


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)


def test_braket_dialect():
    result = qasm_tools.analyse(
        (ROOT / "worker/samples/bell.qasm").read_text(), title="bell")
    braket = qasm_tools.to_braket_qasm(result["openqasm3"])
    assert "include" not in braket
    assert "cnot q[0], q[1];" in braket
