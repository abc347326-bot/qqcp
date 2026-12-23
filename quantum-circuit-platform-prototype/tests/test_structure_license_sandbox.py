"""structure_hash, license classification, sandbox isolation tests.

Run: python3 tests/test_structure_license_sandbox.py
Framework circuit recovery (Qiskit/Cirq/PennyLane hooks) needs those
packages in the sandbox interpreter; verified separately, see README.
The isolation tests here use plain Python candidates.
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "worker"))
import license_classify  # noqa: E402
import qasm_tools as qt  # noqa: E402
import sandbox  # noqa: E402

MIT = """MIT License

Copyright (c) 2026 Someone

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction"""
APACHE = """Apache License
                           Version 2.0, January 2004
                        http://www.apache.org/licenses/"""
GPL3 = """GNU GENERAL PUBLIC LICENSE
                       Version 3, 29 June 2007"""
BSD3 = """Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:
1. Redistributions of source code must retain the above copyright notice.
3. Neither the name of the copyright holder nor the names of its
contributors may be used to endorse or promote products."""


def test_structure_hash_groups_ansatz():
    a = qt.analyse("OPENQASM 3.0; qubit[2] q; ry(0.7) q[0]; ry(0.7) q[1];"
                   " cx q[0],q[1]; rz(0.3) q[0];")
    b = qt.analyse("OPENQASM 3.0; qubit[2] x; ry(1.9) x[0]; ry(1.9) x[1];"
                   " cnot x[0],x[1]; rz(-0.2) x[0];")
    assert a["structure_hash"] == b["structure_hash"]
    assert a["content_hash"] != b["content_hash"]
    assert "theta_0" in a["structure_qasm3"]
    # Untied angles are a different structure (tying is preserved).
    c = qt.analyse("OPENQASM 3.0; qubit[2] q; ry(0.7) q[0]; ry(0.9) q[1];"
                   " cx q[0],q[1]; rz(0.3) q[0];")
    assert a["structure_hash"] != c["structure_hash"]
    # Different gate sequence is a different structure.
    d = qt.analyse("OPENQASM 3.0; qubit[2] q; ry(0.7) q[0]; cx q[0],q[1];")
    assert a["structure_hash"] != d["structure_hash"]


def test_license_classification():
    assert license_classify.classify_license(MIT)["license_spdx"] == "MIT"
    assert license_classify.classify_license(MIT)["commercial_use"] == "yes"
    assert license_classify.classify_license(APACHE)["license_spdx"] == "Apache-2.0"
    assert license_classify.classify_license(GPL3)["commercial_use"] == "conditional"
    assert license_classify.classify_license(BSD3)["license_spdx"] == "BSD-3-Clause"
    none = license_classify.classify_license(None)
    assert none["license_spdx"] is None and none["commercial_use"] == "unknown"
    weird = license_classify.classify_license("All rights reserved. Ask nicely.")
    assert weird["commercial_use"] == "unknown"


def test_sandbox_blocks_network_and_env():
    os.environ["PLATFORM_API_TOKEN"] = "SECRET-SHOULD-NOT-LEAK"
    code = (
        "import os, urllib.request\n"
        "assert os.environ.get('PLATFORM_API_TOKEN') is None, 'env leaked'\n"
        "try:\n"
        "    urllib.request.urlopen('https://example.com', timeout=3)\n"
        "    raise SystemExit('network reachable')\n"
        "except SystemExit:\n"
        "    raise\n"
        "except Exception:\n"
        "    pass  # blocked as expected\n"
    )
    result = sandbox.run_candidate(code, timeout=15)
    assert result["status"] == "no-circuit", result
    assert result["error"] is None, result


def test_sandbox_cpu_limit():
    result = sandbox.run_candidate("while True:\n    pass\n",
                                   timeout=10, cpu_seconds=2)
    assert result["status"] in ("cpu-limit", "timeout"), result
    assert result["circuits"] == []


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
