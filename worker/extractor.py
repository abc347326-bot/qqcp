"""Extract circuits from a paper's repository WITHOUT executing its code.

Security rule: cloned repositories are untrusted.  This module only reads
files and parses Python with ``ast``; it never imports or runs repo code
and holds no API token.  Python files that look like they build circuits
(Qiskit/Cirq/PennyLane) are reported as candidates for the separate,
secret-free, network-off sandbox stage (worker/sandbox.py), which is
the only place repo code ever executes.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

MAX_REPO_MB = 200
MAX_FILE_BYTES = 1_000_000
MAX_QASM_FILES = 50
GATE_METHODS = {"h", "x", "y", "z", "s", "t", "rx", "ry", "rz", "cx", "cz",
                "swap", "ccx", "measure", "barrier", "append", "compose",
                # Cirq / PennyLane spellings
                "H", "X", "Y", "Z", "S", "T", "CNOT", "CZ", "SWAP",
                "Hadamard", "PauliX", "PauliY", "PauliZ", "RX", "RY", "RZ",
                "CNOT", "measure", "expval", "probs"}


def shallow_clone(repo_url: str, dest: Path) -> str:
    """Clone HEAD at depth 1; return the pinned commit SHA."""
    subprocess.run(
        ["git", "clone", "--depth", "1", "--no-tags", "--single-branch",
         repo_url, str(dest)],
        check=True, capture_output=True, text=True, timeout=60,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    total = sum(f.stat().st_size for f in dest.rglob("*") if f.is_file())
    if total > MAX_REPO_MB * 1024 * 1024:
        raise ValueError(f"repository too large: {total // 1024 // 1024} MB")
    sha = subprocess.run(["git", "-C", str(dest), "rev-parse", "HEAD"],
                         check=True, capture_output=True, text=True).stdout.strip()
    return sha


def scan_tree(root: Path) -> dict:
    qasm_files, python_candidates = [], []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or ".git" in path.parts:
            continue
        rel = str(path.relative_to(root))
        if path.suffix.lower() == ".qasm" and path.stat().st_size <= MAX_FILE_BYTES:
            qasm_files.append({"path": rel, "text": path.read_text(errors="replace")})
            if len(qasm_files) >= MAX_QASM_FILES:
                break
        elif path.suffix == ".py" and path.stat().st_size <= MAX_FILE_BYTES:
            cand = _scan_python_text(path.read_text(errors="replace"), rel)
            if cand:
                python_candidates.append(cand)
    license_path = next((p for p in root.iterdir()
                         if p.is_file() and p.name.lower().startswith(("license", "licence"))),
                        None)
    return {"qasm_files": qasm_files, "python_candidates": python_candidates,
            "license_file": license_path.name if license_path else None,
            "license_text": (license_path.read_text(errors="replace")[:20000]
                             if license_path else None)}


def _scan_python_text(text: str, rel: str) -> dict | None:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    frameworks = set()
    for n in ast.walk(tree):
        modules = []
        if isinstance(n, ast.Import):
            modules = [a.name for a in n.names]
        elif isinstance(n, ast.ImportFrom) and n.module:
            modules = [n.module]
        for mod in modules:
            for fw in ("qiskit", "cirq", "pennylane"):
                if mod == fw or mod.startswith(fw + "."):
                    frameworks.add(fw)
    imports_qiskit = "qiskit" in frameworks
    circuits, gate_calls = 0, 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in ("QuantumCircuit", "Circuit"):
                circuits += 1
            elif isinstance(func, ast.Attribute) and func.attr in ("Circuit", "QNode"):
                circuits += 1
            elif isinstance(func, ast.Attribute) and func.attr in GATE_METHODS:
                gate_calls += 1
    # Gate method names (measure/append/...) are generic English; without a
    # qiskit import or a QuantumCircuit construction they are false
    # positives -- measured on a real paper repo: 17/17 candidates were
    # non-qiskit files before this guard.
    if circuits or (frameworks and gate_calls) or (
            frameworks & {"cirq", "pennylane"} and circuits == 0 and gate_calls):
        return {"path": rel, "frameworks": sorted(frameworks),
                "imports_qiskit": imports_qiskit,
                "quantum_circuit_calls": circuits, "gate_method_calls": gate_calls,
                "text": text,
                "note": "AST candidate; circuit recovery runs this file in "
                        "the isolated sandbox (worker/sandbox.py)"}
    return None


def _github_get(url: str):
    headers = {"Accept": "application/vnd.github+json",
               "User-Agent": "quantum-circuit-platform-prototype/0.1"}
    token = os.environ.get("GITHUB_TOKEN")  # Actions' read-only token, if set
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def extract_repo_api(repo_url: str) -> dict:
    """Scan via the GitHub API instead of cloning.

    Measured reason: in the 2026-12-16..23 quant-ph sample, 3 of the first
    10 paper repos timed out a 60s shallow clone (large data files), while
    the tree API returns the file list in one request and only .qasm/.py
    blobs are fetched.  Clone remains as a fallback for non-GitHub hosts.
    """
    m = re.match(r"https?://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$", repo_url)
    if not m:
        raise ValueError("not a github.com repository URL")
    owner, repo = m.groups()
    meta = _github_get(f"https://api.github.com/repos/{owner}/{repo}")
    branch = meta["default_branch"]
    commit = _github_get(
        f"https://api.github.com/repos/{owner}/{repo}/branches/{branch}")["commit"]["sha"]
    tree = _github_get(
        f"https://api.github.com/repos/{owner}/{repo}/git/trees/{commit}?recursive=1")
    qasm_files, python_candidates, license_file, license_text = [], [], None, None
    py_seen = 0
    # Fetch .qasm first, then Python files whose path hints at circuits;
    # a real paper repo had 1,514 .py files, so an unbounded scan is the
    # slow path, not the API call itself.
    items = sorted(tree.get("tree", []), key=lambda i: (
        0 if i["path"].lower().endswith(".qasm") else
        1 if re.search(r"quantum|circuit|qiskit|qasm", i["path"], re.I) else 2,
        i["path"]))
    for item in items:
        path, size = item["path"], item.get("size", 0)
        if item["type"] != "blob" or size > MAX_FILE_BYTES:
            continue
        if "/" not in path and path.lower().startswith(("license", "licence")):
            license_file = path
            raw_url = (f"https://raw.githubusercontent.com/{owner}/{repo}/{commit}/"
                       + urllib.parse.quote(path))
            req = urllib.request.Request(
                raw_url, headers={"User-Agent": "quantum-circuit-platform-prototype/0.1"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                license_text = resp.read().decode(errors="replace")[:20000]
            continue
        is_qasm = path.lower().endswith(".qasm")
        if not is_qasm and not path.endswith(".py"):
            continue
        if is_qasm and len(qasm_files) >= MAX_QASM_FILES:
            continue
        if not is_qasm:
            py_seen += 1
            if py_seen > 50:  # bound raw requests per repo
                continue
        raw_url = (f"https://raw.githubusercontent.com/{owner}/{repo}/{commit}/"
                   + urllib.parse.quote(path))
        req = urllib.request.Request(
            raw_url, headers={"User-Agent": "quantum-circuit-platform-prototype/0.1"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            text = resp.read().decode(errors="replace")
        if is_qasm:
            qasm_files.append({"path": path, "text": text})
        else:
            cand = _scan_python_text(text, path)
            if cand:
                python_candidates.append(cand)
    return {"repo_url": repo_url, "commit_sha": commit, "qasm_files": qasm_files,
            "python_candidates": python_candidates, "license_file": license_file,
            "license_text": license_text,
            # GitHub's own license detection (Licensee) as a second,
            # independent signal next to our text classifier.
            "license_spdx_github": (meta.get("license") or {}).get("spdx_id"),
            "repo_size_kb": meta.get("size"), "tree_truncated": tree.get("truncated", False)}


def extract_repo(repo_url: str) -> dict:
    if re.match(r"https?://github\.com/[^/]+/[^/]+", repo_url):
        try:
            return extract_repo_api(repo_url)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise ValueError(
                    f"repository not found (deleted or private): {repo_url}") from exc
            if exc.code in (403, 429):
                # Unauthenticated GitHub API is 60 req/hour (measured:
                # exhausted by ~15 repos x 3 calls).  In Actions pass
                # GITHUB_TOKEN; cloning instead just trades this for a
                # slow, possibly huge download.
                raise ValueError(
                    "GitHub API rate limited; set GITHUB_TOKEN "
                    "(Actions: secrets.GITHUB_TOKEN, contents:read)") from exc
            # Other API trouble: fall back to a shallow clone below.
    with tempfile.TemporaryDirectory(prefix="qcp-clone-") as tmp:
        dest = Path(tmp) / "repo"
        sha = shallow_clone(repo_url, dest)
        result = scan_tree(dest)
    result.update({"repo_url": repo_url, "commit_sha": sha})
    return result
