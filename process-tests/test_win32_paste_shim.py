"""Regression tests: multi-line paste works on Windows classic conhost.

Bug (upstream prompt_toolkit #1519, unresolved): on Win10/11 classic conhost,
Win32Input picks Vt100ConsoleInputReader via a capability check
(_is_win_vt100_input_enabled()). That reader has NO paste recognition, and
conhost does not synthesize bracketed-paste ESC[200~ markers — so a multi-line
paste delivers discrete key events with real Enters, and uhu's `enter`
binding submits the buffer at the first pasted newline (input truncated to
line 1, remainder spilled to subsequent prompts).

Fix in uhu: _win32_paste_shim_enter/_win32_paste_shim_exit force the legacy
ConsoleInputReader (recognize_paste heuristic — newline+text batch becomes a
single Keys.BracketedPaste event, inserted verbatim by prompt_toolkit's
default binding, no submit) and clear ENABLE_VIRTUAL_TERMINAL_INPUT for the
prompt duration, restoring it afterwards.

These tests run the real shim against the real prompt_toolkit. Skip with a
clear reason when not on Windows/conhost so macOS/Win11-WT environments pass.
"""

import ctypes
import os

import pytest

from ollama_agent import input_utils as iu

from conftest import real_console_available


def _is_conhost():
    if os.name != "nt":
        return False
    # Env markers of hosts that already implement bracketed paste.
    if any(os.environ.get(k) for k in iu._BP_HOST_ENV_KEYS):
        return False
    return True


# pytest's fd-capture replaces console handles with pipes; the shim (and
# these tests) need the real console. Skip with a pointer to -s when absent.
pytestmark = pytest.mark.skipif(
    not real_console_available(),
    reason="needs a real Windows console handle — run pytest with -s",
)


class _RealStdin:
    """Stands in for sys.stdin under pytest capture: reports tty status of the
    real OS console handle, not the pytest pseudo-file."""

    def isatty(self):
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.GetStdHandle(-10)
        mode = ctypes.c_ulong()
        return bool(k32.GetConsoleMode(h, ctypes.byref(mode)))


# pytest's fd-capture replaces console handles with pipes; the shim (and
# these tests) need the real console. Skip with a pointer to -s when absent.
pytestmark = pytest.mark.skipif(
    not real_console_available(),
    reason="needs a real Windows console handle — run pytest with -s",
)


@pytest.mark.skipif(not _is_conhost(), reason="classic conhost on Windows only")
class TestWin32PasteShim:
    def test_shim_activates_and_swaps_reader(self, monkeypatch):
        # pytest's capture replaces sys.stdin with a non-tty pseudo-file;
        # the shim's isatty() gate is correct for production but must be
        # bypassed here to exercise the real console path.
        monkeypatch.setattr(iu.sys, "stdin", _RealStdin())
        shim = iu._win32_paste_shim_enter()
        try:
            assert shim is not None
            from prompt_toolkit.input import win32 as w32
            reader = shim.input_obj.console_input_reader
            assert type(reader).__name__ == "ConsoleInputReader"
            assert getattr(reader, "recognize_paste", False) is True
        finally:
            iu._win32_paste_shim_exit(shim)

    def test_console_mode_restored_after_exit(self, monkeypatch):
        monkeypatch.setattr(iu.sys, "stdin", _RealStdin())
        k32 = ctypes.windll.kernel32
        h = k32.GetStdHandle(-10)
        mode = ctypes.c_ulong()
        assert k32.GetConsoleMode(h, ctypes.byref(mode))
        before = mode.value
        shim = iu._win32_paste_shim_enter()
        assert shim is not None
        k32.GetConsoleMode(h, ctypes.byref(mode))
        during = mode.value
        iu._win32_paste_shim_exit(shim)
        k32.GetConsoleMode(h, ctypes.byref(mode))
        after = mode.value
        assert during & 0x0200 == 0, "VT input bit must be cleared during prompt"
        assert after == before, "input mode must be restored after prompt"

    def test_multiline_batch_is_single_paste_event(self, monkeypatch):
        monkeypatch.setattr(iu.sys, "stdin", _RealStdin())
        from prompt_toolkit.input import win32 as w32
        # Simulate a pasted batch: text, Enter, text — exactly what conhost
        # delivers per ReadConsoleInputW read group during a paste.
        line1 = [w32.KeyPress(k, k) for k in "hello"]
        enter = lambda: w32.KeyPress(w32.Keys.ControlM, "\r")
        line2 = [w32.KeyPress(k, k) for k in "world"]
        batch = line1 + [enter()] + line2 + [enter()]
        # The legacy reader's group heuristic must classify this as ONE paste
        # event (newline + text in the same read group).
        shim = iu._win32_paste_shim_enter()
        try:
            assert shim is not None
            assert w32.ConsoleInputReader._is_paste(batch) is True
        finally:
            iu._win32_paste_shim_exit(shim)

    def test_bare_enter_key_still_submits(self):
        # A deliberate Enter alone (no other keys in the read group) must NOT
        # be classified as paste — the user can still submit normally.
        from prompt_toolkit.input import win32 as w32
        only_enter = [w32.KeyPress(w32.Keys.ControlM, "\r")]
        assert w32.ConsoleInputReader._is_paste(only_enter) is False


class TestShimSkipsBracketedPasteHosts:
    def test_env_marker_blocks_shim(self, monkeypatch):
        # Any recognized bracketed-paste host env marker defers to the host.
        for key in iu._BP_HOST_ENV_KEYS:
            monkeypatch.setenv(key, "1")
            assert iu._win32_paste_shim_enter() is None
            monkeypatch.delenv(key, "1")
