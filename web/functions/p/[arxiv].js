// GET /p/<arxiv-id> -- paper share page; OGP image is its first circuit.
import { escapeHtml, sharePage, supabaseGet } from "../_lib.js";

export async function onRequestGet({ params, request, env }) {
  const arxivId = params.arxiv;
  const rows = await supabaseGet(env,
    `circuit_entries?arxiv_id=eq.${encodeURIComponent(arxivId)}` +
    `&select=id,title,path,num_qubits,depth,og_key&order=discovered_at.asc`);
  if (!rows.length) return Response.json({ error: "not found" }, { status: 404 });
  const origin = new URL(request.url).origin;
  const first = rows[0];
  const description = `${rows.length} circuit(s) extracted · arXiv:${arxivId}`;
  const items = rows.map(r =>
    `<li><a href="/c/${r.id}">${escapeHtml(r.path)}</a> ` +
    `(${r.num_qubits}q, depth ${r.depth})</li>`).join("");
  const bodyHtml =
    `<h1>${escapeHtml(first.title)}</h1><p>${escapeHtml(description)}</p>` +
    `<ul>${items}</ul>` +
    `<p><a href="https://arxiv.org/abs/${arxivId}">arXiv</a></p>`;
  return sharePage({
    title: first.title, description,
    ogImage: first.og_key ? `${origin}/og/${first.id}.png` : null,
    canonical: `${origin}/p/${arxivId}`, bodyHtml,
  });
}
