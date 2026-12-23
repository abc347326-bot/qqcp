// GET /api/circuits/<id>/sources -- every paper/repo using this body.
import { supabaseGet } from "../../../_lib.js";

const SELECT = "id,arxiv_id,title,repo_url,commit_sha,path,license_file," +
  "license_spdx,commercial_use,content_hash,structure_hash,num_qubits,depth";

export async function onRequestGet({ params, env }) {
  const entries = await supabaseGet(env,
    `circuit_entries?id=eq.${encodeURIComponent(params.id)}&select=content_hash`);
  if (!entries.length) return Response.json({ error: "not found" }, { status: 404 });
  const bodyHash = entries[0].content_hash;
  const sources = await supabaseGet(env,
    `circuit_entries?content_hash=eq.${bodyHash}&select=${SELECT}` +
    `&order=discovered_at.asc`);
  return Response.json(
    { circuit_id: params.id, body_hash: bodyHash,
      count: sources.length, sources },
    { headers: { "Cache-Control": "public, max-age=60" } });
}
