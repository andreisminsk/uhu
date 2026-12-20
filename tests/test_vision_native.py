"""Tests for --vision-native (native multimodal mode).

One file, sections per implementation step (dev-docs/VISION-NATIVE.md plan).

Step 0 — capability matrix + vision_native config (foundation, no behavior).
"""

import json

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
        # PDF classifies via BIN_PDF_EXTENSIONS; BIN_MIME_TYPES is the audio set
        for mime in ("audio/mpeg", "audio/wav", "audio/x-wav", "audio/mp4", "audio/ogg"):
            assert mime in BIN_MIME_TYPES

    def test_image_extensions_derived_from_mime_map(self):
        assert BIN_IMAGE_EXTENSIONS == {
            ext for ext, mime in MIME_TYPES.items() if mime in IMAGE_MIME_TYPES
        }
        assert {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tiff", ".tif", ".ico"} <= BIN_IMAGE_EXTENSIONS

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
            json.dumps({"vision_native": {"token_estimate": 2500}})
        )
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
