"""Regression tests: Ctrl+C / timeout handling upon MCP invocation (2026-12-17).

Gaps closed (code review 2026-12-17):
1. Stale responses: neither SSE nor stdio matched response id to request id —
   a response to an interrupted/abandoned call was consumed by the NEXT call
   as its own result. Both transports now drain non-matching ids.
2. stdio reads had no timeout at all — stdout.readline() blocked forever on a
   hung server and Ctrl+C couldn't break the wait. A daemon reader thread +
   timed queue wait makes calls interruptible and bounded by `timeout`.
3. Ctrl+C (KeyboardInterrupt) propagates out of MCPTool.execute to the
   feedback loop — consistent with image_analysis and the global design
   (execute_tool catches Exception/SystemExit only).
"""
import json
import queue
import sys
import time

import pytest

from ollama_agent.tools.mcp import (
    MCPConnectionError,
    MCPError,
    MCPTool,
    SSETransport,
    StdioTransport,
)


# ── SSE: id matching over the response queue ────────────────────────────

class _FakePostResponse:
    def raise_for_status(self):
        pass

    def json(self):
        raise ValueError("no inline response")  # force the queue path


class _FakeSession:
    def __init__(self):
        self.payloads = []

    def post(self, url, json=None, timeout=None):
        self.payloads.append(json)
        return _FakePostResponse()


def _sse_with_queue(monkeypatch, items, timeout=1):
    monkeypatch.setattr("ollama_agent.tools.mcp.uuid.uuid4", lambda: "req-1")
    t = SSETransport("http://x/sse", "test", timeout=timeout)
    t.message_url = "http://x/messages/"
    t._session = _FakeSession()
    t._response_queue = queue.Queue()
    for it in items:
        t._response_queue.put(it)
    return t


class TestSSEIdMatching:
    def test_stale_response_drained_correct_one_returned(self, monkeypatch):
        t = _sse_with_queue(monkeypatch, [
            {"jsonrpc": "2.0", "id": "abandoned-0", "result": {"stale": True}},
            {"jsonrpc": "2.0", "id": "req-1",
             "result": {"content": [{"type": "text", "text": "fresh"}]}},
        ])
        result = t._send_request("tools/call", {"name": "x", "arguments": {}})
        assert result == {"content": [{"type": "text", "text": "fresh"}]}

    def test_only_stale_present_times_out(self, monkeypatch):
        # Old behavior: the stale response was returned as THIS call's result
        t = _sse_with_queue(monkeypatch, [
            {"jsonrpc": "2.0", "id": "abandoned-0", "result": {"stale": True}},
        ], timeout=0.2)
        with pytest.raises(MCPConnectionError, match="did not respond"):
            t._send_request("tools/call", {})

    def test_idless_response_still_accepted(self, monkeypatch):
        # Servers that omit the id keep old behavior — accepted, not drained
        t = _sse_with_queue(monkeypatch, [
            {"jsonrpc": "2.0", "result": {"content": []}},
        ])
        result = t._send_request("tools/call", {})
        assert result == {"content": []}


# ── stdio: id matching + timed queue wait (no real process) ──────────────

class _FakeStdin:
    def write(self, b):
        pass

    def flush(self):
        pass


class _FakeProcess:
    def __init__(self):
        self.stdin = _FakeStdin()
        self.stdout = None
        self.stderr = None

    def poll(self):
        return None


def _stdio_with_queue(items, timeout=1):
    t = StdioTransport("fake", name="test", timeout=timeout)
    t._process = _FakeProcess()
    t._response_queue = queue.Queue()
    for it in items:
        t._response_queue.put(it)
    return t


class TestStdioQueueWait:
    def test_stale_drained(self):
        t = _stdio_with_queue([
            {"jsonrpc": "2.0", "id": 99, "result": {"stale": True}},
            {"jsonrpc": "2.0", "id": 7,
             "result": {"content": [{"type": "text", "text": "ok"}]}},
        ])
        result = t._send_and_receive(
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {}})
        assert result == {"content": [{"type": "text", "text": "ok"}]}

    def test_timeout_enforced(self):
        # Old code blocked forever on readline(); now bounded by timeout
        t = _stdio_with_queue([], timeout=0.2)
        start = time.monotonic()
        with pytest.raises(MCPConnectionError, match="did not respond"):
            t._send_and_receive({"jsonrpc": "2.0", "id": 1, "method": "x", "params": {}})
        assert time.monotonic() - start < 5

    def test_reader_exception_raised(self):
        t = _stdio_with_queue([MCPConnectionError("closed connection. stderr: boom")])
        with pytest.raises(MCPConnectionError, match="boom"):
            t._send_and_receive({"jsonrpc": "2.0", "id": 1, "method": "x", "params": {}})

    def test_error_response_raises_mcp_error(self):
        t = _stdio_with_queue([
            {"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "nope"}},
        ])
        with pytest.raises(MCPError, match="-32601"):
            t._send_and_receive({"jsonrpc": "2.0", "id": 1, "method": "x", "params": {}})


# ── stdio end-to-end with a real subprocess server ──────────────────────

_SERVER_CODE = r"""
import sys, json
for line in sys.stdin:
    try:
        req = json.loads(line)
    except Exception:
        continue
    rid = req.get("id")
    if rid is None:
        continue  # notification — nothing to answer
    method = req.get("method")
    if method == "initialize":
        result = {"protocolVersion": "2025-03-26", "capabilities": {},
                  "serverInfo": {"name": "test"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "echo", "description": "echo",
                             "inputSchema": {"type": "object"}}]}
    elif method == "tools/call":
        result = {"content": [{"type": "text", "text": "hello from server"}]}
    else:
        result = None
    if result is None:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid,
                                     "error": {"code": -32601, "message": "unknown"}}) + "\n")
    else:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}) + "\n")
    sys.stdout.flush()
"""

_HANGING_SERVER_CODE = r"""
import sys, json, time
for line in sys.stdin:
    try:
        req = json.loads(line)
    except Exception:
        continue
    rid = req.get("id")
    if rid is None:
        continue
    if req.get("method") == "initialize":
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid,
            "result": {"protocolVersion": "2025-03-26", "capabilities": {},
                       "serverInfo": {"name": "hang"}}}) + "\n")
        sys.stdout.flush()
    else:
        time.sleep(3600)  # hang: never answers
"""


class TestStdioEndToEnd:
    def test_call_tool_roundtrip(self):
        t = StdioTransport(sys.executable, args=["-c", _SERVER_CODE],
                            name="e2e", timeout=15)
        try:
            t.connect()
            tools = t.list_tools()
            assert tools and tools[0]["name"] == "echo"
            result = t.call_tool("echo", {})
            assert result["content"][0]["text"] == "hello from server"
        finally:
            t.close()

    def test_hanging_server_times_out(self):
        # Old behavior: blocked forever on readline(). Now: MCPConnectionError
        # after `timeout` seconds, and close() still reaps the process.
        t = StdioTransport(sys.executable, args=["-c", _HANGING_SERVER_CODE],
                           name="hang", timeout=1)
        try:
            t.connect()
            start = time.monotonic()
            with pytest.raises(MCPConnectionError, match="did not respond"):
                t.call_tool("echo", {})
            assert time.monotonic() - start < 10
        finally:
            t.close()


# ── Ctrl+C semantics through MCPTool ───────────────────────────────────

class TestKeyboardInterruptPropagation:
    def test_ki_propagates_out_of_execute(self):
        class _KiTransport:
            def call_tool(self, tool_name, arguments):
                raise KeyboardInterrupt

            def reconnect(self):
                raise AssertionError("reconnect must not run for KI")

        tool = MCPTool("mcp_x_y", "y", {}, "x", _KiTransport())
        with pytest.raises(KeyboardInterrupt):
            tool.execute({}, workdir=None)

    def test_connection_error_retries_once(self):
        class _FlakyTransport:
            def __init__(self):
                self.calls = 0

            def call_tool(self, tool_name, arguments):
                self.calls += 1
                if self.calls == 1:
                    raise MCPConnectionError("lost")
                return {"content": [{"type": "text", "text": "recovered"}]}

            def reconnect(self):
                return True

        tool = MCPTool("mcp_x_y", "y", {}, "x", _FlakyTransport())
        out = tool.execute({}, workdir=None)
        assert "recovered" in out
