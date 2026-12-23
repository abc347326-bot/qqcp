// GET /c/<circuit-id> -- share landing page with OGP/Twitter tags.
import { escapeHtml, sharePage, supabaseGet } from "../_lib.js";

export async function onRequestGet({ params, request, env }) {
  const rows = await supabaseGet(env,
    `circuit_entries?id=eq.${encodeURIComponent(params.id)}` +
    `&select=id,arxiv_id,title,path,num_qubits,depth,gate_count,svg_key,og_key`);
  if (!rows.length) return Response.json({ error: "not found" }, { status: 404 });
  const r = rows[0];
  const origin = new URL(request.url).origin;
  const description = `${r.num_qubits} qubits · depth ${r.depth} · ` +
    `${r.gate_count} gates · arXiv:${r.arxiv_id} · ${r.path}`;
  const bodyHtml =
    `<h1>${escapeHtml(r.title)}</h1><p>${escapeHtml(description)}</p>` +
    `<p><img src="/og/${r.id}.png" alt="circuit diagram" style="max-width:100%"></p>` +
    `<p><a href="/?circuit=${r.id}">回路の詳細・変換スニペットを開く</a> · ` +
    `<a href="https://arxiv.org/abs/${r.arxiv_id}">arXiv</a></p>`;
  return sharePage({
    title: r.title, description,
    ogImage: r.og_key ? `${origin}/og/${r.id}.png` : null,
    canonical: `${origin}/c/${r.id}`, bodyHtml,
  });
}
