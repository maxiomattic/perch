"""Read posts from a logged-out x.com profile page.

The profile page embeds the timeline as escaped JSON inside a script. We find
every post object in it and pull out the fields we show. Nothing here logs in
or uses an API token.
"""
import json
import re
import urllib.error
import urllib.request

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
HANDLE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
POST_MARK = re.compile(r'"created_at_ms":(\d+),"display_text_range"')
TCO = re.compile(r"https://t\.co/\w+")


class Blocked(Exception):
    """X refused the request (rate limit or similar)."""

    def __init__(self, status, retry_after=None):
        super().__init__(f"HTTP {status}")
        self.status, self.retry_after = status, retry_after


class NotFound(Exception):
    """The account doesn't exist (or is suspended)."""


def clean_handle(text):
    """Turn '@name', 'x.com/name', 'https://twitter.com/name/...' into 'name', or None."""
    text = (text or "").strip()
    m = re.match(r"^(?:https?://)?(?:www\.|mobile\.)?(?:x|twitter)\.com/([^/?#\s]+)", text, re.I)
    if m:
        text = m.group(1)
    text = text.lstrip("@")
    return text if HANDLE.match(text) else None


def fetch(handle, timeout=30):
    req = urllib.request.Request(f"https://x.com/{handle}", headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-US,en;q=0.9",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (429, 403, 503):
            raise Blocked(e.code, e.headers.get("Retry-After"))
        if e.code == 404:
            raise NotFound(handle)
        raise


def _unescape(page):
    return page.replace('\\"', '"').replace('\\\\', '\\')


def _object_at(text, start):
    """(parsed object, end index) for the JSON object starting at `start`."""
    depth, in_s, esc = 0, False, False
    for i in range(start, min(len(text), start + 400000)):
        c = text[i]
        if in_s:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_s = False
            continue
        if c == '"':
            in_s = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start:i + 1]), i + 1
                except ValueError:
                    return None, i + 1
    return None, None


def _post_object(text, at):
    """Innermost post object (has core + details/legacy) containing index `at`."""
    for pos in range(at, max(0, at - 6000), -1):
        if text[pos] != "{":
            continue
        obj, end = _object_at(text, pos)
        if obj is None or end is None or end <= at:
            continue
        if "core" in obj and ("details" in obj or "legacy" in obj):
            return obj
    return None


def _media(obj):
    out = []
    for m in (obj.get("media_entities2") or obj.get("extended_entities", {}).get("media") or []):
        kind = m.get("type", "photo")
        if kind == "photo":
            out.append({"type": "photo", "url": m.get("media_url_https", "")})
        else:
            mp4 = [v for v in m.get("video_info", {}).get("variants", []) if v.get("content_type") == "video/mp4"]
            url = max(mp4, key=lambda v: v.get("bitrate", 0))["url"] if mp4 else ""
            out.append({"type": kind, "url": url, "poster": m.get("media_url_https", "")})
    return [x for x in out if x["url"] or x.get("poster")]


def _expand(text, url_entities, drop):
    """Swap t.co links for their targets; drop links to the post's own media or quoted post."""
    for u in url_entities or []:
        short, full = u.get("url"), u.get("expanded_url") or u.get("display_url")
        if short and full:
            text = text.replace(short, "" if any(d and d in full for d in drop) else full)
    if drop:
        text = TCO.sub("", text)
    return text.strip()


def _user(obj):
    u = (obj.get("core", {}) or {}).get("user_results", {}).get("result", {}) or {}
    core = u.get("core") or u.get("legacy") or {}
    avatar = (u.get("avatar") or {}).get("image_url") or core.get("profile_image_url_https", "")
    return u, {
        "screen": core.get("screen_name", ""),
        "name": core.get("name", ""),
        "avatar": avatar.replace("_normal.", "_bigger."),
    }


def _plain(text):
    """X sends post text with &, < and > HTML-escaped; turn them back into characters."""
    return (text or "").replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def _fields(obj):
    details = obj.get("details", {}) or obj.get("legacy", {})
    legacy = obj.get("legacy", {})
    _, who = _user(obj)
    note = (((obj.get("note_tweet") or {}).get("note_tweet_results") or {}).get("result") or {})
    text = note.get("text") or details.get("full_text") or legacy.get("full_text", "")
    urls = (note.get("entity_set") or {}).get("urls") or obj.get("url_entities") or \
        legacy.get("entities", {}).get("urls", [])
    media = _media(obj) or _media(legacy)
    drop = ["/photo/", "/video/"] if media else []
    q = (obj.get("quoted_tweet_results") or {}).get("result") or {}
    if q.get("__typename") == "TweetWithVisibilityResults":
        q = q.get("tweet", {})
    if q.get("rest_id"):
        drop.append("/status/" + q["rest_id"])
    counts = obj.get("counts") or {}
    reply = (((obj.get("reply_to_user_results") or {}).get("result") or {}).get("core") or {}).get("screen_name")
    return {
        "id": obj.get("rest_id", ""),
        "ts": int((details.get("created_at_ms") or legacy.get("created_at_ms") or 0)) // 1000,
        "text": _plain(_expand(text, urls, drop)),
        "user": who["screen"], "name": who["name"], "avatar": who["avatar"],
        "media": media,
        "reply_to": reply or "",
        "stats": {
            "replies": counts.get("reply_count", 0), "reposts": counts.get("retweet_count", 0),
            "quotes": counts.get("quote_count", 0), "likes": counts.get("favorite_count", 0),
            "views": int((obj.get("views") or {}).get("count") or 0),
        },
        "_quoted": q,
    }


def is_protected(page):
    return "These posts are protected" in page or '"protected":true' in _unescape(page)[:400000]


def parse(page, handle):
    """(profile or None, posts) for `handle`. Posts are the account's own, newest first."""
    text = _unescape(page)
    posts, seen, profile = [], set(), None
    for m in POST_MARK.finditer(text):
        obj = _post_object(text, m.start())
        if not obj:
            continue
        f = _fields(obj)
        if f["user"].lower() != handle.lower():
            continue
        if profile is None:
            u, who = _user(obj)
            profile = {
                "name": who["name"],
                "avatar": who["avatar"].replace("_bigger.", "_400x400."),
                "banner": (u.get("banner") or {}).get("image_url", "") or _banner(text, u.get("rest_id", "")),
                "bio": _plain((u.get("profile_bio") or {}).get("description", "")),
                "followers": (u.get("relationship_counts") or {}).get("followers", 0),
                "following": (u.get("relationship_counts") or {}).get("following", 0),
                "posts": (u.get("tweet_counts") or {}).get("tweets", 0),
            }
        if not (f["text"] or f["media"]) or f["ts"] in seen:
            continue
        seen.add(f["ts"])
        q = f.pop("_quoted")
        f["quote"] = None
        if q:
            qf = _fields(q)
            qf.pop("_quoted")
            if qf["text"] or qf["media"]:
                f["quote"] = {k: qf[k] for k in ("id", "ts", "text", "user", "name", "avatar", "media")}
        f["user"] = handle
        posts.append(f)
    posts.sort(key=lambda p: p["ts"], reverse=True)
    return profile, posts


def _banner(text, user_id):
    m = re.search(r"https://pbs\.twimg\.com/profile_banners/%s/\d+" % (re.escape(user_id) if user_id else r"\d+"), text)
    return m.group(0) + "/1500x500" if m else ""
