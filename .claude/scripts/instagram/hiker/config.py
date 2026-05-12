"""Configuration for HikerAPI wrapper."""
import os
from pathlib import Path

# Project root = TG_Personal/
PROJECT_ROOT = Path(__file__).resolve().parents[4]

# Where findings are saved (visible to Ivan)
INSTAGRAM_ROOT = PROJECT_ROOT / "data" / "instagram"
BLOGGERS_DIR = INSTAGRAM_ROOT / "bloggers"
POSTS_DIR = INSTAGRAM_ROOT / "posts"
SEARCHES_DIR = INSTAGRAM_ROOT / "searches"
CACHE_DIR = INSTAGRAM_ROOT / "cache"

# HikerAPI
HIKER_BASE = "https://api.hikerapi.com"

# Ensure dirs exist
for d in (BLOGGERS_DIR, POSTS_DIR, SEARCHES_DIR, CACHE_DIR):
    d.mkdir(parents=True, exist_ok=True)


def load_env():
    """Load .env from project root into os.environ (idempotent)."""
    env_path = PROJECT_ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        os.environ.setdefault(k, v)


def get_api_key() -> str:
    load_env()
    key = os.environ.get("HIKERAPI_KEY", "").strip()
    if not key:
        raise RuntimeError(
            "HIKERAPI_KEY is not set. Add it to .env in project root."
        )
    return key
