"""Markdown formatters for compact output that Claude reads."""
from typing import Any


def _fmt_num(n: int | float | None) -> str:
    if n is None:
        return "—"
    if isinstance(n, float):
        return f"{n:.2%}" if n < 1 else f"{n:.2f}"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def _fmt_caption(text: str | None, limit: int = 140) -> str:
    if not text:
        return ""
    text = text.replace("\n", " ").strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def _type_emoji(media: dict) -> str:
    pt = media.get("product_type") or ""
    t = media.get("type") or ""
    if pt == "clips" or t == "video":
        return "📹"
    if t == "carousel":
        return "🖼"
    return "📷"


def format_media_list(items: list[dict], title: str = "Posts") -> str:
    """Render a list of compact media dicts as markdown."""
    if not items:
        return f"## {title}\n\n_Ничего не найдено._\n"
    out = [f"## {title} ({len(items)})", ""]
    for i, m in enumerate(items, 1):
        emoji = _type_emoji(m)
        u = m.get("user") or {}
        username = u.get("username") or "?"
        verified = " ✓" if u.get("is_verified") else ""
        plays = _fmt_num(m.get("play_count"))
        likes = _fmt_num(m.get("like_count"))
        comments = _fmt_num(m.get("comment_count"))
        er = _fmt_num(m.get("er"))
        dur = m.get("video_duration")
        dur_str = f" · {int(dur)}s" if dur else ""
        date = m.get("taken_at") or "—"
        cap = _fmt_caption(m.get("caption"))
        url = m.get("url") or "—"
        out.append(f"{i}. {emoji} @{username}{verified} · {date}{dur_str}")
        out.append(f"   ▶️ {plays} · ❤️ {likes} · 💬 {comments} · ER {er}")
        if cap:
            out.append(f"   _{cap}_")
        out.append(f"   {url}")
        out.append("")
    return "\n".join(out)


def format_user_full(u: dict) -> str:
    """Render a profile dict as markdown."""
    if not u or not u.get("username"):
        return "_Профиль не найден._\n"
    verified = " ✓" if u.get("is_verified") else ""
    private = " 🔒" if u.get("is_private") else ""
    biz = " 💼" if u.get("is_business") else ""
    lines = [
        f"## 👤 @{u['username']}{verified}{private}{biz}",
        f"**{u.get('full_name') or ''}**",
        "",
        f"- Подписчики: **{_fmt_num(u.get('follower_count'))}**",
        f"- Подписки: {_fmt_num(u.get('following_count'))}",
        f"- Постов: {_fmt_num(u.get('media_count'))}",
    ]
    if u.get("category") or u.get("account_category"):
        lines.append(f"- Категория: {u.get('category') or u.get('account_category')}")
    if u.get("biography"):
        bio = u["biography"].replace("\n", " ").strip()
        lines.append(f"- Био: _{bio[:200]}_")
    if u.get("external_url"):
        lines.append(f"- Ссылка: {u['external_url']}")
    if u.get("public_email"):
        lines.append(f"- Email: {u['public_email']}")
    lines.append(f"- Профиль: {u.get('url') or '—'}")
    lines.append("")
    return "\n".join(lines)


def format_users_list(users: list[dict], title: str = "Bloggers") -> str:
    if not users:
        return f"## {title}\n\n_Ничего не найдено._\n"
    out = [f"## {title} ({len(users)})", ""]
    for i, u in enumerate(users, 1):
        verified = " ✓" if u.get("is_verified") else ""
        private = " 🔒" if u.get("is_private") else ""
        followers = _fmt_num(u.get("follower_count")) if u.get("follower_count") is not None else "—"
        out.append(f"{i}. @{u.get('username')}{verified}{private} — {u.get('full_name') or ''}")
        if u.get("follower_count") is not None:
            out.append(f"   Подписчики: {followers}")
        if u.get("category"):
            out.append(f"   Категория: {u.get('category')}")
        out.append(f"   {u.get('url') or '—'}")
        out.append("")
    return "\n".join(out)


def format_post_detail(m: dict) -> str:
    """Full detail of a single post."""
    if not m:
        return "_Пост не найден._\n"
    u = m.get("user") or {}
    verified = " ✓" if u.get("is_verified") else ""
    emoji = _type_emoji(m)
    lines = [
        f"## {emoji} Пост @{u.get('username')}{verified}",
        f"**Дата:** {m.get('taken_at') or '—'}",
        f"**Тип:** {m.get('product_type') or m.get('type')}",
        f"**Длительность:** {int(m['video_duration'])}s" if m.get("video_duration") else "",
        "",
        "**Метрики:**",
        f"- ▶️ Просмотры: {_fmt_num(m.get('play_count'))}",
        f"- ❤️ Лайки: {_fmt_num(m.get('like_count'))}",
        f"- 💬 Комментарии: {_fmt_num(m.get('comment_count'))}",
        f"- 🔁 Репосты: {_fmt_num(m.get('reshare_count'))}",
        f"- 📊 ER: {_fmt_num(m.get('er'))}",
    ]
    lines = [l for l in lines if l != ""]
    lines.append("")
    if m.get("carousel_count"):
        lines.append(f"**Карусель:** {m['carousel_count']} слайдов")
        for it in m.get("carousel_items") or []:
            lines.append(f"  - #{it['index']} ({it['type']}) — {it.get('image_url') or it.get('video_url') or ''}")
        lines.append("")
    if m.get("caption"):
        lines.append("**Подпись:**")
        lines.append(f"> {m['caption']}")
        lines.append("")
    if m.get("music"):
        mu = m["music"]
        lines.append("**Музыка:**")
        if mu.get("is_original"):
            lines.append(f"- Оригинальный звук от @{mu.get('artist') or u.get('username')}")
        else:
            lines.append(f"- {mu.get('title') or '—'} · {mu.get('artist') or '—'}")
        if mu.get("is_trending"):
            lines.append("- 🔥 Трендовый звук")
        lines.append("")
    lines.append(f"**Ссылка:** {m.get('url') or '—'}")
    if m.get("video_url"):
        lines.append(f"**Видео URL:** {m['video_url'][:120]}...")
    lines.append("")
    return "\n".join(lines)


def format_user_posts_list(items: list[dict], title: str = "Posts") -> str:
    """User posts with carousel slide image URLs for analysis."""
    if not items:
        return f"## {title}\n\n_Ничего не найдено._\n"
    out = [f"## {title} ({len(items)})", ""]
    for i, m in enumerate(items, 1):
        emoji = _type_emoji(m)
        likes = _fmt_num(m.get("like_count"))
        comments = _fmt_num(m.get("comment_count"))
        reshares = _fmt_num(m.get("reshare_count"))
        plays = m.get("play_count")
        date = m.get("taken_at") or "—"
        cap = _fmt_caption(m.get("caption"))
        url = m.get("url") or "—"
        cc = m.get("carousel_count")
        cc_str = f" · {cc} slides" if cc else ""

        out.append(f"{i}. {emoji} {date}{cc_str}")
        metrics = f"❤️ {likes} · 💬 {comments} · 🔁 {reshares}"
        if plays:
            metrics = f"▶️ {_fmt_num(plays)} · " + metrics
        out.append(f"   {metrics}")
        if cap:
            out.append(f"   _{cap}_")
        out.append(f"   {url}")
        if m.get("carousel_items"):
            for ci in m["carousel_items"]:
                img = ci.get("image_url") or ci.get("video_url") or "—"
                out.append(f"   slide {ci['index']} ({ci['type']}): {img}")
        out.append("")
    return "\n".join(out)


def format_comments(data: dict) -> str:
    comments = data.get("comments") or []
    total = data.get("total_on_post") or len(comments)
    if not comments:
        return "_Нет комментариев._\n"
    lines = [f"## 💬 Комментарии (топ {len(comments)} из {total})", ""]
    for i, c in enumerate(comments, 1):
        v = " ✓" if c.get("is_verified") else ""
        likes = _fmt_num(c.get("like_count"))
        replies = c.get("reply_count") or 0
        rep_str = f" · ↩️ {replies}" if replies else ""
        lines.append(f"{i}. @{c.get('username')}{v} — ❤️ {likes}{rep_str}")
        text = (c.get("text") or "").replace("\n", " ").strip()
        lines.append(f"   _{text[:300]}_")
        lines.append("")
    return "\n".join(lines)
