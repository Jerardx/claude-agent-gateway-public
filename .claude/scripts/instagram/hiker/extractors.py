"""Extract only the fields we care about from raw HikerAPI responses.

Goal: turn 5000-line JSON into ~10-field dicts so Claude never reads raw.
"""
from datetime import datetime
from typing import Any


def _ts_to_iso(ts: int | float | None) -> str | None:
    if not ts:
        return None
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return None


def _caption_text(media: dict) -> str | None:
    cap = media.get("caption")
    if isinstance(cap, dict):
        return cap.get("text")
    if isinstance(cap, str):
        return cap
    return None


def _image_url(media: dict) -> str | None:
    iv2 = media.get("image_versions2")
    if isinstance(iv2, dict) and isinstance(iv2.get("candidates"), list) and iv2["candidates"]:
        return iv2["candidates"][0].get("url")
    iv = media.get("image_versions")
    if isinstance(iv, dict):
        first = iv.get("0") or iv.get(0)
        if isinstance(first, dict):
            return first.get("url")
    return media.get("thumbnail_url")


def _video_url(media: dict) -> str | None:
    vv = media.get("video_versions")
    if isinstance(vv, list) and vv:
        return vv[0].get("url")
    return media.get("video_url")


def _media_id(media: dict) -> str | None:
    """Always returns the {pk}_{user.pk} string id."""
    if media.get("id"):
        return str(media["id"])
    if media.get("strong_id__"):
        return str(media["strong_id__"])
    pk = media.get("pk")
    user = media.get("user") or {}
    upk = user.get("pk") or user.get("id")
    if pk and upk:
        return f"{pk}_{upk}"
    return None


def _engagement_rate(play: int | None, like: int | None, comment: int | None, reshare: int | None) -> float | None:
    p = play or 0
    if p <= 0:
        return None
    return round(((like or 0) + (comment or 0) + (reshare or 0)) / p, 4)


def _follower_view_ratio(play: int | None, followers: int | None) -> float | None:
    if not followers or not play:
        return None
    return round(play / followers, 3)


def extract_media(media: dict) -> dict:
    """Compact dict for one media (post/reel/carousel)."""
    user = media.get("user") or {}
    play = media.get("play_count") or media.get("ig_play_count") or 0
    like = media.get("like_count") or 0
    comment = media.get("comment_count") or 0
    reshare = media.get("reshare_count") or 0

    media_type = media.get("media_type")
    type_label = {1: "photo", 2: "video", 8: "carousel"}.get(media_type, str(media_type))
    product_type = media.get("product_type")

    # Music / sound info for clips
    clips_md = media.get("clips_metadata") or {}
    music_info = clips_md.get("music_info") or {}
    original_sound = clips_md.get("original_sound_info") or {}
    music_canonical = clips_md.get("music_canonical_id")

    music = None
    if music_info:
        mc = music_info.get("music_consumption_info") or {}
        music_asset = music_info.get("music_asset_info") or {}
        music = {
            "title": music_asset.get("title"),
            "artist": music_asset.get("display_artist"),
            "is_trending": mc.get("is_trending_in_clips"),
            "audio_id": music_asset.get("audio_cluster_id") or music_canonical,
        }
    elif original_sound:
        music = {
            "title": original_sound.get("original_audio_title"),
            "artist": (original_sound.get("ig_artist") or {}).get("username"),
            "is_original": True,
            "audio_id": original_sound.get("audio_asset_id") or music_canonical,
        }

    return {
        "id": _media_id(media),
        "pk": str(media.get("pk")) if media.get("pk") else None,
        "code": media.get("code"),
        "url": f"https://instagram.com/p/{media.get('code')}/" if media.get("code") else None,
        "taken_at": _ts_to_iso(media.get("taken_at") or media.get("1ltaken_at")),
        "type": type_label,
        "product_type": product_type,
        "play_count": play,
        "like_count": like,
        "comment_count": comment,
        "reshare_count": reshare,
        "video_duration": media.get("video_duration") or media.get("1fvideo_duration"),
        "caption": _caption_text(media),
        "image_url": _image_url(media),
        "video_url": _video_url(media),
        "carousel_count": len(media.get("carousel_media") or []) if media.get("carousel_media") else None,
        "user": {
            "pk": str(user.get("pk")) if user.get("pk") else None,
            "username": user.get("username"),
            "full_name": user.get("full_name"),
            "is_verified": user.get("is_verified"),
        },
        "music": music,
        "er": _engagement_rate(play, like, comment, reshare),
    }


def extract_carousel_items(media: dict) -> list[dict]:
    """For carousel posts: return list of {index, type, image_url, video_url}."""
    items = media.get("carousel_media") or []
    out = []
    for i, item in enumerate(items, 1):
        mt = item.get("media_type")
        out.append({
            "index": i,
            "type": {1: "photo", 2: "video"}.get(mt, str(mt)),
            "image_url": _image_url(item),
            "video_url": _video_url(item),
            "video_duration": item.get("video_duration") or item.get("1fvideo_duration"),
        })
    return out


def extract_user_full(user: dict) -> dict:
    """Compact profile dict from /v2/user/by/id or /v2/user/by/username."""
    return {
        "pk": str(user.get("pk")) if user.get("pk") else None,
        "username": user.get("username"),
        "full_name": user.get("full_name"),
        "is_verified": user.get("is_verified"),
        "is_private": user.get("is_private"),
        "is_business": user.get("is_business"),
        "category": user.get("category"),
        "account_category": user.get("account_category"),
        "biography": user.get("biography"),
        "external_url": user.get("external_url"),
        "follower_count": user.get("follower_count"),
        "following_count": user.get("following_count"),
        "media_count": user.get("media_count"),
        "public_email": user.get("public_email"),
        "profile_pic_url": user.get("profile_pic_url"),
        "url": f"https://instagram.com/{user.get('username')}/" if user.get("username") else None,
    }


def extract_user_brief(user: dict) -> dict:
    """Compact dict for search results (sparse data — no follower_count usually)."""
    return {
        "pk": str(user.get("pk")) if user.get("pk") else None,
        "username": user.get("username"),
        "full_name": user.get("full_name"),
        "is_verified": user.get("is_verified"),
        "is_private": user.get("is_private"),
        "follower_count": user.get("follower_count"),  # may be None — needs enrichment
        "url": f"https://instagram.com/{user.get('username')}/" if user.get("username") else None,
    }


# ----- per-endpoint top-level extractors -----

def from_fbsearch_reels(resp: dict) -> dict:
    """/v2/fbsearch/reels response → {items, next_max_id, has_more}."""
    items = []
    for module in resp.get("reels_serp_modules") or []:
        if module.get("module_type") == "clips":
            for clip in module.get("clips") or []:
                m = clip.get("media")
                if m:
                    items.append(extract_media(m))
    return {
        "items": items,
        "next_max_id": resp.get("reels_max_id"),
        "has_more": bool(resp.get("has_more")),
    }


def from_fbsearch_topsearch(resp: dict) -> dict:
    """/v2/fbsearch/topsearch → mixed: posts/reels + accounts.

    Top search returns media_grid (posts) and may also include accounts in
    different sections. We extract any media found.
    """
    items = []
    grid = resp.get("media_grid") or {}
    for section in grid.get("sections") or []:
        layout = section.get("layout_content") or {}
        # one_by_two_item with clips
        oby = layout.get("one_by_two_item") or {}
        if isinstance(oby, dict):
            clips_obj = oby.get("clips") or {}
            for it in clips_obj.get("items") or []:
                m = it.get("media")
                if m:
                    items.append(extract_media(m))
        # fill_items
        for fi in layout.get("fill_items") or []:
            m = fi.get("media")
            if m:
                items.append(extract_media(m))
        # medias array
        for m in layout.get("medias") or []:
            inner = m.get("media") if isinstance(m, dict) else None
            if inner:
                items.append(extract_media(inner))
    return {
        "items": items,
        "next_max_id": resp.get("next_max_id") or grid.get("next_max_id"),
        "has_more": bool(resp.get("has_more") or grid.get("more_available")),
    }


def from_fbsearch_accounts(resp: dict) -> dict:
    """/v2/fbsearch/accounts → {users, page_token, has_more}."""
    return {
        "users": [extract_user_brief(u) for u in resp.get("users") or []],
        "page_token": resp.get("page_token"),
        "has_more": bool(resp.get("has_more")),
    }


def from_user_full(resp: dict) -> dict:
    """/v2/user/by/id or /v2/user/by/username → user dict."""
    user = resp.get("user") or {}
    return extract_user_full(user)


def from_media_info(resp: dict) -> dict:
    """/v2/media/info/by/code or /by/url or /by/id → media dict."""
    media = resp.get("media_or_ad") or resp.get("media") or {}
    out = extract_media(media)
    if media.get("carousel_media"):
        out["carousel_items"] = extract_carousel_items(media)
    return out


def from_comments(resp: dict, limit: int = 30) -> dict:
    """/v2/media/comments → {comments[], next_min_id, total}."""
    inner = resp.get("response") or resp
    comments_raw = inner.get("comments") or []
    out_comments = []
    for c in comments_raw:
        user = c.get("user") or {}
        out_comments.append({
            "text": c.get("text"),
            "like_count": c.get("comment_like_count") or c.get("like_count") or 0,
            "reply_count": c.get("child_comment_count") or 0,
            "username": user.get("username"),
            "is_verified": user.get("is_verified"),
            "created_at": _ts_to_iso(c.get("created_at")),
            "did_report_as_spam": c.get("did_report_as_spam"),
        })
    # Sort by likes descending, take top N
    out_comments.sort(key=lambda x: x.get("like_count") or 0, reverse=True)
    return {
        "total_in_response": len(comments_raw),
        "total_on_post": inner.get("comment_count"),
        "comments": out_comments[:limit],
        "next_min_id": inner.get("next_min_id") or resp.get("next_page_id"),
    }


def from_user_clips(resp: dict) -> dict:
    """/v2/user/clips → {items[], next_page_id}."""
    inner = resp.get("response") or resp
    items_raw = inner.get("items") or []
    items = []
    for it in items_raw:
        m = it.get("media") if isinstance(it, dict) else None
        if m:
            items.append(extract_media(m))
    return {
        "items": items,
        "next_page_id": resp.get("next_page_id") or inner.get("next_page_id"),
    }


def from_hashtag_chunk(resp: Any) -> dict:
    """/v1/hashtag/medias/top/recent/chunk and /v1/hashtag/medias/clips/chunk
    → both return [items[], next_token].
    """
    if isinstance(resp, list) and len(resp) >= 1:
        items_raw = resp[0] or []
        next_token = resp[1] if len(resp) > 1 else None
        return {
            "items": [extract_media(m) for m in items_raw],
            "next_max_id": next_token,
        }
    return {"items": [], "next_max_id": None}


def from_suggested_profiles(resp: dict) -> dict:
    """/v2/user/suggested/profiles → {users[]}."""
    return {
        "users": [extract_user_brief(u) for u in resp.get("users") or []],
    }


def from_gql_user_medias(resp: dict) -> dict:
    """/gql/user/medias (flat=true) → {items[], next_max_id, more_available}."""
    items = []
    for item in resp.get("items") or []:
        m = extract_media(item)
        if item.get("carousel_media"):
            m["carousel_items"] = extract_carousel_items(item)
        items.append(m)
    return {
        "items": items,
        "next_max_id": resp.get("next_max_id"),
        "more_available": bool(resp.get("more_available")),
    }
