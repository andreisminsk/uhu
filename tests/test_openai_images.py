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
