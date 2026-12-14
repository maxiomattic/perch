"""Synthetic logged-out profile pages, shaped like the JSON x.com embeds."""
import json


def user(handle, name=None, protected=False):
    return {"user_results": {"result": {
        "__typename": "User",
        "avatar": {"image_url": f"https://pbs.twimg.com/profile_images/1/{handle}_normal.jpg"},
        "core": {"name": name or handle.title(), "screen_name": handle},
        "privacy": {"protected": protected},
        "profile_bio": {"description": f"bio of {handle}"},
        "relationship_counts": {"followers": 1234, "following": 56},
        "rest_id": "999",
        "tweet_counts": {"tweets": 789},
    }}}


def post(pid, handle, ts_ms, text, **kw):
    p = {
        "__typename": "Tweet",
        "core": user(handle),
        "counts": {"favorite_count": 10, "quote_count": 1, "reply_count": 2, "retweet_count": 3},
        "details": {"created_at_ms": ts_ms, "display_text_range": [0, len(text)], "full_text": text},
        "media_entities2": kw.get("media", []),
        "rest_id": pid,
        "url_entities": kw.get("urls", []),
        "views": {"count": "4567"},
    }
    if "note" in kw:
        p["note_tweet"] = {"note_tweet_results": {"result": {"text": kw["note"], "entity_set": {"urls": kw.get("urls", [])}}}}
    if "quote" in kw:
        p["quoted_tweet_results"] = {"result": kw["quote"]}
    if "reply_to" in kw:
        p["reply_to_user_results"] = {"result": {"core": {"screen_name": kw["reply_to"]}}}
    return p


def page(*posts, protected_note=False):
    timeline = {"entries": [{"content": {"tweet_results": {"result": p}}} for p in posts]}
    blob = json.dumps(timeline, separators=(",", ":"))
    # The page carries the JSON as an escaped string inside a script.
    escaped = blob.replace("\\", "\\\\").replace('"', '\\"')
    body = "<p>These posts are protected</p>" if protected_note else ""
    return f'<html><body>{body}<script>self.__next_f.push([1,"{escaped}"])</script></body></html>'


def sample(handle="alice"):
    photo = {"type": "photo", "media_url_https": "https://pbs.twimg.com/media/P1.jpg"}
    quoted = post("200", "bob", 1_700_000_000_000, "quoted words https://t.co/qmedia",
                  media=[photo])
    return page(
        post("101", handle, 1_700_000_300_000, "short", ),
        post("102", handle, 1_700_000_200_000, "cut off …",
             note="the whole long post, see https://t.co/abc",
             urls=[{"url": "https://t.co/abc", "expanded_url": "https://example.com/x"}]),
        post("103", handle, 1_700_000_100_000, "look https://t.co/pic", media=[photo]),
        post("104", handle, 1_700_000_050_000, "so true https://t.co/q",
             urls=[{"url": "https://t.co/q", "expanded_url": "https://x.com/bob/status/200"}], quote=quoted),
        post("105", handle, 1_700_000_040_000, "@carol replying", reply_to="carol"),
        post("300", "dave", 1_700_000_400_000, "a repost by someone else"),
    )
