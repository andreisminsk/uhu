"""Tests for --auto-compact / /auto-compact (opt-in auto-compaction).

Behavior: the 95% context-pressure branch of _check_context_pressure runs
do_compact() only when session.auto_compact == "on" (default "off" = warn
only). The 85% warning is unconditional.
"""
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ollama_agent.cli import build_parser
from ollama_agent.commands import DISPATCH_CONTINUE


@pytest.fixture
def make_session(monkeypatch):
    """Build a real ChatSession cheaply: no probes, no network, no job threads.

    Same hard-safety pattern as tests/test_vision_native.py: backend.call is
    a static no-action stub, JobManager is faked (no _watch threads).
    """
    from ollama_agent import backends as backends_mod
    from ollama_agent.session import ChatSession

    class FakeBackend:
        def __init__(self, **kw):
            self.model = kw.get("model", "test-model")
            self.ctx_size = kw.get("ctx_size", 1024000)
            self._tools_schemas = kw.get("tools_schemas", [])
            self.last_output_tokens = None
            self.last_reasoning_tokens = None
            self.last_cached_tokens = None

        def _call_create(self, messages, stream=True, tools=None):
            raise RuntimeError("network disabled in tests")

        def _sanitize_messages(self, messages):
            return messages

        def call(self, history, stream=True):
            return "Noted.", 0

        def _call_blocking(self, messages):
            return self.call(messages, stream=False)

    class FakeJobManager:
        def __init__(self, **kw):
            pass
        def load_state(self): pass
        def list_jobs(self): return []
        def drain_notifications(self): return []
        def shutdown_all(self, *a, **kw): pass
        def save_state(self, *a, **kw): pass

    def factory(**overrides):
        monkeypatch.setattr(
            ChatSession, "_model_supports_tools",
            lambda self, host, model, api_type_is_openai=False: True, raising=False)
        monkeypatch.setattr(ChatSession, "_probe_native_tools", lambda self: None,
                            raising=False)
        monkeypatch.setattr(backends_mod, "create_backend",
                            lambda **kw: FakeBackend(**kw))
        import ollama_agent.jobs as jobs_mod
        monkeypatch.setattr(jobs_mod, "JobManager", FakeJobManager)
        kwargs = dict(
            host="http://test", model="test-model", ctx_size=1024000,
            stream=False, log_path=None, agent=False, workdir=tempfile.mkdtemp(),
            tools=True, skills=False, thinking=True, quiet=True,
            api_type="openai", tools_mode="hybrid",
        )
        kwargs.update(overrides)
        return ChatSession(**kwargs)
    return factory


def _set_pressure(session, pct):
    """Resize ctx_size so the crude chars/4 estimate lands at ~pct%."""
    session.history.append({"role": "user", "content": "hello " * 100})
    total_tokens = sum(len(m["content"]) / 4 for m in session.history)
    session.ctx_size = max(1, int(total_tokens * 100 / pct))


# ── CLI ────────────────────────────────────────────────────────────

class TestCli:
    def test_default_off(self):
        assert build_parser().parse_args([]).auto_compact == "off"

    def test_on(self):
        a = build_parser().parse_args(["--auto-compact", "on"])
        assert a.auto_compact == "on"

    def test_invalid_rejected(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["--auto-compact", "maybe"])


# ── Session ─────────────────────────────────────────────────────────

class TestSession:
    def test_default_off(self, make_session):
        assert make_session().auto_compact == "off"

    def test_constructor_wiring(self, make_session):
        assert make_session(auto_compact="on").auto_compact == "on"

    def test_pressure_off_warns_only(self, make_session, monkeypatch):
        s = make_session()
        _set_pressure(s, 96)
        called = []
        monkeypatch.setattr(s, "do_compact", lambda *a, **kw: called.append(1),
                            raising=False)
        assert s._check_context_pressure() is True
        assert called == []

    def test_pressure_on_compacts(self, make_session, monkeypatch):
        s = make_session(auto_compact="on")
        _set_pressure(s, 96)
        called = []
        monkeypatch.setattr(s, "do_compact", lambda *a, **kw: called.append(1),
                            raising=False)
        assert s._check_context_pressure() is False
        assert called == [1]

    def test_pressure_85_warn_only_even_when_on(self, make_session, monkeypatch):
        s = make_session(auto_compact="on")
        _set_pressure(s, 90)
        called = []
        monkeypatch.setattr(s, "do_compact", lambda *a, **kw: called.append(1),
                            raising=False)
        assert s._check_context_pressure() is True
        assert called == []


# ── Slash command ──────────────────────────────────────────────────

class TestCommand:
    def test_show_keeps_state(self, make_session):
        s = make_session()
        assert s._dispatch_command("/auto-compact") == DISPATCH_CONTINUE
        assert s.auto_compact == "off"

    def test_set_on(self, make_session):
        s = make_session()
        s._dispatch_command("/auto-compact on")
        assert s.auto_compact == "on"

    def test_set_off(self, make_session):
        s = make_session(auto_compact="on")
        s._dispatch_command("/auto-compact off")
        assert s.auto_compact == "off"

    def test_invalid_arg_keeps_state(self, make_session):
        s = make_session()
        s._dispatch_command("/auto-compact maybe")
        assert s.auto_compact == "off"

    def test_not_swallowed_by_auto_prefix(self, make_session, monkeypatch):
        """/auto-compact must route to _cmd_auto_compact, not _cmd_auto."""
        s = make_session()
        hits = []
        monkeypatch.setattr(type(s), "_cmd_auto",
                            lambda self, args: hits.append(args) or DISPATCH_CONTINUE,
                            raising=False)
        s._dispatch_command("/auto-compact on")
        assert hits == []
        assert s.auto_compact == "on"
        # plain /auto still routes to _cmd_auto
        s._dispatch_command("/auto")
        assert hits == [""]
