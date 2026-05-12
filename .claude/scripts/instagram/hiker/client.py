"""HTTP client for HikerAPI: auth, retry, raw cache, light usage log."""
import json
import time
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import HIKER_BASE, CACHE_DIR, get_api_key, INSTAGRAM_ROOT

USAGE_LOG = INSTAGRAM_ROOT / "usage.log"


def _safe(s: str) -> str:
    return "".join(c if c.isalnum() or c in "._-" else "_" for c in str(s))[:120]


def _cache_path(endpoint: str, params: dict) -> Path:
    parts = [endpoint.strip("/").replace("/", "_")]
    for k in sorted(params.keys()):
        parts.append(f"{k}-{_safe(params[k])}")
    name = "__".join(parts) + ".json"
    return CACHE_DIR / name


def _log_call(endpoint: str, params: dict, status: int, cached: bool):
    try:
        with USAGE_LOG.open("a", encoding="utf-8") as f:
            ts = datetime.now().isoformat(timespec="seconds")
            tag = "CACHE" if cached else "API"
            f.write(f"{ts}\t{tag}\t{status}\t{endpoint}\t{json.dumps(params, ensure_ascii=False)}\n")
    except Exception:
        pass


_BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"


class HikerClient:
    def __init__(self, api_key: str | None = None, timeout: int = 30, user_agent: str | None = None):
        self.key = api_key or get_api_key()
        self.timeout = timeout
        self.user_agent = user_agent or "tg-personal-ig/1.0"

    def get(
        self,
        endpoint: str,
        params: dict | None = None,
        *,
        use_cache: bool = True,
        cache_ttl_sec: int | None = None,
        retries: int = 2,
    ) -> Any:
        params = params or {}
        # Drop None values
        params = {k: v for k, v in params.items() if v is not None}

        cache_file = _cache_path(endpoint, params)
        if use_cache and cache_file.exists():
            if cache_ttl_sec is None or (time.time() - cache_file.stat().st_mtime) < cache_ttl_sec:
                _log_call(endpoint, params, 200, cached=True)
                return json.loads(cache_file.read_text(encoding="utf-8"))

        qs = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
        url = f"{HIKER_BASE}{endpoint}"
        if qs:
            url = f"{url}?{qs}"

        req = urllib.request.Request(
            url,
            headers={
                "x-access-key": self.key,
                "accept": "application/json",
                "Accept-Language": "en-US,en;q=0.9",
                "user-agent": self.user_agent,
            },
        )

        last_err = None
        for attempt in range(retries + 1):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    body = resp.read()
                    data = json.loads(body)
                    cache_file.write_bytes(body)
                    _log_call(endpoint, params, resp.status, cached=False)
                    return data
            except urllib.error.HTTPError as e:
                # 4xx — don't retry
                if 400 <= e.code < 500:
                    try:
                        msg = e.read().decode("utf-8", errors="replace")[:300]
                    except Exception:
                        msg = ""
                    _log_call(endpoint, params, e.code, cached=False)
                    raise RuntimeError(f"HikerAPI {e.code} on {endpoint}: {msg}")
                last_err = e
            except (urllib.error.URLError, TimeoutError) as e:
                last_err = e
            time.sleep(1.5 * (attempt + 1))

        raise RuntimeError(f"HikerAPI request failed for {endpoint}: {last_err}")
