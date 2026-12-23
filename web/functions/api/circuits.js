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
    order: "discovered_at.desc", limit: "100",
  });
  if (q) params.set("or", `(title.ilike.*${q}*,path.ilike.*${q}*)`);
  if (["1", "yes", "true"].includes(search.get("commercial") ?? "")) {
    params.set("commercial_use", "eq.yes");
  }
  if (search.get("license")) params.set("license_spdx", `eq.${search.get("license")}`);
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
