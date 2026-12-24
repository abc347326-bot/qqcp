#!/usr/bin/env python3
"""Import QASMBench small circuits (non-transpiled only).

Dry-run by default.
  git clone --depth 1 https://github.com/pnnl/QASMBench
  python tools/import_qasmbench.py QASMBench
  PLATFORM_API_TOKEN=... python tools/import_qasmbench.py QASMBench --upload
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("PLATFORM_API_URL", "https://quantum-circuits.pages.dev")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("--upload", action="store_true")
    args = ap.parse_args()
    from worker.pipeline import build_record, upload

    root = Path(args.root)
    files = sorted((root / "small").rglob("*.qasm")) if (root / "small").exists() \
        else sorted(root.rglob("*.qasm"))
    files = [f for f in files if "transpiled" not in f.name]
    print(f"{len(files)} small circuits")
    seen = set()
    ok = dup = fail = 0
    for i, f in enumerate(files):
        name = f.stem
        try:
            paper = {"arxiv_id": f"0002.{i:05d}",
                     "title": f"{name} (QASMBench)",
                     "authors": ["QASMBench"], "published": "2026-12-24",
                     "categories": ["quant-ph"]}
            repo = {"repo_url": "https://github.com/pnnl/QASMBench",
                    "commit_sha": "qasmbench", "license_file": "LICENSE",
                    "license_spdx_github": "BSD-2-Clause"}
            text = f.read_text(errors="ignore")
            if "OPENQASM 2" in text:  # convert via Qiskit
                from qiskit import QuantumCircuit, qasm3
                text = qasm3.dumps(QuantumCircuit.from_qasm_str(text))
            record = build_record(paper, repo,
                                  {"path": f"qasmbench/{name}.qasm",
                                   "text": text})
            h = record["content_hash"]
            if h in seen:
                dup += 1
                print(f"{name}: duplicate")
                continue
            seen.add(h)
            if args.upload:
                import urllib.error
                try:
                    print(name, upload(record).get("id"))
                except urllib.error.HTTPError as e:
                    print(name, "HTTP", e.code, e.read().decode()[:300])
                    fail += 1
                    continue
            else:
                m = record["metrics"]
                print(f"{name}: ok qubits={m['num_qubits']} "
                      f"depth={m['depth']} gates={m['gate_count']}")
            ok += 1
        except Exception as exc:  # noqa: BLE001
            fail += 1
            print(f"{name}: FAIL {type(exc).__name__}: {exc}")
    print(f"ok={ok} duplicate={dup} fail={fail} total={len(files)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
