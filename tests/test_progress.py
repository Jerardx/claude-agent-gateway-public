from __future__ import annotations

import time

from claude_agent.runner.progress import ProgressState, render_progress


def _state(**overrides):
    s = ProgressState()
    for k, v in overrides.items():
        setattr(s, k, v)
    return s


def test_basic_elapsed_only():
    s = _state()
    out = render_progress(s, mode="progress")
    assert out.startswith("⏳ working —")


def test_thinking_shown_in_progress_mode():
    s = _state(last_thinking="Looking at kb/registration")
    out = render_progress(s, mode="progress")
    assert "💭" in out and "kb/registration" in out


def test_thinking_hidden_in_partial_mode():
    s = _state(last_thinking="hidden text")
    out = render_progress(s, mode="partial")
    assert "💭" not in out
    assert "hidden text" not in out


def test_tools_aggregated_in_progress():
    s = _state(tools_used=["Read", "Read", "Bash", "Read"])
    out = render_progress(s, mode="progress")
    assert "Read ×3" in out
    assert "Bash" in out


def test_tools_count_only_in_partial():
    s = _state(tools_used=["Read", "Bash", "Edit"])
    out = render_progress(s, mode="partial")
    assert "tool calls: 3" in out


def test_todos_progress_bar():
    todos = [
        {"content": "task1", "status": "completed"},
        {"content": "task2", "status": "completed"},
        {"content": "task3", "status": "in_progress"},
        {"content": "task4", "status": "pending"},
    ]
    out = render_progress(_state(todos=todos), mode="progress")
    assert "2/4" in out
    assert "[→] task3" in out


def test_todos_show_pending_when_no_in_progress():
    todos = [
        {"content": "done1", "status": "completed"},
        {"content": "next1", "status": "pending"},
    ]
    out = render_progress(_state(todos=todos), mode="progress")
    assert "[ ] next1" in out


def test_todos_hidden_in_partial_mode():
    todos = [{"content": "x", "status": "in_progress"}]
    out = render_progress(_state(todos=todos), mode="partial")
    assert "📋" not in out


def test_subagents_progress_only():
    s = _state(subagents=["research kb", "summarize"])
    out_p = render_progress(s, mode="progress")
    out_pa = render_progress(s, mode="partial")
    assert "🤖" in out_p
    assert "summarize" in out_p
    assert "🤖" not in out_pa


def test_subagents_truncated_to_last_three():
    s = _state(subagents=[f"sub-{i}" for i in range(10)])
    out = render_progress(s, mode="progress")
    assert "sub-9" in out
    assert "sub-0" not in out
