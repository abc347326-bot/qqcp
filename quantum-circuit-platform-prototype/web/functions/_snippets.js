// GENERATED from snippets.json by tools/sync_snippets.py --
// do not edit by hand; edit snippets.json and re-run.
export const SNIPPET_TEMPLATES = {
  "qiskit": {
    "label": "Qiskit",
    "install": "pip install 'qiskit[qasm3-import]'",
    "code": "import urllib.request\nqasm = urllib.request.urlopen('{qasm3}').read().decode()\nfrom qiskit import qasm3\nqc = qasm3.loads(qasm)\nprint(qc.draw())\n",
    "notes": "OpenQASM 3.0 via qiskit.qasm3.loads (QuantumCircuit.from_qasm_str is QASM 2 only)."
  },
  "cirq": {
    "label": "Cirq",
    "install": "pip install cirq ply",
    "code": "import urllib.request\nqasm = urllib.request.urlopen('{qasm2}').read().decode()\nfrom cirq.contrib.qasm_import import circuit_from_qasm\ncircuit = circuit_from_qasm(qasm)\nprint(circuit)\n",
    "notes": "Cirq's importer supports an OpenQASM 2/3 subset (no classical control flow / custom gates)."
  },
  "pennylane": {
    "label": "PennyLane",
    "install": "pip install pennylane pennylane-qiskit",
    "code": "import urllib.request\nqasm = urllib.request.urlopen('{qasm2}').read().decode()\nimport pennylane as qml\nqfunc = qml.from_qasm(qasm, measurements=[])\ndev = qml.device('default.qubit', wires={wires})\nqnode = qml.QNode(lambda: (qfunc(wires=range({wires})), qml.probs(wires=range({wires})))[1], dev)\nprint(qnode())\n",
    "notes": "from_qasm is OpenQASM 2 via the pennylane-qiskit plugin. Newer PennyLane also has from_qasm3 with an explicit qubit mapping."
  },
  "braket": {
    "label": "Amazon Braket",
    "install": "pip install amazon-braket-sdk",
    "code": "import urllib.request\nqasm = urllib.request.urlopen('{braket}').read().decode()\nfrom braket.circuits import Circuit\ncircuit = Circuit.from_ir(qasm)\nprint(circuit)\n# to run on a device instead:\n# from braket.ir.openqasm import Program\n# task = device.run(Program(source=qasm), shots=1024)\n",
    "notes": "OpenQASM 3.0, Braket dialect (no stdgates include, cnot not cx). Circuit.from_ir builds a Braket Circuit; Program(source=...) submits the QASM as-is."
  }
};
