"""Regression tests for run_with_timeout (field-found 2026-12-13).

subprocess.run(timeout=...) kills only the direct child; grandchildren
holding the pipe handles make its internal communicate() block forever —
run_command and the pytest tool hung far past their timeouts. run_with_timeout
must kill the whole tree and return within timeout + small slack.
"""

import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ollama_agent.process import run_with_timeout


def test_fast_command_returns_output():
    res = run_with_timeout(
        ["cmd", "/c", "echo hello"] if sys.platform == "win32" else ["echo", "hello"],
        timeout=10,
    )
    assert res.timed_out is False
    assert "hello" in (res.stdout or "")


def test_timeout_kills_tree_and_returns(tmp_path):
    """A command that spawns a child holding the pipe must not hang past the
    timeout — the whole tree gets killed and we return promptly."""
    if sys.platform == "win32":
        # cmd spawns a grandchild that sleeps; killing only cmd.exe would
        # leave the grandchild holding stdout, hanging communicate() forever.
        cmd = ["cmd", "/c", "start /b ping -n 30 127.0.0.1 >nul & ping -n 30 127.0.0.1 >nul"]
    else:
        cmd = ["/bin/sh", "-c", "sleep 30 & sleep 30 & wait"]

    t0 = time.time()
    res = run_with_timeout(cmd, timeout=2)
    elapsed = time.time() - t0

    assert res.timed_out is True
    # Must return within timeout + generous kill/drain slack — NOT hang.
    assert elapsed < 2 + 15, f"run_with_timeout hung for {elapsed:.1f}s"


def test_timeout_none_runs_to_completion():
    res = run_with_timeout(
        ["cmd", "/c", "echo done"] if sys.platform == "win32" else ["echo", "done"],
        timeout=None,
    )
    assert res.timed_out is False
    assert "done" in (res.stdout or "")


def test_returncode_captured():
    res = run_with_timeout(
        ["cmd", "/c", "exit /b 3"] if sys.platform == "win32" else ["sh", "-c", "exit 3"],
        timeout=10,
    )
    assert res.returncode == 3


def test_shell_mode():
    res = run_with_timeout("echo shellmode", timeout=10, shell=True)
    assert "shellmode" in (res.stdout or "")


def test_run_command_tool_respects_timeout():
    """End-to-end: the run_command tool must return a timeout error, not hang."""
    from ollama_agent.tools.run_command import RunCommandTool

    tool = RunCommandTool()
    t0 = time.time()
    if sys.platform == "win32":
        # PowerShell-safe: no >nul redirect (non-Latin codepage machines route
        # cmd through PowerShell, where >nul is invalid syntax)
        command = "ping -n 30 127.0.0.1"
    else:
        command = "sleep 30"
    out = tool.execute({"command": command, "timeout": 2}, workdir=str(
        os.path.dirname(os.path.abspath(__file__))))
    elapsed = time.time() - t0
    assert "timed out" in out
    assert elapsed < 2 + 15, f"run_command hung for {elapsed:.1f}s"


def test_pytest_tool_respects_timeout(tmp_path):
    """End-to-end: the pytest tool must return a timeout error, not hang."""
    from ollama_agent.tools.pytest_tool import PytestTool

    # A test dir with one test that spawns a sleeping child and waits on it —
    # the exact field scenario (grandchild holds the pipe).
    test_file = tmp_path / "test_hang.py"
    test_file.write_text(
        "import subprocess, sys\n"
        "def test_spawns_child():\n"
        "    p = subprocess.Popen(\n"
        "        ['ping', '-n', '30', '127.0.0.1'] if sys.platform == 'win32' else ['sleep', '30'],\n"
        "        stdout=subprocess.PIPE)\n"
        "    p.wait()\n"
    )
    tool = PytestTool()
    t0 = time.time()
    out = tool.execute({"path": str(test_file), "timeout": 10}, workdir=str(tmp_path))
    elapsed = time.time() - t0
    assert "timed out" in out
    assert elapsed < 10 + 15, f"pytest tool hung for {elapsed:.1f}s"
