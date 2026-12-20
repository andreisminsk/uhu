"""Tests for /embed-bin MIME propagation (session → history → wire).

Field-found 2026-12-20: _build_message kept only e["base64"] from each
pending embed, so the per-image MIME was lost before reaching history.
OpenAIBackend._sanitize_messages then had to hardcode image/jpeg for every
embedded image — a PNG went out labeled as JPEG. The fix carries a parallel
image_mimes list from pending_embeds through _build_message into
msg["image_mimes"], consumed at the OpenAI wire boundary.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ollama_agent.session import ChatSession
from ollama_agent.backends import OpenAIBackend


def _bare_session():
    s = ChatSession.__new__(ChatSession)
    s.pending_content = []
    s.pending_embeds = []
    return s


def _embed(s, b64, mime, filename="x"):
    s.pending_embeds.append({"filename": filename, "mime": mime, "size": 1, "base64": b64})


def test_build_message_returns_mimes_parallel_to_images():
    s = _bare_session()
    _embed(s, "AAA", "image/png")
    _embed(s, "BBB", "image/webp")
    text, images, mimes = s._build_message("compare these")
    assert images == ["AAA", "BBB"]
    assert mimes == ["image/png", "image/webp"]
    assert "2 images attached" in text
    # pending_embeds drained
    assert s.pending_embeds == []


def test_build_message_no_images_returns_none_triple():
    s = _bare_session()
    text, images, mimes = s._build_message("hello")
    assert images is None and mimes is None
    assert text == "hello"


def test_build_message_missing_mime_defaults_to_jpeg():
    s = _bare_session()
    s.pending_embeds.append({"filename": "x", "size": 1, "base64": "AAA"})  # no mime key
    _, _, mimes = s._build_message("")
    assert mimes == ["image/jpeg"]


def test_build_message_empty_input_gets_describe_prompt():
    s = _bare_session()
    _embed(s, "AAA", "image/png")
    text, _, _ = s._build_message("")
    assert "Describe this image." in text


def test_wire_end_to_end_png_not_mislabeled():
    """The whole point: a PNG embed must reach the OpenAI wire as image/png."""
    s = _bare_session()
    _embed(s, "AAA", "image/png")
    _, images, mimes = s._build_message("what is this?")
    msg = {"role": "user", "content": "what is this?", "images": images}
    if mimes:
        msg["image_mimes"] = mimes
    be = OpenAIBackend("http://localhost:9999/v1", "k", "t", 48000)
    out = be._sanitize_messages([msg])
    url = out[0]["content"][1]["image_url"]["url"]
    assert url == "data:image/png;base64,AAA"
