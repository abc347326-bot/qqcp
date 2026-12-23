"""Unitary equivalence, weights hosting logic, sandbox runtime tests.

Run: python3 tests/test_community.py
"""
import io
import os
import struct
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "worker"))
import qasm_tools as qt  # noqa: E402
import unitary  # noqa: E402
import weights  # noqa: E402


def test_unitary_equivalence_decomposition():
    bell = qt.parse_qasm("OPENQASM 3.0; qubit[2] q; h q[0]; cx q[0],q[1];")
    decomposed = qt.parse_qasm(
        "OPENQASM 3.0; qubit[2] q; h q[0]; h q[1]; cz q[0],q[1];"
        " h q[1]; h q[0]; h q[0];")  # cx via cz, h*h = I
    assert unitary.equivalent(bell, decomposed) is True
    other = qt.parse_qasm("OPENQASM 3.0; qubit[2] q; x q[0]; cx q[0],q[1];")
    assert unitary.equivalent(bell, other) is False


def test_unitary_global_phase_and_limits():
    rz = qt.parse_qasm("OPENQASM 3.0; qubit[1] q; rz(0.5) q[0];")
    p = qt.parse_qasm("OPENQASM 3.0; qubit[1] q; p(0.5) q[0];")
    assert unitary.equivalent(rz, p) is True  # differ by global phase
    big = qt.parse_qasm("OPENQASM 3.0; qubit[11] q; h q[0];")
    assert unitary.unitary_hash(big) is None  # above cap: no claim


def _make_npz() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        header = "{'descr': '<f8', 'fortran_order': False, 'shape': (3,), }"
        header = header.ljust(118) + "\n"
        npy = (b"\x93NUMPY\x01\x00" + struct.pack("<H", len(header))
               + header.encode("latin1")
               + struct.pack("<3d", 0.1, 0.2, 0.3))
        zf.writestr("theta.npy", npy)
    return buf.getvalue()


def test_weights_npz_inspect_and_load():
    data = _make_npz()
    meta = weights.inspect_weights(data, "trained.npz")
    assert meta["format"] == "npz"
    assert meta["arrays"][0] == {"name": "theta", "shape": (3,),
                                  "dtype": "<f8"}
    assert weights.load_weights(data, "trained.npz") == {
        "theta": [0.1, 0.2, 0.3]}
    meta = weights.inspect_weights(b'{"theta": [0.1]}', "w.json")
    assert meta["keys"] == ["theta"]


def test_weights_rejects_object_arrays():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        header = "{'descr': '|O', 'fortran_order': False, 'shape': (), }"
        header = header.ljust(118) + "\n"
        zf.writestr("evil.npy", b"\x93NUMPY\x01\x00"
                    + struct.pack("<H", len(header))
                    + header.encode("latin1") + b"pickle-bytes")
    try:
        weights.inspect_weights(buf.getvalue(), "evil.npz")
        raise AssertionError("object array must be rejected")
    except ValueError as exc:
        assert "pickle" in str(exc)


def test_sandbox_runtime_env_documented():
    src = (ROOT / "worker" / "sandbox.py").read_text()
    assert "SANDBOX_RUNTIME" in src and "runsc" in src
    assert "--runtime=" in src


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
