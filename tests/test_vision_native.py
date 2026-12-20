"""Tests for --vision-native (native multimodal mode).

One file, sections per implementation step (dev-docs/VISION-NATIVE.md plan).

Step 0 — capability matrix + vision_native config (foundation, no behavior).
Step 1 — mode flag + /vision-native slash command + status (UX surface).
"""

import json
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


@pytest.fixture
def make_session(monkeypatch):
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

    def factory(**overrides):
        monkeypatch.setattr(
            ChatSession, "_model_supports_tools",
            lambda self, host, model, api_type_is_openai=False: True, raising=False)
        monkeypatch.setattr(ChatSession, "_probe_native_tools", lambda self: None,
                            raising=False)
        monkeypatch.setattr(backends_mod, "create_backend",
                            lambda **kw: FakeBackend(**kw))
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


# ── Step 0: vision_native config section ───────────────────────────────


class TestVisionConfig:
    def test_default_config_section(self):
        assert DEFAULT_CONFIG["vision_native"] == {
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
            json.dumps({"vision_native": {"token_estimate": 2500}}))
        got = get_vision_config(str(tmp_path))
        assert got == {"token_estimate": 2500, "strip_on_save": True, "max_side": 0}

    def test_accessor_survives_garbage_user_config(self, tmp_path):
        (tmp_path / ".ollama_agent.json").write_text("{not json")
        assert get_vision_config(str(tmp_path))["token_estimate"] == 1000

    def test_load_config_inherits_vision_section(self, tmp_path):
        """A user config with unrelated keys still gets vision_native defaults."""
        (tmp_path / ".ollama_agent.json").write_text(json.dumps({"user_name": "Andrei"}))
        config = cfgmod.load_config(str(tmp_path))
        assert config["vision_native"] == DEFAULT_CONFIG["vision_native"]
        assert config["user_name"] == "Andrei"


# ── Step 1: mode flag ──────────────────────────────────────────────────


class TestVisionNativeFlag:
    def test_argparse_default_off(self):
        from ollama_agent.cli import build_parser
        assert build_parser().parse_args([]).vision_native is False

    def test_argparse_store_true(self):
        from ollama_agent.cli import build_parser
        assert build_parser().parse_args(["--vision-native"]).vision_native is True


# ── Step 1: session init + backend kind ────────────────────────────────


class TestSessionBackendKind:
    def test_default_off_and_kind_openai(self, make_session):
        s = make_session(api_type="openai")
        assert s.vision_native is False
        assert s._backend_kind == "openai"

    def test_flag_on(self, make_session):
        s = make_session(api_type="openai", vision_native=True)
        assert s.vision_native is True

    def test_kind_ollama(self, make_session):
        s = make_session(api_type="ollama")
        assert s._backend_kind == "ollama"

    def test_kind_flips_on_llm_swap(self, make_session):
        s = make_session(api_type="openai")
        s._rebuild_backend(api_type="ollama", model="other-model", ctx_size=4096)
        assert s._backend_kind == "ollama"
        s._rebuild_backend(api_type="openai", model="other-model", ctx_size=4096)
        assert s._backend_kind == "openai"


# ── Step 1: /vision-native slash command ───────────────────────────────


class TestVisionNativeCommand:
    def test_toggle(self, make_session, out):
        s = make_session()
        assert s.vision_native is False
        assert _run_cmd(s, "/vision-native") == "continue"
        assert s.vision_native is True
        assert any("native" in line for line in out)
        _run_cmd(s, "/vision-native")
        assert s.vision_native is False

    def test_on_off_explicit(self, make_session, out):
        s = make_session()
        _run_cmd(s, "/vision-native on")
        assert s.vision_native is True
        _run_cmd(s, "/vision-native off")
        assert s.vision_native is False
        _run_cmd(s, "/vision-native on")
        assert s.vision_native is True  # idempotent set, no toggle-back

    def test_status_shows_state_even_when_off(self, make_session, out):
        s = make_session(api_type="openai")
        assert _run_cmd(s, "/vision-native status") == "continue"
        text = "\n".join(out)
        assert "Vision mode: tool" in text
        assert "openai" in text
        assert "image: native" in text
        assert "pdf: native" in text
        assert "audio: native" in text

    def test_status_ollama_rows(self, make_session, out):
        s = make_session(api_type="ollama")
        _run_cmd(s, "/vision-native status")
        text = "\n".join(out)
        assert "ollama" in text
        assert "image: native" in text
        assert "pdf: fallback (text extraction)" in text
        assert "audio: unsupported" in text

    def test_unknown_arg_shows_usage(self, make_session, out):
        s = make_session()
        _run_cmd(s, "/vision-native sideways")
        assert s.vision_native is False
        assert any("usage" in line.lower() for line in out)


# ── Step 1: prompt rebuild on toggle ───────────────────────────────────


class TestVisionPromptReinject:
    def test_history0_rebuilt_on_toggle(self, make_session, out):
        s = make_session()
        assert s.history and s.history[0]["role"] == "system"
        before = s.history[0]["content"]
        _run_cmd(s, "/vision-native on")
        after = s.history[0]["content"]
        # The rebuilt prompt contains the native-multimodal section only when on
        assert "Native multimodal input" in after
        assert "Native multimodal input" not in before
        # Re-injection appends a system + assistant ack pair (do_sober pattern)
        assert any(m["role"] == "assistant" for m in s.history[-2:])

    def test_section_absent_after_off(self, make_session, out):
        s = make_session()
        _run_cmd(s, "/vision-native on")
        _run_cmd(s, "/vision-native off")
        assert "Native multimodal input" not in s.history[0]["content"]

    def test_text_protocol_prompt_still_rebuilt(self, make_session, out):
        s = make_session(api_type="ollama", tools_mode="text")
        _run_cmd(s, "/vision-native on")
        assert "Native multimodal input" in s.history[0]["content"]


# ── Step 1: status line ────────────────────────────────────────────────


class TestVisionStatusLine:
    def test_show_ctx_appends_vision_when_native(self, make_session, out):
        s = make_session(vision_native=True)
        s.show_ctx()
        assert any("vision: native" in line for line in out)

    def test_show_ctx_appends_tool_by_default(self, make_session, out):
        s = make_session()
        s.show_ctx()
        assert any("vision: tool" in line for line in out)

    def test_logged_with_ctx(self, make_session, out, monkeypatch):
        s = make_session(vision_native=True)
        logged = []
        monkeypatch.setattr(s, "_log", lambda role, msg: logged.append((role, msg)))
        s.show_ctx()
        assert any("vision: native" in msg for _, msg in logged)


# ── Step 1: prompt text flips (NEVER-ask lines) ─────────────────────────


class TestPromptTextFlip:
    def test_native_prompt_uses_embed_bin(self):
        from ollama_agent.tools import tools_native_prompt
        nat = tools_native_prompt(channel="hybrid", vision_native=True)
        plain = tools_native_prompt(channel="hybrid", vision_native=False)
        assert "embed-bin" in nat
        assert "image-analysis` is the fallback" in nat
        assert "NEVER ask the user to attach" not in nat
        assert "NEVER ask the user to attach" in plain
        assert "embed-bin" not in plain

    def test_text_protocol_prompt_flips(self, tmp_path):
        from ollama_agent.tools import tools_system_prompt
        # vision_native=False keeps the classic guard
        plain = tools_system_prompt(workdir=str(tmp_path), vision_native=False)
        assert "NEVER ask the user to /attach-bin or /embed-bin" in plain
        nat = tools_system_prompt(workdir=str(tmp_path), vision_native=True)
        assert "embed-bin" in nat
        assert "NEVER ask the user to /attach-bin or /embed-bin" not in nat

    def test_vision_native_prompt_constant(self):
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
