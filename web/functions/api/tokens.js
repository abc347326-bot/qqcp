// POST /api/tokens -- issue a personal qcp token (master token only).
// The token is returned once; only its SHA-256 hash is stored.
import { hasRole, supabase } from "../_lib.js";

export async function onRequestPost({ request, env }) {
  if (!(await hasRole(env, request, "admin"))) {
    return Response.json({ error: "admin role required" }, { status: 403 });
  }
  const payload = await request.json().catch(() => null);
  if (!payload?.user_label) {
    return Response.json({ error: "user_label required" }, { status: 400 });
  }
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  const token = "qcp_" + btoa(String.fromCharCode(...bytes))
    .replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
  const digest = await crypto.subtle.digest("SHA-256",
    new TextEncoder().encode(token));
  const hash = [...new Uint8Array(digest)]
    .map(b => b.toString(16).padStart(2, "0")).join("");
  const role = payload.role ?? "user";
  if (!["admin", "worker", "user"].includes(role)) {
    return Response.json({ error: "role admin|worker|user" }, { status: 400 });
  }
  await supabase(env, "POST", "api_tokens",
    { token_hash: hash, user_label: payload.user_label, role },
    "return=minimal");
  return Response.json({ user_label: payload.user_label, role, token,
                         note: "shown once; store it safely" },
                       { status: 201 });
}
