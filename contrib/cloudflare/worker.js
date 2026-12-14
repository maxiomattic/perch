// Cloudflare Worker in front of a perch server that it reaches through
// Workers VPC (a Cloudflare Tunnel with no public hostname).
//
// It only passes requests through. perch itself decides who gets in: devices
// are connected with one-time links, and feed readers use a key in the feed
// URL. Keep perch's auth on (the default) when it's reachable this way.
//
// Bindings: ORIGIN (vpc_services) and ORIGIN_URL (var, e.g. "http://127.0.0.1:8080").
// See wrangler.example.jsonc.

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const headers = new Headers(request.headers);
    headers.set("X-Forwarded-Proto", "https");
    headers.set("X-Forwarded-Host", url.host);
    headers.set("X-Forwarded-For", request.headers.get("CF-Connecting-IP") || "");
    try {
      return await env.ORIGIN.fetch(env.ORIGIN_URL + url.pathname + url.search, {
        method: request.method,
        headers,
        body: ["GET", "HEAD"].includes(request.method) ? undefined : request.body,
        redirect: "manual",
      });
    } catch {
      return new Response("perch is offline right now. Try again in a bit.\n", {
        status: 502, headers: { "Content-Type": "text/plain; charset=utf-8" },
      });
    }
  },
};
