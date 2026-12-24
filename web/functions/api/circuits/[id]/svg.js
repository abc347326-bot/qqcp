// GET /api/circuits/<id>/svg -- sanitized circuit diagram.
import { supabaseGet, getObject } from "../../../_lib.js";

export async function onRequestGet({ params, env }) {
  const rows = await supabaseGet(env,
    `circuit_entries?id=eq.${encodeURIComponent(params.id)}&select=svg_key`);
  if (!rows.length || !rows[0].svg_key) {
    return Response.json({ error: "not found" }, { status: 404 });
  }
  const object = await getObject(env, rows[0].svg_key);
  if (!object) return Response.json({ error: "object missing" }, { status: 404 });
  return new Response(object.body, {
    headers: { "Content-Type": "image/svg+xml",
               "Cache-Control": "public, max-age=86400, immutable",
               "Content-Security-Policy": "default-src 'none'; sandbox",
               "X-Content-Type-Options": "nosniff" },
  });
}
