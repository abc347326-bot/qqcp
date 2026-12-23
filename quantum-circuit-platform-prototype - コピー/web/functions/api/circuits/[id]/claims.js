// GET/POST /api/circuits/<id>/claims -- author claim / correction (PR-like).
import { authorizedLabel, supabase, supabaseGet } from "../../../_lib.js";

export async function onRequestGet({ params, env }) {
  const claims = await supabaseGet(env,
    `claims?source_id=eq.${encodeURIComponent(params.id)}` +
    `&select=id,source_id,claimant,status,note,correction_qasm,created_at,decided_at&order=id.asc`);
  return Response.json({ circuit_id: params.id, claims });
}

export async function onRequestPost({ params, request, env }) {
  const label = await authorizedLabel(env, request);
  if (label === null) return Response.json({ error: "bad token" }, { status: 401 });
  const payload = await request.json().catch(() => ({}));
  const inserted = await supabase(env, "POST", "claims", {
    source_id: params.id, claimant: label, note: payload.note ?? null,
    correction_qasm: payload.correction_qasm ?? null,
  }, "return=representation");
  return Response.json({ claim_id: inserted[0]?.id, status: "pending",
                         claimant: label }, { status: 201 });
}
