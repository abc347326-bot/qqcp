"""Runs INSIDE the sandbox: execute one untrusted candidate file and
emit recovered circuits as JSON on stdout.

Hooking strategy (monkeypatch before exec):
  * qiskit.QuantumCircuit.__init__ wrapped to register every instance
  * cirq.Circuit.__init__ wrapped likewise
  * pennylane.QNode.__init__ wrapped; tapes recovered via construct()
After exec, registered objects (plus any circuit objects found in the
module globals) are serialised to OpenQASM.  Duplicates and empty
circuits are dropped; the largest circuits are kept.

This process must be launched by worker/sandbox.py, which provides the
actual isolation (network namespace / container, rlimits, cleared
environment, timeout).  The socket block below is defence in depth,
not the isolation boundary.
"""
from __future__ import annotations

import ast
import inspect
import json
import socket
import sys
import traceback

# Defence in depth: even if the network namespace failed, no sockets.
def _blocked(*args, **kwargs):
    raise OSError("network access is disabled in the sandbox")
socket.socket.connect = _blocked
socket.create_connection = _blocked
socket.getaddrinfo = _blocked

REGISTERED: list[tuple[str, object]] = []


def _hook(module_name: str, class_name: str, framework: str):
    try:
        module = __import__(module_name, fromlist=[class_name])
        cls = getattr(module, class_name)
    except Exception:
        return
    original = cls.__init__

    def wrapped(self, *args, **kwargs):
        original(self, *args, **kwargs)
        REGISTERED.append((framework, self))

    cls.__init__ = wrapped


def _serialise(framework: str, obj) -> str | None:
    try:
        if framework == "qiskit":
            if obj.num_qubits == 0 or len(obj.data) == 0:
                return None
            from qiskit import qasm3
            return qasm3.dumps(obj)
        if framework == "cirq":
            if len(obj) == 0:
                return None
            return obj.to_qasm()
        if framework == "pennylane":
            import inspect

            import pennylane as qml
            # Dummy angle 0.5 for each positional parameter: structure
            # recovery, the exact optimised values are the paper's.
            params = [p for p in inspect.signature(obj.func).parameters.values()
                      if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
                      and p.default is p.empty]
            return qml.to_openqasm(obj)(*([0.5] * len(params)))
    except Exception:
        return None
    return None


def _dummy_arg(name: str, annotation: str = ""):
    """Plausible dummy value for a circuit-builder parameter."""
    n = name.lower()
    if any(k in n for k in ("num_qubits", "n_qubits", "qubits", "wires",
                            "n_q", "size", "width")):
        return 4
    if n in ("n", "num", "count"):
        return 4
    if any(k in n for k in ("depth", "layers", "layer", "reps", "p")):
        return 2
    if any(k in n for k in ("theta", "param", "angle", "phi", "gamma",
                            "beta", "weights", "coeff")):
        return [0.5] * 16
    if "shot" in n:
        return 1024
    if "seed" in n:
        return 42
    if annotation in ("int",):
        return 4
    if annotation in ("float",):
        return 0.5
    if annotation in ("list", "tuple", "ndarray", "array"):
        return [0.5] * 16
    return 4


def _call_with_dummies(fn):
    sig = inspect.signature(fn)
    args, kwargs = [], {}
    for param in sig.parameters.values():
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        if param.default is not param.empty:
            continue  # author's own default is the best dummy
        ann = ""
        if param.annotation is not param.empty:
            ann = getattr(param.annotation, "__name__",
                          str(param.annotation)).lower()
        value = _dummy_arg(param.name, ann)
        if param.kind == param.KEYWORD_ONLY:
            kwargs[param.name] = value
        else:
            args.append(value)
    return fn(*args, **kwargs)


def _function_fallback(code: str, path: str, globals_dict: dict) -> list[str]:
    """Top-level exec failed (or built nothing): call builder functions.

    If the failure happened before the defs executed, re-exec only the
    imports and function/class definitions from the AST, skipping the
    top-level script body that crashed (missing data files, CLI args,
    training loops...).  Then call each function whose name or body
    suggests circuit construction, with dummy arguments.  Returned
    circuit objects and anything the hooks register during the call
    are captured by the caller.
    """
    tried = []
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return tried
    fn_nodes = [n for n in tree.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    if not fn_nodes:
        return tried
    missing = [n.name for n in fn_nodes
               if not callable(globals_dict.get(n.name))]
    if missing:
        keep = [n for n in tree.body
                if isinstance(n, (ast.Import, ast.ImportFrom,
                                  ast.FunctionDef, ast.AsyncFunctionDef,
                                  ast.ClassDef))]
        module = ast.Module(body=keep, type_ignores=[])
        try:
            exec(compile(module, path, "exec"), globals_dict)
        except BaseException:
            pass
    for node in fn_nodes:
        fn = globals_dict.get(node.name)
        if not callable(fn):
            continue
        body_src = ast.get_source_segment(code, node) or ""
        looks_like_builder = (
            any(k in node.name.lower() for k in
                ("circuit", "ansatz", "build", "make", "create", "qaoa",
                 "vqe", "unitary", "layer"))
            or any(k in body_src for k in
                   ("QuantumCircuit", "cirq.Circuit", "QNode", "qml.")))
        if not looks_like_builder:
            continue
        tried.append(node.name)
        try:
            returned = _call_with_dummies(fn)
        except BaseException:
            continue
        # Returned circuit objects may not pass through hooked ctors
        # (e.g. built via from_qasm or copy); register them directly.
        for value in (returned if isinstance(returned, (list, tuple))
                      else [returned]):
            mod = type(value).__module__
            if mod.startswith("qiskit") and type(value).__name__ == "QuantumCircuit":
                REGISTERED.append(("qiskit", value))
            elif mod.startswith("cirq") and type(value).__name__ == "Circuit":
                REGISTERED.append(("cirq", value))
            elif mod.startswith("pennylane") and type(value).__name__ == "QNode":
                REGISTERED.append(("pennylane", value))
    return tried


def main() -> int:
    path = sys.argv[1]
    result_path = sys.argv[2] if len(sys.argv) > 2 else None
    code = open(path, encoding="utf-8", errors="replace").read()
    # Hook only frameworks the file mentions: importing all three costs
    # seconds and can eat the sandbox wall clock on cold starts.
    if "qiskit" in code:
        _hook("qiskit", "QuantumCircuit", "qiskit")
    if "cirq" in code:
        _hook("cirq", "Circuit", "cirq")
    if "pennylane" in code:
        _hook("pennylane", "QNode", "pennylane")
    globals_dict = {"__name__": "__main__", "__file__": path}
    error = None
    try:
        exec(compile(code, path, "exec"), globals_dict)
    except BaseException as exc:  # candidate code may raise/exit; report it
        error = f"{type(exc).__name__}: {exc}"
    # Also scan globals for circuit objects built without the hooked
    # constructors (e.g. returned by helper functions / from_qasm).
    seen_ids = {id(obj) for _, obj in REGISTERED}
    for value in list(globals_dict.values()):
        framework = None
        mod = type(value).__module__
        if mod.startswith("qiskit") and type(value).__name__ == "QuantumCircuit":
            framework = "qiskit"
        elif mod.startswith("cirq") and type(value).__name__ == "Circuit":
            framework = "cirq"
        if framework and id(value) not in seen_ids:
            REGISTERED.append((framework, value))
            seen_ids.add(id(value))
    # Fallback: script crashed or built nothing at top level -> try
    # calling its builder functions with dummy arguments.
    fallback_tried = []
    has_circuit = any(_serialise(fw, obj) for fw, obj in REGISTERED)
    if error or not has_circuit:
        fallback_tried = _function_fallback(code, path, globals_dict)
    circuits, seen_qasm = [], set()
    for framework, obj in REGISTERED:
        qasm = _serialise(framework, obj)
        if qasm and qasm not in seen_qasm:
            seen_qasm.add(qasm)
            circuits.append({"framework": framework, "qasm": qasm})
    # Prefer the most complete circuits if a file builds many.
    circuits.sort(key=lambda c: -len(c["qasm"]))
    payload = json.dumps({"status": "ok" if circuits else "no-circuit",
                          "error": error,
                          "fallback_functions_tried": fallback_tried,
                          "circuits": circuits[:5]})
    if result_path:
        # Result travels via file, not stdout: candidate prints (or a
        # forged JSON line) cannot impersonate the runner result.
        with open(result_path, "w") as fh:
            fh.write(payload)
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except BaseException:
        traceback.print_exc()
        print(json.dumps({"status": "runner-error", "circuits": []}))
        code = 1
    raise SystemExit(code)
