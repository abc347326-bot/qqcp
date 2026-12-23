// POST /api/claims/<id>/decide -- admin verifies/rejects a claim.
import { hasRole, supabase } from "../../../_lib.js";

export async function onRequestPost({ params, request, env }) {
  if (!(await hasRole(env, request, "admin"))) {
    return Response.json({ error: "admin role required" }, { status: 403 });
  }
  const payload = await request.json().catch(() => null);
  if (!["verified", "rejected"].includes(payload?.status)) {
    return Response.json({ error: "status verified|rejected" }, { status: 400 });
  }
  const updated = await supabase(env, "PATCH",
    `claims?id=eq.${encodeURIComponent(params.id)}&status=eq.pending`,
    { status: payload.status, decided_at: new Date().toISOString() },
    "return=representation");
  if (!updated.length) {
    return Response.json({ error: "pending claim not found" }, { status: 404 });
  }
  return Response.json({ claim_id: Number(params.id), status: payload.status });
}
