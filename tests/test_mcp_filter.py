"""Tests for --mcp server filtering (--mcp a,b syntax).

Bare --mcp connects all configured servers; --mcp name1,name2 connects only
the named ones. Unknown names warn and are skipped — never a hard error.
"""

import pytest

from ollama_agent.tools.mcp import MCPManager, parse_mcp_filter


class _FakeTransport:
    def __init__(self, tools):
        self.tools = tools
        self.connected = False

    def connect(self):
        self.connected = True

    def list_tools(self):
        return self.tools


def _write_config(workdir, servers):
    import json
    import os
    with open(os.path.join(workdir, ".ollama_agent.json"), "w", encoding="utf-8") as f:
        json.dump({"mcpServers": servers}, f)


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return str(tmp_path)


def _patch_connect(monkeypatch, tools_by_server):
    """Replace MCPManager._create_transport with a fake returning canned tools."""
    def fake_create(self, server_name, server_config):
        return _FakeTransport(tools_by_server.get(server_name, []))
    monkeypatch.setattr(MCPManager, "_create_transport", fake_create)


def test_bare_flag_connects_all(workdir, monkeypatch):
    _write_config(workdir, {"a": {"url": "http://x/sse"}, "b": {"url": "http://y/sse"}})
    _patch_connect(monkeypatch, {"a": [{"name": "t1"}], "b": [{"name": "t2"}]})
    mgr = MCPManager(workdir=workdir, quiet=True)
    tools = mgr.load_and_connect()
    assert {t.server_name for t in tools} == {"a", "b"}


def test_filter_connects_only_named(workdir, monkeypatch):
    _write_config(workdir, {"a": {"url": "http://x/sse"}, "b": {"url": "http://y/sse"}})
    _patch_connect(monkeypatch, {"a": [{"name": "t1"}], "b": [{"name": "t2"}]})
    mgr = MCPManager(workdir=workdir, quiet=True, server_filter=["a"])
    tools = mgr.load_and_connect()
    assert {t.server_name for t in tools} == {"a"}
    assert len(mgr.transports) == 1


def test_unknown_name_warns_and_skips(workdir, monkeypatch):
    _write_config(workdir, {"a": {"url": "http://x/sse"}})
    _patch_connect(monkeypatch, {"a": [{"name": "t1"}]})
    printed = []
    monkeypatch.setattr("ollama_agent.tools.mcp.agent_print", printed.append)
    mgr = MCPManager(workdir=workdir, quiet=False, server_filter=["a", "typo"])
    tools = mgr.load_and_connect()
    # Named server still connected; unknown one skipped without raising
    assert {t.server_name for t in tools} == {"a"}
    assert any("unknown server 'typo'" in line for line in printed)


def test_all_unknown_returns_empty(workdir, monkeypatch):
    _write_config(workdir, {"a": {"url": "http://x/sse"}})
    _patch_connect(monkeypatch, {"a": [{"name": "t1"}]})
    mgr = MCPManager(workdir=workdir, quiet=True, server_filter=["nope"])
    assert mgr.load_and_connect() == []
    assert mgr.transports == []


def test_filter_respects_enabled_false(workdir, monkeypatch):
    # A filtered-in but disabled server is still skipped (existing behavior)
    _write_config(workdir, {"a": {"url": "http://x/sse", "enabled": False}})
    _patch_connect(monkeypatch, {"a": [{"name": "t1"}]})
    mgr = MCPManager(workdir=workdir, quiet=True, server_filter=["a"])
    assert mgr.load_and_connect() == []


def test_parse_mcp_filter():
    # The CLI hands session a string (nargs="?") — this is the field bug:
    # a string filter fell through to None and ALL servers connected.
    assert parse_mcp_filter("huggingface") == ["huggingface"]
    assert parse_mcp_filter("a,b") == ["a", "b"]
    assert parse_mcp_filter(" a , b ") == ["a", "b"]
    assert parse_mcp_filter("") is None
    assert parse_mcp_filter(",") is None
    assert parse_mcp_filter(True) is None
    assert parse_mcp_filter(False) is None
    assert parse_mcp_filter(None) is None
    assert parse_mcp_filter(["a", "b"]) == ["a", "b"]
    assert parse_mcp_filter(("a",)) == ["a"]


def test_cli_parsing():
    import argparse
    from ollama_agent.cli import main  # noqa: F401 — import check only
    # Reproduce the exact --mcp argument definition to verify argparse behavior
    p = argparse.ArgumentParser()
    p.add_argument("--mcp", nargs="?", const=True, default=False)
    assert p.parse_args([]).mcp is False
    assert p.parse_args(["--mcp"]).mcp is True
    assert p.parse_args(["--mcp", "a,b"]).mcp == "a,b"
    assert p.parse_args(["--mcp=a"]).mcp == "a"
