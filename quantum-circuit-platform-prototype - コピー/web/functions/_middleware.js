// Per-IP token-bucket rate limiting for Pages Functions.
// Mirror of rate_limit.py policy.  NOTE: buckets live in isolate
// memory, so this is a second line of defence -- the first line is a
// Cloudflare WAF rate-limiting rule on your own zone (see
// cloudflare/waf-rate-limiting.md; *.pages.dev has no WAF of its own).
const POLICY = {
  expensive: { rate: 30 / 60, burst: 10 },
  write: { rate: 60 / 60, burst: 20 },
  read: { rate: 300 / 60, burst: 60 },
};
const EXPENSIVE = ["/comparison", "/leaderboard", "/dataset", "/benchmarks"];
const buckets = new Map();

function classify(method, path) {
  if (method === "GET" && EXPENSIVE.some(s => path.endsWith(s))) {
    return "expensive";
  }
  return method === "GET" ? "read" : "write";
}

export async function onRequest(context) {
  const { request, next } = context;
  const url = new URL(request.url);
  if (!url.pathname.startsWith("/api/")) return next();
  const client = request.headers.get("CF-Connecting-IP") ?? "unknown";
  const cls = classify(request.method, url.pathname);
  const { rate, burst } = POLICY[cls];
  const key = `${client}|${cls}`;
  const now = Date.now() / 1000;
  const [tokens0, last] = buckets.get(key) ?? [burst, now];
  const tokens = Math.min(burst, tokens0 + (now - last) * rate);
  if (tokens < 1) {
    buckets.set(key, [tokens, now]);
    const retry = Math.max(1, Math.ceil((1 - tokens) / rate));
    return Response.json(
      { error: "rate limit exceeded", retry_after: retry },
      { status: 429, headers: { "Retry-After": String(retry) } });
  }
  buckets.set(key, [tokens - 1, now]);
  if (buckets.size > 10000) buckets.clear();  // bound isolate memory
  return next();
}
