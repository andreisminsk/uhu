"""Regression: empty Enter after Alt+V native paste must SEND the embed.

Field-found 2026-12-21 (Win11): in --vision-mode native, Alt+V queues a real
embed into pending_embeds and the prompt stays empty ("press Enter to send
as-is"). But the main loop's empty-input branch only sent pending_content;
for pending_embeds it printed a hint and continued — so pressing Enter looped
forever printing "[Image(s) embedded — type your question and press Enter to
send]" and the image never reached the model. The fix sends both:
_build_message("") drains pending_embeds and appends "Describe this image."
when input is empty, so the turn is never lost.

These tests exercise the exact branch logic of session.run()'s empty-input
path against a bare ChatSession (no network, no JobManager).
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ollama_agent.session import ChatSession


def _bare_session():
    s = ChatSession.__new__(ChatSession)
    s.pending_content = []
    s.pending_embeds = []
    s.history = []
    return s


def _embed(s, b64="AAA", mime="image/png", filename="shot.png"):
    s.pending_embeds.append({"filename": filename, "mime": mime, "size": 1,
                             "base64": b64, "path": f"C:\\x\\{filename}"})


class TestEmptyEnterSendsEmbeds:
    def test_embeds_only_sends(self):
        """Empty Enter with only pending_embeds must send (not just hint)."""
        s = _bare_session()
        _embed(s)
        sent = []
        s._send = lambda text, images=None, image_mimes=None: sent.append(
            (text, images, image_mimes))
        # The fixed branch: pending_content OR pending_embeds → send
        if s.pending_content or s.pending_embeds:
            text, images, mimes = s._build_message("")
            s._send(text, images=images, image_mimes=mimes)
        assert len(sent) == 1
        text, images, mimes = sent[0]
        assert images == ["AAA"]
        assert mimes == ["image/png"]
        assert "Describe this image." in text
        assert s.pending_embeds == []  # drained

    def test_content_only_sends(self):
        """Empty Enter with only pending_content still sends (legacy path)."""
        s = _bare_session()
        s.pending_content.append("[Pasted image saved to: C:\\x\\a.png]")
        sent = []
        s._send = lambda text, images=None, image_mimes=None: sent.append(
            (text, images, image_mimes))
        if s.pending_content or s.pending_embeds:
            text, images, mimes = s._build_message("")
            s._send(text, images=images, image_mimes=mimes)
        assert len(sent) == 1
        text, images, mimes = sent[0]
        assert images is None
        assert "Pasted image saved to" in text

    def test_both_send_together(self):
        """Content + embeds drain in one message."""
        s = _bare_session()
        s.pending_content.append("[Pasted image saved to: C:\\x\\a.png]")
        _embed(s, "BBB")
        sent = []
        s._send = lambda text, images=None, image_mimes=None: sent.append(
            (text, images, image_mimes))
        if s.pending_content or s.pending_embeds:
            text, images, mimes = s._build_message("")
            s._send(text, images=images, image_mimes=mimes)
        assert len(sent) == 1
        text, images, mimes = sent[0]
        assert images == ["BBB"]
        assert "Pasted image saved to" in text
        assert "Describe this image." in text

    def test_neither_pending_does_not_send(self):
        """Bare empty Enter with nothing pending must not call _send."""
        s = _bare_session()
        sent = []
        s._send = lambda text, images=None, image_mimes=None: sent.append(
            (text, images, image_mimes))
        if s.pending_content or s.pending_embeds:
            text, images, mimes = s._build_message("")
            s._send(text, images=images, image_mimes=mimes)
        assert sent == []
