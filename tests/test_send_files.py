from __future__ import annotations

from pathlib import Path

import pytest

from claude_agent.bot.sender import _is_safe_to_send


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "kb").mkdir()
    return ws


def _make(path: Path, content: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_accepts_file_inside_workspace_with_allowed_ext(workspace):
    p = _make(workspace / "kb" / "note.md", b"hello")
    assert _is_safe_to_send(str(p), workspace) == p.resolve()


def test_rejects_path_outside_workspace(workspace, tmp_path):
    outside = _make(tmp_path / "outside.md", b"x")
    assert _is_safe_to_send(str(outside), workspace) is None


def test_rejects_path_traversal(workspace, tmp_path):
    # ../../etc/passwd-style relative escape
    rogue = _make(tmp_path / "rogue.md", b"x")
    assert _is_safe_to_send(f"{workspace}/../{rogue.name}", workspace) is None


def test_rejects_disallowed_extension(workspace):
    p = _make(workspace / "danger.exe", b"MZ")
    assert _is_safe_to_send(str(p), workspace) is None


def test_rejects_missing_file(workspace):
    assert _is_safe_to_send(str(workspace / "ghost.md"), workspace) is None


def test_rejects_empty_file(workspace):
    p = _make(workspace / "empty.md", b"")
    assert _is_safe_to_send(str(p), workspace) is None


def test_rejects_directory(workspace):
    d = workspace / "subdir"
    d.mkdir()
    assert _is_safe_to_send(str(d), workspace) is None


def test_accepts_image_extensions(workspace):
    p = _make(workspace / "screenshot.png", b"\x89PNG")
    assert _is_safe_to_send(str(p), workspace) == p.resolve()


def test_accepts_zip(workspace):
    p = _make(workspace / "bundle.zip", b"PK\x03\x04")
    assert _is_safe_to_send(str(p), workspace) == p.resolve()
