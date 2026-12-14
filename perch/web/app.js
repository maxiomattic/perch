"use strict";

const $ = (s, el = document) => el.querySelector(s);
const view = $("#view");
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// Two-step button instead of a browser confirm(): the first tap arms it, the
// second does it, and it disarms itself after a few seconds.
function confirmTap(btn, label, action) {
  if (btn.dataset.armed) { action(); return; }
  const old = btn.textContent;
  btn.dataset.armed = "1";
  btn.textContent = label;
  btn.classList.add("armed");
  setTimeout(() => { delete btn.dataset.armed; btn.textContent = old; btn.classList.remove("armed"); }, 4000);
}

// ---------------------------------------------------------------- data

// Build URLs from the origin so perch works under a sub-path too.
const BASE = location.origin + location.pathname.replace(/[^/]*$/, "");
async function api(path, opts = {}) {
  const res = await fetch(BASE + path, {
    ...opts,
    headers: { "X-Perch": "1", ...(opts.body ? { "Content-Type": "application/json" } : {}) },
  });
  // This device was removed: reload to show the "not connected" page.
  if (res.status === 401) {
    location.reload();
    return new Promise(() => {});
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(data.error || res.statusText), { status: res.status });
  return data;
}

let followed = new Map();          // lowercase handle -> account
async function loadAccounts() {
  const list = await api("api/accounts");
  followed = new Map(list.map((a) => [a.handle.toLowerCase(), a]));
  return list;
}

// ---------------------------------------------------------------- formatting

function num(n) {
  n = Number(n || 0);
  if (n >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M";
  if (n >= 1e4) return Math.floor(n / 1e3) + "K";
  if (n >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, "") + "K";
  return String(n);
}

function ago(ts) {
  const d = Date.now() / 1000 - ts, dt = new Date(ts * 1000);
  if (d < 60) return "now";
  if (d < 3600) return Math.floor(d / 60) + "m";
  if (d < 86400) return Math.floor(d / 3600) + "h";
  const sameYear = dt.getFullYear() === new Date().getFullYear();
  return dt.toLocaleDateString(undefined, { month: "short", day: "numeric", year: sameYear ? undefined : "numeric" });
}
const fullTime = (ts) => new Date(ts * 1000).toLocaleString();

const userLink = (u) => followed.has(u.toLowerCase()) ? `#/@${u}` : `https://x.com/${u}`;

const TOKEN = /(https?:\/\/[^\s<]+)|(?<![\w/])@(\w{1,15})|(?<![\w&])#(\w+)/g;
function rich(text) {
  let out = "", last = 0;
  for (const m of text.matchAll(TOKEN)) {
    out += esc(text.slice(last, m.index));
    let [all, url, user, tag] = m;
    if (url) {
      let trail = "";
      while (/[.,;:!?)”"']$/.test(url)) { trail = url.slice(-1) + trail; url = url.slice(0, -1); }
      let shown = url.replace(/^https?:\/\/(www\.)?/, "");
      if (shown.length > 40) shown = shown.slice(0, 39) + "…";
      out += `<a href="${esc(url)}" target="_blank" rel="noreferrer">${esc(shown)}</a>${esc(trail)}`;
    } else if (user) {
      out += `<a href="${esc(userLink(user))}">@${esc(user)}</a>`;
    } else {
      out += `<a href="https://x.com/hashtag/${esc(tag)}" target="_blank" rel="noreferrer">#${esc(tag)}</a>`;
    }
    last = m.index + all.length;
  }
  return out + esc(text.slice(last));
}

function media(items) {
  if (!items || !items.length) return "";
  const cells = items.slice(0, 4).map((m) => {
    if (m.type === "photo") {
      return `<a href="${esc(m.url)}?name=orig" target="_blank" rel="noreferrer"><img loading="lazy" src="${esc(m.url)}?name=medium" alt=""></a>`;
    }
    if (m.url) {
      const flags = m.type === "animated_gif" ? "autoplay loop muted playsinline" : 'controls preload="none"';
      return `<video ${flags} poster="${esc(m.poster || "")}" src="${esc(m.url)}"></video>`;
    }
    return m.poster ? `<img loading="lazy" src="${esc(m.poster)}" alt="">` : "";
  });
  return `<div class="media n${cells.length}">${cells.join("")}</div>`;
}

const ICONS = {
  replies: "M14 4H10a7 7 0 0 0-1 13.9V21l5-3.5h0A7 7 0 0 0 14 4zm0 11.5h-.6L11 17.2v-1.9l-1-.1A5 5 0 0 1 10 6h4a5 5 0 0 1 0 9.5z",
  reposts: "M5 7.5 8.5 4 12 7.5h-2.5V15a1 1 0 0 0 1 1H14v2h-3.5a3 3 0 0 1-3-3V7.5zm14 9L15.5 20 12 16.5h2.5V9a1 1 0 0 0-1-1H10V6h3.5a3 3 0 0 1 3 3v7.5z",
  quotes: "M6 7h5v5c0 3-1.6 5-4.5 5.5l-.5-1.6c1.6-.5 2.3-1.5 2.4-2.9H6zm8 0h5v5c0 3-1.6 5-4.5 5.5l-.5-1.6c1.6-.5 2.3-1.5 2.4-2.9H14z",
  likes: "M12 20s-7-4.4-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.6-7 10-7 10zm0-2.4c2.2-1.6 5-4.3 5-7.6a2 2 0 0 0-3.6-1.2L12 10.4l-1.4-1.6A2 2 0 0 0 7 10c0 3.3 2.8 6 5 7.6z",
  views: "M5 19V11h2v8zm4 0V5h2v14zm4 0v-6h2v6zm4 0V8h2v11z",
};

const avatar = (src, cls = "") => src
  ? `<img class="${cls}" loading="lazy" src="${esc(src)}" alt="">`
  : `<span class="av-fallback ${cls}"></span>`;

function postHTML(p) {
  const prof = followed.get(p.user.toLowerCase())?.profile || {};
  const name = p.name || prof.name || p.user;
  const link = p.id ? `https://x.com/${p.user}/status/${p.id}` : `https://x.com/${p.user}`;
  let h = `<article class="post"><a href="#/@${esc(p.user)}">${avatar(p.avatar || prof.avatar)}</a><div class="body">
    <div class="meta"><b><a href="#/@${esc(p.user)}">${esc(name)}</a></b><a class="h" href="#/@${esc(p.user)}">@${esc(p.user)}</a>
    <a class="t" href="${esc(link)}" target="_blank" rel="noreferrer" title="${esc(fullTime(p.ts))}">${ago(p.ts)}</a></div>`;
  if (p.reply_to && p.reply_to.toLowerCase() !== p.user.toLowerCase()) {
    h += `<div class="reply">Replying to <a href="${esc(userLink(p.reply_to))}">@${esc(p.reply_to)}</a></div>`;
  }
  if (p.text) h += `<div class="text">${rich(p.text)}</div>`;
  h += media(p.media);
  const q = p.quote;
  if (q) {
    const qlink = q.id ? `https://x.com/${q.user}/status/${q.id}` : `https://x.com/${q.user}`;
    h += `<div class="quote"><div class="meta">${q.avatar ? `<img loading="lazy" src="${esc(q.avatar)}" alt="">` : ""}
      ${q.name ? `<b>${esc(q.name)}</b>` : ""}<a class="h" href="${esc(userLink(q.user))}">@${esc(q.user)}</a>
      <a class="t" href="${esc(qlink)}" target="_blank" rel="noreferrer">${q.ts ? ago(q.ts) : "open"}</a></div>
      ${q.text ? `<div class="text${q.text.length > 400 ? " clamp" : ""}">${rich(q.text)}</div>` +
        (q.text.length > 400 ? `<span class="more-link">Show more</span>` : "") : ""}${media(q.media)}</div>`;
  }
  if (p.stats) {
    h += `<div class="stats">${Object.keys(ICONS).map((k) =>
      `<span title="${k}"><svg viewBox="0 0 24 24"><path d="${ICONS[k]}"/></svg>${num(p.stats[k])}</span>`).join("")}</div>`;
  }
  return h + "</div></article>";
}

// ---------------------------------------------------------------- post lists

const showReplies = () => localStorage.getItem("perch.replies") !== "0";
let feed = null;     // the active list, so the new-posts check knows what is on screen

function postList(container, handle) {
  const state = { newest: 0, oldest: null, done: false, busy: false, handle };
  const list = document.createElement("div");
  const more = document.createElement("div");
  more.className = "more";
  container.append(list, more);
  const q = (extra) => `api/posts?limit=40&replies=${showReplies() ? 1 : 0}` +
    (handle ? `&handle=${encodeURIComponent(handle)}` : "") + extra;

  async function next() {
    if (state.busy || state.done) return;
    state.busy = true;
    more.textContent = "Loading…";
    try {
      const posts = await api(q(state.oldest ? `&before=${state.oldest}` : ""));
      if (posts.length) {
        list.insertAdjacentHTML("beforeend", posts.map(postHTML).join(""));
        state.oldest = posts[posts.length - 1].ts;
        state.newest = Math.max(state.newest, posts[0].ts);
      }
      if (posts.length < 40) {
        state.done = true;
        more.textContent = list.children.length ? "That's everything for now." : "";
        if (!list.children.length) {
          more.innerHTML = handle
            ? `<div class="empty">No posts yet.</div>`
            : `<div class="empty"><h2>Nothing here yet</h2>Posts show up a minute or two after you <a href="#/following">follow someone</a>.</div>`;
        }
      } else {
        more.textContent = "";
      }
    } catch (e) {
      more.textContent = "Couldn't load posts: " + e.message;
    }
    state.busy = false;
  }
  const io = new IntersectionObserver((es) => es.some((e) => e.isIntersecting) && next(), { rootMargin: "800px" });
  io.observe(more);
  state.count = async () => {
    if (!state.newest) return 0;
    const posts = await api(q(""));
    return posts.filter((p) => p.ts > state.newest).length;
  };
  feed = state;
  return state;
}

// ---------------------------------------------------------------- pages

function setTab(name) {
  document.querySelectorAll("nav .tab").forEach((t) => t.classList.toggle("on", t.dataset.tab === name));
}

async function timelinePage() {
  setTab("timeline");
  document.title = "perch";
  view.innerHTML = `<div class="bar"><span id="count"></span><span class="spacer"></span>
    <label class="toggle"><input type="checkbox" id="rep" ${showReplies() ? "checked" : ""}> Replies</label></div>`;
  $("#rep").onchange = (e) => { localStorage.setItem("perch.replies", e.target.checked ? "1" : "0"); route(); };
  await loadAccounts();
  $("#count").textContent = `${followed.size} account${followed.size === 1 ? "" : "s"}`;
  if (!followed.size) {
    view.insertAdjacentHTML("beforeend", `<div class="empty"><h2>Welcome to perch</h2>
      Follow X accounts without an X account. <a href="#/following">Add the first one</a>.</div>`);
    return;
  }
  postList(view, null);
}

async function profilePage(handle) {
  setTab(null);
  document.title = `@${handle} · perch`;
  await loadAccounts();
  const a = followed.get(handle.toLowerCase());
  if (!a) {
    view.innerHTML = `<div class="empty"><h2>@${esc(handle)}</h2>You don't follow this account.
      <div class="actions" style="justify-content:center;margin-top:14px">
      <button class="btn primary" id="follow">Follow</button>
      <a class="btn" href="https://x.com/${esc(handle)}" target="_blank" rel="noreferrer">Open on x.com</a></div></div>`;
    $("#follow").onclick = async () => { await api("api/accounts", { method: "POST", body: JSON.stringify({ handles: [handle] }) }); route(); };
    return;
  }
  const p = a.profile || {};
  view.innerHTML = `<section class="prof"><div class="banner" ${p.banner ? `style="background-image:url('${esc(p.banner)}')"` : ""}></div>
    <div class="info"><div class="top">${avatar(p.avatar, "av")}
      <div class="actions"><button class="btn" id="refresh">Check now</button><button class="btn danger" id="unfollow">Unfollow</button></div></div>
    <h1>${esc(p.name || a.handle)}</h1><div class="h">@${esc(a.handle)}</div>
    ${p.bio ? `<div class="bio">${rich(p.bio)}</div>` : ""}
    <div class="counts">${a.profile ? `<span><b>${num(p.posts)}</b> posts</span><span><b>${num(p.following)}</b> following</span><span><b>${num(p.followers)}</b> followers</span>` : ""}
      <a href="https://x.com/${esc(a.handle)}" target="_blank" rel="noreferrer">x.com</a><a href="rss/${esc(a.handle)}.xml">RSS</a></div>
    ${a.status !== "ok" ? `<div class="reply" style="margin-top:10px">${esc(statusText(a))}</div>` : ""}
    </div></section>`;
  $("#refresh").onclick = async (e) => {
    e.target.disabled = true;
    await api(`api/accounts/${a.handle}/refresh`, { method: "POST" });
    e.target.textContent = "Checking…";
    setTimeout(route, 6000);
  };
  $("#unfollow").onclick = (e) => confirmTap(e.target, "Unfollow and delete posts?", async () => {
    await api(`api/accounts/${a.handle}`, { method: "DELETE" });
    location.hash = "#/following";
  });
  postList(view, a.handle);
}

function statusText(a) {
  switch (a.status) {
    case "pending": return "Waiting for the first check";
    case "ok": return `Checked ${ago(a.checked)}${ago(a.checked) === "now" ? "" : " ago"}`;
    case "protected": return "Protected: posts aren't visible logged out";
    case "not_found": return "No account with this name, or it's suspended";
    default: return a.error || "Last check failed";
  }
}

async function followingPage() {
  setTab("following");
  document.title = "Following · perch";
  feed = null;
  view.innerHTML = `<div class="add"><form id="addform"><input id="addbox" placeholder="@handle, or several separated by spaces" autocomplete="off" autocapitalize="off" spellcheck="false">
    <button class="btn primary">Follow</button></form>
    <div class="hint">Paste handles or x.com links. You can paste a whole list at once.</div><div class="msg" id="addmsg"></div></div>
    <div class="sys" id="sys"></div>
    <input class="filter" id="filter" placeholder="Filter accounts" autocomplete="off">
    <div id="accts"></div>`;
  $("#addform").onsubmit = async (e) => {
    e.preventDefault();
    const box = $("#addbox"), msg = $("#addmsg");
    if (!box.value.trim()) return;
    try {
      const r = await api("api/accounts", { method: "POST", body: JSON.stringify({ handles: box.value }) });
      const parts = [];
      if (r.added.length) parts.push(`Following ${r.added.map((h) => "@" + h).join(", ")}.`);
      if (r.existing.length) parts.push(`Already following ${r.existing.map((h) => "@" + h).join(", ")}.`);
      if (r.invalid.length) parts.push(`Not valid handles: ${r.invalid.join(", ")}.`);
      msg.textContent = parts.join(" ");
      box.value = "";
      renderAccounts();
    } catch (err) { msg.textContent = "Couldn't add: " + err.message; }
  };
  $("#filter").oninput = renderAccounts;
  await Promise.all([renderAccounts(), renderStatus()]);
}

async function renderAccounts() {
  const list = await loadAccounts();
  const f = ($("#filter")?.value || "").toLowerCase();
  const el = $("#accts");
  if (!el) return;
  const shown = list.filter((a) => !f || a.handle.toLowerCase().includes(f) || (a.profile?.name || "").toLowerCase().includes(f));
  el.innerHTML = shown.map((a) => `<div class="acct">${avatar(a.profile?.avatar)}
    <div class="who"><a href="#/@${esc(a.handle)}">${esc(a.profile?.name || a.handle)}</a> <span class="sub">@${esc(a.handle)}</span>
      <div class="sub">${esc(statusText(a))}</div></div>
    ${a.status === "ok" ? "" : `<span class="chip ${esc(a.status)}">${esc(a.status.replace("_", " "))}</span>`}
    <button class="btn danger" data-h="${esc(a.handle)}">Unfollow</button></div>`).join("")
    || `<div class="empty">${list.length ? "No matches." : "You're not following anyone yet."}</div>`;
  el.querySelectorAll("button[data-h]").forEach((b) => b.onclick = () => confirmTap(b, "Sure?", async () => {
    await api(`api/accounts/${b.dataset.h}`, { method: "DELETE" });
    renderAccounts();
  }));
}

function mins(s) { return s >= 3600 ? `${+(s / 3600).toFixed(1)} h` : `${Math.round(s / 60)} min`; }

async function renderStatus() {
  const s = await api("api/status");
  const el = $("#sys");
  if (!el) return;
  const now = Date.now() / 1000;
  let alert = "";
  if (s.backoff_until > now) alert = `<span class="alert">X is refusing requests. Paused until ${new Date(s.backoff_until * 1000).toLocaleTimeString()}; it resumes on its own.</span>`;
  else if (s.accounts && s.last_ok && now - s.last_ok > 3 * 3600) alert = `<span class="alert">Nothing read for ${mins(now - s.last_ok)}.</span>`;
  el.innerHTML = `${alert}<span><b>${s.accounts}</b> accounts</span><span><b>${num(s.posts)}</b> posts saved</span>
    <span>each checked every <b>${mins(s.effective_interval)}</b></span><span><b>${s.requests_last_hour}</b> requests in the last hour</span>
    <span class="links"><a href="perch.opml">Export OPML</a><a href="rss/all.xml">RSS: everyone</a><a href="#" id="checkall">Check all now</a></span>`;
  $("#checkall").onclick = async (e) => { e.preventDefault(); await api("api/refresh", { method: "POST" }); e.target.textContent = "Checking…"; };
}

// ---------------------------------------------------------------- devices

let qrLoaded = null;
function loadQR() {
  qrLoaded ??= new Promise((ok, fail) => {
    const s = document.createElement("script");
    s.src = BASE + "vendor/qrcode.js";
    s.onload = ok;
    s.onerror = fail;
    document.head.append(s);
  });
  return qrLoaded;
}

function qrSVG(text) {
  const q = qrcode(0, "M");
  q.addData(text);
  q.make();
  const n = q.getModuleCount();
  let d = "";
  for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) if (q.isDark(r, c)) d += `M${c} ${r}h1v1h-1z`;
  return `<svg viewBox="-3 -3 ${n + 6} ${n + 6}" shape-rendering="crispEdges"><rect x="-3" y="-3" width="${n + 6}" height="${n + 6}" fill="#fff"/><path d="${d}" fill="#000"/></svg>`;
}

async function devicesPage() {
  setTab("devices");
  document.title = "Devices · perch";
  view.innerHTML = `<div class="pairbox"><h2>Add a device</h2>
    <p>Make a link, then open it on the other device, or scan the code with its camera. Each link works once, for 15 minutes.</p>
    <button class="btn primary" id="mklink">Make a link</button><div id="link"></div></div>
    <div id="devs"></div>
    <div class="pairbox feeds"><h2>Feed readers</h2>
    <p>Feed readers can't be connected like a device, so their feed links carry a key. Get them all at once from
    <a href="perch.opml">Export OPML</a>. If a feed link gets out, reset the key; old feed links stop working.</p>
    <button class="btn danger" id="resetkey">Reset feed links</button> <span class="msg" id="keymsg"></span></div>`;
  $("#mklink").onclick = async (e) => {
    e.target.disabled = true;
    const [r] = await Promise.all([api("api/devices/link", { method: "POST" }), loadQR().catch(() => {})]);
    const until = new Date(r.expires * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    $("#link").innerHTML = `${window.qrcode ? `<div class="qr">${qrSVG(r.url)}</div>` : ""}
      <div class="linkrow"><input readonly value="${esc(r.url)}"><button class="btn" id="copy">Copy</button></div>
      <div class="hint">Works once, until ${esc(until)}.</div>`;
    $("#copy").onclick = async (ev) => {
      try { await navigator.clipboard.writeText(r.url); ev.target.textContent = "Copied"; }
      catch { $("#link input").select(); }
    };
    e.target.disabled = false;
    e.target.textContent = "Make another link";
  };
  $("#resetkey").onclick = (e) => confirmTap(e.target, "Old feed links stop working. Reset?", async () => {
    await api("api/feeds/reset", { method: "POST" });
    e.target.textContent = "Reset feed links";
    $("#keymsg").textContent = "Done. Export OPML again for your feed reader.";
  });
  await renderDevices();
}

async function renderDevices() {
  const { devices } = await api("api/devices");
  const el = $("#devs");
  if (!el) return;
  const day = (t) => new Date(t * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  el.innerHTML = `<div class="sechead">Connected devices</div>` + devices.map((d) => `<div class="acct">
    <div class="who"><b>${esc(d.name)}</b>${d.current ? ` <span class="chip ok here">this device</span>` : ""}
      <div class="sub">Added ${esc(day(d.added))} · used ${d.current ? "now" : esc(ago(d.last_seen)) + (ago(d.last_seen) === "now" ? "" : " ago")}</div></div>
    <button class="btn danger" data-d="${esc(d.id)}">${d.current ? "Disconnect" : "Remove"}</button></div>`).join("");
  el.querySelectorAll("button[data-d]").forEach((b) => b.onclick = () => confirmTap(b, "Sure?", async () => {
    await api(`api/devices/${b.dataset.d}`, { method: "DELETE" });
    renderDevices();
  }));
}

// ---------------------------------------------------------------- health + new posts

async function tick() {
  try {
    const s = await api("api/status");
    $("#devtab").hidden = !s.auth;
    const dot = $("#health"), now = Date.now() / 1000;
    let cls = "ok", title = "Updating normally";
    if (s.backoff_until > now) { cls = "bad"; title = "Paused: X is refusing requests"; }
    else if (!s.last_ok) { cls = ""; title = "Waiting for the first check"; }
    else if (now - s.last_ok > 3 * 3600) { cls = "warn"; title = `Nothing read for ${mins(now - s.last_ok)}`; }
    dot.className = "health " + cls;
    dot.title = title;
    if (feed && !feed.handle && feed.count) {
      const n = await feed.count();
      const pill = $("#newposts");
      pill.hidden = !n;
      pill.textContent = `Show ${n} new post${n === 1 ? "" : "s"}`;
    }
  } catch (e) { /* offline; try again next tick */ }
}
view.addEventListener("click", (e) => {
  const more = e.target.closest(".more-link");
  const clamped = e.target.closest(".text.clamp");
  if (!more && !clamped) return;
  const box = (more || clamped).closest(".quote");
  box.querySelector(".text")?.classList.remove("clamp");
  box.querySelector(".more-link")?.remove();
});
$("#newposts").onclick = () => { $("#newposts").hidden = true; window.scrollTo(0, 0); route(); };

// ---------------------------------------------------------------- router

async function route() {
  $("#newposts").hidden = true;
  feed = null;
  const h = location.hash.replace(/^#\/?/, "");
  try {
    if (h === "following") await followingPage();
    else if (h === "devices") await devicesPage();
    else if (h.startsWith("@")) await profilePage(decodeURIComponent(h.slice(1)));
    else await timelinePage();
  } catch (e) {
    view.innerHTML = `<div class="empty"><h2>Something went wrong</h2>${esc(e.message)}</div>`;
  }
}

window.addEventListener("hashchange", () => { window.scrollTo(0, 0); route(); });
route();
tick();
setInterval(tick, 60000);
setInterval(() => { if (location.hash === "#/following") { renderAccounts(); renderStatus(); } }, 30000);
