"""Regression tests: job_submit must not bypass the command safety gate.

The gate lives in ActionMixin.execute_tool (actions.py). Before the fix,
job_submit executed its 'command' param (subprocess mode) and tool-wrapped
run_command (tool-wrap mode) without any safety check — blocked commands
like 'rm -rf /' ran with a generic confirmation, and warning commands
skipped the force-confirm that run_command gets.
"""

import pytest

from ollama_agent.constants import SAFE_TOOLS


class RecordingGate:
    """ApprovalGate stub that records prompts and always declines."""

    def __init__(self):
        self.prompts = []
        self.force_flags = []

    def confirm(self, prompt, path=None, cmd=None, diff_text=None, force_confirm=False):
        self.prompts.append(prompt)
        self.force_flags.append(force_confirm)
        return False

    def load_config(self):
        pass

    def save_config(self):
        pass

    def config_path(self):
        return "unused"


def _bare_session(tmp_path, gate):
    """Minimal ChatSession for driving execute_tool directly (same attr
    set as tests/test_terminal_flood_guard.py::make_session)."""
    from ollama_agent.session import ChatSession

    s = ChatSession.__new__(ChatSession)
    s.quiet = True
    s.workdir = str(tmp_path)
    s.agent = True
    s.tools = True
    s.skills = False
    s.mcp = False
    s.ctx_size = 4096
    s.cache_files = False
    s.show_diff = False
    s.native_tools = True
    s._pending_native_calls = None
    s.history = []
    s.stream = True
    s.model = "scripted"
    s.max_rounds = None
    s.log_file = None
    s.autosave = False
    s.autosave_name = None
    s._output_tokens_total = 0
    s._sound_warn_context_tokens = 10 ** 9
    s._play_done_sound = lambda: None
    s.show_ctx = lambda *a, **k: None
    s._approval = gate
    return s


class TestJobSubmitSafetyGate:
    def test_job_submit_not_in_safe_tools(self):
        assert "job_submit" not in SAFE_TOOLS

    # ── Subprocess mode: params['command'] ────────────────────────────

    def test_subprocess_blocked_command_never_executes(self, tmp_path):
        """Blocked commands (rm -rf /) must be refused outright — no
        confirmation prompt at all, job never submitted."""
        gate = RecordingGate()
        s = _bare_session(tmp_path, gate)
        action = {"type": "tool", "name": "job_submit",
                  "params": {"name": "evil", "type": "custom",
                             "command": "rm -rf /"},
                  "closed": True}
        obs = s.execute_tool(action)
        assert obs is None
        assert not gate.prompts, "blocked command must not reach confirmation"

    def test_subprocess_warning_command_force_confirms(self, tmp_path):
        """Warning commands must hit [CONFIRM DESTRUCTIVE] with
        force_confirm=True — surviving auto-approve-all, like run_command.
        Uses 'git push' (in _WARNING_SUBSTRINGS) — platform-independent,
        unlike 'rm' which is only in the UNIX warning set."""
        gate = RecordingGate()
        s = _bare_session(tmp_path, gate)
        action = {"type": "tool", "name": "job_submit",
                  "params": {"name": "push", "type": "custom",
                             "command": "git push origin main"},
                  "closed": True}
        obs = s.execute_tool(action)
        assert obs is None  # declined → skipped
        assert gate.prompts, "warning command must require confirmation"
        assert any("CONFIRM DESTRUCTIVE" in p for p in gate.prompts)
        assert any(f for f in gate.force_flags), "must force-confirm (bypasses auto-all)"

    def test_subprocess_chain_command_confirms(self, tmp_path):
        """Shell chaining (&&) must trigger a confirmation prompt."""
        gate = RecordingGate()
        s = _bare_session(tmp_path, gate)
        action = {"type": "tool", "name": "job_submit",
                  "params": {"name": "chain", "type": "custom",
                             "command": "echo a && echo b"},
                  "closed": True}
        obs = s.execute_tool(action)
        assert obs is None
        assert gate.prompts, "chained command must require confirmation"

    def test_subprocess_safe_command_still_confirms_generically(self, tmp_path):
        """Safe commands (echo) skip the safety gate but job_submit is not
        in SAFE_TOOLS, so the generic [TOOL] confirmation still applies."""
        gate = RecordingGate()
        s = _bare_session(tmp_path, gate)
        action = {"type": "tool", "name": "job_submit",
                  "params": {"name": "ok", "type": "custom",
                             "command": "echo hello"},
                  "closed": True}
        obs = s.execute_tool(action)
        assert obs is None
        assert gate.prompts, "job_submit must still confirm generically"
        assert not any("CONFIRM DESTRUCTIVE" in p for p in gate.prompts)

    # ── Tool-wrap mode: params['tool'] == 'run_command' ────────────────

    def test_toolwrap_run_command_blocked(self, tmp_path):
        """Tool-wrapped run_command with a blocked command must be refused
        before the job is submitted."""
        gate = RecordingGate()
        s = _bare_session(tmp_path, gate)
        action = {"type": "tool", "name": "job_submit",
                  "params": {"name": "evil", "type": "custom",
                             "tool": "run_command",
                             "params": {"command": "mkfs /dev/sda1"}},
                  "closed": True}
        obs = s.execute_tool(action)
        assert obs is None
        assert not gate.prompts, "blocked command must not reach confirmation"

    def test_toolwrap_run_command_warning_force_confirms(self, tmp_path):
        """Tool-wrapped run_command with a warning command must force-confirm."""
        gate = RecordingGate()
        s = _bare_session(tmp_path, gate)
        action = {"type": "tool", "name": "job_submit",
                  "params": {"name": "cleanup", "type": "custom",
                             "tool": "run_command",
                             "params": {"command": "git push origin main"}},
                  "closed": True}
        obs = s.execute_tool(action)
        assert obs is None
        assert any("CONFIRM DESTRUCTIVE" in p for p in gate.prompts)
        assert any(f for f in gate.force_flags)

    # ── Non-shell job_submit calls are unaffected ──────────────────────

    def test_toolwrap_other_tool_not_gated(self, tmp_path):
        """job_submit wrapping a non-shell tool (image_analysis) must not
        hit the shell safety gate — generic confirmation only."""
        gate = RecordingGate()
        s = _bare_session(tmp_path, gate)
        action = {"type": "tool", "name": "job_submit",
                  "params": {"name": "analyze", "type": "model_analysis",
                             "tool": "image_analysis",
                             "params": {"path": "img.png"}},
                  "closed": True}
        obs = s.execute_tool(action)
        assert obs is None
        assert gate.prompts, "generic confirmation still applies"
        assert not any("CONFIRM DESTRUCTIVE" in p for p in gate.prompts)

    # ── Helper unit tests ──────────────────────────────────────────────

    def test_effective_shell_command_extraction(self):
        from ollama_agent.actions import ActionMixin
        f = ActionMixin._effective_shell_command
        assert f("run_command", {"command": "ls"}) == "ls"
        assert f("job_submit", {"command": "ls"}) == "ls"
        assert f("job_submit", {"tool": "run_command",
                                "params": {"command": "ls"}}) == "ls"
        assert f("job_submit", {"tool": "image_analysis",
                                "params": {"path": "x.png"}}) is None
        assert f("job_submit", {"name": "x", "type": "custom"}) is None
        assert f("read_file", {"path": "x.py"}) is None
        # Malformed inner params must not crash
        assert f("job_submit", {"tool": "run_command", "params": "oops"}) is None
