// Cloudflare Pages Function: GET /api/circuits?q=...
// Reads the circuit_entries view (sources joined with paper, body and
// latest benchmark) through PostgREST with the anon key + RLS public-read
// policies; the service role key is only used by /api/ingest.
export async function onRequestGet({ request, env }) {
  const search = new URL(request.url).searchParams;
  const q = search.get("q") ?? "";
  const params = new URLSearchParams({
    select: "id,arxiv_id,title,repo_url,commit_sha,path,license_file," +
            "license_spdx,commercial_use,content_hash,structure_hash," +
            "num_qubits,num_clbits,depth,gate_count," +
            "two_qubit_gates,svg_key,qasm_key,qasm2_key,og_key,latest_engine,latest_status",
    order: ({depth_asc:"depth.asc",depth_desc:"depth.desc",
      gates_asc:"gate_count.asc",gates_desc:"gate_count.desc",
      qubits_asc:"num_qubits.asc",qubits_desc:"num_qubits.desc"})[search.get("sort")]
      ?? "discovered_at.desc", limit: "100",
  });
  if (q) params.set("or", `(title.ilike.*${q}*,path.ilike.*${q}*)`);
  if (["1", "yes", "true"].includes(search.get("commercial") ?? "")) {
    params.set("commercial_use", "eq.yes");
  }
  if (search.get("license")) params.set("license_spdx", `eq.${search.get("license")}`);
  const num = (name) => {
    const v = parseInt(search.get(name) ?? "", 10);
    return Number.isFinite(v) ? v : null;
  };
  if (num("qubits_min") !== null) params.set("num_qubits", `gte.${num("qubits_min")}`);
  if (num("qubits_max") !== null) params.append("num_qubits", `lte.${num("qubits_max")}`);
  if (num("depth_max") !== null) params.set("depth", `lte.${num("depth_max")}`);
  if (num("gates_min") !== null) params.set("gate_count", `gte.${num("gates_min")}`);
  const algo = (search.get("algo") ?? "").replace(/[^A-Za-z0-9_-]/g, "");
  if (algo) params.append("or", `(title.ilike.*${algo}*,path.ilike.*${algo}*)`);
  if (search.get("structure_hash")) {
    params.set("structure_hash", `eq.${search.get("structure_hash")}`);
  }
  const resp = await fetch(`${env.SUPABASE_URL}/rest/v1/circuit_entries?${params}`, {
    headers: { apikey: env.SUPABASE_ANON_KEY,
               Authorization: `Bearer ${env.SUPABASE_ANON_KEY}` },
  });
  return new Response(await resp.text(), {
    status: resp.status,
    headers: { "Content-Type": "application/json",
               "Cache-Control": "public, max-age=300" },
  });
}
