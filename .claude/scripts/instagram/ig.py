#!/usr/bin/env python3
"""ig.py — единая точка входа для работы с Instagram через HikerAPI.

Цель — никогда не отдавать в контекст Claude сырой JSON. Все подкоманды
читают сырой ответ HikerAPI, прогоняют через extractors → formatters,
и печатают компактный markdown.

Использование:
  python ig.py search-reels <query> [--limit 12]
  python ig.py search-bloggers <query> [--limit 10] [--enrich]
  python ig.py search-top <query> [--pages 3]
  python ig.py search-hashtag <tag> [--clips-only] [--limit 24]
  python ig.py profile <username|user_id> [--with-clips] [--limit-clips 12]
  python ig.py user-posts <username|user_id> [--type all|carousels|photos|videos] [--limit 20] [--pages 3]
  python ig.py post <code|url>
  python ig.py post-comments <code|url> [--limit 30]
  python ig.py post-track <code|url>
  python ig.py related-bloggers <username|user_id> [--limit 10]
  python ig.py download <url> --out <path>

Опции:
  --format md|json   формат вывода (default: md)
  --no-save          не сохранять находку в data/instagram/
  --no-cache         не использовать кэш HikerAPI
"""
import argparse
import json
import re
import sys
from pathlib import Path

# Make hiker package importable when running as a script
sys.path.insert(0, str(Path(__file__).parent))

from hiker import client as _client_mod
from hiker import extractors as ex
from hiker import formatters as fm
from hiker import storage as st
from hiker import media as mm


def _shortcode_from(value: str) -> str:
    """Accept either a code (e.g. 'DTfLuVcDanx') or a full URL."""
    m = re.search(r"instagram\.com/(?:p|reel|tv)/([A-Za-z0-9_-]+)", value)
    if m:
        return m.group(1)
    return value


def _username_from(value: str) -> str:
    """Strip @ and any URL parts."""
    value = value.strip().lstrip("@")
    m = re.search(r"instagram\.com/([A-Za-z0-9._]+)/?", value)
    if m:
        return m.group(1)
    return value


def _print(text: str, fmt: str, payload: dict | None = None):
    if fmt == "json":
        print(json.dumps(payload or {"text": text}, ensure_ascii=False, indent=2))
    else:
        print(text)


def _resolve_user_id(client: _client_mod.HikerClient, who: str) -> tuple[str | None, dict | None]:
    """Accept username, @username, instagram.com/username, or numeric id.
    Returns (user_id, full_user_dict_or_None).
    """
    who = _username_from(who) if not who.isdigit() else who
    if who.isdigit():
        resp = client.get("/v2/user/by/id", {"id": who})
        u = ex.from_user_full(resp)
        return u.get("pk"), u
    # username path
    resp = client.get("/v2/user/by/username", {"username": who})
    u = ex.from_user_full(resp)
    return u.get("pk"), u


# ----------------- subcommands -----------------

def cmd_search_reels(args, client):
    items_all = []
    next_token = None
    for _ in range(max(1, args.pages)):
        params = {"query": args.query}
        if next_token:
            params["reels_max_id"] = next_token
        resp = client.get("/v2/fbsearch/reels", params)
        page = ex.from_fbsearch_reels(resp)
        items_all.extend(page["items"])
        next_token = page.get("next_max_id")
        if not page.get("has_more") or not next_token:
            break
    # Sort by play_count desc, take top N
    items_all.sort(key=lambda x: x.get("play_count") or 0, reverse=True)
    items = items_all[: args.limit]
    md = fm.format_media_list(items, title=f"Reels: «{args.query}»")
    if not args.no_save:
        st.save_search(args.query, "search-reels", md, raw_meta={"pages": args.pages, "limit": args.limit, "found": len(items_all)})
    _print(md, args.format, {"items": items, "found_total": len(items_all)})


def cmd_search_bloggers(args, client):
    users_all = []
    page_token = None
    for _ in range(max(1, args.pages)):
        params = {"query": args.query}
        if page_token:
            params["page_token"] = page_token
        resp = client.get("/v2/fbsearch/accounts", params)
        page = ex.from_fbsearch_accounts(resp)
        users_all.extend(page["users"])
        page_token = page.get("page_token")
        if not page.get("has_more") or not page_token:
            break
    # Take top N (already sorted by Instagram relevance)
    users = users_all[: args.limit]
    if args.enrich:
        enriched = []
        for u in users:
            try:
                full_resp = client.get("/v2/user/by/username", {"username": u["username"]}, cache_ttl_sec=86400)
                enriched.append(ex.from_user_full(full_resp))
            except Exception as e:
                u["_enrich_error"] = str(e)
                enriched.append(u)
        users = enriched
        # Re-sort by follower_count desc when we have it
        users.sort(key=lambda x: x.get("follower_count") or 0, reverse=True)
    md = fm.format_users_list(users, title=f"Блогеры: «{args.query}»")
    if not args.no_save:
        st.save_search(args.query, "search-bloggers", md, raw_meta={"enriched": args.enrich, "found": len(users_all)})
    _print(md, args.format, {"users": users})


def cmd_search_top(args, client):
    items_all = []
    next_id = None
    for _ in range(max(1, args.pages)):
        params = {"query": args.query}
        if next_id:
            params["next_max_id"] = next_id
        resp = client.get("/v2/fbsearch/topsearch", params)
        page = ex.from_fbsearch_topsearch(resp)
        items_all.extend(page["items"])
        next_id = page.get("next_max_id")
        if not page.get("has_more") or not next_id:
            break
    items_all.sort(key=lambda x: x.get("play_count") or x.get("like_count") or 0, reverse=True)
    items = items_all[: args.limit]
    md = fm.format_media_list(items, title=f"Top search: «{args.query}»")
    if not args.no_save:
        st.save_search(args.query, "search-top", md, raw_meta={"pages": args.pages, "found": len(items_all)})
    _print(md, args.format, {"items": items})


def cmd_search_hashtag(args, client):
    endpoint = "/v1/hashtag/medias/clips/chunk" if args.clips_only else "/v1/hashtag/medias/top/recent/chunk"
    items_all = []
    max_id = None
    for _ in range(max(1, args.pages)):
        params = {"name": args.tag.lstrip("#")}
        if max_id:
            params["max_id"] = max_id
        resp = client.get(endpoint, params)
        page = ex.from_hashtag_chunk(resp)
        items_all.extend(page["items"])
        max_id = page.get("next_max_id")
        if not max_id:
            break
    items_all.sort(key=lambda x: x.get("play_count") or x.get("like_count") or 0, reverse=True)
    items = items_all[: args.limit]
    title = f"#{args.tag.lstrip('#')}" + (" (только Reels)" if args.clips_only else "")
    md = fm.format_media_list(items, title=title)
    if not args.no_save:
        st.save_search(args.tag, "search-hashtag", md, raw_meta={"clips_only": args.clips_only, "found": len(items_all)})
    _print(md, args.format, {"items": items})


def cmd_profile(args, client):
    user_id, user = _resolve_user_id(client, args.who)
    if not user:
        _print(f"_Профиль не найден: {args.who}_", args.format, {})
        return
    out_md = fm.format_user_full(user)
    clips_items = []
    if args.with_clips and user_id:
        try:
            resp = client.get("/v2/user/clips", {"user_id": user_id})
            clips_data = ex.from_user_clips(resp)
            clips_items = clips_data["items"][: args.limit_clips]
            # Compute follower→view ratio per item if we have followers
            for it in clips_items:
                it["fv_ratio"] = ex._follower_view_ratio(it.get("play_count"), user.get("follower_count")) if hasattr(ex, "_follower_view_ratio") else None
            out_md += "\n" + fm.format_media_list(clips_items, title="Последние Reels")
        except Exception as e:
            out_md += f"\n_Не удалось получить Reels: {e}_\n"
    if not args.no_save and user.get("username"):
        st.save_blogger(user["username"], out_md)
    _print(out_md, args.format, {"user": user, "clips": clips_items})


def cmd_post(args, client):
    val = args.code_or_url
    code = _shortcode_from(val)
    # Use by/url if it's a full URL, else by/code
    if val.startswith("http"):
        resp = client.get("/v2/media/info/by/url", {"url": val})
    else:
        resp = client.get("/v2/media/info/by/code", {"code": code})
    media = ex.from_media_info(resp)
    md = fm.format_post_detail(media)
    if not args.no_save and media.get("code"):
        st.save_post_analysis(media["code"], "post.md", md)
    _print(md, args.format, {"media": media})


def cmd_post_comments(args, client):
    val = args.code_or_url
    if val.startswith("http") or len(val) < 20:
        # Need to look up media first to get the proper id
        if val.startswith("http"):
            resp = client.get("/v2/media/info/by/url", {"url": val})
        else:
            resp = client.get("/v2/media/info/by/code", {"code": _shortcode_from(val)})
        media = ex.from_media_info(resp)
        media_id = media.get("id")
        code = media.get("code")
    else:
        media_id = val
        code = None

    if not media_id:
        _print("_Не удалось определить ID поста._", args.format, {})
        return

    cresp = client.get("/v2/media/comments", {"id": media_id})
    data = ex.from_comments(cresp, limit=args.limit)
    md = fm.format_comments(data)
    if not args.no_save and code:
        st.save_post_analysis(code, "comments.md", md)
    _print(md, args.format, data)


def cmd_post_track(args, client):
    val = args.code_or_url
    if val.startswith("http"):
        resp = client.get("/v2/media/info/by/url", {"url": val})
    else:
        resp = client.get("/v2/media/info/by/code", {"code": _shortcode_from(val)})
    media = ex.from_media_info(resp)
    music = media.get("music")
    lines = [f"## 🎵 Музыка в @{(media.get('user') or {}).get('username')}", ""]
    if not music:
        lines.append("_У поста нет музыкальной информации (или это не Reel)._")
    else:
        if music.get("is_original"):
            lines.append(f"- Тип: оригинальный звук от @{music.get('artist') or '—'}")
        else:
            lines.append(f"- Название: **{music.get('title') or '—'}**")
            lines.append(f"- Исполнитель: {music.get('artist') or '—'}")
        if music.get("is_trending"):
            lines.append("- 🔥 **Трендовый звук** — фактор успеха ролика")
        if music.get("audio_id"):
            lines.append(f"- audio_id: `{music['audio_id']}`")
    md = "\n".join(lines) + "\n"
    if not args.no_save and media.get("code"):
        st.save_post_analysis(media["code"], "track.md", md)
    _print(md, args.format, {"music": music})


def cmd_related_bloggers(args, client):
    user_id, user = _resolve_user_id(client, args.who)
    if not user_id:
        _print(f"_Не удалось получить ID для {args.who}._", args.format, {})
        return
    resp = client.get("/v2/user/suggested/profiles", {"user_id": user_id})
    data = ex.from_suggested_profiles(resp)
    users = data["users"][: args.limit]
    if args.enrich:
        enriched = []
        for u in users:
            try:
                full_resp = client.get("/v2/user/by/username", {"username": u["username"]}, cache_ttl_sec=86400)
                enriched.append(ex.from_user_full(full_resp))
            except Exception as e:
                u["_enrich_error"] = str(e)
                enriched.append(u)
        users = enriched
        users.sort(key=lambda x: x.get("follower_count") or 0, reverse=True)
    md = fm.format_users_list(users, title=f"Похожие на @{user.get('username')}")
    if not args.no_save and user.get("username"):
        st.save_search(user["username"], "related-bloggers", md, raw_meta={"enriched": args.enrich})
    _print(md, args.format, {"users": users})


def cmd_user_posts(args, client):
    user_id, user = _resolve_user_id(client, args.who)
    if not user:
        _print(f"_Профиль не найден: {args.who}_", args.format, {})
        return

    # /gql/user/medias requires a browser UA — create a dedicated client instance
    gql_client = _client_mod.HikerClient(
        api_key=client.key,
        user_agent=_client_mod._BROWSER_UA,
    )

    type_filter = {"carousels": "carousel", "photos": "photo", "videos": "video", "all": None}.get(args.type)

    items_all = []
    next_max_id = None
    for _ in range(max(1, args.pages)):
        params = {"user_id": user_id, "flat": "true", "amount": "12"}
        if next_max_id:
            params["max_id"] = next_max_id
        resp = gql_client.get("/gql/user/medias", params)
        page = ex.from_gql_user_medias(resp)
        items_all.extend(page["items"])
        next_max_id = page.get("next_max_id")
        if not page.get("more_available") or not next_max_id:
            break

    if type_filter:
        items_all = [i for i in items_all if i.get("type") == type_filter]
    items = items_all[: args.limit]

    type_label = args.type.capitalize()
    title = f"Посты @{user.get('username')} ({type_label})"
    md = fm.format_user_posts_list(items, title=title)
    if not args.no_save and user.get("username"):
        st.save_blogger(user["username"], md)
    _print(md, args.format, {"user": user, "items": items})


def cmd_download(args, client):
    out = Path(args.out) if args.out else Path.cwd() / "downloaded"
    if out.is_dir() or not out.suffix:
        # Pick a filename from URL
        name = args.url.split("?")[0].rsplit("/", 1)[-1] or "download.bin"
        out = (out if out.is_dir() else Path.cwd()) / name
    path = mm.download(args.url, out)
    print(f"Saved: {path}")
    if args.extract_audio:
        audio = mm.extract_audio(path)
        print(f"Audio: {audio}")


# ----------------- arg parsing -----------------

def build_parser():
    p = argparse.ArgumentParser(prog="ig", description="HikerAPI Instagram wrapper for tg-personal")
    p.add_argument("--format", choices=["md", "json"], default="md")
    p.add_argument("--no-save", action="store_true", help="don't save findings to data/instagram/")
    p.add_argument("--no-cache", action="store_true", help="bypass HikerAPI cache")
    sub = p.add_subparsers(dest="cmd", required=True)

    sr = sub.add_parser("search-reels", help="search reels by free-text query")
    sr.add_argument("query")
    sr.add_argument("--limit", type=int, default=12)
    sr.add_argument("--pages", type=int, default=1)
    sr.set_defaults(func=cmd_search_reels)

    sb = sub.add_parser("search-bloggers", help="search accounts by free-text query")
    sb.add_argument("query")
    sb.add_argument("--limit", type=int, default=10)
    sb.add_argument("--pages", type=int, default=1)
    sb.add_argument("--enrich", action="store_true", help="fetch full profile (follower_count) for each result")
    sb.set_defaults(func=cmd_search_bloggers)

    stp = sub.add_parser("search-top", help="top search (mixed posts/reels)")
    stp.add_argument("query")
    stp.add_argument("--limit", type=int, default=20)
    stp.add_argument("--pages", type=int, default=3)
    stp.set_defaults(func=cmd_search_top)

    sh = sub.add_parser("search-hashtag", help="search by exact hashtag")
    sh.add_argument("tag")
    sh.add_argument("--clips-only", action="store_true")
    sh.add_argument("--limit", type=int, default=24)
    sh.add_argument("--pages", type=int, default=1)
    sh.set_defaults(func=cmd_search_hashtag)

    pr = sub.add_parser("profile", help="full profile (and optional last clips)")
    pr.add_argument("who", help="username, @username, instagram URL, or numeric user_id")
    pr.add_argument("--with-clips", action="store_true")
    pr.add_argument("--limit-clips", type=int, default=12)
    pr.set_defaults(func=cmd_profile)

    po = sub.add_parser("post", help="single post details")
    po.add_argument("code_or_url")
    po.set_defaults(func=cmd_post)

    pc = sub.add_parser("post-comments", help="top comments for a post")
    pc.add_argument("code_or_url")
    pc.add_argument("--limit", type=int, default=30)
    pc.set_defaults(func=cmd_post_comments)

    pt = sub.add_parser("post-track", help="music/track info for a Reel")
    pt.add_argument("code_or_url")
    pt.set_defaults(func=cmd_post_track)

    rb = sub.add_parser("related-bloggers", help="bloggers similar to a given user")
    rb.add_argument("who")
    rb.add_argument("--limit", type=int, default=10)
    rb.add_argument("--enrich", action="store_true")
    rb.set_defaults(func=cmd_related_bloggers)

    up = sub.add_parser("user-posts", help="all posts from a user profile (photos/carousels/videos)")
    up.add_argument("who", help="username, @username, instagram URL, or numeric user_id")
    up.add_argument("--type", choices=["all", "carousels", "photos", "videos"], default="all")
    up.add_argument("--limit", type=int, default=20)
    up.add_argument("--pages", type=int, default=3)
    up.set_defaults(func=cmd_user_posts)

    dl = sub.add_parser("download", help="download a media URL to disk (optionally extract audio)")
    dl.add_argument("url")
    dl.add_argument("--out")
    dl.add_argument("--extract-audio", action="store_true")
    dl.set_defaults(func=cmd_download)

    return p


def main():
    parser = build_parser()
    args = parser.parse_args()
    client = _client_mod.HikerClient()
    if args.no_cache:
        original_get = client.get
        def no_cache_get(endpoint, params=None, **kw):
            kw["use_cache"] = False
            return original_get(endpoint, params, **kw)
        client.get = no_cache_get
    args.func(args, client)


if __name__ == "__main__":
    main()
