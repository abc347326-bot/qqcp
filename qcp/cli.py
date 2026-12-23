"""qcp CLI: local analysis + registration with a personal API token.

  pip install .            (or pip install ".[engines]" for Aer/Stim)
  export QCP_API_URL=https://your-platform.example
  export QCP_API_TOKEN=qcp_...        # personal token, issued by admin
  qcp analyse circuit.qasm
  qcp register circuit.qasm --arxiv-id 2612.12345 --title "..." \
      --parameters optimal.json --observable "ZZ:1.0,ZI:-0.5"
  qcp collect --max-results 20
  qcp sandbox-test candidate.py
  qcp hardware-submit <circuit-id> --provider ibm
  qcp hardware-poll --provider ibm
  qcp observable <circuit-id> --terms "ZZ:1.0" --name "Ising ZZ"

The token is read from the environment, never from a command-line
argument (shell history / process lists leak those).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from worker import (hardware_jobs, observables, pipeline,
                    qasm_tools, sandbox, weights)


def _api(method: str, path: str, payload: dict | None = None) -> dict:
    return hardware_jobs._api(method, path, payload)


def cmd_analyse(args) -> int:
    text = Path(args.file).read_text()
    parameters = None
    if args.parameters:
        parameters = json.loads(Path(args.parameters).read_text())
        parameters = parameters.get("values", parameters)
    result = qasm_tools.analyse(text, title=Path(args.file).name,
                                parameters=parameters)
    result.pop("svg", None)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_register(args) -> int:
    text = Path(args.file).read_text()
    parameters = None
    if args.parameters:
        raw = json.loads(Path(args.parameters).read_text())
        parameters = raw if "values" in raw else {"values": raw,
                                                  "source": args.parameters}
    specs = []
    for spec in args.observable or []:
        name, _, terms_text = spec.partition("=")
        if not terms_text:
            name, terms_text = None, spec
        specs.append({"name": name,
                      "terms": observables.parse_terms(terms_text)})
    paper = {"arxiv_id": args.arxiv_id, "title": args.title,
             "authors": [], "published": "", "categories": [],
             "abs_url": f"https://arxiv.org/abs/{args.arxiv_id}"}
    repo = {"repo_url": args.repo_url, "commit_sha": args.commit_sha,
            "license_file": None, "license_text": None}
    record = pipeline.build_record(
        paper, repo, {"path": Path(args.file).name, "text": text},
        parameters=parameters, observable_specs=specs or None)
    print(json.dumps(pipeline.upload(record), ensure_ascii=False, indent=2))
    return 0


def cmd_observable(args) -> int:
    detail = _api("GET", f"/api/circuits/{args.circuit_id}")
    circuit = qasm_tools.parse_qasm(detail["openqasm3"])
    param_values = None
    if detail.get("parameters"):
        param_values = detail["parameters"].get("values")
    terms = observables.parse_terms(args.terms)
    exact = observables.expectation_exact(circuit, terms,
                                          parameters=param_values)
    payload = {"id": observables.observable_hash(terms), "name": args.name,
               "terms": terms, "expectation_exact": exact}
    print(json.dumps(_api("POST",
                          f"/api/circuits/{args.circuit_id}/observables",
                          payload), ensure_ascii=False))
    print(f"expectation_exact = {exact}")
    return 0


def cmd_weights(args) -> int:
    import base64
    if args.action == "upload":
        data = Path(args.file).read_bytes()
        meta = weights.inspect_weights(data, Path(args.file).name)
        print(json.dumps(_api("POST", f"/api/circuits/{args.circuit_id}/weights",
                              {"filename": Path(args.file).name,
                               "data_base64": base64.b64encode(data).decode(),
                               "meta": meta}), ensure_ascii=False))
    else:
        resp = _api("GET", f"/api/circuits/{args.circuit_id}/weights")
        data = base64.b64decode(resp["data_base64"])
        filename = resp["weights"]["filename"]
        if args.out:
            Path(args.out).write_bytes(data)
            print(f"wrote {args.out} ({len(data)} bytes)")
        print(json.dumps(weights.load_weights(data, filename),
                         ensure_ascii=False, indent=2))
    return 0


def cmd_contribute(args) -> int:
    counts = json.loads(args.counts)
    print(json.dumps(_api("POST",
                          f"/api/circuits/{args.circuit_id}/benchmarks",
                          {"engine": args.engine, "backend": args.backend,
                           "counts": counts, "shots": args.shots,
                           "external_job_id": args.external_job_id,
                           "bit_order": args.bit_order}),
                     ensure_ascii=False))
    return 0


def cmd_claim(args) -> int:
    correction = (Path(args.correction).read_text()
                  if args.correction else None)
    print(json.dumps(_api("POST", f"/api/circuits/{args.circuit_id}/claims",
                          {"note": args.note,
                           "correction_qasm": correction}),
                     ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="qcp", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("analyse", help="analyse a QASM file locally")
    p.add_argument("file"); p.add_argument("--parameters")
    p.set_defaults(fn=cmd_analyse)

    p = sub.add_parser("register", help="register a QASM file via POST /api/ingest")
    p.add_argument("file")
    p.add_argument("--arxiv-id", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--repo-url"); p.add_argument("--commit-sha")
    p.add_argument("--parameters", help="optimal parameters JSON file")
    p.add_argument("--observable", action="append",
                   help='e.g. "Ising=ZZ:1.0,ZI:-0.5" (repeatable)')
    p.set_defaults(fn=cmd_register)

    p = sub.add_parser("collect", help="collect paper candidates")
    p.add_argument("--query", default='cat:quant-ph AND all:"quantum circuit"')
    p.add_argument("--max-results", type=int, default=20)
    p.set_defaults(fn=lambda a: pipeline.cmd_collect(a))

    p = sub.add_parser("sandbox-test", help="recover circuits from a Python file")
    p.add_argument("file")
    p.set_defaults(fn=lambda a: print(json.dumps(
        sandbox.run_candidate(Path(a.file).read_text(),
                              Path(a.file).name),
        ensure_ascii=False, indent=2)) or 0)

    p = sub.add_parser("hardware-submit")
    p.add_argument("circuit_id"); p.add_argument("--provider", default="mock")
    p.add_argument("--shots", type=int, default=1024)
    p.set_defaults(fn=lambda a: print(hardware_jobs.submit_job(
        a.circuit_id, a.provider, a.shots)) or 0)

    p = sub.add_parser("hardware-poll")
    p.add_argument("--provider", default="mock")
    p.set_defaults(fn=lambda a: [print(o) for o in
                                 hardware_jobs.poll_pending(a.provider)] and 0)

    p = sub.add_parser("observable", help="attach a Hamiltonian observable")
    p.add_argument("circuit_id")
    p.add_argument("--terms", required=True, help='e.g. "ZZ:1.0,ZI:-0.5"')
    p.add_argument("--name")
    p.set_defaults(fn=cmd_observable)

    p = sub.add_parser("submit", help="submit QASM for worker processing")
    p.add_argument("file"); p.add_argument("--arxiv-id", required=True)
    p.add_argument("--title", required=True); p.add_argument("--repo-url")
    p.set_defaults(fn=lambda a: print(json.dumps(_api(
        "POST", "/api/submissions",
        {"arxiv_id": a.arxiv_id, "title": a.title,
         "qasm": Path(a.file).read_text(), "repo_url": a.repo_url}),
        ensure_ascii=False)) or 0)

    p = sub.add_parser("weights", help="host/load trained weight files")
    p.add_argument("action", choices=["upload", "download"])
    p.add_argument("circuit_id"); p.add_argument("file", nargs="?")
    p.add_argument("--out")
    p.set_defaults(fn=cmd_weights)

    p = sub.add_parser("contribute", help="contribute a benchmark result")
    p.add_argument("circuit_id"); p.add_argument("--engine", required=True)
    p.add_argument("--backend"); p.add_argument("--counts", required=True,
                   help='JSON e.g. \'{"00": 512, "11": 512}\'')
    p.add_argument("--shots", type=int); p.add_argument("--external-job-id")
    p.add_argument("--bit-order", choices=["little", "big"],
                   help="counts key order: little = q0 first (Cirq/Braket), "
                        "big = highest qubit first (Qiskit)")
    p.set_defaults(fn=cmd_contribute)

    p = sub.add_parser("claim", help="claim a circuit / propose correction")
    p.add_argument("circuit_id"); p.add_argument("--note")
    p.add_argument("--correction", help="corrected QASM file")
    p.set_defaults(fn=cmd_claim)

    args = ap.parse_args(argv)
    if not (os.environ.get("QCP_API_TOKEN")
            or os.environ.get("PLATFORM_API_TOKEN")):
        print("note: QCP_API_TOKEN not set; using dev-token default",
              file=sys.stderr)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
