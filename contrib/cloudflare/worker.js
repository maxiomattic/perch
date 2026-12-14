// Cloudflare Worker in front of a perch server that it reaches through
// Workers VPC (a Cloudflare Tunnel with no public hostname). The Worker asks
// for a password, then passes the request through.
//
// Bindings: ORIGIN (vpc_services), ORIGIN_URL (var, e.g. "http://127.0.0.1:8080"),
// PASSWORD (secret, required: without it every request is refused).
// See wrangler.example.jsonc.

const enc = new TextEncoder();

function sameSecret(given, expected) {
  const a = enc.encode(given), b = enc.encode(expected);
  if (a.length !== b.length) {
    crypto.subtle.timingSafeEqual(b, b);   // keep timing the same
    return false;
  }
  return crypto.subtle.timingSafeEqual(a, b);
}

function authorized(request, env) {
  if (!env.PASSWORD) return false;   // fail closed until the secret is set
  const h = request.headers.get("Authorization") || "";
  if (!h.startsWith("Basic ")) return false;
  try {
    const decoded = atob(h.slice(6));
    const password = decoded.slice(decoded.indexOf(":") + 1);
    return sameSecret(password, env.PASSWORD);
  } catch {
    return false;
  }
}

export default {
  async fetch(request, env) {
    if (!authorized(request, env)) {
      return new Response("Password required\n", {
        status: 401,
        headers: { "WWW-Authenticate": 'Basic realm="perch", charset="UTF-8"', "Content-Type": "text/plain" },
      });
    }
    const url = new URL(request.url);
    const headers = new Headers(request.headers);
    headers.delete("Authorization");
    headers.set("X-Forwarded-Proto", "https");
    headers.set("X-Forwarded-Host", url.host);
    const hasBody = !["GET", "HEAD"].includes(request.method);
    try {
      const res = await env.ORIGIN.fetch(env.ORIGIN_URL + url.pathname + url.search, {
        method: request.method,
        headers,
        body: hasBody ? request.body : undefined,
        redirect: "manual",
      });
      const out = new Response(res.body, res);
      out.headers.set("Cache-Control", out.headers.get("Cache-Control") || "private, no-cache");
      return out;
    } catch (e) {
      return new Response("perch is offline right now. Try again in a bit.\n", {
        status: 502, headers: { "Content-Type": "text/plain" },
      });
    }
  },
};
