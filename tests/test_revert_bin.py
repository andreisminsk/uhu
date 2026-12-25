"""Tests for /revert-bin (REVERT-BIN.md) — manual binary eviction.

Covers the session strip helpers (_strip_binaries_from_message,
do_revert_bin), the command handler (do_revert_bin in CommandMixin), and
the hard-reject ladder extension (_handle_vision_hard_reject wired into
the feedback loop and grace round). No network — the make_session fixture
stubs the backend with a static no-action response.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ollama_agent.commands import CommandMixin
from ollama_agent.session import ChatSession

# Shared fixtures from the vision-native suite (make_session builds a real
# ChatSession with a stubbed backend; out captures agent_print).
from tests.test_vision_native import make_session, out


# ── session-level strip helpers (no full session needed) ────────────────

class _StripRecorder:
    """Minimal host for the session-side helpers: history + pending_embeds.

    The strip helpers live on ChatSession (session.py), not CommandMixin —
    bind them to a bare instance via __class__ trickery-free delegation.
    """

    def __init__(self):
        from ollama_agent.session import ChatSession
        self.history = []
        self.pending_embeds = []
        self.printed = []
        self._vision_degraded = False
        self.vision_mode = "tools"
        self._log_entries = []
        # Bind ChatSession's unbound methods to this bare instance
        self._strip_binaries_from_message = ChatSession._strip_binaries_from_message.__get__(self)
        self.revert_bin = ChatSession.revert_bin.__get__(self)
        self._msg_carries_bins = ChatSession._msg_carries_bins.__get__(self)
        self._BIN_MSG_KEYS = ChatSession._BIN_MSG_KEYS

    def _log(self, role, text):
        self._log_entries.append((role, text))


@pytest.fixture
def strip_rec(monkeypatch):
    import ollama_agent.session as session_mod
    r = _StripRecorder()
    monkeypatch.setattr(session_mod, "agent_print",
                        lambda *a, **k: r.printed.append(" ".join(str(x) for x in a)))
    return r


def _bin_msg(content="user text", images=("aGk=",), mimes=("image/png",),
             paths=("C:/x/a.png",), binaries=None):
    msg = {"role": "user", "content": content}
    if images:
        msg["images"] = list(images)
        msg["image_mimes"] = list(mimes)
    if paths:
        msg["bin_paths"] = list(paths)
    if binaries:
        msg["binaries"] = list(binaries)
    return msg


class TestStripBinariesFromMessage:
    def test_removes_all_four_keys(self, strip_rec):
        msg = _bin_msg()
        s = strip_rec._strip_binaries_from_message(msg)
        assert s is not None
        for k in ("images", "image_mimes", "binaries", "bin_paths"):
            assert k not in msg

    def test_text_preserved_tombstone_appended(self, strip_rec):
        msg = _bin_msg(content="look at this")
        strip_rec._strip_binaries_from_message(msg)
        assert "look at this" in msg["content"]
        assert "binaries removed by /revert-bin" in msg["content"]
        assert "image/png" in msg["content"]
        assert "C:/x/a.png" in msg["content"]

    def test_no_bins_returns_none(self, strip_rec):
        msg = {"role": "user", "content": "plain"}
        assert strip_rec._strip_binaries_from_message(msg) is None
        assert msg["content"] == "plain"

    def test_binaries_list_covered(self, strip_rec):
        msg = _bin_msg(images=(), mimes=(), paths=(),
                       binaries=[{"kind": "pdf", "mime": "application/pdf",
                                  "data": "ZA==", "format": "pdf", "filename": "doc.pdf"}])
        s = strip_rec._strip_binaries_from_message(msg)
        assert s is not None
        assert "doc.pdf" in s
        assert "application/pdf" in s


class TestDoRevertBin:
    def test_last_message_only(self, strip_rec):
        strip_rec.history = [
            _bin_msg(content="first", images=("YQ==",), mimes=("image/png",), paths=("C:/a.png",)),
            {"role": "assistant", "content": "Noted."},
            _bin_msg(content="second", images=("Yg==",), mimes=("image/png",), paths=("C:/b.png",)),
            {"role": "assistant", "content": "Noted."},
        ]
        strip_rec.revert_bin()
        # First message untouched, second stripped
        assert "images" in strip_rec.history[0]
        assert "images" not in strip_rec.history[2]
        assert "binaries removed" in strip_rec.history[2]["content"]

    def test_all_strips_every_message(self, strip_rec):
        strip_rec.history = [
            _bin_msg(content="first", images=("YQ==",), mimes=("image/png",), paths=("C:/a.png",)),
            {"role": "assistant", "content": "Noted."},
            _bin_msg(content="second", images=("Yg==",), mimes=("image/png",), paths=("C:/b.png",)),
        ]
        strip_rec.revert_bin(all=True)
        assert "images" not in strip_rec.history[0]
        assert "images" not in strip_rec.history[2]

    def test_clears_pending_embeds(self, strip_rec):
        strip_rec.history = [_bin_msg()]
        strip_rec.pending_embeds = [{"filename": "q.png"}]
        strip_rec.revert_bin()
        assert strip_rec.pending_embeds == []

    def test_noop_notice(self, strip_rec):
        strip_rec.history = [{"role": "user", "content": "plain"}]
        strip_rec.revert_bin()
        assert any("nothing to remove" in p for p in strip_rec.printed)

    def test_degraded_flag_untouched(self, strip_rec):
        strip_rec.history = [_bin_msg()]
        strip_rec._vision_degraded = True
        strip_rec.revert_bin()
        assert strip_rec._vision_degraded is True

    def test_mode_agnostic(self, strip_rec):
        strip_rec.vision_mode = "tools"
        strip_rec.history = [_bin_msg()]
        strip_rec.revert_bin()
        assert "images" not in strip_rec.history[0]


# ── command handler (CommandMixin.do_revert_bin) ────────────────────────

class _CmdRecorder(CommandMixin):
    def __init__(self):
        self.workdir = os.getcwd()
        self.printed = []
        self.revert_calls = []

    def revert_bin(self, all=False):
        self.revert_calls.append(all)


@pytest.fixture
def cmd_rec(monkeypatch):
    import ollama_agent.commands as cmd_mod
    r = _CmdRecorder()
    monkeypatch.setattr(cmd_mod, "agent_print",
                        lambda *a, **k: r.printed.append(" ".join(str(x) for x in a)))
    return r


class TestRevertBinCommand:
    def test_plain_delegates_last(self, cmd_rec):
        cmd_rec.do_revert_bin("")
        assert cmd_rec.revert_calls == [False]

    def test_all_arg(self, cmd_rec):
        cmd_rec.do_revert_bin("all")
        assert cmd_rec.revert_calls == [True]

    def test_all_alias_case_insensitive(self, cmd_rec):
        cmd_rec.do_revert_bin("ALL")
        assert cmd_rec.revert_calls == [True]

    def test_invalid_arg_prints_usage(self, cmd_rec):
        cmd_rec.do_revert_bin("bogus")
        assert cmd_rec.revert_calls == []
        assert any("Usage" in p for p in cmd_rec.printed)

    def test_dispatch_reaches_handler(self, make_session, out):
        s = make_session()
        s.history = [{"role": "user", "content": "hi",
                      "images": ["aGk="], "image_mimes": ["image/png"],
                      "bin_paths": ["C:/x/a.png"]}]
        s._dispatch_command("/revert-bin")
        assert "images" not in s.history[0]
        assert "binaries removed" in s.history[0]["content"]

    def test_dispatch_all(self, make_session, out):
        s = make_session()
        s.history = [
            {"role": "user", "content": "a", "images": ["YQ=="],
             "image_mimes": ["image/png"], "bin_paths": ["C:/a.png"]},
            {"role": "assistant", "content": "Noted."},
            {"role": "user", "content": "b", "images": ["Yg=="],
             "image_mimes": ["image/png"], "bin_paths": ["C:/b.png"]},
        ]
        s._dispatch_command("/revert-bin all")
        assert "images" not in s.history[0]
        assert "images" not in s.history[2]

    def test_help_row_present(self, make_session, out):
        s = make_session()
        s._dispatch_command("/help")
        assert any("/revert-bin" in line for line in out)


# ── hard-reject ladder extension (REVERT-BIN.md Step 3) ─────────────────

class TestHardRejectLadder:
    def test_send_ladder_pops_and_degrades(self, make_session, out, monkeypatch):
        s = make_session(vision_mode="native")
        s.history = [{"role": "user", "content": "analyze this"}]
        state = {"n": 0}

        def boom():
            state["n"] += 1
            if state["n"] == 1:
                raise RuntimeError("400 Bad Request for url 'http://localhost:11434/api/chat'")
            return "Done — no more actions", 0

        monkeypatch.setattr(s, "_call_model", boom)
        monkeypatch.setattr(s, "_vision_fallback_reanalyze", lambda failed: s.history.append(
            {"role": "user", "content": "[image-analysis fallback: a.png]"}))
        # The real /embed-bin flow: the user message itself carries the
        # images (_build_message → _send(message, images=...)) — history[-1]
        # at the failing call is the bins-carrying message.
        s._send("go", images=["aGk="], image_mimes=["image/png"])
        # Poisoned message popped, degrade set, fallback observation appended
        assert s._vision_degraded is True
        assert not any(m.get("images") for m in s.history)
        assert any("image-analysis fallback" in m.get("content", "") for m in s.history)

    def test_feedback_loop_ladder(self, make_session, out, monkeypatch):
        """The actual poison path (REVERT-BIN.md): model-initiated embed-bin
        mid-loop → _drain_tool_embeds lands the synthetic message right
        before the model call → 400 → ladder must catch it (previously the
        generic handler left the poison in history and bricked the session)."""
        s = make_session(vision_mode="native")
        # A read-only FILE: action so the loop reaches its model call
        x = os.path.join(s.workdir, "x.txt")
        with open(x, "w") as f:
            f.write("hello")
        s.history = [
            {"role": "user", "content": "go"},
            {"role": "assistant", "content":
             "**FILE:`x.txt`**\n```\nEOF marker\n```\n**EOF:`x.txt`**"},
        ]
        # The embed-bin tool ran this round: its pending embed drains into
        # the synthetic message immediately before the failing model call
        s.pending_embeds = [{"filename": "a.png", "mime": "image/png", "size": 3,
                             "base64": "aGk=", "path": "C:/x/a.png"}]
        state = {"n": 0}

        def boom():
            state["n"] += 1
            if state["n"] == 1:
                raise RuntimeError("400 Bad Request for url 'http://localhost:11434/api/chat'")
            return "Done — no more actions", 0

        monkeypatch.setattr(s, "_call_model", boom)
        monkeypatch.setattr(s, "_vision_fallback_reanalyze", lambda failed: s.history.append(
            {"role": "user", "content": "[image-analysis fallback: a.png]"}))
        s._feedback_loop(max_rounds=3)
        # Ladder fired: degrade set, synthetic message popped, no bins left
        assert s._vision_degraded is True
        assert not any(m.get("images") for m in s.history)
        assert any("image-analysis fallback" in m.get("content", "") for m in s.history)

    def test_feedback_loop_ladder_no_double_done(self, make_session, out, monkeypatch):
        """Field 2026-12-26: the ladder's re-run must NOT nest a feedback
        loop when called from the feedback loop — the outer loop continues
        and processes the response itself. A nested loop double-processed
        the same assistant message and printed "Done — no more actions"
        twice."""
        s = make_session(vision_mode="native")
        x = os.path.join(s.workdir, "x.txt")
        with open(x, "w") as f:
            f.write("hello")
        s.history = [
            {"role": "user", "content": "go"},
            {"role": "assistant", "content":
             "**FILE:`x.txt`**\n```\nEOF marker\n```\n**EOF:`x.txt`**"},
        ]
        s.pending_embeds = [{"filename": "a.png", "mime": "image/png", "size": 3,
                             "base64": "aGk=", "path": "C:/x/a.png"}]
        state = {"n": 0}

        def boom():
            state["n"] += 1
            if state["n"] == 1:
                raise RuntimeError("400 Bad Request for url 'http://localhost:11434/api/chat'")
            return "Done — no more actions", 0

        monkeypatch.setattr(s, "_call_model", boom)
        monkeypatch.setattr(s, "_vision_fallback_reanalyze", lambda failed: s.history.append(
            {"role": "user", "content": "[image-analysis fallback: a.png]"}))
        s._feedback_loop(max_rounds=3)
        # Exactly ONE "Done" — the outer loop processed the response once
        assert sum(1 for p in out if "Done — no more actions" in p) == 1
        assert s._vision_degraded is True

    def test_non_400_keeps_generic_path(self, make_session, out, monkeypatch):
        s = make_session(vision_mode="native")
        s.history = [{"role": "user", "content": "analyze this"}]

        def boom():
            raise RuntimeError("connection refused")

        monkeypatch.setattr(s, "_call_model", boom)
        s._send("go", images=["aGk="], image_mimes=["image/png"])
        # No degrade, plain error path. The appended message STAYS in
        # history (pre-existing _send behavior: history_len_before is
        # captured after the append, so the rollback loop only pops what
        # the model call added — nothing here). The bins remain — which is
        # exactly the poison /revert-bin exists to cure.
        assert s._vision_degraded is False
        assert len(s.history) == 2
        assert "images" in s.history[1]
        # And /revert-bin cures it
        s._dispatch_command("/revert-bin")
        assert "images" not in s.history[1]
        assert "binaries removed" in s.history[1]["content"]

    def test_revert_bin_recovers_bricked_session(self, make_session, out, monkeypatch):
        """End-to-end: a bricked session (poison in history, generic handler
        already ran) is recovered by /revert-bin — next send succeeds."""
        s = make_session(vision_mode="native")
        # The bricked state: synthetic message with images + "Noted."
        s.history = [
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": "I'll embed it."},
            {"role": "user", "content": "[embedded file: a.png]", "_synthetic": True,
             "images": ["aGk="], "image_mimes": ["image/png"], "bin_paths": ["C:/x/a.png"]},
            {"role": "assistant", "content": "Noted."},
        ]
        s._dispatch_command("/revert-bin")
        assert not any(m.get("images") for m in s.history)
        assert "binaries removed" in s.history[2]["content"]
        # Next send works (backend stub returns "Noted.")
        s._send("continue")
        assert s.history[-1]["role"] == "assistant"
