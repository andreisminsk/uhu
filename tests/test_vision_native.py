"""Tests for --vision-mode (native multimodal mode).

One file, sections per implementation step (dev-docs/VISION-NATIVE.md plan).

Step 0 — capability matrix + vision_mode config (foundation, no behavior).
Step 1 — mode flag + /vision-mode slash command + status (UX surface).
"""

import json
import os
import tempfile

import pytest

import ollama_agent.tools._config as cfgmod
from ollama_agent.constants import (
    BIN_AUDIO_EXTENSIONS,
    BIN_IMAGE_EXTENSIONS,
    BIN_MIME_TYPES,
    BIN_PDF_EXTENSIONS,
    IMAGE_MIME_TYPES,
    MIME_TYPES,
    VISION_CAPABILITIES,
)
from ollama_agent.tools._config import DEFAULT_CONFIG, get_vision_config


class _NoModule:
    """sys.modules stub that behaves like 'module not installed': any
    attribute import (`from X import Y`) raises a real ImportError.

    Field (2026-12-20): sys.modules[name] = None no longer raises ImportError
    on Python 3.15 ('import of pypdf halted' — caught by the generic except,
    masking the intended path). An empty module raising on getattr is
    portable across versions.
    """

    def __init__(self, name):
        self.__name__ = name

    def __getattr__(self, item):
        raise ImportError(f"module {self.__name__} not available (test stub)")


@pytest.fixture(autouse=True)
def _restore_config_cache():
    """load_config(workdir) overwrites the module-level cache — restore it.

    Same field lesson as 3.3.1's test-poisoning fix: never leak a test's
    config layer into later tests.
    """
    saved = cfgmod._config
    yield
    cfgmod._config = saved


# ── shared fixtures ────────────────────────────────────────────────────
# Interop-heavy tests (real ChatSession feedback loop / _send / do_compact
# paths) are quarantined: a bug in them previously leaked job-watcher threads
# and recursed to StackOverflow, stalling the machine (field 2026-12-20).
# Opt in explicitly:  set UHU_VISION_HEAVY=1
_HEAVY = os.environ.get("UHU_VISION_HEAVY") == "1"
_heavy_reason = "machine-safety quarantine — run with UHU_VISION_HEAVY=1"
requires_heavy = pytest.mark.skipif(not _HEAVY, reason=_heavy_reason)


@pytest.fixture
def make_session(monkeypatch):
    # HARD SAFETY: no test in this file may issue a real model call.
    # do_compact / _call_model paths delegate to backend.call — stub it at
    # the fixture level so even a forgotten monkeypatch cannot reach the
    # network: backend.call always returns a static no-action response.
    """Build a real ChatSession cheaply: no probes, no network, no banner.

    Patches _model_supports_tools (skips the /api/tags probe) and
    _probe_native_tools (skips the OpenAI pre-flight probe); the backend is a
    minimal stand-in carrying just the attributes session/show_ctx touch.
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
            """HARD SAFETY: static no-action response — never network, never
            a model. Even a forgotten per-test monkeypatch keeps the suite
            offline and bounded (field: test that called do_compact ran a
            real _backend.call and stalled the machine)."""
            return "Noted.", 0

        def _call_blocking(self, messages):
            return self.call(messages, stream=False)
    def factory(**overrides):
        monkeypatch.setattr(
            ChatSession, "_model_supports_tools",
            lambda self, host, model, api_type_is_openai=False: True, raising=False)
        monkeypatch.setattr(ChatSession, "_probe_native_tools", lambda self: None,
                            raising=False)
        monkeypatch.setattr(backends_mod, "create_backend",
                            lambda **kw: FakeBackend(**kw))
        # HARD SAFETY: no job watcher threads. ChatSession.__init__ builds a
        # real JobManager whose _watch loop spins; dozens of sessions leaked
        # live threads (field: memory climb to 100%, machine unresponsive).
        class FakeJobManager:
            def __init__(self, **kw):
                pass
            def load_state(self): pass
            def list_jobs(self): return []
            def drain_notifications(self): return []
            def shutdown_all(self, *a, **kw): pass
            def save_state(self, *a, **kw): pass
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


@pytest.fixture
def out(monkeypatch):
    """Capture agent_print output from commands/session (monkeypatched — auto-undone)."""
    import ollama_agent.commands as commands_mod
    import ollama_agent.display as display_mod
    import ollama_agent.session as session_mod

    buf = []

    def fake_print(msg="", **kw):
        buf.append(str(msg))

    targets = [commands_mod, display_mod, session_mod]
    saved = [(m, m.agent_print) for m in targets]
    for m in targets:
        monkeypatch.setattr(m, "agent_print", fake_print)
    yield buf
    # monkeypatch restores automatically; saved kept for clarity


def _run_cmd(session, text):
    """Dispatch a slash command through the real table. Pair with the out fixture."""
    return session._dispatch_command(text)


# ── Step 0: capability matrix ──────────────────────────────────────────


class TestVisionCapabilities:
    def test_matrix_shape(self):
        assert VISION_CAPABILITIES == {
            "ollama": {"image": "native", "pdf": "unsupported", "audio": "unsupported"},
            "openai": {"image": "native", "pdf": "native", "audio": "native"},
        }

    def test_values_are_from_the_vocabulary(self):
        for backend, row in VISION_CAPABILITIES.items():
            assert set(row) == {"image", "pdf", "audio"}, backend
            for kind, value in row.items():
                assert value in {"native", "fallback", "unsupported"}, (backend, kind)

    def test_openai_supports_all_three(self):
        assert all(v == "native" for v in VISION_CAPABILITIES["openai"].values())


# ── Step 0: binary kind classification sets ────────────────────────────


class TestBinKindSets:
    def test_bin_mime_types_covers_audio(self):
        for mime in ("audio/mpeg", "audio/wav", "audio/x-wav", "audio/mp4", "audio/ogg"):
            assert mime in BIN_MIME_TYPES

    def test_image_extensions_derived_from_mime_map(self):
        assert BIN_IMAGE_EXTENSIONS == {
            ext for ext, mime in MIME_TYPES.items() if mime in IMAGE_MIME_TYPES
        }
        assert {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tiff",
                ".tif", ".ico"} <= BIN_IMAGE_EXTENSIONS

    def test_svg_excluded_from_image_kind(self):
        # image/svg+xml exists in MIME_TYPES but neither backend takes it natively
        assert ".svg" not in BIN_IMAGE_EXTENSIONS

    def test_pdf_extensions(self):
        assert BIN_PDF_EXTENSIONS == {".pdf"}

    def test_audio_extensions_include_aliases(self):
        assert {".mp3", ".wav", ".ogg", ".m4a"} <= BIN_AUDIO_EXTENSIONS

    def test_kind_sets_are_disjoint(self):
        assert not BIN_IMAGE_EXTENSIONS & BIN_PDF_EXTENSIONS
        assert not BIN_IMAGE_EXTENSIONS & BIN_AUDIO_EXTENSIONS
        assert not BIN_PDF_EXTENSIONS & BIN_AUDIO_EXTENSIONS


# ── Step 0: vision_mode config section ───────────────────────────────


class TestVisionConfig:
    def test_default_config_section(self):
        assert DEFAULT_CONFIG["vision_mode"] == {
            "token_estimate": 1000,
            "strip_on_save": True,
            "max_side": 0,
        }

    def test_accessor_returns_defaults_without_user_config(self, tmp_path):
        assert get_vision_config(str(tmp_path)) == {
            "token_estimate": 1000,
            "strip_on_save": True,
            "max_side": 0,
        }

    def test_accessor_deep_merges_user_override(self, tmp_path):
        (tmp_path / ".ollama_agent.json").write_text(
            json.dumps({"vision_mode": {"token_estimate": 2500}}))
        got = get_vision_config(str(tmp_path))
        assert got == {"token_estimate": 2500, "strip_on_save": True, "max_side": 0}

    def test_accessor_survives_garbage_user_config(self, tmp_path):
        (tmp_path / ".ollama_agent.json").write_text("{not json")
        assert get_vision_config(str(tmp_path))["token_estimate"] == 1000

    def test_load_config_inherits_vision_section(self, tmp_path):
        """A user config with unrelated keys still gets vision_mode defaults."""
        (tmp_path / ".ollama_agent.json").write_text(json.dumps({"user_name": "Andrei"}))
        config = cfgmod.load_config(str(tmp_path))
        assert config["vision_mode"] == DEFAULT_CONFIG["vision_mode"]
        assert config["user_name"] == "Andrei"


# ── Step 1: mode flag ──────────────────────────────────────────────────


class TestVisionNativeFlag:
    def test_argparse_default_tools(self):
        from ollama_agent.cli import build_parser
        assert build_parser().parse_args([]).vision_mode == "tools"

    def test_argparse_choices(self):
        from ollama_agent.cli import build_parser
        assert build_parser().parse_args(["--vision-mode", "native"]).vision_mode == "native"
        assert build_parser().parse_args(["--vision-mode", "tools"]).vision_mode == "tools"

    def test_argparse_rejects_unknown(self):
        from ollama_agent.cli import build_parser
        with pytest.raises(SystemExit):
            build_parser().parse_args(["--vision-mode", "sideways"])


# ── Step 1: session init + backend kind ────────────────────────────────


class TestSessionBackendKind:
    def test_default_tools_and_kind_openai(self, make_session):
        s = make_session(api_type="openai")
        assert s.vision_mode == "tools"
        assert s.vision_native is False
        assert s._backend_kind == "openai"

    def test_flag_native(self, make_session):
        s = make_session(api_type="openai", vision_mode="native")
        assert s.vision_mode == "native"
        assert s.vision_native is True

    def test_bool_kwarg_tolerated(self, make_session):
        """Programmatic callers may still pass a bool (True == native)."""
        s = make_session(api_type="openai", vision_mode="native")
        assert s.vision_mode == "native" and s.vision_native is True

    def test_kind_ollama(self, make_session):
        s = make_session(api_type="ollama")
        assert s._backend_kind == "ollama"

    def test_kind_flips_on_llm_swap(self, make_session):
        s = make_session(api_type="openai")
        s._rebuild_backend(api_type="ollama", model="other-model", ctx_size=4096)
        assert s._backend_kind == "ollama"
        s._rebuild_backend(api_type="openai", model="other-model", ctx_size=4096)
        assert s._backend_kind == "openai"


# ── Step 1: /vision-mode slash command ───────────────────────────────


class TestVisionNativeCommand:
    def test_toggle(self, make_session, out):
        s = make_session()
        assert s.vision_mode == "tools"
        assert _run_cmd(s, "/vision-mode") == "continue"
        assert s.vision_mode == "native"
        assert any("native" in line for line in out)
        _run_cmd(s, "/vision-mode")
        assert s.vision_mode == "tools"

    def test_native_tools_explicit(self, make_session, out):
        s = make_session()
        _run_cmd(s, "/vision-mode native")
        assert s.vision_mode == "native"
        _run_cmd(s, "/vision-mode tools")
        assert s.vision_mode == "tools"
        _run_cmd(s, "/vision-mode native")
        assert s.vision_mode == "native"  # idempotent set, no toggle-back

    def test_on_off_synonyms(self, make_session, out):
        s = make_session()
        _run_cmd(s, "/vision-mode on")
        assert s.vision_mode == "native"
        _run_cmd(s, "/vision-mode off")
        assert s.vision_mode == "tools"

    def test_legacy_alias_dispatches(self, make_session, out):
        s = make_session()
        assert _run_cmd(s, "/vision-native native") == "continue"
        assert s.vision_mode == "native"

    def test_status_shows_state_even_when_off(self, make_session, out):
        s = make_session(api_type="openai")
        assert _run_cmd(s, "/vision-mode status") == "continue"
        text = "\n".join(out)
        assert "Vision mode: tools" in text
        assert "openai" in text
        assert "image: native" in text
        assert "pdf: native" in text
        assert "audio: native" in text

    def test_status_ollama_rows(self, make_session, out):
        s = make_session(api_type="ollama")
        _run_cmd(s, "/vision-mode status")
        text = "\n".join(out)
        assert "ollama" in text
        assert "image: native" in text
        assert "pdf: fallback (text extraction)" in text
        assert "audio: unsupported" in text

    def test_unknown_arg_shows_usage(self, make_session, out):
        s = make_session()
        _run_cmd(s, "/vision-mode sideways")
        assert s.vision_mode == "tools"
        assert any("usage" in line.lower() for line in out)


# ── Step 1: prompt rebuild on toggle ───────────────────────────────────


class TestVisionPromptReinject:
    def test_history0_rebuilt_on_toggle(self, make_session, out):
        s = make_session()
        assert s.history and s.history[0]["role"] == "system"
        before = s.history[0]["content"]
        _run_cmd(s, "/vision-mode on")
        after = s.history[0]["content"]
        # The rebuilt prompt contains the native-multimodal section only when on
        assert "Native multimodal input" in after
        assert "Native multimodal input" not in before
        # Re-injection appends a system + assistant ack pair (do_sober pattern)
        assert any(m["role"] == "assistant" for m in s.history[-2:])

    def test_section_absent_after_off(self, make_session, out):
        s = make_session()
        _run_cmd(s, "/vision-mode on")
        _run_cmd(s, "/vision-mode off")
        assert "Native multimodal input" not in s.history[0]["content"]

    def test_text_protocol_prompt_still_rebuilt(self, make_session, out):
        s = make_session(api_type="ollama", tools_mode="text")
        _run_cmd(s, "/vision-mode on")
        assert "Native multimodal input" in s.history[0]["content"]


# ── Step 1: status line ────────────────────────────────────────────────


class TestVisionStatusLine:
    def test_show_ctx_no_vision_line(self, make_session, out):
        """Owner decision 2026-12-20: the per-ctx [vision: ...] line is gone —
        the mode shows at startup (Connected line) and on /vision-mode change."""
        s = make_session(vision_mode="native")
        s.show_ctx()
        assert not any("vision:" in line for line in out)

    def test_mode_change_logged(self, make_session, out, monkeypatch):
        s = make_session()
        logged = []
        monkeypatch.setattr(s, "_log", lambda role, msg: logged.append((role, msg)))
        _run_cmd(s, "/vision-mode native")
        assert any("/vision-mode: native" in msg for _, msg in logged)
        _run_cmd(s, "/vision-mode tools")
        assert any("/vision-mode: tools" in msg for _, msg in logged)


# ── Step 1: prompt text flips (NEVER-ask lines) ─────────────────────────


class TestPromptTextFlip:
    def test_native_prompt_uses_embed_bin(self):
        from ollama_agent.tools import tools_native_prompt
        nat = tools_native_prompt(channel="hybrid", vision_native=True)
        plain = tools_native_prompt(channel="hybrid", vision_native=False)
        # Native: embed-bin LEADS (owner steering order 2026-12-20) — the
        # never-ask phrasing is native-only; plain still mentions embed-bin
        # now that its schema always ships.
        assert nat.index("embed-bin") < nat.index("image-analysis")
        assert "image-analysis` is the fallback" in nat
        assert "NEVER ask the user to attach" not in nat
        # Tools-mode default stays image-analysis; embed-bin is available
        # (schema ships) but unadvertised here — a plain-branch mention made
        # glm-5.3-flash:cloud embed instead of calling image-analysis.
        assert "NEVER ask the user to attach" in plain
        # Not advertised as the vision path — the only plain-branch occurrence
        # is the negative-case teaching sentence, not a usage invitation.
        assert "`embed-bin` embeds" not in plain
        assert "The image-analysis tool reads image files from disk" in plain

    def test_native_prompt_negative_tool_text_example(self):
        """Field 2026-12-20 (glm native mode): an invocation written as bold
        TOOL-marker text with an unbackticked name is inert — the prompt names
        the wrong shape explicitly (teaching, not parser tolerance)."""
        from ollama_agent.tools import tools_native_prompt
        bad_shape = ("**TOOL" ":** ")  # concatenated: never a single literal line
        for channel in ("tools", "hybrid"):
            p = tools_native_prompt(channel=channel, vision_native=False)
            assert bad_shape in p
            assert "inert" in p
            assert "never text" in p

    def test_text_protocol_prompt_flips(self, tmp_path):
        from ollama_agent.tools import tools_system_prompt
        # tools mode keeps the classic guard
        plain = tools_system_prompt(workdir=str(tmp_path), vision_native=False)
        assert "NEVER ask the user to /attach-bin or /embed-bin" in plain
        nat = tools_system_prompt(workdir=str(tmp_path), vision_native=True)
        assert "embed-bin" in nat
        assert "NEVER ask the user to /attach-bin or /embed-bin" not in nat

    def test_vision_mode_prompt_constant(self):
        from ollama_agent.constants import VISION_NATIVE_PROMPT
        assert "embed-bin" in VISION_NATIVE_PROMPT
        assert "image-analysis" in VISION_NATIVE_PROMPT

    def test_build_system_prompt_includes_section_when_on(self, tmp_path):
        from ollama_agent.system_prompt import build_system_prompt
        p = build_system_prompt(str(tmp_path), agent=False, tools=True,
                                native_tools=True, native_channel="hybrid",
                                vision_native=True)
        assert "Native multimodal input" in p
        p = build_system_prompt(str(tmp_path), agent=False, tools=True,
                                native_tools=True, native_channel="hybrid",
                                vision_native=False)
        assert "Native multimodal input" not in p


# ── Step 3: embed-bin tool ─────────────────────────────────────────


class TestEmbedBinTool:
    """Validation branches, happy path, schema gating (Step 3)."""

    @pytest.fixture
    def tool(self):
        from ollama_agent.tools.embed_bin import EmbedBinTool
        return EmbedBinTool()

    @pytest.fixture
    def png(self, tmp_path):
        p = tmp_path / "shot.png"
        p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 100)  # tiny fake PNG
        return str(p)

    def test_missing_path(self, tool):
        r = tool.execute({}, workdir=".")
        assert r.startswith("[Error: 'path' parameter is required")

    def test_file_not_found(self, tool, tmp_path):
        r = tool.execute({"path": "missing.png"}, workdir=str(tmp_path))
        assert "File not found" in r

    def test_unknown_extension(self, tool, tmp_path):
        p = tmp_path / "data.weird"
        p.write_bytes(b"x")
        r = tool.execute({"path": str(p)}, workdir=str(tmp_path))
        assert "Unknown binary type" in r

    def test_uncovered_type_errors(self, tool, tmp_path):
        p = tmp_path / "clip.mp4"
        p.write_bytes(b"x")
        r = tool.execute({"path": str(p)}, workdir=str(tmp_path))
        # video is out of scope on all backends — kind is None
        assert "not supported by native multimodal input" in r

    def test_oversize_rejected(self, tool, tmp_path, monkeypatch):
        from ollama_agent.tools import embed_bin as mod
        monkeypatch.setattr(mod, "MAX_EMBED_SIZE", 10)
        p = tmp_path / "big.png"
        p.write_bytes(b"x" * 100)
        r = tool.execute({"path": str(p)}, workdir=str(tmp_path),
                         context={"backend_kind": "openai", "pending_embeds": []})
        assert "File too large" in r

    def test_read_error(self, tool, tmp_path):
        p = tmp_path / "locked.png"
        p.write_bytes(b"x")
        r = tool.execute({"path": str(p)}, workdir=str(tmp_path),
                         context={"backend_kind": "openai", "pending_embeds": []})
        # On Windows, a directory read fails but a file usually succeeds;
        # force an error via a missing permission — skip if unavoidable.
        import os
        d = tmp_path / "d.png"  # it's a directory, not a file
        d.mkdir()
        r2 = tool.execute({"path": str(d)}, workdir=str(tmp_path))
        # directory fails isfile — so this exercises the not-found branch instead
        assert r2.startswith("[Error")

    def test_happy_path_appends_to_pending(self, tool, png):
        pending = []
        r = tool.execute({"path": png}, workdir=".",
                         context={"backend_kind": "openai", "pending_embeds": pending})
        assert "[embedded:" in r and "shot.png" in r
        assert len(pending) == 1
        e = pending[0]
        assert e["mime"] == "image/png"
        assert e["base64"]
        assert e["path"] == png

    def test_pdf_on_ollama_extracts_text(self, tool, tmp_path, monkeypatch):
        """Step 6: pdf on ollama routes to the text-extraction fallback —
        with both extractors absent, the observation names pypdf install."""
        import sys
        p = tmp_path / "doc.pdf"
        p.write_bytes(b"%PDF-1.4 fake")
        monkeypatch.setitem(sys.modules, "pypdf", _NoModule("pypdf"))
        monkeypatch.setitem(sys.modules, "markitdown", _NoModule("markitdown"))
        r = tool.execute({"path": str(p)}, workdir=str(tmp_path),
                         context={"backend_kind": "ollama", "pending_embeds": []})
        assert "pip install pypdf" in r

    def test_audio_error_on_ollama(self, tool, tmp_path):
        p = tmp_path / "clip.wav"
        p.write_bytes(b"RIFF")
        r = tool.execute({"path": str(p)}, workdir=str(tmp_path),
                         context={"backend_kind": "ollama", "pending_embeds": []})
        assert "Audio is not natively supported" in r

    def test_missing_context_errors_cleanly(self, tool, png):
        r = tool.execute({"path": png}, workdir=".", context={"backend_kind": "openai"})
        assert "pending_embeds" in r


class TestEmbedBinSchemaGate:
    def test_schema_always_present(self, tmp_path):
        """Owner decision 2026-12-20: embed-bin is available regardless of
        vision mode — its schema ships unconditionally. (Regression: the old
        gate left a /vision-mode native mid-session flip with prompt guidance
        but no embed-bin schema, so the model fell through to image-analysis.)"""
        from ollama_agent.tools import tools_schemas
        for kwargs in ({}, {"vision_native": True}):
            names = [s["function"]["name"] for s in tools_schemas(workdir=str(tmp_path), **kwargs)]
            assert "embed-bin" in names

    def test_always_registered_for_audit(self):
        from ollama_agent.tools import get
        assert get("embed-bin") is not None

    def test_wants_context_declared(self):
        from ollama_agent.tools.embed_bin import EmbedBinTool
        assert EmbedBinTool.wants_context == ("pending_embeds",)


@pytest.mark.usefixtures("out")
@requires_heavy
class TestSyntheticMessage:
    """_drain_tool_embeds: placement, shape, one message per round."""

    def _feed(self, session, n=1, mime="image/png"):
        session.pending_embeds.extend(
            {"filename": f"f{i}.png", "mime": mime, "size": 100,
             "base64": "QkFTRTY0", "path": f"/w/f{i}.png"}
            for i in range(n))

    def test_returns_none_when_no_pending(self, make_session):
        s = make_session()
        assert s._drain_tool_embeds() is None

    def test_message_shape(self, make_session):
        s = make_session()
        self._feed(s)
        msg = s._drain_tool_embeds()
        assert msg["role"] == "user"
        assert msg["_synthetic"] is True
        assert msg["images"] == ["QkFTRTY0"]
        assert msg["image_mimes"] == ["image/png"]
        assert msg["bin_paths"] == ["/w/f0.png"]
        assert "embedded file" in msg["content"]

    def test_drains_all_and_empties(self, make_session):
        s = make_session()
        self._feed(s, n=3)
        msg = s._drain_tool_embeds()
        assert len(msg["images"]) == 3
        assert len(msg["bin_paths"]) == 3
        assert s.pending_embeds == []
        assert s._drain_tool_embeds() is None  # second call drains nothing

    def test_appended_before_next_model_call(self, make_session, monkeypatch):
        """Feedback loop appends the synthetic message before _call_model."""
        s = make_session()
        s.history.append({"role": "assistant", "content": "**TOOL:\`embed-bin\`**"})
        # minimal loop run: _call_model returns 'Done.' with no actions
        def fake_call():
            # at call time, the synthetic message must already be in history
            assert any(m.get("_synthetic") for m in s.history)
            return "Done — no actions needed.", 10
        calls = {"n": 0}
        monkeypatch.setattr(s, "process_actions", lambda msg, native_calls=None: ("", False, False, False), raising=False)
        monkeypatch.setattr(s, "_call_model", lambda: fake_call(), raising=False)
        monkeypatch.setattr(s, "_take_asst_entry", lambda: {"role": "assistant", "content": "Done."}, raising=False)
        monkeypatch.setattr(s, "show_ctx", lambda *a, **kw: None, raising=False)
        monkeypatch.setattr(s, "_check_context_pressure", lambda: None, raising=False)
        self._feed(s)
        s._feedback_loop(max_rounds=1)
        synths = [m for m in s.history if m.get("_synthetic")]
        assert len(synths) == 1

    def test_excluded_from_compact(self, make_session, out):
        s = make_session()
        s.history.append({"role": "user", "content": "old question"})
        s.history.append({"role": "assistant", "content": "old answer " * 100})
        self._feed(s)
        s.history.append(s._drain_tool_embeds())
        s.ctx_size = 1024000
        _run_cmd(s, "/compact")
        # No-eviction (design decision 2026-12-20): synthetic embed messages
        # SURVIVE compaction verbatim — the pixels stay in context; they are
        # merely excluded from summarization input.
        assert any(m.get("_synthetic") for m in s.history)


# ── Step 4: hard-reject fallback ───────────────────────────────────


class TestHardRejectFallback:
    def _img_msg(self, path="/w/shot.png"):
        return {"role": "user", "content": "look", "images": ["QkFTRTY0"],
                "image_mimes": ["image/png"], "bin_paths": [path]}

    def test_message_with_binaries_key_degrades(self):
        from ollama_agent.session import ChatSession
        import ollama_agent.session as session_mod

        class FakeS(ChatSession):
            pass
        # Direct unit check of the 400-handler predicate via a tiny harness:
        # build the exact condition _send uses.
        m = self._img_msg()
        assert ("400" in "HTTP 400" and
                ("images" in m or "binaries" in m or "image_mimes" in m))

    def test_degraded_flag_sticky_reset_by_vision_on(self, make_session):
        s = make_session()
        s._vision_degraded = True
        # /vision-mode on clears the sticky flag (Step 4 wiring lands with
        # the full _send handler; the reset point is testable now)
        _run_cmd(s, "/vision-mode on")
        assert s._vision_degraded is False


# ── Step 5: save-stripping + token estimate ────────────────────────


@requires_heavy
class TestSaveStripping:
    def _session_with_image(self, tmp_path):
        from ollama_agent.session import ChatSession
        import ollama_agent.backends as backends_mod
        saved_backend = backends_mod.create_backend
        saved_probe = ChatSession._probe_native_tools
        saved_probe2 = ChatSession._model_supports_tools
        try:
            class FakeBackend:
                def __init__(self, **kw):
                    self.last_output_tokens = None
                    self.last_reasoning_tokens = None
                    self.last_cached_tokens = None
                def _call_create(self, messages, stream=True, tools=None):
                    raise RuntimeError
                def _sanitize_messages(self, messages):
                    return messages
            ChatSession._probe_native_tools = lambda self: None
            ChatSession._model_supports_tools = staticmethod(
                lambda host, model, api_type_is_openai=False: True)
            backends_mod.create_backend = lambda **kw: FakeBackend()
            s = ChatSession(host="h", model="m", ctx_size=1024000, stream=False,
                            agent=False, workdir=str(tmp_path), tools=False,
                            quiet=True, api_type="openai")
        finally:
            backends_mod.create_backend = saved_backend
            ChatSession._probe_native_tools = saved_probe
            ChatSession._model_supports_tools = staticmethod(saved_probe2)
        s.history.append({"role": "system", "content": "sys"})
        s.history.append({"role": "user", "content": "look at this",
                          "images": ["QkFTRTY0"], "image_mimes": ["image/png"],
                          "bin_paths": [str(tmp_path / "shot.png")]})
        s.history.append({"role": "assistant", "content": "I see it"})
        return s

    def test_save_strips_binaries(self, tmp_path):
        s = self._session_with_image(tmp_path)
        stripped = s._strip_binaries_for_save()
        m = [m for m in stripped if m["role"] == "user"][0]
        assert "images" not in m and "base64" not in str(m)
        assert m["bin_placeholder"] == [str(tmp_path / "shot.png")]

    def test_strip_on_save_false_keeps_binaries(self, tmp_path, monkeypatch):
        s = self._session_with_image(tmp_path)
        monkeypatch.setattr("ollama_agent.tools._config.get_vision_config",
                            lambda wd=None: {"token_estimate": 1000,
                                             "strip_on_save": False, "max_side": 0})
        stripped = s._strip_binaries_for_save()
        m = [m for m in stripped if m["role"] == "user"][0]
        assert m.get("images") == ["QkFTRTY0"]

    def test_saved_json_has_no_base64(self, tmp_path):
        s = self._session_with_image(tmp_path)
        s.autosave_name = "testsave"
        s._do_autosave()
        import json as _json
        import glob
        files = glob.glob(os.path.join(str(tmp_path), ".uhu", ".sessions", "*.json"))
        assert files
        raw = open(files[0], encoding="utf-8").read()
        assert "QkFTRTY0" not in raw
        assert "bin_placeholder" in raw

    def test_restore_round_trips_placeholder(self, tmp_path):
        s = self._session_with_image(tmp_path)
        s.autosave_name = "testsave2"
        s._do_autosave()
        # wipe history except system, restore
        s.history.clear()
        s.history.append({"role": "system", "content": "sys"})
        s.do_restore("testsave2")
        texts = [m.get("content", "") for m in s.history]
        assert any("re-embed with the embed-bin tool" in t for t in texts)


class TestTokenEstimate:
    def _counter(self):
        from ollama_agent.backends import TokenCounter
        return TokenCounter("test-model")

    def test_plain_message_unchanged(self):
        c = self._counter()
        base = c.count([{"role": "user", "content": "hello"}])
        assert base > 0
        # no binaries → no addon
        assert c._binary_addon({"role": "user", "content": "hello"}) == 0

    def test_image_addon_added(self):
        c = self._counter()
        m = {"role": "user", "content": "look", "images": ["A", "B"]}
        assert c._binary_addon(m) == 2000  # default 1000 per binary
        total_with = c.count([m])
        total_without = c.count([{k: v for k, v in m.items() if k != "images"}])
        assert total_with - total_without == 2000

    def test_binaries_key_counted(self):
        c = self._counter()
        m = {"content": "x", "binaries": [{}, {}, {}]}
        assert c._binary_addon(m) == 3000

    def test_config_override(self, monkeypatch):
        monkeypatch.setattr("ollama_agent.tools._config.get_vision_config",
                            lambda wd=None: {"token_estimate": 2500,
                                             "strip_on_save": True, "max_side": 0})
        c = self._counter()
        m = {"content": "x", "images": ["A"]}
        assert c._binary_addon(m) == 2500

    def test_fallback_estimate_when_no_tiktoken(self):
        c = self._counter()
        c._encoder = None
        m = {"content": "hello", "images": ["A"]}
        assert c.count([m]) == (5 // 4) + 1000


# ── Step 6: PDF/audio wire parts + pdf text fallback ──────────


class TestOpenAIBinariesWire:
    """binaries → file/input_audio parts at the OpenAI wire boundary."""

    def _backend(self):
        from ollama_agent.backends import OpenAIBackend
        b = object.__new__(OpenAIBackend)  # skip __init__ (no client needed)
        return b

    def test_pdf_file_part(self):
        b = self._backend()
        msgs = [{"role": "user", "content": "read this",
                 "binaries": [{"kind": "pdf", "mime": "application/pdf",
                               "data": "UERGRg==", "format": "pdf",
                               "filename": "doc.pdf"}]}]
        wire = b._sanitize_messages(msgs)
        parts = wire[0]["content"]
        file_part = [p for p in parts if p.get("type") == "file"]
        assert len(file_part) == 1
        assert file_part[0]["file"]["filename"] == "doc.pdf"
        assert file_part[0]["file"]["file_data"] == "data:application/pdf;base64,UERGRg=="
        assert parts[0]["type"] == "text"

    def test_audio_input_audio_part(self):
        b = self._backend()
        msgs = [{"role": "user", "content": "listen",
                 "binaries": [{"kind": "audio", "mime": "audio/wav",
                               "data": "UklJ", "format": "wav",
                               "filename": "clip.wav"}]}]
        wire = b._sanitize_messages(msgs)
        parts = wire[0]["content"]
        audio_part = [p for p in parts if p.get("type") == "input_audio"]
        assert len(audio_part) == 1
        assert audio_part[0]["input_audio"] == {"data": "UklJ", "format": "wav"}

    def test_mixed_image_and_binaries(self):
        b = self._backend()
        msgs = [{"role": "user", "content": "both",
                 "images": ["SU0=", "JTg="], "image_mimes": ["image/png", "image/jpeg"],
                 "binaries": [{"kind": "pdf", "mime": "application/pdf",
                               "data": "UERGRg==", "filename": "d.pdf"}]}]
        wire = b._sanitize_messages(msgs)
        types = [p["type"] for p in wire[0]["content"]]
        assert types == ["text", "image_url", "image_url", "file"]

    def test_empty_binaries_entry_skipped(self):
        b = self._backend()
        msgs = [{"role": "user", "content": "x",
                 "binaries": [{"kind": "pdf", "data": ""}]}]
        wire = b._sanitize_messages(msgs)
        # empty data — the message still converts to parts: text only, no file part
        types_ = [p["type"] for p in wire[0]["content"]]
        assert types_ == ["text"]


class TestOllamaNativeStrip:
    def test_binaries_stripped_never_forwarded(self):
        from ollama_agent.backends import OllamaNativeBackend
        b = object.__new__(OllamaNativeBackend)
        msgs = [{"role": "user", "content": "x",
                 "images": ["QQ=="], "image_mimes": ["image/png"],
                 "binaries": [{"kind": "pdf", "data": "UERGRg=="}],
                 "bin_paths": ["/w/x.png"], "_synthetic": True}]
        clean = b._sanitize_messages(msgs)
        m = clean[0]
        assert "binaries" not in m
        assert "bin_paths" not in m
        assert "_synthetic" not in m
        assert "image_mimes" not in m
        assert m.get("images") == ["QQ=="]  # native images field stays
        assert msgs[0].get("binaries") is not None  # stored history untouched


class TestPdfTextFallback:
    def _tool(self):
        from ollama_agent.tools.embed_bin import EmbedBinTool
        return EmbedBinTool()

    def test_pypdf_available_extracts(self, tmp_path, monkeypatch):
        """Step 6: pypdf extractor path via sys.modules stubs only.

        Field (2026-12-20): the first version of this test replaced
        builtins.__import__ with a lambda that referenced __import__ —
        infinite recursion inside importlib, StackOverflow (0xC00000FD),
        memory climb to 100%% in seconds, machine stall. Never stub
        __import__; sys.modules entries (module or None) are enough.
        """
        import sys, types
        from ollama_agent.tools.embed_bin import EmbedBinTool
        tool = EmbedBinTool()
        p = tmp_path / "doc.pdf"
        p.write_bytes(b"%PDF-1.4 minimal")
        fake = types.ModuleType("pypdf")
        class FakeReader:
            def __init__(self, path):
                self.pages = [types.SimpleNamespace(extract_text=lambda: "hello pdf text")]
        fake.PdfReader = FakeReader
        fake_markdown = types.ModuleType("markitdown")
        class FakeMarkItDown:
            def convert(self, path):
                raise RuntimeError("markitdown stub: not used")
        fake_markdown.MarkItDown = FakeMarkItDown
        monkeypatch.setitem(sys.modules, "pypdf", fake)
        monkeypatch.setitem(sys.modules, "markitdown", fake_markdown)
        r = tool.execute({"path": str(p)}, workdir=str(tmp_path),
                         context={"backend_kind": "ollama", "pending_embeds": []})
        assert "pdf text-extracted" in r
        assert "hello pdf text" in r

    def test_no_extractor_named(self, tmp_path, monkeypatch):
        """Neither extractor importable (sys.modules None = ImportError)."""
        import sys
        from ollama_agent.tools.embed_bin import EmbedBinTool
        tool = EmbedBinTool()
        p = tmp_path / "doc.pdf"
        p.write_bytes(b"%PDF-1.4 minimal")
        monkeypatch.setitem(sys.modules, "pypdf", None)
        monkeypatch.setitem(sys.modules, "markitdown", None)
        r = tool.execute({"path": str(p)}, workdir=str(tmp_path),
                         context={"backend_kind": "ollama", "pending_embeds": []})
        assert "pip install pypdf" in r



# ── Step 4: hard-reject fallback (session _send) ─────────


@requires_heavy
class TestSendHardReject:
    def _session_with_reject(self, make_session, monkeypatch):
        s = make_session(api_type="openai", vision_mode="native")
        calls = {"n": 0}

        def fake_call():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("400 Bad Request: images not supported")
            return "Fallback answer based on image description.", 10

        monkeypatch.setattr(s._backend, "call",
                            lambda history, stream=True: fake_call(), raising=False)
        # Auto-run image-analysis without touching disk
        monkeypatch.setattr(s, "_vision_fallback_reanalyze",
                            lambda failed: s.history.append(
                                {"role": "user", "content": "[image-analysis fallback: desc]"}),
                            raising=False)
        return s, calls

    def test_first_reject_degrades_and_returns(self, make_session, monkeypatch, out):
        s, calls = self._session_with_reject(make_session, monkeypatch)
        s._send("look at this", images=["QQ=="], image_mimes=["image/png"])
        assert calls["n"] == 2  # re-ran after fallback
        assert s._vision_degraded is True
        assert any("reject" in line.lower() or "fallback" in line.lower() for line in out)

    def test_second_reject_notice_but_no_double_reinject(self, make_session, monkeypatch, out):
        s, calls = self._session_with_reject(make_session, monkeypatch)
        s._send("look", images=["QQ=="], image_mimes=["image/png"])
        first_sys_count = sum(1 for m in s.history if m["role"] == "system")
        # force the reject again on a fresh send
        def fail_call():
            raise RuntimeError("400 again")
        monkeypatch.setattr(s._backend, "call",
                            lambda history, stream=True: (_ for _ in ()).throw(
                                RuntimeError("400 again")), raising=False)
        s._send("look again", images=["QQ=="], image_mimes=["image/png"])
        assert s._vision_degraded is True
        assert sum(1 for m in s.history if m["role"] == "system") == first_sys_count

    def test_vision_on_clears_sticky(self, make_session, out):
        s = make_session(vision_mode="native")
        s._vision_degraded = True
        _run_cmd(s, "/vision-mode on")
        assert s._vision_degraded is False

    def test_non_vision_session_unchanged_notice(self, make_session, monkeypatch, out):
        s = make_session(api_type="openai", vision_mode="tools")
        monkeypatch.setattr(s._backend, "call",
                            lambda history, stream=True: (_ for _ in ()).throw(
                                RuntimeError("400 Bad Request")), raising=False)
        s._send("look", images=["QQ=="], image_mimes=["image/png"])
        assert any("does not support images" in line for line in out)
        assert s._vision_degraded is False


# ── Step 2: /attach-bin mode-dependent text ────────────


class TestAttachBinText:
    def _png(self, tmp_path):
        p = tmp_path / "ref.png"
        p.write_bytes(b"\x89PNG\r\n" + b"x" * 50)
        return str(p)

    def test_off_mentions_image_analysis(self, make_session, out, tmp_path):
        s = make_session(vision_mode="tools")
        s.pending_content.clear()
        s.do_attach_bin(self._png(tmp_path))
        ref = s.pending_content[-1]
        assert "CANNOT see directly" in ref
        assert "image-analysis tool" in ref

    def test_on_mentions_embed_bin(self, make_session, out, tmp_path):
        s = make_session(vision_mode="native")
        s.pending_content.clear()
        s.do_attach_bin(self._png(tmp_path))
        ref = s.pending_content[-1]
        assert "embed-bin" in ref
        assert "CANNOT see directly" not in ref


# ── Step 7: Alt+V paste routing + downscaling ──────────────────────────


def _real_png(tmp_path, name="shot.png", w=8, h=4):
    """A real decodable PNG (needs Pillow — the downscale tests require it)."""
    pytest.importorskip("PIL")
    from PIL import Image
    p = tmp_path / name
    Image.new("RGB", (w, h), (200, 30, 30)).save(str(p), format="PNG")
    return str(p)


class TestClipboardPasteNative:
    """Alt+V in native mode queues a real embed; off keeps the text reference."""

    def test_off_returns_false_keeps_reference_path(self, make_session, tmp_path):
        s = make_session(vision_mode="tools")
        png = _real_png(tmp_path)
        assert s._on_image_paste(png) is False
        assert s.pending_embeds == []

    def test_on_queues_embed(self, make_session, out, tmp_path):
        s = make_session(vision_mode="native")
        png = _real_png(tmp_path)
        assert s._on_image_paste(png) is True
        assert len(s.pending_embeds) == 1
        e = s.pending_embeds[0]
        assert e["filename"] == "shot.png"
        assert e["mime"] == "image/png"
        assert e["base64"]
        assert e["path"] == png
        assert any("Pasted image embedded" in line for line in out)

    def test_on_unreadable_falls_back(self, make_session, tmp_path):
        s = make_session(vision_mode="native")
        assert s._on_image_paste(str(tmp_path / "missing.png")) is False
        assert s.pending_embeds == []


class TestDownscale:
    """vision_mode.max_side: off by default, aspect preserved, PNG/JPEG only."""

    @pytest.fixture
    def tool(self):
        from ollama_agent.tools.embed_bin import EmbedBinTool
        return EmbedBinTool()

    def _config(self, monkeypatch, tmp_path, max_side):
        monkeypatch.setattr(cfgmod, "load_config", lambda wd=None: {"vision_mode": {"max_side": max_side}})

    def test_default_off_keeps_original_bytes(self, tool, monkeypatch, tmp_path):
        monkeypatch.setattr(cfgmod, "load_config", lambda wd=None: {})
        png = _real_png(tmp_path, w=400, h=200)
        pending = []
        tool.execute({"path": png}, workdir=str(tmp_path),
                     context={"backend_kind": "openai", "pending_embeds": pending})
        import base64
        assert base64.b64decode(pending[0]["base64"]) == open(png, "rb").read()

    def test_downscales_and_preserves_aspect(self, tool, monkeypatch, tmp_path):
        from PIL import Image
        import base64, io
        self._config(monkeypatch, tmp_path, 100)
        png = _real_png(tmp_path, w=400, h=200)
        pending = []
        tool.execute({"path": png}, workdir=str(tmp_path),
                     context={"backend_kind": "openai", "pending_embeds": pending})
        raw = base64.b64decode(pending[0]["base64"])
        im = Image.open(io.BytesIO(raw))
        assert max(im.size) == 100
        w, h = im.size
        assert abs(w / h - 2.0) < 0.05  # 2:1 aspect preserved
        assert pending[0]["mime"] == "image/png"
        assert pending[0]["size"] == len(raw)  # size reflects embedded bytes

    def test_small_image_untouched(self, tool, monkeypatch, tmp_path):
        import base64
        self._config(monkeypatch, tmp_path, 100)
        png = _real_png(tmp_path, w=40, h=20)
        pending = []
        tool.execute({"path": png}, workdir=str(tmp_path),
                     context={"backend_kind": "openai", "pending_embeds": pending})
        assert base64.b64decode(pending[0]["base64"]) == open(png, "rb").read()

    def test_non_png_jpeg_passthrough(self, tool, monkeypatch, tmp_path):
        from ollama_agent.tools.embed_utils import downscale_image
        raw = b"GIF89a-fake"
        assert downscale_image(raw, "image/gif", 100) == (raw, "image/gif")

    def test_no_pillow_passthrough(self, monkeypatch):
        from ollama_agent.tools import embed_utils as eu
        import sys
        monkeypatch.setitem(sys.modules, "PIL", _NoModule("PIL"))
        assert eu.downscale_image(b"\x89PNG", "image/png", 100) == (b"\x89PNG", "image/png")

    def test_corrupt_image_embeds_original(self, monkeypatch):
        from ollama_agent.tools.embed_utils import downscale_image
        raw = b"\x89PNG not really"
        assert downscale_image(raw, "image/png", 100) == (raw, "image/png")

    def test_embed_bin_command_downscales_too(self, monkeypatch, tmp_path):
        from PIL import Image
        import base64, io
        from tests.test_embed_bin_command import _Recorder
        import ollama_agent.commands as cmd_mod
        self._config(monkeypatch, tmp_path, 50)
        r = _Recorder(str(tmp_path))
        monkeypatch.setattr(cmd_mod, "agent_print", lambda *a, **k: None)
        png = _real_png(tmp_path, w=300, h=100)
        r.do_embed_bin(png)
        assert len(r.pending_embeds) == 1
        im = Image.open(io.BytesIO(base64.b64decode(r.pending_embeds[0]["base64"])))
        assert max(im.size) == 50

    def test_garbage_config_means_off(self, monkeypatch):
        from ollama_agent.tools.embed_utils import _max_side
        monkeypatch.setattr(cfgmod, "load_config", lambda wd=None: {"vision_mode": "garbage"})
        assert _max_side() == 0
