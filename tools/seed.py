#!/usr/bin/env python3
"""Register seed sample circuits to the platform (needs worker token).

  PLATFORM_API_TOKEN=... python tools/seed.py
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("PLATFORM_API_URL", "https://quantum-circuits.pages.dev")
from worker.pipeline import build_record, upload  # noqa: E402

SEEDS = [
    ("bell.qasm", "Bell state (seed sample)"),
    ("ghz4.qasm", "GHZ state, 4 qubits (seed sample)"),
    ("variational.qasm", "Simple VQE ansatz (seed sample)"),
    ("qaoa.qasm", "QAOA, 3 qubits p=1 (seed sample)"),
    ("grover.qasm", "Grover search, 2 qubits (seed sample)"),
]
paper = {"arxiv_id": "0000.00000", "title": "Seed samples",
         "authors": ["Quantum Circuits"], "published": "2026-12-24",
         "categories": ["quant-ph"]}
repo = {"repo_url": "https://github.com/abc347326-bot/qqcp",
        "commit_sha": "seed", "license_file": "LICENSE",
        "license_spdx_github": "MIT"}
samples = Path(__file__).resolve().parent.parent / "worker" / "samples"
import urllib.error
for i, (name, title) in enumerate(SEEDS):
    record = build_record({**paper, "arxiv_id": f"0000.0001{i}",
                           "title": title}, repo,
                          {"path": f"samples/{name}",
                           "text": (samples / name).read_text()})
    try:
        print(name, upload(record))
    except urllib.error.HTTPError as e:
        print(name, "HTTP", e.code, e.read().decode()[:500])
