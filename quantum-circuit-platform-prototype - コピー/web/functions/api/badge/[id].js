// Cloudflare Pages Function: GET /api/badge/<id>.svg
// <id> is a circuit_sources id; qubit count and depth come from the
// circuit body via the circuit_entries view.  The badge content is
// immutable per id, so it is served with a long cache lifetime and
// Cloudflare's edge absorbs repeat requests.  Values are integers from
// the database, and the response carries a sandbox CSP as defence in
// depth (same policy as circuit SVGs).
export async function onRequestGet({ params, env }) {
  const id = String(params.id).replace(/\.svg$/, "");
  const resp = await fetch(
    `${env.SUPABASE_URL}/rest/v1/circuit_entries?id=eq.${encodeURIComponent(id)}&select=num_qubits,depth`,
    { headers: { apikey: env.SUPABASE_ANON_KEY,
                 Authorization: `Bearer ${env.SUPABASE_ANON_KEY}` } });
  const rows = await resp.json().catch(() => []);
  if (!rows.length) return Response.json({ error: "not found" }, { status: 404 });
  const left = "quantum circuit";
  const right = `${Number(rows[0].num_qubits)}q · depth ${Number(rows[0].depth)}`;
  const lw = 7 * left.length + 14, rw = 7 * right.length + 14;
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${lw + rw}" height="20" font-family="Verdana,sans-serif" font-size="11">` +
    `<rect width="${lw}" height="20" fill="#555"/><rect x="${lw}" width="${rw}" height="20" fill="#4c6ef5"/>` +
    `<text x="${lw / 2}" y="14" fill="#fff" text-anchor="middle">${left}</text>` +
    `<text x="${lw + rw / 2}" y="14" fill="#fff" text-anchor="middle">${right}</text></svg>`;
  return new Response(svg, {
    headers: { "Content-Type": "image/svg+xml",
               "Cache-Control": "public, max-age=86400, immutable",
               "Content-Security-Policy": "default-src 'none'; sandbox",
               "X-Content-Type-Options": "nosniff" },
  });
}
