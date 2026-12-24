#!/usr/bin/env python3
"""CI badge tool: measure circuits in a repo, emit badge + README block.

Usage in a user's repository (GitHub Actions):
  python badge_ci.py --readme README.md
Scans **/*.qasm, analyses each (qubits/depth/gates), writes
quantum-circuits-badge.svg and updates the README section between
<!-- quantum-circuits:start --> and <!-- quantum-circuits:end -->
(inserting it at the end if absent). No network, no token needed.
With --register and QCP_API_TOKEN set, also registers circuits to
the platform and links badges to their pages.
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from worker.qasm_tools import analyse  # noqa: E402

START = "<!-- quantum-circuits:start -->"
END = "<!-- quantum-circuits:end -->"


def badge_svg(label: str, value: str) -> str:
    lw = 7 * len(label) + 14
    rw = 7 * len(value) + 14
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{lw + rw}" height="20" '
        f'font-family="Verdana,sans-serif" font-size="11">'
        f'<rect width="{lw}" height="20" fill="#555"/>'
        f'<rect x="{lw}" width="{rw}" height="20" fill="#4c6ef5"/>'
        f'<text x="{lw / 2}" y="14" fill="#fff" text-anchor="middle">{label}</text>'
        f'<text x="{lw + rw / 2}" y="14" fill="#fff" text-anchor="middle">{value}</text></svg>')


def scan(root: Path) -> list[dict]:
    rows = []
    for path in sorted(root.rglob("*.qasm")):
        if ".git" in path.parts:
            continue
        try:
            result = analyse(path.read_text())
        except Exception as exc:
            print(f"skip {path}: {exc}")
            continue
        m = result["metrics"]
        rows.append({"path": str(path.relative_to(root)),
                     "num_qubits": m["num_qubits"], "depth": m["depth"],
                     "gate_count": m["gate_count"],
                     "two_qubit_gates": m["two_qubit_gates"],
                     "content_hash": result["content_hash"]})
    return rows


def readme_block(rows: list[dict]) -> str:
    lines = [START, "", "## Quantum circuits", "",
             "![quantum circuits](quantum-circuits-badge.svg)", "",
             "| Circuit | Qubits | Depth | Gates | 2q gates |",
             "|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| `{r['path']}` | {r['num_qubits']} | {r['depth']} "
                     f"| {r['gate_count']} | {r['two_qubit_gates']} |")
    lines += ["", "Measured automatically by "
              "[Quantum Circuits](https://quantum-circuits.pages.dev).", "", END]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--readme", default="README.md")
    ap.add_argument("--badge", default="quantum-circuits-badge.svg")
    args = ap.parse_args()
    root = Path(args.root)
    rows = scan(root)
    if not rows:
        print("no .qasm circuits found")
        return 0
    total_q = max(r["num_qubits"] for r in rows)
    total_d = max(r["depth"] for r in rows)
    Path(args.badge).write_text(
        badge_svg("quantum circuits",
                  f"{len(rows)} circuits · max {total_q}q · depth {total_d}"))
    readme = Path(args.readme)
    text = readme.read_text() if readme.exists() else ""
    block = readme_block(rows)
    if START in text and END in text:
        text = text[:text.index(START)] + block + text[text.index(END) + len(END):]
    else:
        text = text.rstrip() + "\n\n" + block + "\n"
    readme.write_text(text)
    print(json.dumps(rows, indent=2))
    print(f"wrote {args.badge} and updated {args.readme} ({len(rows)} circuits)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
