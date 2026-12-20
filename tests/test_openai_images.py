"""Tests for in-context images on the OpenAI-compatible backend (/embed-bin).

Field case 2026-12-18: _send stores msg["images"] (native Ollama shape), but
OpenAIBackend._sanitize_messages built only {role, content} — the images key
was silently dropped, so /embed-bin never reached OpenAI-compatible models.
The fix converts images to multimodal content parts at the wire boundary.
"""

from ollama_agent.backends import OpenAIBackend


def _backend():
    return OpenAIBackend("http://localhost:9999/v1", "k", "t", 48000)


B64 = "aGVsbG8="  # "hello"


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


def test_image_mimes_used_for_data_uri():
    """Per-image MIME must travel to the wire: a PNG embedded via /embed-bin
    goes out as data:image/png, not the old hardcoded image/jpeg."""
    be = _backend()
    msgs = [{"role": "user", "content": "what is this?",
            "images": [B64, B64], "image_mimes": ["image/png", "image/webp"]}]
    out = be._sanitize_messages(msgs)
    urls = [p["image_url"]["url"] for p in out[0]["content"] if p["type"] == "image_url"]
    assert urls == [f"data:image/png;base64,{B64}", f"data:image/webp;base64,{B64}"]
    assert "image_mimes" not in out[0]


def test_image_mimes_missing_falls_back_to_jpeg():
    """Sessions restored from before image_mimes existed: jpeg fallback."""
    be = _backend()
    msgs = [{"role": "user", "content": "q", "images": [B64]}]
    out = be._sanitize_messages(msgs)
    assert out[0]["content"][1]["image_url"]["url"] == f"data:image/jpeg;base64,{B64}"


def test_image_mimes_short_list_falls_back_to_jpeg():
    """A truncated/misaligned mimes list must not raise — missing entries fall back."""
    be = _backend()
    msgs = [{"role": "user", "content": "q", "images": [B64, B64],
    "image_mimes": ["image/png"]}]
    out = be._sanitize_messages(msgs)
    urls = [p["image_url"]["url"] for p in out[0]["content"] if p["type"] == "image_url"]
    assert urls[0].startswith("data:image/png;")
    assert urls[1].startswith("data:image/jpeg;")


def test_native_wire_strips_image_mimes():
    """image_mimes is uhu-internal — the native /api/chat sanitizer must never
    forward it (unknown keys may be rejected by the server)."""
    from ollama_agent.backends import OllamaNativeBackend
    msgs = [{"role": "user", "content": "q", "images": [B64], "image_mimes": ["image/png"]}]
    out = OllamaNativeBackend._sanitize_messages(msgs)
    assert "image_mimes" not in out[0]
    assert out[0]["images"] == [B64]


def test_image_mimes_used_for_data_uri():
    """Per-image MIME (msg["image_mimes"], parallel to "images") must drive
    the data-URI type — a PNG goes out as image/png, not the jpeg fallback."""
    be = _backend()
    msgs = [{"role": "user", "content": "q", "images": [B64, B64],
            "image_mimes": ["image/png", "image/gif"]}]
    out = be._sanitize_messages(msgs)
    urls = [p["image_url"]["url"] for p in out[0]["content"] if p["type"] == "image_url"]
    assert urls == [f"data:image/png;base64,{B64}", f"data:image/gif;base64,{B64}"]
    assert "image_mimes" not in out[0]


def test_image_mimes_short_list_falls_back_to_jpeg():
    """A mimes list shorter than images (or empty entries) → jpeg fallback per image."""
    be = _backend()
    msgs = [{"role": "user", "content": "q", "images": [B64, B64, B64],
            "image_mimes": ["image/png", None]}]
    out = be._sanitize_messages(msgs)
    urls = [p["image_url"]["url"] for p in out[0]["content"] if p["type"] == "image_url"]
    assert urls[0].startswith("data:image/png;")
    assert urls[1].startswith("data:image/jpeg;")
    assert urls[2].startswith("data:image/jpeg;")


def test_image_mimes_not_leaked_to_native_wire():
    """Native /api/chat has no image_mimes field — the native sanitizer must
    strip it (unknown keys may be rejected by the server)."""
    from ollama_agent.backends import OllamaNativeBackend
    msgs = [{"role": "user", "content": "q", "images": [B64], "image_mimes": ["image/png"]}]
    out = OllamaNativeBackend._sanitize_messages(msgs)
    assert out[0]["images"] == [B64]
    assert "image_mimes" not in out[0]


# ── per-image MIME (image_mimes) ─────────────────────────────────────────

def test_image_mimes_used_for_data_uri():
    """A PNG embedded via /embed-bin must go out as data:image/png — not
    mislabeled image/jpeg. The MIME travels in a parallel image_mimes list."""
    be = _backend()
    msgs = [{"role": "user", "content": "what is this?",
            "images": [B64], "image_mimes": ["image/png"]}]
    out = be._sanitize_messages(msgs)
    assert out[0]["content"][1]["image_url"]["url"] == f"data:image/png;base64,{B64}"


def test_image_mimes_mixed_per_image():
    be = _backend()
    msgs = [{"role": "user", "content": "compare", "images": [B64, B64, B64],
            "image_mimes": ["image/png", "image/webp", "image/gif"]}]
    out = be._sanitize_messages(msgs)
    urls = [p["image_url"]["url"] for p in out[0]["content"] if p["type"] == "image_url"]
    assert [u.split(";")[0] for u in urls] == [
        "data:image/png", "data:image/webp", "data:image/gif"]


def test_image_mimes_missing_falls_back_to_jpeg():
    """Sessions restored from before image_mimes existed: jpeg fallback."""
    be = _backend()
    msgs = [{"role": "user", "content": "q", "images": [B64]}]
    out = be._sanitize_messages(msgs)
    assert out[0]["content"][1]["image_url"]["url"] == f"data:image/jpeg;base64,{B64}"


def test_image_mimes_short_or_invalid_falls_back_to_jpeg():
    be = _backend()
    # shorter list → first image honored, second falls back; empty entries
    # and non-list values → per-image jpeg fallback
    cases = [
        (["image/png"], ["data:image/png", "data:image/jpeg"]),
        (["", None], ["data:image/jpeg", "data:image/jpeg"]),
        ("image/png", ["data:image/jpeg", "data:image/jpeg"]),
    ]
    for mimes, expected in cases:
        msgs = [{"role": "user", "content": "q", "images": [B64, B64],
                     "image_mimes": mimes}]
        out = be._sanitize_messages(msgs)
        urls = [p["image_url"]["url"].split(";")[0]
                for p in out[0]["content"] if p["type"] == "image_url"]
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
    from ollama_agent.backends import OllamaNativeBackend
    msgs = [{"role": "user", "content": "q", "images": [B64],
             "image_mimes": ["image/png"]}]
    out = OllamaNativeBackend._sanitize_messages(msgs)
    assert "image_mimes" not in out[0]
    assert out[0]["images"] == [B64]
    assert msgs[0]["image_mimes"] == ["image/png"]  # stored entry untouched


def test_multiple_images_all_converted():
    be = _backend()
    msgs = [{"role": "user", "content": "compare", "images": [B64, B64, B64]}]
    out = be._sanitize_messages(msgs)
    parts = out[0]["content"]
    assert len(parts) == 4  # 1 text + 3 images
    assert sum(1 for p in parts if p["type"] == "image_url") == 3


def test_no_images_untouched():
    be = _backend()
    msgs = [{"role": "user", "content": "plain"}]
    out = be._sanitize_messages(msgs)
    assert out[0]["content"] == "plain"


def test_empty_images_list_untouched():
    be = _backend()
    msgs = [{"role": "user", "content": "plain", "images": []}]
    out = be._sanitize_messages(msgs)
    assert out[0]["content"] == "plain"


def test_stored_history_not_mutated():
    """The conversion must not mutate the stored history entry (AS-IS-HISTORY-ARCH)."""
    be = _backend()
    original = {"role": "user", "content": "q", "images": [B64]}
    msgs = [original]
    be._sanitize_messages(msgs)
    # Original still has the native shape: string content + images key
    assert original["content"] == "q"
    assert original["images"] == [B64]


def test_already_multimodal_passthrough():
    be = _backend()
    parts = [{"type": "text", "text": "hi"},
             {"type": "image_url", "image_url": {"url": "data:image/png;base64,xyz"}}]
    msgs = [{"role": "user", "content": parts}]
    out = be._sanitize_messages(msgs)
    assert out[0]["content"] is parts


def test_native_tool_calls_still_sanitized():
    """Regression: the native_tool_calls conversion must keep working."""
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
