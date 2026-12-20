"""Tests for the /embed-bin command handler (do_embed_bin) and _unquote_path.

Covers every validation branch of do_embed_bin: usage, missing file, unknown
extension, non-image type, oversize, unreadable file, and the happy path
(queues {filename, mime, size, base64} into pending_embeds). No network —
the command only reads the file and queues it.
"""

import base64
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ollama_agent.commands import CommandMixin, _unquote_path

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGMAAQAABQAB"
    "DQYtAAAAAElFTkSuQmCC"
)


class _Recorder(CommandMixin):
    """CommandMixin needs only workdir + pending_embeds + an agent_print sink."""

    def __init__(self, workdir):
        self.workdir = workdir
        self.pending_embeds = []
        self.printed = []

    # CommandMixin imports agent_print at module level; patch the module
    # attribute instead so the mixin's calls land in our recorder.


@pytest.fixture
def rec(tmp_path, monkeypatch):
    import ollama_agent.commands as cmd_mod
    r = _Recorder(str(tmp_path))
    monkeypatch.setattr(cmd_mod, "agent_print", lambda *a, **k: r.printed.append(" ".join(str(x) for x in a)))
    return r


def _png(tmp_path, name="a.png", data=TINY_PNG):
    p = tmp_path / name
    p.write_bytes(data)
    return p


# ── _unquote_path ────────────────────────────────────────────────────────

def test_unquote_strips_matching_double_quotes():
    assert _unquote_path('"C:\\pics\\a.png"') == "C:\\pics\\a.png"


def test_unquote_strips_matching_single_quotes():
    assert _unquote_path("'a.png'") == "a.png"


def test_unquote_keeps_unbalanced_quotes():
    # A lone quote may be part of the filename — never stripped
    assert _unquote_path('"a.png') == '"a.png'
    assert _unquote_path("a.png'") == "a.png'"


def test_unquote_keeps_mixed_quote_pair():
    assert _unquote_path('"a.png\'') == '"a.png\''


def test_unquote_strips_only_one_layer():
    assert _unquote_path('""a.png""') == '"a.png"'


def test_unquote_no_quotes():
    assert _unquote_path("a.png") == "a.png"


# ── do_embed_bin validation branches ────────────────────────────────────

def test_embed_bin_usage_when_empty(rec):
    rec.do_embed_bin("")
    assert rec.pending_embeds == []
    assert any("Usage" in p for p in rec.printed)


def test_embed_bin_file_not_found(rec):
    rec.do_embed_bin("nope.png")
    assert rec.pending_embeds == []
    assert any("not found" in p.lower() for p in rec.printed)


def test_embed_bin_unknown_extension(rec, tmp_path):
    f = tmp_path / "x.unknownext"
    f.write_bytes(b"zz")
    rec.do_embed_bin(str(f))
    assert rec.pending_embeds == []
    assert any("Unknown binary type" in p for p in rec.printed)


def test_embed_bin_rejects_non_image(rec, tmp_path):
    f = tmp_path / "doc.pdf"
    f.write_bytes(b"%PDF-1.4")
    rec.do_embed_bin(str(f))
    assert rec.pending_embeds == []
    assert any("Not an image type" in p for p in rec.printed)


def test_embed_bin_rejects_oversize(rec, tmp_path, monkeypatch):
    f = _png(tmp_path)
    monkeypatch.setattr(os.path, "getsize", lambda p: 21 * 1024 * 1024)
    rec.do_embed_bin(str(f))
    assert rec.pending_embeds == []
    assert any("too large" in p.lower() for p in rec.printed)


def test_embed_bin_read_error(rec, tmp_path, monkeypatch):
    f = _png(tmp_path)
    real_open = open

    def boom(path, *a, **k):
        if path.endswith("a.png"):
            raise OSError("disk on fire")
        return real_open(path, *a, **k)

    monkeypatch.setattr("builtins.open", boom)
    rec.do_embed_bin(str(f))
    assert rec.pending_embeds == []
    assert any("Error reading" in p for p in rec.printed)


def test_embed_bin_happy_path_queues_embed(rec, tmp_path):
    f = _png(tmp_path)
    rec.do_embed_bin(str(f))
    assert len(rec.pending_embeds) == 1
    e = rec.pending_embeds[0]
    assert e["filename"] == "a.png"
    assert e["mime"] == "image/png"
    assert e["size"] == len(TINY_PNG)
    assert base64.b64decode(e["base64"]) == TINY_PNG
    assert any("Image embedded" in p for p in rec.printed)


def test_embed_bin_relative_path_resolved_against_workdir(rec, tmp_path):
    _png(tmp_path)
    rec.do_embed_bin("a.png")
    assert len(rec.pending_embeds) == 1
    assert rec.pending_embeds[0]["filename"] == "a.png"


def test_embed_bin_strips_outer_quotes(rec, tmp_path):
    f = _png(tmp_path)
    rec.do_embed_bin(f'"{f}"')
    assert len(rec.pending_embeds) == 1


def test_embed_bin_accumulates_multiple(rec, tmp_path):
    _png(tmp_path, "a.png")
    _png(tmp_path, "b.png")
    rec.do_embed_bin("a.png")
    rec.do_embed_bin("b.png")
    assert [e["filename"] for e in rec.pending_embeds] == ["a.png", "b.png"]
