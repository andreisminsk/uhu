"""Tests for the pre-flight native-tools probe (session start, /llm rebuild).

Field case 2026-12-18 (fifth report, gpt-6.3-astra): the post-call degrade
landed AFTER the first response was generated — the model, prompted with the
hybrid system prompt (text TOOL: docs stripped) and rejected native schemas,
correctly concluded "the image-analysis tool isn't available in this
session" and fell back to PowerShell. The probe detects the rejection at
session start, before the first user message, so the degrade lands in time.
"""

import pytest


def _make_session(tmp_path, monkeypatch, tools_mode="hybrid", probe_rejects=True):
    """Offline ChatSession whose backend probe rejects (or accepts) tools."""
    import ollama_agent.backends as backends_mod
    import ollama_agent.session as session_mod

    class _FakeBackend:
        def __init__(self, **kw):
            self.kw = kw
            self._tools_dropped = False
            self._tools_schemas = kw.get("tools_schemas")
            self.last_tool_calls = []
            self.last_output_tokens = 0
            self.last_thinking_chars = 0
            self.last_reasoning_tokens = None

        def _call_create(self, messages, stream=False):
            if probe_rejects and self._tools_schemas:
                # Simulate the server rejecting the tools param — the
                # fallback chain strips it and sets the sticky flag
                self._tools_dropped = True
                self._tools_schemas = None
                return "ok"
            return "ok"

    monkeypatch.setattr(backends_mod, "create_backend", lambda **kw: _FakeBackend(**kw))
    s = session_mod.ChatSession(
        host="http://127.0.0.1:8080", model="gpt-6.3-astra",
        ctx_size=131072, stream=False, agent=True, tools=True,
        skills=False, quiet=True, api_type="openai", tools_mode=tools_mode,
        workdir=str(tmp_path))
    return s


def test_probe_degrades_before_first_message(tmp_path, monkeypatch):
    """Session start on a tools-rejecting server: the probe must flip
    solicitation off and rebuild history[0] in text mode BEFORE any user
    message — the first response is generated with the text protocol."""
    s = _make_session(tmp_path, monkeypatch, probe_rejects=True)
    assert s._native_solicit is False
    assert s._native_downgrade is True
    assert s._tools_drop_notified is True
    # history[0] is the TEXT prompt — TOOL: invocation format present
    assert "**TOOL:`read_file`**" in s.history[0]["content"]
    assert "Available tools:" in s.history[0]["content"]
    # No re-injection at session start — no conversation exists yet
    sys_msgs = [m for m in s.history if m["role"] == "system"]
    assert len(sys_msgs) == 1


def test_probe_accepting_server_keeps_native(tmp_path, monkeypatch):
    """Server accepts tools: no degrade, hybrid prompt stays."""
    s = _make_session(tmp_path, monkeypatch, probe_rejects=False)
    assert s._native_solicit is True
    assert s._native_downgrade is False
    assert getattr(s, "_tools_drop_notified", False) is False
    assert "**TOOL:`read_file`**" not in s.history[0]["content"]


def test_probe_skipped_on_ollama_backend(tmp_path, monkeypatch):
    """Native Ollama backends use the /api/tags capability probe instead —
    the pre-flight completion probe must not fire."""
    import ollama_agent.backends as backends_mod
    import ollama_agent.session as session_mod

    probe_calls = []

    class _FakeBackend:
        def __init__(self, **kw):
            self.kw = kw
            self._tools_dropped = False
            self._tools_schemas = kw.get("tools_schemas")
        def _call_create(self, messages, stream=False):
            probe_calls.append(1)
            return "ok"

    monkeypatch.setattr(backends_mod, "create_backend", lambda **kw: _FakeBackend(**kw))
    s = session_mod.ChatSession(
        host="http://127.0.0.1:11434", model="m",
        ctx_size=8192, stream=False, agent=True, tools=True,
        skills=False, quiet=True, api_type="ollama", tools_mode="hybrid",
        workdir=str(tmp_path))
    assert probe_calls == []  # no completion probe on Ollama


def test_probe_skipped_when_tools_off(tmp_path, monkeypatch):
    """--no-tools: nothing to probe."""
    import ollama_agent.backends as backends_mod
    import ollama_agent.session as session_mod

    probe_calls = []

    class _FakeBackend:
        def __init__(self, **kw):
            self.kw = kw
            self._tools_dropped = False
            self._tools_schemas = kw.get("tools_schemas")
        def _call_create(self, messages, stream=False):
            probe_calls.append(1)
            return "ok"

    monkeypatch.setattr(backends_mod, "create_backend", lambda **kw: _FakeBackend(**kw))
    s = session_mod.ChatSession(
        host="http://127.0.0.1:8080", model="m",
        ctx_size=8192, stream=False, agent=True, tools=False,
        skills=False, quiet=True, api_type="openai", tools_mode="hybrid",
        workdir=str(tmp_path))
    assert probe_calls == []


def test_post_call_backstop_still_works(tmp_path, monkeypatch):
    """Probe failure (network error at start) must not break the session —
    the post-call degrade in _call_model remains as the backstop."""
    import ollama_agent.backends as backends_mod
    import ollama_agent.session as session_mod

    class _FakeBackend:
        def __init__(self, **kw):
            self.kw = kw
            self._tools_dropped = False
            self._tools_schemas = kw.get("tools_schemas")
            self.last_tool_calls = []
            self.last_output_tokens = 0
            self.last_thinking_chars = 0
            self.last_reasoning_tokens = None
        def _call_create(self, messages, stream=False):
            raise RuntimeError("network down at probe time")
        def call(self, history, stream=False):
            # Later, mid-session, the server rejects tools
            self._tools_dropped = True
            return ("ok", 5)

    monkeypatch.setattr(backends_mod, "create_backend", lambda **kw: _FakeBackend(**kw))
    s = session_mod.ChatSession(
        host="http://127.0.0.1:8080", model="m",
        ctx_size=131072, stream=False, agent=True, tools=True,
        skills=False, quiet=True, api_type="openai", tools_mode="hybrid",
        workdir=str(tmp_path))
    # Probe failed — no degrade yet, hybrid prompt intact
    assert s._native_solicit is True
    assert "**TOOL:`read_file`**" not in s.history[0]["content"]
    # First real call: server rejects → post-call backstop degrades
    s._call_model()
    assert s._native_solicit is False
    assert s._tools_drop_notified is True
    assert "**TOOL:`read_file`**" in s.history[0]["content"]
    # Mid-conversation degrade re-injects the prompt (sober pattern)
    sys_msgs = [m for m in s.history if m["role"] == "system"]
    assert len(sys_msgs) >= 2


def test_llm_rebuild_reprobes(tmp_path, monkeypatch):
    """/llm creates a fresh backend — the probe must re-fire for the new model.
    The fake backend's _call_create still rejects (closure captured
    probe_rejects=True), so the re-probe degrades again — proving the
    probe re-fires after a rebuild."""
    s = _make_session(tmp_path, monkeypatch, probe_rejects=True)
    assert s._native_solicit is False
    assert s._tools_drop_notified is True
    # /llm rebuild: degrade state resets, probe re-fires, rejects again
    s._rebuild_backend()
    assert s._tools_drop_notified is True  # re-probe degraded again
    assert s._native_solicit is False
    # And the prompt is still the text one
    assert "**TOOL:`read_file`**" in s.history[0]["content"]
