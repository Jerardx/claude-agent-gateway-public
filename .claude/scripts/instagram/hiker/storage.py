"""Save Instagram findings under research/instagram/."""
import json
from datetime import datetime
from pathlib import Path

from .config import BLOGGERS_DIR, POSTS_DIR, SEARCHES_DIR


def _safe_name(s: str) -> str:
    return "".join(c if c.isalnum() or c in "._-" else "_" for c in str(s))[:120]


def save_search(topic: str, command: str, markdown: str, raw_meta: dict | None = None) -> Path:
    """Save a search result as markdown in searches/."""
    today = datetime.now().strftime("%Y-%m-%d")
    name = f"{today}__{_safe_name(command)}__{_safe_name(topic)}.md"
    path = SEARCHES_DIR / name
    header = f"# Поиск: `{command}` — «{topic}»\n\n_Сохранено {datetime.now().isoformat(timespec='seconds')}_\n\n"
    if raw_meta:
        header += "```json\n" + json.dumps(raw_meta, ensure_ascii=False, indent=2) + "\n```\n\n"
    path.write_text(header + markdown, encoding="utf-8")
    return path


def save_blogger(username: str, markdown: str) -> Path:
    """Save/overwrite blogger dossier."""
    path = BLOGGERS_DIR / f"{_safe_name(username)}.md"
    stamp = f"\n\n---\n_Обновлено: {datetime.now().isoformat(timespec='seconds')}_\n"
    path.write_text(markdown + stamp, encoding="utf-8")
    return path


def post_dir(code: str) -> Path:
    """Return (and create) the directory for a post analysis."""
    p = POSTS_DIR / _safe_name(code)
    (p / "media").mkdir(parents=True, exist_ok=True)
    return p


def save_post_analysis(code: str, filename: str, content: str) -> Path:
    """Save a file inside the post's analysis folder."""
    pd = post_dir(code)
    path = pd / filename
    path.write_text(content, encoding="utf-8")
    return path
