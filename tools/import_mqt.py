#!/usr/bin/env python3
"""Import MQT Bench circuits (42 algorithms, one representative size each).

Dry-run by default: generates each circuit, builds the platform record
locally, and reports success/failure/duplicates without uploading.

  pip install mqt.bench
  python tools/import_mqt.py              # dry-run
  PLATFORM_API_TOKEN=... python tools/import_mqt.py --upload
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("PLATFORM_API_URL", "https://quantum-circuits.pages.dev")

SIZES = [4, 5, 6, 8, 10]  # try smallest first, cap at 10 qubits


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--upload", action="store_true")
    args = ap.parse_args()

    from mqt.bench import BenchmarkLevel, get_benchmark
    from mqt.bench.benchmarks import get_available_benchmark_names
    from qiskit import qasm3

    from worker.pipeline import build_record, upload

    names = get_available_benchmark_names()
    print(f"{len(names)} benchmarks")
    seen_hashes = set()
    ok = dup = fail = 0
    for i, name in enumerate(names):
        try:
            qc = None
            for size in SIZES:
                try:
                    cand = get_benchmark(name, BenchmarkLevel.ALG, size)
                except Exception:
                    continue
                if cand.num_qubits <= 10:
                    qc = cand
                    break
            if qc is None:
                raise ValueError("no size <= 10 qubits")
            qasm = qasm3.dumps(qc)
            paper = {"arxiv_id": f"0001.{i:05d}",
                     "title": f"{name} (MQT Bench)",
                     "authors": ["MQT Bench"],
                     "published": "2026-12-24", "categories": ["quant-ph"]}
            repo = {"repo_url": "https://github.com/munich-quantum-toolkit/bench",
                    "commit_sha": "mqt-bench", "license_file": "LICENSE",
                    "license_spdx_github": "MIT"}
            record = build_record(paper, repo,
                                  {"path": f"mqt/{name}.qasm", "text": qasm})
            h = record["content_hash"]
            if h in seen_hashes:
                dup += 1
                print(f"{name}: duplicate")
                continue
            seen_hashes.add(h)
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
    print(f"ok={ok} duplicate={dup} fail={fail} total={len(names)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
