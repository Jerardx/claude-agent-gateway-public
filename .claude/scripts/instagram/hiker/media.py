"""Download Instagram media (images, videos) and extract audio with ffmpeg."""
import shutil
import subprocess
import urllib.request
from pathlib import Path


def download(url: str, out_path: Path) -> Path:
    """Download a single URL to out_path. Creates parent dirs."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        url,
        headers={
            "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        },
    )
    with urllib.request.urlopen(req, timeout=60) as r, out_path.open("wb") as f:
        shutil.copyfileobj(r, f)
    return out_path


def extract_audio(video_path: Path, audio_path: Path | None = None) -> Path:
    """Extract MP3 audio from a video using ffmpeg.

    Requires ffmpeg in PATH. Raises RuntimeError if ffmpeg fails.
    """
    if audio_path is None:
        audio_path = video_path.with_suffix(".mp3")
    audio_path.parent.mkdir(parents=True, exist_ok=True)

    if shutil.which("ffmpeg") is None:
        raise RuntimeError(
            "ffmpeg not found in PATH. Install: winget install ffmpeg (Windows) "
            "or apt install ffmpeg (Linux)."
        )

    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel", "error",
        "-i", str(video_path),
        "-vn",
        "-acodec", "libmp3lame",
        "-ab", "128k",
        str(audio_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {res.stderr.strip()}")
    return audio_path


def video_duration_seconds(video_path: Path) -> float | None:
    """Use ffprobe to get duration; returns None on failure."""
    if shutil.which("ffprobe") is None:
        return None
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(video_path),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        return float(res.stdout.strip())
    except Exception:
        return None
