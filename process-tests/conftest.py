"""Shared pytest helpers for uhu tests.

Some tests (e.g. test_win32_paste_shim.py) exercise the REAL Windows
console: they read console modes via GetConsoleMode and swap prompt_toolkit
input readers. pytest's default fd-capture replaces the real console
handles with pipes, making GetConsoleMode fail and the code under test
correctly decline to act.

pytest's capture plugin installs its handles before any conftest hook can
reconfigure the option, so capture cannot be disabled per-test. Instead,
console-dependent tests detect the missing console handle at runtime and
skip with a clear reason. Run them with -s (or --capture=no) to execute:

    python -m pytest tests/test_win32_paste_shim.py -s
"""

import sys

# Interactive SIGINT diagnostic scripts (sigint_test*.py, sigint_trace.py) are
# meant to be run standalone: they build a prompt_toolkit PromptSession at
# module level and wait for keystrokes. They match pytest's *_test.py pattern,
# so under capture they crash collection with NoConsoleScreenBufferError and
# break the whole suite (field-found 2026-12-13). Exclude them from collection.
collect_ignore_glob = ["sigint_*.py"]


def real_console_available():
    """True when STD_INPUT is a real Windows console handle (not a pipe)."""
    if sys.platform != "win32":
        return False
    import ctypes
    k32 = ctypes.windll.kernel32
    h = k32.GetStdHandle(-10)  # STD_INPUT_HANDLE
    mode = ctypes.c_ulong()
    return bool(k32.GetConsoleMode(h, ctypes.byref(mode)))
