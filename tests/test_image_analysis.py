"""Regression tests for the image-analysis tool.

Covers the 3.1.3 hardening pass (field-found 2026-12-13): OpenAI-compatibility
end-to-end with a stubbed SDK and config, configurable max_tokens (thinking
models burning a hardcoded cap on hidden reasoning), api_key resolution
(config → OLLAMA_API_KEY → literal "ollama"), empty-completion surfacing with
a max_tokens hint, worker thread termination on timeout (timeout passed to the
native Ollama client so the HTTP call self-terminates), and single-load config
handling. All network/SDK calls are monkeypatched — no real I/O beyond a
tiny temp PNG.
"""

import base64
import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ollama_agent.tools.image_analysis import ImageAnalysisTool

# A 1x1 PNG, minimal but valid
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGMAAQAABQAB"
    "DQYtAAAAAElFTkSuQmCC"
)


@pytest.fixture
def png_file(tmp_path):
    p = tmp_path / "img.png"
    p.write_bytes(TINY_PNG)
    return str(p)


@pytest.fixture
def tool():
    return ImageAnalysisTool()


def _stub_config(monkeypatch, section):
    """Force load_config to return a config with the given image_analysis section."""
    import ollama_agent.tools._config as cfg_mod

    def fake_load_config(workdir=None):
        return {"tools": {"image_analysis": dict(section)}}

    monkeypatch.setattr(cfg_mod, "load_config", fake_load_config)


def _fake_openai_sdk(monkeypatch, seen, content="ok"):
    class FakeCompletions:
        def create(self, **kwargs):
            seen.update(kwargs)
            m = type("M", (), {"content": content})()
            ch = type("C", (), {"message": m})()
            return type("R", (), {"choices": [ch]})()

    class FakeOpenAI:
        def __init__(self, base_url=None, api_key=None):
            seen["base_url"] = base_url
            seen["api_key"] = api_key
            self.chat = type("Chat", (), {"completions": FakeCompletions()})()

    monkeypatch.setitem(sys.modules, "openai", type("S", (), {"OpenAI": FakeOpenAI}))


# ── OpenAI path end-to-end ───────────────────────────────────────────────

def test_openai_type_end_to_end(tool, png_file, monkeypatch):
    _stub_config(monkeypatch, {
        "base_url": "http://myvision.example:9000",
        "model": "gpt-4o-mini",
        "api_type": "openai",
        "api_key": "sk-config",
        "timeout": 99,
        "max_tokens": 7777,
    })
    seen = {}
    _fake_openai_sdk(monkeypatch, seen, content="an answer")

    out = tool.execute({"path": png_file}, workdir=os.getcwd())
    assert "an answer" in out
    # /v1 suffix appended, api_key + max_completion_tokens + timeout passed through
    # (modern param first; max_tokens is the fallback for older gateways)
    assert seen["base_url"].endswith("/v1") and "myvision.example:9000" in seen["base_url"]
    assert seen["api_key"] == "sk-config"
    assert seen["max_completion_tokens"] == 7777
    assert seen["timeout"] == 99


def test_base_url_v1_suffix_not_duplicated(tool, png_file, monkeypatch):
    for raw in ("http://host:8080", "http://host:8080/", "http://host:8080/v1/"):
        _stub_config(monkeypatch, {
            "base_url": raw, "model": "m", "api_type": "openai", "api_key": "k",
        })
        seen = {}
        _fake_openai_sdk(monkeypatch, seen)
        out = tool.execute({"path": png_file}, workdir=os.getcwd())
        assert "ok" in out
        assert seen["base_url"].endswith("/v1")
        assert not seen["base_url"].endswith("/v1/v1")


# ── max_tokens resolution ────────────────────────────────────────────────

def test_max_tokens_from_config(tool, png_file, monkeypatch):
    _stub_config(monkeypatch, {
        "base_url": "http://h", "model": "m", "api_type": "openai",
        "api_key": "k", "max_tokens": 20000,
    })
    seen = {}
    _fake_openai_sdk(monkeypatch, seen)
    tool.execute({"path": png_file}, workdir=os.getcwd())
    assert seen["max_completion_tokens"] == 20000


def test_max_tokens_param_overrides_config(tool, png_file, monkeypatch):
    _stub_config(monkeypatch, {
        "base_url": "http://h", "model": "m", "api_type": "openai",
        "api_key": "k", "max_tokens": 20000,
    })
    seen = {}
    _fake_openai_sdk(monkeypatch, seen)
    tool.execute({"path": png_file, "max_tokens": "512"}, workdir=os.getcwd())
    assert seen["max_completion_tokens"] == 512


def test_max_tokens_coercion_edge_cases(tool, png_file, monkeypatch):
    """max_tokens is a token count, not a timeout: positive int coercion.
    Numeric strings accepted; bool/None/unparsable/non-positive → config
    default (4096 when unset). Previously routed through coerce_timeout,
    which returned a float and treated 0 as 'unset' via `or`."""
    _stub_config(monkeypatch, {
        "base_url": "http://h", "model": "m", "api_type": "openai", "api_key": "k",
    })
    cases = [
        ("2048", 2048),      # numeric string
        (1500.0, 1500),       # float → int
        (True, 4096),         # bool is not a token count
        ("abc", 4096),       # unparsable
        (0, 4096),            # non-positive
        (-5, 4096),
        (None, 4096),
    ]
    for value, expected in cases:
        seen = {}
        _fake_openai_sdk(monkeypatch, seen)
        tool.execute({"path": png_file, "max_tokens": value}, workdir=os.getcwd())
        assert seen["max_completion_tokens"] == expected, value
        assert isinstance(seen["max_completion_tokens"], int), value


def test_max_tokens_config_default_when_unset(tool, png_file, monkeypatch):
    _stub_config(monkeypatch, {
        "base_url": "http://h", "model": "m", "api_type": "openai", "api_key": "k",
    })
    seen = {}
    _fake_openai_sdk(monkeypatch, seen)
    tool.execute({"path": png_file}, workdir=os.getcwd())
    assert seen["max_completion_tokens"] == 4096


@pytest.mark.parametrize("bad", [0, -5, "abc", True, "", 3.9])
def test_max_tokens_invalid_falls_back_to_config(tool, png_file, monkeypatch, bad):
    """max_tokens is a token count, not a timeout: non-positive/bool/unparsable
    values fall back to the config default; a float is truncated to int."""
    _stub_config(monkeypatch, {
        "base_url": "http://h", "model": "m", "api_type": "openai",
        "api_key": "k", "max_tokens": 20000,
    })
    seen = {}
    _fake_openai_sdk(monkeypatch, seen)
    tool.execute({"path": png_file, "max_tokens": bad}, workdir=os.getcwd())
    expected = 3 if bad == 3.9 else 20000
    assert seen["max_completion_tokens"] == expected


# ── api_key resolution ───────────────────────────────────────────────────

def test_api_key_env_fallback(tool, png_file, monkeypatch):
    seen = {}
    _stub_config(monkeypatch, {
        "base_url": "http://h", "model": "m", "api_type": "openai",
    })
    _fake_openai_sdk(monkeypatch, seen)
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    tool.execute({"path": png_file}, workdir=os.getcwd())
    assert seen["api_key"] == "ollama"

    seen.clear()
    monkeypatch.setenv("OLLAMA_API_KEY", "sk-from-env")
    tool.execute({"path": png_file}, workdir=os.getcwd())
    assert seen["api_key"] == "sk-from-env"


# ── Empty completion handling ────────────────────────────────────────────

def test_empty_completion_error_with_hint(tool, png_file, monkeypatch):
    _stub_config(monkeypatch, {
        "base_url": "http://h", "model": "m", "api_type": "openai",
        "api_key": "k", "max_tokens": 100,
    })
    _fake_openai_sdk(monkeypatch, {}, content="")

    out = tool.execute({"path": png_file}, workdir=os.getcwd())
    assert "[Error:" in out
    assert "max_tokens" in out


def test_none_content_error_with_hint(tool, png_file, monkeypatch):
    _stub_config(monkeypatch, {
        "base_url": "http://h", "model": "m", "api_type": "openai", "api_key": "k",
    })
    _fake_openai_sdk(monkeypatch, {}, content=None)

    out = tool.execute({"path": png_file}, workdir=os.getcwd())
    assert "[Error:" in out
    assert "max_tokens" in out


# ── Timeout / thread behavior ────────────────────────────────────────────

def test_timeout_returns_error_and_client_gets_timeout(tool, png_file, monkeypatch):
    """The native Ollama client must receive timeout= so the HTTP call
    self-terminates and the worker thread exits (no leaked threads)."""
    captured = []

    class FakeOllamaClient:
        def __init__(self, host=None, timeout=None):
            captured.append({"host": host, "timeout": timeout})
            if timeout is None:
                raise AssertionError("Client must be constructed with timeout")
            self._timeout = timeout

        def chat(self, model=None, messages=None):
            # Simulates a hung request that the client's own timeout
            # terminates (the real ollama Client self-terminates at timeout=).
            # Sleep well past the tool's wait so the timeout branch is
            # deterministic (no race between wait(1) and sleep(1)).
            time.sleep(self._timeout + 5 if self._timeout else 30)

    monkeypatch.setitem(sys.modules, "ollama", type("O", (), {"Client": FakeOllamaClient}))
    _stub_config(monkeypatch, {
        "base_url": "http://h", "model": "m", "api_type": "ollama", "timeout": 1,
    })

    before = threading.active_count()
    t0 = time.time()
    out = tool.execute({"path": png_file}, workdir=os.getcwd())
    elapsed = time.time() - t0

    assert "timed out after 1s" in out
    assert elapsed < 1 + 10, f"image-analysis hung for {elapsed:.1f}s"
    assert captured and captured[0]["timeout"] == 1

    # Worker thread must not leak: it self-terminates via the client timeout.
    deadline = time.time() + 5
    while threading.active_count() > before and time.time() < deadline:
        time.sleep(0.05)
    assert threading.active_count() <= before, "worker thread leaked after timeout"


def test_worker_error_propagates(tool, png_file, monkeypatch):
    _stub_config(monkeypatch, {
        "base_url": "http://h", "model": "m", "api_type": "ollama",
    })

    class FakeOllamaClient:
        def __init__(self, host=None, timeout=None):
            pass

        def chat(self, model=None, messages=None):
            raise RuntimeError("boom")

    monkeypatch.setitem(sys.modules, "ollama", type("O", (), {"Client": FakeOllamaClient}))

    out = tool.execute({"path": png_file}, workdir=os.getcwd())
    assert "[Error:" in out and "boom" in out


def test_success_returns_promptly_with_metadata(tool, png_file, monkeypatch):
    """done_event.set() regression: a fast successful call must NOT wait for
    the full timeout (the worker must signal completion)."""
    _stub_config(monkeypatch, {
        "base_url": "http://h:1", "model": "vis-m", "api_type": "ollama", "timeout": 60,
    })

    class FakeOllamaClient:
        def __init__(self, host=None, timeout=None):
            pass

        def chat(self, model=None, messages=None):
            return {"message": {"content": "saw it"}}

    monkeypatch.setitem(sys.modules, "ollama", type("O", (), {"Client": FakeOllamaClient}))

    t0 = time.time()
    out = tool.execute({"path": png_file}, workdir=os.getcwd())
    elapsed = time.time() - t0
    assert elapsed < 5, f"success path waited {elapsed:.1f}s — done_event.set() missing?"
    assert out.startswith("[image-analysis | model: vis-m | base_url: http://h:1 | api_type: ollama]")
    assert "saw it" in out


# ── Existing behavior guards ────────────────────────────────────────────

def test_missing_path_param(tool):
    out = tool.execute({}, workdir=os.getcwd())
    assert "'path' parameter is required" in out


def test_file_not_found(tool, tmp_path):
    out = tool.execute({"path": "nope.png"}, workdir=str(tmp_path))
    assert "File not found" in out


def test_non_image_extension_rejected(tool, tmp_path):
    p = tmp_path / "data.zip"
    p.write_bytes(b"PK\x03\x04")
    out = tool.execute({"path": "data.zip"}, workdir=str(tmp_path))
    assert "Not an image file" in out


def test_image_too_large(tool, tmp_path, monkeypatch):
    p = tmp_path / "big.png"
    p.write_bytes(TINY_PNG)
    monkeypatch.setattr(os.path, "getsize", lambda path: 21 * 1024 * 1024)
    out = tool.execute({"path": "big.png"}, workdir=str(tmp_path))
    assert "Image too large" in out


def test_do_not_truncate_flag(tool):
    assert tool.do_not_truncate_observations is True
