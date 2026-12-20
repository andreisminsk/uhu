"""Tests for in-context images on the OpenAI-compatible backend (/embed-bin).

Field case 2026-12-18: _send stores msg["images"] (native Ollama shape), but
OpenAIBackend._sanitize_messages built only {role, content} — the images key
was silently dropped, so /embed-bin never reached OpenAI-compatible models.
The fix converts images to multimodal content parts at the wire boundary.
"""

from ollama_agent.backends import OpenAIBackend, OllamaNativeBackend


def _backend():
    return OpenAIBackend("http://localhost:9999/v1", "k", "t", 48000)


B64 = "aGVsbG8="  # "hello"


def _image_urls(entry):
    return [p["image_url"]["url"] for p in entry["content"] if p["type"] == "image_url"]


# ── images → multimodal parts ───────────────────────────────────────────

def test_images_converted_to_multimodal_parts():
    be = _backend()
    msgs = [{"role": "user", "content": "what is this?", "images": [B64]}]
    out = be._sanitize_messages(msgs)
    assert len(out) == 1
    content = out[0]["content"]
    assert isinstance(content, list)
    assert content[0] == {"type": "text", "text": "what is this?"}
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"] == f"data:image/jpeg;base64,{B64}"


def test_multiple_images_all_converted():
    be = _backend()
    msgs = [{"role": "user", "content": "compare", "images": [B64, B64, B64]}]
    out = be._sanitize_messages(msgs)
    parts = out[0]["content"]
    assert len(parts) == 4  # 1 text + 3 images
    assert sum(1 for p in parts if p["type"] == "image_url") == 3


# ── per-image MIME (image_mimes) ─────────────────────────────────────────

def test_image_mimes_used_for_data_uri():
    """A PNG embedded via /embed-bin must go out as data:image/png — not
    mislabeled image/jpeg. The MIME travels in a parallel image_mimes list."""
    be = _backend()
    msgs = [{"role": "user", "content": "what is this?",
            "images": [B64], "image_mimes": ["image/png"]}]
    out = be._sanitize_messages(msgs)
    assert _image_urls(out[0]) == [f"data:image/png;base64,{B64}"]


def test_image_mimes_mixed_per_image():
    be = _backend()
    msgs = [{"role": "user", "content": "compare", "images": [B64, B64, B64],
            "image_mimes": ["image/png", "image/webp", "image/gif"]}]
    out = be._sanitize_messages(msgs)
    assert [u.split(";")[0] for u in _image_urls(out[0])] == [
        "data:image/png", "data:image/webp", "data:image/gif"]


def test_image_mimes_missing_falls_back_to_jpeg():
    """Sessions restored from before image_mimes existed: jpeg fallback."""
    be = _backend()
    msgs = [{"role": "user", "content": "q", "images": [B64]}]
    out = be._sanitize_messages(msgs)
    assert _image_urls(out[0]) == [f"data:image/jpeg;base64,{B64}"]


def test_image_mimes_short_or_empty_entries_fall_back_to_jpeg():
    """A mimes list shorter than images, or with empty/None entries, must not
    raise — each missing entry falls back to jpeg per image."""
    be = _backend()
    cases = [
        (["image/png"], ["data:image/png", "data:image/jpeg"]),
        (["", None], ["data:image/jpeg", "data:image/jpeg"]),
    ]
    for mimes, expected in cases:
        msgs = [{"role": "user", "content": "q", "images": [B64, B64],
                 "image_mimes": mimes}]
        out = be._sanitize_messages(msgs)
        urls = [u.split(";")[0] for u in _image_urls(out[0])]
        assert urls == expected, mimes


def test_image_mimes_not_leaked_on_wire_or_mutated():
    """image_mimes is uhu-internal metadata: never sent to the server, and
    the stored history entry must keep it untouched (AS-IS-HISTORY-ARCH)."""
    be = _backend()
    original = {"role": "user", "content": "q", "images": [B64],
                "image_mimes": ["image/png"]}
    out = be._sanitize_messages([original])
    assert "image_mimes" not in out[0]
    assert original["image_mimes"] == ["image/png"]


def test_native_backend_strips_image_mimes():
    """The native /api/chat sanitizer must drop image_mimes — Ollama has no
    such field and may reject unknown keys."""
    msgs = [{"role": "user", "content": "q", "images": [B64],
             "image_mimes": ["image/png"]}]
    out = OllamaNativeBackend._sanitize_messages(msgs)
    assert "image_mimes" not in out[0]
    assert out[0]["images"] == [B64]
    assert msgs[0]["image_mimes"] == ["image/png"]  # stored entry untouched


# ── native tool calls on the /v1 wire ────────────────────────────────────

def test_native_tool_calls_converted_to_openai_shape():
    be = _backend()
    msgs = [{"role": "assistant", "content": "",
             "native_tool_calls": [{"name": "read_file", "params": {"path": "a.py"}}]}]
    out = be._sanitize_messages(msgs)
    assert out[0]["tool_calls"][0]["function"]["name"] == "read_file"
    assert "native_tool_calls" not in out[0]


def test_native_tool_calls_have_type_field():
    """Field case 2026-12-18 (gpt-6.3-astra): OpenAI's /v1 requires
    'type': 'function' on each tool_call entry — Ollama's /v1 tolerates the
    omission, OpenAI's API rejects with "Missing required parameter:
    'messages[N].tool_calls[0].type'". The sanitizer must emit it."""
    be = _backend()
    msgs = [{"role": "assistant", "content": "",
             "native_tool_calls": [{"name": "read_file", "params": {"path": "a.py"}},
                                   {"name": "run_command", "params": {"command": "dir"}}]}]
    out = be._sanitize_messages(msgs)
    for tc in out[0]["tool_calls"]:
        assert tc["type"] == "function"
        assert tc["function"]["name"]
        assert isinstance(tc["function"]["arguments"], str)


# ── token counting / trimming with image messages ───────────────────────

def test_token_counter_handles_image_messages():
    """TokenCounter must not crash on image messages (counts text only)."""
    from ollama_agent.backends import TokenCounter
    tc = TokenCounter("t")
    msgs = [{"role": "user", "content": "hello world", "images": [B64]}]
    n = tc.count(msgs)
    assert n > 0


def test_trimmer_handles_image_messages():
    """HistoryTrimmer must not crash on image messages."""
    from ollama_agent.backends import HistoryTrimmer, TokenCounter
    tc = TokenCounter("t")
    tr = HistoryTrimmer(tc, max_tokens=100, reserve_output=10)
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hello", "images": [B64]},
        {"role": "assistant", "content": "hi"},
    ]
    out = tr.trim(msgs)
    assert isinstance(out, list) and len(out) >= 1
