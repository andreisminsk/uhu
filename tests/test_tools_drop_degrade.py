"""Tests for the tools-drop degrade path: system prompt rebuild in text mode.

Field case 2026-12-18 (gpt-6.3-astra, second report): the fallback chain fix
stopped the 400 crash, but the model then reported "I don't see tools" —
the hybrid system prompt strips the text TOOL: protocol docs (native schemas
were supposed to carry them), so after the server rejected the tools param
the model had no way to learn the text protocol. The drop must degrade the
session fully: solicitation off + system prompt rebuilt in text mode.
"""

import pytest


def _make_session(tmp_path, monkeypatch, tools_mode="hybrid"):
    """Offline ChatSession with a fake backend whose _tools_dropped we control."""
    import ollama_agent.backends as backends_mod
    import ollama_agent.session as session_mod

    class _FakeBackend:
        def __init__(self, **kw):
            self.kw = kw
            self._tools_dropped = False
            self.last_tool_calls = []
            self.last_output_tokens = 0
            self.last_thinking_chars = 0
            self.last_reasoning_tokens = None

    monkeypatch.setattr(backends_mod, "create_backend", lambda **kw: _FakeBackend(**kw))
    s = session_mod.ChatSession(
        host="http://127.0.0.1:8080", model="gpt-6.3-astra",
        ctx_size=131072, stream=False, agent=True, tools=True,
        skills=False, quiet=True, api_type="openai", tools_mode=tools_mode,
        workdir=str(tmp_path))
    return s


def test_hybrid_prompt_strips_text_tool_docs():
    """Sanity: the hybrid native prompt must NOT enumerate tool names —
    that's the gap the degrade path fills (schemas were supposed to carry
    them, but the server rejected the tools param)."""
    from ollama_agent.system_prompt import build_system_prompt
    hybrid = build_system_prompt("w", agent=True, tools=True, skills=False,
                                 native_tools=True, native_channel="hybrid")
    text = build_system_prompt("w", agent=True, tools=True, skills=False,
                               native_tools=False, native_channel="text")
    # The text prompt documents the TOOL: invocation format and enumerates
    # tools; the hybrid one defers to the runtime (no format, no listing)
    assert "**TOOL:`read_file`**" in text and "Available tools:" in text
    assert "**TOOL:`read_file`**" not in hybrid and "Available tools:" not in hybrid


def test_tools_drop_degrades_solicit_and_rebuilds_prompt(tmp_path, monkeypatch):
    """_call_model on a dropped-tools backend must flip solicitation off and
    rebuild history[0] in text mode (TOOL: docs present)."""
    s = _make_session(tmp_path, monkeypatch)
    assert s._native_solicit is True
    # Hybrid prompt in history: no TOOL: invocation format, no tool listing
    assert "**TOOL:`read_file`**" not in s.history[0]["content"]

    s._backend._tools_dropped = True
    s._backend.call = lambda history, stream=False: ("ok", 5)
    s._call_model()

    assert s._native_solicit is False
    assert s._native_downgrade is True
    assert s._tools_drop_notified is True
    # history[0] rebuilt in text mode — invocation format + tool listing present
    assert "**TOOL:`read_file`**" in s.history[0]["content"]
    assert "Available tools:" in s.history[0]["content"]
    # Re-injected as a fresh system message + ack (sober pattern)
    sys_msgs = [m for m in s.history if m["role"] == "system"]
    assert len(sys_msgs) >= 2
    assert "**TOOL:`read_file`**" in sys_msgs[-1]["content"]


def test_degrade_is_one_time(tmp_path, monkeypatch):
    """Second _call_model with the drop still set must not re-inject the
    prompt (no duplicate system messages)."""
    s = _make_session(tmp_path, monkeypatch)
    s._backend._tools_dropped = True
    s._backend.call = lambda history, stream=False: ("ok", 5)
    s._call_model()
    n_sys = len([m for m in s.history if m["role"] == "system"])
    s._call_model()
    assert len([m for m in s.history if m["role"] == "system"]) == n_sys


def test_rebuild_backend_resets_drop_state(tmp_path, monkeypatch):
    """/llm creates a fresh backend — the degrade notice must reset so the new
    model gets a chance to solicit natively (and re-degrade if it also rejects)."""
    s = _make_session(tmp_path, monkeypatch)
    s._backend._tools_dropped = True
    s._backend.call = lambda history, stream=False: ("ok", 5)
    s._call_model()
    assert s._tools_drop_notified is True
    assert s._native_solicit is False

    s._rebuild_backend()  # fresh backend, _tools_dropped=False
    assert s._tools_drop_notified is False
    assert s._native_solicit is True  # re-solicits for the new model


def test_no_drop_no_degrade(tmp_path, monkeypatch):
    """Healthy backend: solicitation stays on, prompt untouched."""
    s = _make_session(tmp_path, monkeypatch)
    s._backend.call = lambda history, stream=False: ("ok", 5)
    s._call_model()
    assert s._native_solicit is True
    assert "**TOOL:`read_file`**" not in s.history[0]["content"]
    assert len([m for m in s.history if m["role"] == "system"]) == 1
