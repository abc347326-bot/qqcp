// POST /api/submissions/<id>/complete -- worker marks processed.
import { hasRole, supabase } from "../../../_lib.js";

export async function onRequestPost({ params, request, env }) {
  if (!(await hasRole(env, request, "worker"))) {
    return Response.json({ error: "worker role required" }, { status: 403 });
  }
  const payload = await request.json().catch(() => ({}));
  const status = payload.status ?? "done";
  if (!["done", "rejected"].includes(status)) {
    return Response.json({ error: "status done|rejected" }, { status: 400 });
  }
  const updated = await supabase(env, "PATCH",
    `submissions?id=eq.${encodeURIComponent(params.id)}&status=eq.pending`,
    { status, circuit_id: payload.circuit_id ?? null,
      note: payload.note ?? null,
      processed_at: new Date().toISOString() },
    "return=representation");
  if (!updated.length) {
    return Response.json({ error: "pending submission not found" },
                         { status: 404 });
  }
  return Response.json({ submission_id: Number(params.id), status });
}
