#!/usr/bin/env python3
"""Weekly pipeline: collect -> extract -> validate -> register.

Subcommands
  collect   arXiv search, print papers + GitHub-link hit rate (1 API call)
  validate  analyse one .qasm file, write result JSON + SVG
  extract   shallow-clone a repo, list .qasm files / Python candidates
  run       full path for one query: collect, extract, validate, POST
  demo      offline end-to-end on the bundled sample circuits + POST

The POST target is PLATFORM_API_URL (default http://127.0.0.1:8787) with
bearer token PLATFORM_API_TOKEN.  In GitHub Actions the token exists only
in the uploader job, never in the job that clones untrusted repositories;
this CLI keeps the same split by reading the token only at upload time.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
try:
    from . import (arxiv_client, engines, extractor, hardware_jobs,
                   license_classify, link_discovery, observables,
                   og_image, qasm_tools, sandbox, unitary)
except ImportError:  # direct script execution: python worker/pipeline.py
    import arxiv_client  # noqa: E402
    import engines  # noqa: E402
    import extractor  # noqa: E402
    import hardware_jobs  # noqa: E402
    import license_classify  # noqa: E402
    import link_discovery  # noqa: E402
    import observables  # noqa: E402
    import og_image  # noqa: E402
    import qasm_tools  # noqa: E402
    import sandbox  # noqa: E402
    import unitary  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent.parent))
try:
    from svg_sanitize import sanitize_svg  # noqa: E402
except ImportError:
    sys.path.insert(0, str(Path(__file__).parent.parent))
    from svg_sanitize import sanitize_svg  # noqa: E402

HERE = Path(__file__).parent


def upload(record: dict) -> dict:
    base = (os.environ.get("QCP_API_URL")
            or os.environ.get("PLATFORM_API_URL")
            or "http://127.0.0.1:8787")
    url = base.rstrip("/") + "/api/ingest"
    token = os.environ.get("QCP_API_TOKEN") or os.environ.get("PLATFORM_API_TOKEN", "dev-token")
    req = urllib.request.Request(
        url, data=json.dumps(record).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 "User-Agent": "quantum-circuits-worker/0.2.0",
                 "Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def build_record(paper: dict, repo: dict, qasm_file: dict,
                 parameters: dict | None = None,
                 observable_specs: list[dict] | None = None) -> dict:
    import base64
    # parameters: {"values": {name: float|list}, "source": str} optimal
    # parameters for a parameterized circuit, stored as parameters.json.
    param_values = (parameters or {}).get("values") if parameters else None
    analysis = qasm_tools.analyse(qasm_file["text"], title=qasm_file["path"],
                                  parameters=param_values)
    # Multi-engine benchmark: every engine that can run this circuit,
    # plus explicit skipped entries (Stim non-Clifford, cuQuantum
    # without GPU, real device without credentials).
    circuit = qasm_tools.parse_qasm(qasm_file["text"])
    if circuit.parameter_names and param_values:
        bound = qasm_tools.bind_parameters(circuit, param_values)
        analysis["simulations"] = engines.run_all_engines(
            qasm_tools.to_openqasm3(bound), bound)
    elif circuit.parameter_names:
        analysis["simulations"] = [analysis["simulation"]]
    else:
        analysis["simulations"] = engines.run_all_engines(
            qasm_file["text"], circuit)
    if observable_specs:
        obs_records = []
        for spec in observable_specs:
            terms = observables.canonical_terms(spec["terms"])
            obs_id = observables.observable_hash(terms)
            try:
                exact = observables.expectation_exact(
                    circuit, terms, parameters=param_values)
            except Exception:
                exact = None
            obs_records.append({"id": obs_id, "name": spec.get("name"),
                                "terms": terms,
                                "expectation_exact": exact})
            for sim in analysis["simulations"]:
                if sim.get("status") != "ok":
                    continue
                counts = sim.get("counts")
                if not counts and sim.get("probabilities"):
                    shots = sim.get("shots") or 1024
                    counts = {k: v * shots
                              for k, v in sim["probabilities"].items()}
                value = (observables.expectation_from_counts(counts, terms)
                         if counts else None)
                if value is None and sim.get("probabilities") is not None:
                    value = exact  # exact-distribution run
                if value is not None:
                    sim.setdefault("expectations", {})[obs_id] = value
        analysis["observables"] = obs_records
    if parameters is not None:
        analysis["parameters"] = parameters
        # Server-side energy verification for the leaderboard: the
        # claimed energy must match a simulator recomputation from
        # the registered observable + parameters (tolerance 1e-3), or
        # a measured expectation within shot noise (5/sqrt(shots)).
        # Unverifiable claims are recorded but excluded from ranking.
        claimed = parameters.get("energy")
        exacts = [o["expectation_exact"] for o in
                  analysis.get("observables", [])
                  if o.get("expectation_exact") is not None]
        verified_energy = exacts[0] if exacts else None
        analysis["energy_verified"] = bool(
            claimed is not None and verified_energy is not None
            and abs(claimed - verified_energy) <= 1e-3)
        analysis["verified_energy"] = verified_energy
    analysis["unitary_hash"] = unitary.unitary_hash(
        circuit, parameters=param_values)
    analysis["simulation"] = next(
        (r for r in analysis["simulations"] if r["status"] == "ok"),
        analysis["simulations"][0])
    # OGP card is rasterised from the sanitized SVG (the ingest API
    # sanitizes again before storage; the preview must match what is
    # actually served).  None when Pillow is unavailable.
    clean_svg, _ = sanitize_svg(analysis["svg"])
    m = analysis["metrics"]
    og_png = og_image.make_og_png(
        clean_svg,
        title=paper.get("title") or qasm_file["path"],
        subtitle=(f"{m['num_qubits']} qubits · depth {m['depth']} · "
                  f"{m['gate_count']} gates ({m['two_qubit_gates']} two-qubit)"),
        footer=f"arXiv:{paper.get('arxiv_id')} · {qasm_file['path']}")
    if og_png:
        analysis["og_png_base64"] = base64.b64encode(og_png).decode()
    return {
        "paper": {k: paper.get(k) for k in
                  ("arxiv_id", "title", "authors", "published", "categories", "abs_url")},
        "source": {"repo_url": repo.get("repo_url"), "commit_sha": repo.get("commit_sha"),
                   "path": qasm_file["path"], "license_file": repo.get("license_file"),
                   **license_classify.classify_license(
                       repo.get("license_text"),
                       repo.get("license_spdx_github"))},
        "qasm_original": qasm_file["text"],
        **analysis,
    }


def cmd_collect(args) -> int:
    papers = arxiv_client.search(args.query, args.max_results)
    with_repo = [p for p in papers if p["github_repos"]]
    print(f"papers: {len(papers)}  with GitHub URL in metadata: {len(with_repo)} "
          f"({len(with_repo) / max(len(papers), 1):.0%})")
    for p in papers:
        mark = p["github_repos"][0] if p["github_repos"] else "-"
        print(f"  {p['arxiv_id']}  {p['title'][:70]}  [{mark}]")
    if args.out:
        Path(args.out).write_text(json.dumps(papers, ensure_ascii=False, indent=2))
    return 0


def cmd_validate(args) -> int:
    text = Path(args.file).read_text()
    result = qasm_tools.analyse(text, title=Path(args.file).name, shots=args.shots)
    out = Path(args.out or (Path(args.file).stem + ".result.json"))
    svg_path = out.with_suffix(".svg")
    svg_path.write_text(result.pop("svg"))
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    m, s = result["metrics"], result["simulation"]
    print(f"qubits={m['num_qubits']} gates={m['gate_count']} depth={m['depth']} "
          f"2q={m['two_qubit_gates']} engine={s['engine']} status={s['status']}")
    print(f"counts/probabilities: {s.get('counts') or s.get('probabilities') or s.get('reason')}")
    print(f"wrote {out} and {svg_path}")
    return 0


def cmd_extract(args) -> int:
    result = extractor.extract_repo(args.repo)
    print(f"commit: {result['commit_sha']}  license file: {result['license_file']}")
    print(f"qasm files: {[f['path'] for f in result['qasm_files']]}")
    print(f"python candidates: {json.dumps(result['python_candidates'], ensure_ascii=False)}")
    return 0


def cmd_run(args) -> int:
    papers = arxiv_client.search(args.query, args.max_results)
    registered, records = 0, []
    for paper in papers:
        for repo_url in paper["github_repos"][:1]:
            try:
                repo = extractor.extract_repo(repo_url)
            except Exception as exc:
                print(f"skip {repo_url}: {exc}")
                continue
            for qasm_file in repo["qasm_files"]:
                try:
                    record = build_record(paper, repo, qasm_file)
                except Exception as exc:
                    print(f"skip {qasm_file['path']}: {exc}")
                    continue
                if args.records_out:
                    # CI split: this job holds no token; it only writes the
                    # records artifact for the separate uploader job.
                    records.append(record)
                else:
                    print("registered:", upload(record))
                registered += 1
    if args.records_out:
        Path(args.records_out).write_text(json.dumps(records, ensure_ascii=False))
        print(f"wrote {len(records)} record(s) to {args.records_out}")
    print(f"done: {registered} circuit(s) from {len(papers)} papers")
    return 0


def cmd_collect_candidates(args) -> int:
    """Job 1 (network, no platform token): arXiv + repo extraction only.

    Writes qasm files and AST python candidates to an artifact; repo
    code is NOT executed here.
    """
    papers = []
    if args.source in ("arxiv", "both"):
        papers += arxiv_client.search(args.query, args.max_results)
    if args.source in ("openalex", "both"):
        seen = {p["arxiv_id"] for p in papers}
        papers += [p for p in link_discovery.openalex_search(
            args.openalex_query, args.max_results)
            if p["arxiv_id"] not in seen]
    bundles = []
    for paper in papers:
        if not args.no_link_discovery:
            # HTML full text + OpenAlex recover code links that arXiv
            # metadata misses (measured: metadata 0/20 vs HTML 9/20
            # papers with a non-boilerplate GitHub link, 2026-12-23).
            paper = link_discovery.enrich_paper(
                paper, use_pdf=getattr(args, 'pdf_fallback', False))
        for repo_url in paper["github_repos"][:args.max_repos_per_paper]:
            try:
                repo = extractor.extract_repo(repo_url)
            except Exception as exc:
                print(f"skip {repo_url}: {exc}")
                continue
            bundles.append({"paper": paper, "repo": {
                k: repo.get(k) for k in
                ("repo_url", "commit_sha", "license_file", "license_text")},
                "qasm_files": repo["qasm_files"],
                "python_candidates": repo["python_candidates"]})
    Path(args.out).write_text(json.dumps(bundles, ensure_ascii=False))
    print(f"wrote {len(bundles)} bundle(s) to {args.out}")
    return 0


def cmd_sandbox_records(args) -> int:
    """Job 2 (no token; candidate code runs only inside the sandbox):
    turn bundles into registration records."""
    bundles = json.loads(Path(args.file).read_text())
    # Cap total sandbox executions: each candidate can burn the full
    # 30s wall timeout, so an unbounded bundle list ran 50+ minutes
    # in the first production weekly-collect (2026-12-24).
    budget = [getattr(args, "max_candidates", 20)]
    records = []
    for bundle in bundles:
        paper, repo = bundle["paper"], bundle["repo"]
        qasm_files = list(bundle["qasm_files"])
        for cand in bundle["python_candidates"]:
            if budget[0] <= 0:
                print(f"skip {cand['path']}: candidate budget exhausted")
                continue
            budget[0] -= 1
            result = sandbox.run_candidate(cand["text"], Path(cand["path"]).name)
            print(f"sandbox {cand['path']}: {result['status']} "
                  f"via {result['isolation']}, "
                  f"{len(result['circuits'])} circuit(s)")
            for i, circuit in enumerate(result["circuits"]):
                qasm_files.append({
                    "path": f"{cand['path']}#circuit{i}",
                    "text": circuit["qasm"]})
        for qasm_file in qasm_files:
            try:
                records.append(build_record(paper, repo, qasm_file))
            except Exception as exc:
                print(f"skip {qasm_file['path']}: {exc}")
    Path(args.out).write_text(json.dumps(records, ensure_ascii=False))
    print(f"wrote {len(records)} record(s) to {args.out}")
    return 0


def cmd_sandbox_test(args) -> int:
    text = Path(args.file).read_text()
    result = sandbox.run_candidate(text, Path(args.file).name)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_process_submissions(args) -> int:
    """Worker side of external manual submissions: analyse + ingest
    each pending submission, then mark it done/rejected."""
    pending = hardware_jobs._api("GET", "/api/submissions/pending")
    for sub in pending.get("submissions", []):
        try:
            paper = {"arxiv_id": sub["arxiv_id"], "title": sub["title"],
                     "authors": [], "published": "", "categories": [],
                     "abs_url": f"https://arxiv.org/abs/{sub['arxiv_id']}"}
            repo = {"repo_url": sub.get("repo_url"), "commit_sha": None,
                    "license_file": None, "license_text": None}
            record = build_record(paper, repo,
                                  {"path": "submitted.qasm",
                                   "text": sub["qasm"]})
            result = upload(record)
            print(hardware_jobs._api(
                "POST", f"/api/submissions/{sub['id']}/complete",
                {"status": "done", "circuit_id": result.get("id")}))
        except Exception as exc:
            print(hardware_jobs._api(
                "POST", f"/api/submissions/{sub['id']}/complete",
                {"status": "rejected", "note": f"{type(exc).__name__}: {exc}"}))
    return 0


def cmd_hardware_submit(args) -> int:
    print(hardware_jobs.submit_job(args.circuit_id, args.provider, args.shots))
    return 0


def cmd_check_auth(args) -> int:
    result = hardware_jobs.check_auth()
    if "jobs" in result:
        print(f"OK: token accepted (worker/admin), "
              f"{len(result['jobs'])} pending hardware job(s)")
        return 0
    print(f"NG: HTTP {result.get('http_status')} "
          f"{result.get('error', result)}")
    print("Check that PLATFORM_API_URL points at the Pages site and "
          "PLATFORM_API_TOKEN matches the Pages INGEST_TOKEN "
          "(worker/admin scope).")
    return 1


def cmd_hardware_poll(args) -> int:
    for outcome in hardware_jobs.poll_pending(args.provider):
        print(outcome)
    return 0


def cmd_upload_records(args) -> int:
    records = json.loads(Path(args.file).read_text())
    for record in records:
        print("registered:", upload(record))
    print(f"done: {len(records)} record(s) uploaded")
    return 0


def cmd_demo(args) -> int:
    paper = {"arxiv_id": "0000.00000", "title": "Bundled sample circuits (demo)",
             "authors": ["prototype"], "published": "2026-12-23",
             "categories": ["quant-ph"], "abs_url": "https://arxiv.org/abs/0000.00000"}
    repo = {"repo_url": "local:samples", "commit_sha": "demo", "license_file": None}
    for path in sorted((HERE / "samples").glob("*.qasm")):
        record = build_record(paper, repo, {"path": path.name, "text": path.read_text()})
        print(path.name, "->", upload(record))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("collect"); p.add_argument("--query", default='cat:quant-ph AND all:"quantum circuit"')
    p.add_argument("--max-results", type=int, default=50); p.add_argument("--out")
    p.set_defaults(fn=cmd_collect)
    p = sub.add_parser("validate"); p.add_argument("file")
    p.add_argument("--shots", type=int, default=1024); p.add_argument("--out")
    p.set_defaults(fn=cmd_validate)
    p = sub.add_parser("extract"); p.add_argument("repo"); p.set_defaults(fn=cmd_extract)
    p = sub.add_parser("run"); p.add_argument("--query", default='cat:quant-ph AND all:"quantum circuit"')
    p.add_argument("--max-results", type=int, default=50)
    p.add_argument("--records-out", help="write records JSON instead of uploading (CI job split)")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("upload-records"); p.add_argument("file")
    p.set_defaults(fn=cmd_upload_records)
    p = sub.add_parser("collect-candidates")
    p.add_argument("--query", default='cat:quant-ph AND all:"quantum circuit"')
    p.add_argument("--openalex-query", default="quantum circuit")
    p.add_argument("--source", choices=["arxiv", "openalex", "both"],
                   default="both")
    p.add_argument("--no-link-discovery", action="store_true",
                   help="skip arXiv HTML / OpenAlex code-link enrichment")
    p.add_argument("--pdf-fallback", action="store_true",
                   help="scan arXiv PDF when cheaper sources find nothing")
    p.add_argument("--max-repos-per-paper", type=int, default=3)
    p.add_argument("--max-results", type=int, default=50)
    p.add_argument("--out", required=True); p.set_defaults(fn=cmd_collect_candidates)
    p = sub.add_parser("sandbox-records"); p.add_argument("file")
    p.add_argument("--out", required=True)
    p.add_argument("--max-candidates", type=int, default=20)
    p.set_defaults(fn=cmd_sandbox_records)
    p = sub.add_parser("sandbox-test"); p.add_argument("file")
    p.set_defaults(fn=cmd_sandbox_test)
    p = sub.add_parser("hardware-submit"); p.add_argument("circuit_id")
    p.add_argument("--provider", default="mock")
    p.add_argument("--shots", type=int, default=1024)
    p.set_defaults(fn=cmd_hardware_submit)
    p = sub.add_parser("process-submissions")
    p.set_defaults(fn=cmd_process_submissions)
    p = sub.add_parser("hardware-poll")
    p.add_argument("--provider", default="mock")
    p.set_defaults(fn=cmd_hardware_poll)
    p = sub.add_parser("check-auth"); p.set_defaults(fn=cmd_check_auth)
    p = sub.add_parser("demo"); p.set_defaults(fn=cmd_demo)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
