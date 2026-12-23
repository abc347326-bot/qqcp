// POST /api/circuits/<id>/signed-url -- issue an expiring signed
// download URL for dataset/weights (requires any valid token and
// the SIGNING_SECRET secret).
import { authorizedLabel, signUrl } from "../../../_lib.js";

export async function onRequestPost({ params, request, env }) {
  if ((await authorizedLabel(env, request)) === null) {
    return Response.json({ error: "bad token" }, { status: 401 });
  }
  if (!env.SIGNING_SECRET) {
    return Response.json({ error: "SIGNING_SECRET not set" },
                         { status: 503 });
  }
  const payload = await request.json().catch(() => ({}));
  const resource = payload.resource ?? "dataset";
  if (!["dataset", "weights"].includes(resource)) {
    return Response.json({ error: "resource dataset|weights" },
                         { status: 400 });
  }
  const ttl = Math.min(Number(payload.ttl_seconds ?? 900), 86400);
  const path = `/api/circuits/${params.id}/${resource}`;
  const { expires, sig } = await signUrl(env, path, ttl);
  const origin = new URL(request.url).origin;
  return Response.json({
    url: `${origin}${path}?expires=${expires}&sig=${sig}`, expires });
}
