from __future__ import annotations

from unittest.mock import patch

from claude_agent.tools import mcp_setup
from claude_agent.tools.mcp_setup import build_mcp_servers


def test_empty_returns_none():
    assert build_mcp_servers(None) is None
    assert build_mcp_servers([]) is None


def test_unknown_returns_none_with_warning():
    # Default registry is empty — every name is "unknown".
    assert build_mcp_servers(["bogus", "fake"]) is None


def test_registered_server_is_resolved():
    fake_server = {"command": "node", "args": ["/tmp/x.js"]}
    with patch.dict(mcp_setup._REGISTRY, {"my_server": fake_server}, clear=False):
        cfg = build_mcp_servers(["my_server"])
        assert cfg is not None
        assert cfg["my_server"] == fake_server


def test_known_and_unknown_mixed():
    fake_server = {"command": "node", "args": ["/tmp/x.js"]}
    with patch.dict(mcp_setup._REGISTRY, {"my_server": fake_server}, clear=False):
        cfg = build_mcp_servers(["my_server", "no-such-server"])
        assert cfg == {"my_server": fake_server}


def test_case_insensitive():
    fake_server = {"command": "node", "args": ["/x.js"]}
    with patch.dict(mcp_setup._REGISTRY, {"my_server": fake_server}, clear=False):
        cfg = build_mcp_servers(["MY_SERVER", "My_Server"])
        assert cfg is not None
        assert "my_server" in cfg
