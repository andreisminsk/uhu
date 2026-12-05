"""Regression tests for coerce_timeout (shared numeric-param coercion).

Field-found 2026-12-06 (SANDBOX uhu-BUG-REPORT.md): the model sent
{"timeout": "10"} (string) to run_command; subprocess.run's internal
time.monotonic() + timeout raised
"TypeError: unsupported operand type(s) for +: 'float' and 'str'"
— every command failed with no stdout/stderr, while other tools worked.
"""

import subprocess
import sys

import pytest

from ollama_agent.utils import coerce_timeout
from ollama_agent.jobs import coerce_timeout as jobs_reexport


class TestCoerceTimeout:
    def test_int_and_float(self):
        assert coerce_timeout(10) == 10.0
        assert coerce_timeout(2.5) == 2.5

    def test_numeric_string(self):
        assert coerce_timeout("10") == 10.0
        assert coerce_timeout("2.5") == 2.5

    def test_none_returns_default(self):
        assert coerce_timeout(None) is None
        assert coerce_timeout(None, default=30) == 30

    def test_bool_rejected(self):
        assert coerce_timeout(True) is None
        assert coerce_timeout(False, default=30) == 30

    def test_junk_string_returns_default(self):
        assert coerce_timeout("abc") is None
        assert coerce_timeout("5m", default=30) == 30

    def test_nonpositive_returns_default(self):
        assert coerce_timeout(0) is None
        assert coerce_timeout(-5, default=30) == 30

    def test_jobs_reexport(self):
        """tools/jobs.py imports coerce_timeout from ollama_agent.jobs —
        the re-export must keep working after the helper moved to utils."""
        assert jobs_reexport is coerce_timeout


class TestRunCommandStringTimeout:
    """End-to-end: run_command must survive a string timeout param."""

    def test_string_timeout_executes(self):
        from ollama_agent.tools.run_command import RunCommandTool
        result = RunCommandTool().execute(
            {"command": "echo ok", "timeout": "10"}, workdir=".")
        assert "Exit code: 0" in result
        assert "ok" in result

    def test_junk_timeout_falls_back_to_default(self):
        from ollama_agent.tools.run_command import RunCommandTool
        result = RunCommandTool().execute(
            {"command": "echo ok", "timeout": "abc"}, workdir=".")
        assert "Exit code: 0" in result

    def test_subprocess_string_timeout_is_the_reported_error(self):
        """Documents the upstream failure mode: subprocess.run(timeout=str)
        raises the exact TypeError from the bug report. Guards the fix's
        motivation — if CPython ever coerces, this canary may be relaxed."""
        with pytest.raises(TypeError, match="unsupported operand"):
            subprocess.run([sys.executable, "-c", "pass"], timeout="10")
