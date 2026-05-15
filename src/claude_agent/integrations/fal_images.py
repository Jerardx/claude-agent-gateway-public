"""Fal.ai integration — generate Wildberries product card images via GPT Image 2.

This module wraps the ``openai/gpt-image-2/edit`` endpoint (OpenAI's GPT
Image 2 edit pipeline, hosted on fal.ai) with the fixed knobs we want for
WB product cards: vertical 3:4 aspect (768×1024), ``quality=low`` (cheap
iteration tier), and a single reference image (the product photo the
operator sent) passed via ``image_urls`` as a one-element list.

The edit pipeline is specifically what we want for WB cards: it
preserves the product's label/text/details exactly and only restyles
the surrounding context (background, lighting, composition).

Authentication
--------------

The wrapper reads the API key from one of these env vars (in order):

1. ``FAL_API_KEY`` — the project convention; this is what lives in
   ``.env`` for ClaudeAgent.
2. ``FAL_KEY`` — the variable name the underlying ``fal-client`` library
   reads natively.

If ``FAL_API_KEY`` is set but ``FAL_KEY`` is not, the wrapper copies the
value across so the library's default credential resolution works.

Usage
-----

    >>> from claude_agent.integrations.fal_images import generate_product_image
    >>>
    >>> # Single call — reference photo + prompt → saved PNG path
    >>> out = generate_product_image(
    ...     "data/inbox/headphones.jpg",
    ...     "Studio product photo on a clean light-grey backdrop, "
    ...     "soft top-down lighting, no props, sharp focus on the case.",
    ... )
    >>> print(out)
    PosixPath('.../generated/gpt_image2_20260515_165230.png')

    >>> # Custom output directory & filename
    >>> generate_product_image(
    ...     "headphones.jpg",
    ...     "Lifestyle shot: hand holding the case against a sunset.",
    ...     out_dir="data/wb_cards/sku123",
    ...     out_name="lifestyle_1.png",
    ... )

    >>> # Batch (one call per prompt) — useful when generating a full card set
    >>> for prompt in main_shot, lifestyle, detail, infographic:
    ...     generate_product_image("ref.jpg", prompt, out_dir="cards/sku123")

CLI demo (``python -m claude_agent.integrations.fal_images``)
"""
from __future__ import annotations

import os
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

__all__ = [
    "generate_product_image",
    "FalImageError",
    "MODEL_ID",
    "IMAGE_SIZE",
    "QUALITY",
]


# ── Fixed parameters per the operator's spec ──────────────────────────────

# Edit endpoint: takes one or more reference images via ``image_urls`` and
# preserves their content (labels, text, product details) while restyling
# the surrounding context per ``prompt``. Verified working in practice —
# the bare ``fal-ai/gpt-image-2`` text-to-image variant doesn't preserve
# the label, which is what WB cards need.
MODEL_ID = "openai/gpt-image-2/edit"

# Vertical 3:4 — closest fal preset to WB's required 3:4 / 900×1200 grid.
# 768×1024 is the standard portrait_4_3 preset (same aspect, 16-multiple).
IMAGE_SIZE = "portrait_4_3"

# "low" quality — cheapest tier; per spec we never bump this from the
# wrapper. If you need higher fidelity, call ``fal_client.subscribe``
# directly with quality="high".
QUALITY = "low"


# ── Errors ────────────────────────────────────────────────────────────────


class FalImageError(RuntimeError):
    """Raised on fal.ai API failure or missing credentials."""


# ── Credentials ───────────────────────────────────────────────────────────


def _ensure_credentials() -> None:
    """Make sure ``FAL_KEY`` is set in env before ``fal_client`` reads it.

    The ``fal-client`` library only looks at ``FAL_KEY``. We honour the
    project's ``FAL_API_KEY`` convention by mirroring it across when the
    library's expected variable is absent.
    """
    if os.environ.get("FAL_KEY"):
        return
    fallback = os.environ.get("FAL_API_KEY")
    if fallback:
        os.environ["FAL_KEY"] = fallback
        return
    raise FalImageError(
        "FAL credentials not found. Set FAL_API_KEY (project convention) "
        "or FAL_KEY (fal-client native) in your .env."
    )


# ── Main entrypoint ───────────────────────────────────────────────────────


def generate_product_image(
    image_path: str | Path,
    prompt: str,
    *,
    out_dir: str | Path = "generated",
    out_name: str | None = None,
    on_progress: Any = None,
) -> Path:
    """Run GPT Image 2 (image-to-image) against a reference photo.

    Parameters
    ----------
    image_path
        Path to the local reference photo (the product the agent received
        from the operator). Uploaded to fal's CDN once before the call.
    prompt
        Free-form description of the *generated* image. The reference
        photo anchors the subject; the prompt controls everything else
        (lighting, composition, background, mood).
    out_dir
        Directory where the downloaded result is saved. Created if it
        doesn't exist. Default: ``./generated``.
    out_name
        Optional explicit filename for the saved image. Default:
        ``gpt_image2_<UTC timestamp>.png``.
    on_progress
        Optional callback fired on each progress event from fal's queue
        (``fal_client.InProgress`` etc.). Signature: ``(event) -> None``.

    Returns
    -------
    Path
        Absolute path to the saved image file.

    Raises
    ------
    FalImageError
        On missing credentials, upload failure, API error, or a response
        with no ``images`` array.
    FileNotFoundError
        If ``image_path`` doesn't exist on disk.

    Notes
    -----
    Fixed parameters baked in (matching the operator's spec for WB cards):
        * model: ``openai/gpt-image-2/edit``
        * quality: ``low``
        * image_size: ``portrait_4_3`` (768×1024, vertical 3:4)
        * image_urls: ``[<uploaded reference>]`` (one-element list)
        * num_images: 1
        * output_format: ``png``
    """
    _ensure_credentials()

    # Import lazily so unit tests / non-image flows don't pay the cost.
    import fal_client

    ref = Path(image_path).expanduser().resolve()
    if not ref.exists():
        raise FileNotFoundError(f"reference image not found: {ref}")

    # Step 1: upload reference photo so the model can fetch it from fal CDN.
    try:
        image_url = fal_client.upload_file(str(ref))
    except Exception as e:  # noqa: BLE001
        raise FalImageError(f"fal upload failed: {type(e).__name__}: {e}") from e

    # Step 2: submit the editing job and wait for completion. Progress
    # events flow through ``on_queue_update``; we forward them to the
    # caller's callback if provided.
    def _queue_cb(event: Any) -> None:
        if on_progress is not None:
            try:
                on_progress(event)
            except Exception:  # noqa: BLE001
                pass  # Don't let observer bugs break the generation.

    try:
        result: dict[str, Any] = fal_client.subscribe(
            MODEL_ID,
            arguments={
                "prompt": prompt,
                "image_urls": [image_url],
                "image_size": IMAGE_SIZE,
                "quality": QUALITY,
                "num_images": 1,
                "output_format": "png",
            },
            with_logs=False,
            on_queue_update=_queue_cb,
        )
    except Exception as e:  # noqa: BLE001
        raise FalImageError(f"fal subscribe failed: {type(e).__name__}: {e}") from e

    images = (result or {}).get("images") or []
    if not images:
        raise FalImageError(f"fal returned no images. Full response: {result!r}")
    out_url = images[0].get("url")
    if not out_url:
        raise FalImageError(f"fal response missing image url. Got: {images[0]!r}")

    # Step 3: download the hosted PNG to ``out_dir/out_name``.
    out_dir_path = Path(out_dir).expanduser()
    out_dir_path.mkdir(parents=True, exist_ok=True)
    if out_name is None:
        ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        out_name = f"gpt_image2_{ts}.png"
    out_path = (out_dir_path / out_name).resolve()

    try:
        with urllib.request.urlopen(out_url, timeout=60) as resp:
            out_path.write_bytes(resp.read())
    except Exception as e:  # noqa: BLE001
        raise FalImageError(
            f"failed to download generated image from {out_url}: "
            f"{type(e).__name__}: {e}"
        ) from e

    return out_path


# ── CLI demo ──────────────────────────────────────────────────────────────


def _demo() -> int:
    """Tiny smoke-test entrypoint.

    Run with a reference photo path and a prompt::

        python -m claude_agent.integrations.fal_images \\
            data/inbox/headphones.jpg \\
            "Studio product shot on neutral grey, soft lighting"
    """
    import argparse
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("image", help="Path to reference product photo")
    ap.add_argument("prompt", help="Text prompt for the generated image")
    ap.add_argument("--out-dir", default="generated")
    ap.add_argument("--out-name", default=None)
    args = ap.parse_args()

    try:
        path = generate_product_image(
            args.image,
            args.prompt,
            out_dir=args.out_dir,
            out_name=args.out_name,
            on_progress=lambda ev: print(f"  [{type(ev).__name__}]", flush=True),
        )
    except FalImageError as e:
        print(f"FAIL: {e}", file=sys.stderr)
        return 1
    print(f"OK: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_demo())
