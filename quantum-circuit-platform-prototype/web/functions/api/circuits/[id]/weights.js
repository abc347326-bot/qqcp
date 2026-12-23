// GET/POST /api/circuits/<id>/weights -- trained weight files in R2.
// POST body: {filename, data_base64, meta} (meta from qcp validation).
import { authorizedLabel, downloadAllowed, supabase, supabaseGet } from "../../../_lib.js";

async function body(env, id) {
  const entries = await supabaseGet(env,
    `circuit_entries?id=eq.${encodeURIComponent(id)}&select=content_hash`);
  if (!entries.length) return null;
  const bodies = await supabaseGet(env,
    `circuit_bodies?content_hash=eq.${entries[0].content_hash}` +
    `&select=content_hash,weights_key,weights_meta`);
  return bodies[0] ?? null;
}

export async function onRequestGet({ params, env, request }) {
  if (!(await downloadAllowed(env, request))) {
    return Response.json({ error: "signed url or token required" },
                         { status: 403 });
  }
  const b = await body(env, params.id);
  if (!b?.weights_key) return Response.json({ error: "no weights hosted" },
                                            { status: 404 });
  const obj = await env.CIRCUITS.get(b.weights_key);
  if (!obj) return Response.json({ error: "weights object missing" },
                                 { status: 404 });
  const bytes = new Uint8Array(await obj.arrayBuffer());
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return Response.json({ circuit_id: params.id, weights: b.weights_meta,
                         data_base64: btoa(binary) });
}

export async function onRequestPost({ params, request, env }) {
  const label = await authorizedLabel(env, request);
  if (label === null) return Response.json({ error: "bad token" }, { status: 401 });
  const b = await body(env, params.id);
  if (!b) return Response.json({ error: "not found" }, { status: 404 });
  const payload = await request.json().catch(() => null);
  const format = payload?.filename?.toLowerCase().endsWith(".npz") ? "npz"
    : payload?.filename?.toLowerCase().endsWith(".json") ? "json" : null;
  if (!format || !payload?.data_base64) {
    return Response.json({ error: "filename (.json/.npz) and data_base64 required" },
                         { status: 400 });
  }
  const bytes = Uint8Array.from(atob(payload.data_base64), c => c.charCodeAt(0));
  if (bytes.length > 10_000_000) {
    return Response.json({ error: "weights file too large" }, { status: 400 });
  }
  const key = `${b.content_hash}.weights.${format}`;
  await env.CIRCUITS.put(key, bytes, {
    httpMetadata: { contentType: "application/octet-stream" } });
  const meta = { ...(payload.meta ?? {}), format, size: bytes.length,
                 filename: payload.filename, uploaded_by: label };
  await supabase(env, "PATCH",
    `circuit_bodies?content_hash=eq.${b.content_hash}`,
    { weights_key: key, weights_meta: meta }, "return=minimal");
  return Response.json({ circuit_id: params.id, weights: meta,
                         download_url: `/api/circuits/${params.id}/weights` },
                       { status: 201 });
}
