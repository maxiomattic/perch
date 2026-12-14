// Cloudflare Worker in front of a perch server that it reaches through
// Workers VPC (a Cloudflare Tunnel with no public hostname).
//
// Sign-in is a real page: the password is posted once and a signed, HttpOnly
// cookie keeps the browser signed in. Feed readers use a key in the feed URL
// instead (the OPML export adds it). The browser's built-in password prompt is
// never triggered.
//
// Bindings: ORIGIN (vpc_services), ORIGIN_URL (var, e.g. "http://127.0.0.1:8080"),
// PASSWORD (secret, required: without it nothing is served), LOGIN_LIMIT
// (optional ratelimits binding for sign-in attempts). See wrangler.example.jsonc.

const COOKIE = "__Host-perch";
const SESSION_DAYS = 365;
const enc = new TextEncoder();

// ---------------------------------------------------------------- crypto

const keyCache = new Map();
async function hmacKey(secret) {
  if (!keyCache.has(secret)) {
    keyCache.set(secret, crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]));
  }
  return keyCache.get(secret);
}

async function sign(secret, msg) {
  const sig = await crypto.subtle.sign("HMAC", await hmacKey(secret), enc.encode(msg));
  return btoa(String.fromCharCode(...new Uint8Array(sig))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function same(a, b) {
  const x = enc.encode(a), y = enc.encode(b);
  if (x.length !== y.length) { crypto.subtle.timingSafeEqual(y, y); return false; }
  return crypto.subtle.timingSafeEqual(x, y);
}

// Feed key: fixed for a given password, so feed URLs keep working until it changes.
const feedKey = (env) => sign(env.PASSWORD, "feed-key");

async function makeSession(env) {
  const exp = String(Math.floor(Date.now() / 1000) + SESSION_DAYS * 86400);
  return `${exp}.${await sign(env.PASSWORD, "session:" + exp)}`;
}

async function validSession(env, value) {
  const [exp, sig] = (value || "").split(".");
  if (!exp || !sig || !/^\d+$/.test(exp) || Number(exp) < Date.now() / 1000) return false;
  return same(sig, await sign(env.PASSWORD, "session:" + exp));
}

function cookie(request, name) {
  for (const part of (request.headers.get("Cookie") || "").split(/;\s*/)) {
    const i = part.indexOf("=");
    if (i > 0 && part.slice(0, i) === name) return part.slice(i + 1);
  }
  return null;
}

// ---------------------------------------------------------------- pages

const PAGE = (error, next) => `<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark light"><meta name="robots" content="noindex">
<title>Sign in · perch</title>
<style>
:root{--bg:#0f0f0f;--panel:#161616;--line:#2c2c2c;--fg:#e9e9e9;--mute:#8a8a8a;--acc:#ff6c60;--bad:#e0574f}
@media (prefers-color-scheme:light){:root{--bg:#fafafa;--panel:#fff;--line:#dedede;--fg:#161616;--mute:#6b6b6b;--acc:#d9483e}}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--fg);
  font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;padding:16px}
main{width:100%;max-width:340px}
.logo{display:flex;align-items:center;justify-content:center;gap:10px;font-weight:700;font-size:22px;margin-bottom:24px}
.logo svg{width:34px;height:34px}
form{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:22px}
label{display:block;font-weight:600;margin-bottom:8px}
input[type=password]{width:100%;font:inherit;color:inherit;background:var(--bg);border:1px solid var(--line);
  border-radius:10px;padding:11px 12px;outline:none}
input[type=password]:focus{border-color:var(--acc)}
button{width:100%;margin-top:14px;font:inherit;font-weight:600;color:#fff;background:var(--acc);border:0;
  border-radius:999px;padding:11px;cursor:pointer}
button:hover{filter:brightness(1.08)}
.err{color:var(--bad);font-size:14px;margin-top:10px}
.hidden{position:absolute;left:-9999px}
</style></head>
<body><main>
<div class="logo"><svg viewBox="0 0 32 32"><rect width="32" height="32" rx="8" fill="#ff6c60"/><path d="M8 20c3-7 9-10 14-9l3-3 1 4c0 5-4 9-10 9H9z" fill="#fff"/><path d="M6 23h20" stroke="#fff" stroke-width="2" stroke-linecap="round"/><circle cx="21" cy="13" r="1.3" fill="#ff6c60"/></svg>perch</div>
<form method="post" action="/login">
<input class="hidden" type="text" name="username" value="perch" autocomplete="username" tabindex="-1" aria-hidden="true">
<input type="hidden" name="next" value="${escapeHtml(next)}">
<label for="pw">Password</label>
<input id="pw" type="password" name="password" autocomplete="current-password" required autofocus>
<button>Sign in</button>
${error ? `<div class="err">${escapeHtml(error)}</div>` : ""}
</form></main></body></html>`;

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

const html = (body, status = 200, headers = {}) => new Response(body, {
  status,
  headers: {
    "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    "Referrer-Policy": "no-referrer", ...headers,
  },
});

// Only same-site paths, so the sign-in page can't be used to bounce people elsewhere.
const safeNext = (n) => (typeof n === "string" && /^\/(?!\/)[^\\\s]*$/.test(n) ? n : "/");

// ---------------------------------------------------------------- handlers

async function login(request, env) {
  if (request.method !== "POST") {
    const next = safeNext(new URL(request.url).searchParams.get("next"));
    return html(PAGE("", next));
  }
  const form = await request.formData();
  const next = safeNext(form.get("next"));
  if (env.LOGIN_LIMIT) {
    const ip = request.headers.get("CF-Connecting-IP") || "unknown";
    const { success } = await env.LOGIN_LIMIT.limit({ key: ip });
    if (!success) return html(PAGE("Too many attempts. Wait a minute and try again.", next), 429);
  }
  if (!same(String(form.get("password") || ""), env.PASSWORD)) {
    return html(PAGE("That password isn't right.", next), 401);
  }
  return new Response(null, {
    status: 303,
    headers: {
      Location: next,
      "Set-Cookie": `${COOKIE}=${await makeSession(env)}; Path=/; Max-Age=${SESSION_DAYS * 86400}; Secure; HttpOnly; SameSite=Lax`,
      "Cache-Control": "no-store",
    },
  });
}

function logout() {
  return new Response(null, {
    status: 303,
    headers: { Location: "/login", "Set-Cookie": `${COOKIE}=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Lax` },
  });
}

async function proxy(request, env, url, key) {
  const headers = new Headers(request.headers);
  headers.delete("Authorization");
  headers.delete("Cookie");
  headers.set("X-Forwarded-Proto", "https");
  headers.set("X-Forwarded-Host", url.host);
  const params = new URLSearchParams(url.search);
  params.delete("key");
  const qs = params.toString();
  let res;
  try {
    res = await env.ORIGIN.fetch(env.ORIGIN_URL + url.pathname + (qs ? "?" + qs : ""), {
      method: request.method,
      headers,
      body: ["GET", "HEAD"].includes(request.method) ? undefined : request.body,
      redirect: "manual",
    });
  } catch {
    return new Response("perch is offline right now. Try again in a bit.\n", { status: 502, headers: { "Content-Type": "text/plain" } });
  }
  // Feed links handed to readers carry the key, since readers can't sign in.
  if (/^\/(perch\.)?opml$/.test(url.pathname) && res.ok) {
    const body = (await res.text()).replace(/(xmlUrl="[^"?]*\.xml)"/g, `$1?key=${key}"`);
    const out = new Response(body, res);
    out.headers.delete("Content-Length");
    return out;
  }
  const out = new Response(res.body, res);
  if (!out.headers.has("Cache-Control")) out.headers.set("Cache-Control", "private, no-cache");
  return out;
}

export default {
  async fetch(request, env) {
    if (!env.PASSWORD) return new Response("Not configured: set the PASSWORD secret.\n", { status: 503 });
    const url = new URL(request.url);
    if (url.pathname === "/login") return login(request, env);
    if (url.pathname === "/logout") return logout();

    const key = await feedKey(env);
    const isFeed = /\.(xml|opml)$|^\/(perch\.)?opml$/.test(url.pathname);
    const signedIn = await validSession(env, cookie(request, COOKIE));
    const keyed = isFeed && same(url.searchParams.get("key") || "", key);
    if (signedIn || keyed) return proxy(request, env, url, key);

    if (isFeed || url.pathname.startsWith("/api/")) {
      return new Response("Sign in required\n", { status: 401, headers: { "Content-Type": "text/plain", "Cache-Control": "no-store" } });
    }
    return new Response(null, {
      status: 303,
      headers: { Location: "/login?next=" + encodeURIComponent(url.pathname + url.search), "Cache-Control": "no-store" },
    });
  },
};
