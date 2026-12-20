"""Console isolation for tool-spawned subprocesses (field-found 2026-12-20).

On Windows a child spawned WITHOUT CREATE_NO_WINDOW inherits the parent's
console. A console control event raised inside the child tree
(GenerateConsoleCtrlEvent — e.g. from a test suite, or a crashed installer)
is then delivered to EVERY process attached to that console, including
uhu, surfacing as a spurious KeyboardInterrupt ("[Interrupted]" + turn
rollback) while a tool was merely running pytest with a 900s timeout.

The fix: subprocess_flags() adds CREATE_NO_WINDOW so the child has no
console to broadcast to. These tests pin the flag and reproduce the field
scenario end-to-end — a child that fires CTRL_C at its own console group
must leave the parent's run_with_timeout call untouched.
"""

import os
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ollama_agent.platform import terminal


pytestmark = pytest.mark.skipif(
    sys.platform != "win32",
    reason="console control events are a Windows console concept",
)


def test_subprocess_flags_include_no_window():
    flags = terminal.subprocess_flags()
    cf = flags.get("creationflags", 0)
    assert cf & subprocess.CREATE_NEW_PROCESS_GROUP, "process-group isolation must remain"
    assert cf & subprocess.CREATE_NO_WINDOW, "child must not inherit uhu's console"


def test_run_with_timeout_child_ctrl_c_does_not_interrupt_parent():
    """The field case: the child raises a console Ctrl+C event. With console
    sharing that event reaches the parent as KeyboardInterrupt; with
    CREATE_NO_WINDOW the child has no console and the event is a no-op —
    run_with_timeout must return normally with the child's output."""
    from ollama_agent.process import run_with_timeout

    # Child: broadcast CTRL_C to its own process group, then print a marker.
    # In a shared console this event also lands on uhu; with no console the
    # call simply fails harmlessly (we ignore its return value).
    child = (
        "import ctypes, sys;"
        "ctypes.windll.kernel32.GenerateConsoleCtrlEvent(0, 0);"
        "print('child-survived')"
    )
    res = run_with_timeout([sys.executable, "-c", child], timeout=30)
    assert res.timed_out is False
    assert "child-survived" in (res.stdout or "")
    assert res.returncode == 0


def test_run_command_tool_spawns_without_console():
    """End-to-end through the tool: the spawned process must report that it
    has no console (GetConsoleWindow() == 0) — proving console detachment."""
    from ollama_agent.tools.run_command import RunCommandTool

    # Write the probe to a temp .py file — avoids cmd/PowerShell quoting
    # differences entirely (non-Latin codepages route cmd through PowerShell).
    import tempfile
    fd, probe_path = tempfile.mkstemp(suffix=".py", prefix="console_probe_")
    os.close(fd)
    try:
        with open(probe_path, "w", encoding="utf-8") as f:
            f.write("import ctypes\nprint(ctypes.windll.kernel32.GetConsoleWindow())\n")
        tool = RunCommandTool()
        out = tool.execute(
            {"command": f'"{sys.executable}" "{probe_path}"', "timeout": 30},
            workdir=os.path.dirname(os.path.abspath(__file__)),
        )
    finally:
        try:
            os.unlink(probe_path)
        except OSError:
            pass
    assert "Exit code: 0" in out
    # GetConsoleWindow() returns 0 (NULL) when the process has no console.
    assert "stdout:\n0" in out, f"child still attached to a console:\n{out}"
