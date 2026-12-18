"""Tests for the gpt-6.3-astra tool-wrap field case (2026-12-18, third report).

The model wrapped image-analysis in a job_submit background job using the
underscore variant "image_analysis" — the registry name is "image-analysis".
Three gaps found:
1. job_submit's system-prompt example itself used the wrong name
2. _tool_wrap_worker did exact-only lookup (no hyphen/underscore resolution)
3. The binary attachment reference didn't tell the model what to DO with it
   (it asked the user to re-attach an already-attached file)
"""


# ── 1. System-prompt example uses the real registry name ────────────

def test_job_submit_example_uses_registry_name():
    from ollama_agent.tools.jobs import JobSubmitTool
    assert '"tool": "image-analysis"' in JobSubmitTool.system_prompt
    assert '"tool": "image_analysis"' not in JobSubmitTool.system_prompt


# ── 2. Tool-wrap worker resolves hyphen/underscore variants ─────────

class _FakeJob:
    def __init__(self):
        import threading
        self.cancel_event = threading.Event()


def test_tool_wrap_worker_resolves_underscore_variant(tmp_path):
    """image_analysis (underscore) must resolve to image-analysis (hyphen)."""
    from ollama_agent.tools.jobs import _tool_wrap_worker
    job = _FakeJob()
    # Execute with the underscore variant — must not raise "Unknown tool"
    result = _tool_wrap_worker(job, "image_analysis",
                               {"path": "nonexistent.png"}, str(tmp_path))
    # The real tool runs and returns its own error for a missing file —
    # that's success for resolution purposes (no "Unknown tool" RuntimeError)
    assert "Unknown tool" not in str(result)


def test_tool_wrap_worker_exact_name_still_works(tmp_path):
    from ollama_agent.tools.jobs import _tool_wrap_worker
    job = _FakeJob()
    result = _tool_wrap_worker(job, "image-analysis",
                               {"path": "nonexistent.png"}, str(tmp_path))
    assert "Unknown tool" not in str(result)


def test_tool_wrap_worker_unknown_tool_still_fails(tmp_path):
    """Genuinely unknown names must still fail — resolution is not a blanket pass."""
    import pytest
    from ollama_agent.tools.jobs import _tool_wrap_worker
    job = _FakeJob()
    with pytest.raises(RuntimeError, match="Unknown tool"):
        _tool_wrap_worker(job, "definitely_not_a_tool_xyz", {}, str(tmp_path))


# ── 3. execute_tool normalizes the wrapped name BEFORE the gate ─────

def test_execute_tool_normalizes_wrapped_tool_name(tmp_path, monkeypatch):
    """job_submit wrapping image_analysis must be auto-corrected to
    image-analysis in params before execution (and before the safety gate)."""
    import ollama_agent.actions as actions_mod

    captured = {}

    class _FakeTool:
        name = "image-analysis"
        parameters = {}
        def execute(self, params, workdir=None):
            captured["params"] = params
            return "analyzed"

    class _FakeJobSubmit:
        name = "job_submit"
        parameters = {}
        def execute(self, params, workdir=None):
            captured["params"] = params
            return {"job_id": "job-001", "status": "completed"}

    class _FakeRegistry:
        @staticmethod
        def get(name):
            if name == "image-analysis":
                return _FakeTool()
            if name == "job_submit":
                return _FakeJobSubmit()
            return None
        @staticmethod
        def all_tools():
            return [_FakeTool(), _FakeJobSubmit()]

    # Build a minimal ActionMixin host
    host = actions_mod.ActionMixin.__new__(actions_mod.ActionMixin)
    host.workdir = str(tmp_path)
    host.quiet = True
    host._approval = None
    host.cache_files = False
    host._load_tools_module = lambda: (_FakeRegistry.get, _FakeRegistry.all_tools)

    # Auto-approve the confirmation
    class _AutoApprove:
        def confirm(self, *a, **kw):
            return True
    host._get_approval = lambda: _AutoApprove()

    action = {"type": "tool", "name": "job_submit",
              "params": {"name": "analyze", "type": "model_analysis",
                         "tool": "image_analysis",
                         "params": {"path": "img.png"}},
              "params_explicit": True}
    # Patch the job manager so submit doesn't run a real job
    import ollama_agent.tools.jobs as jobs_mod
    class _FakeMgr:
        def submit(self, *a, **kw):
            return "job-001"
        def get_result(self, job_id):
            return ("completed", "ok")
    monkeypatch.setattr(jobs_mod, "get_active_manager", lambda: _FakeMgr())

    result = host.execute_tool(action)
    # The wrapped tool name was corrected in the params passed to job_submit
    assert captured.get("params", {}).get("tool") == "image-analysis"


def test_effective_shell_command_gate_not_bypassed_by_variants():
    """The safety gate's exact run_command check must still fire — the
    normalization happens before the gate, so wrapping run_command under
    any variant name is still gated."""
    from ollama_agent.actions import ActionMixin
    # Exact name → gated
    assert ActionMixin._effective_shell_command(
        "job_submit", {"tool": "run_command", "params": {"command": "echo hi"}}) == "echo hi"
    # A variant like run-command is NOT auto-gated by the exact check —
    # but execute_tool normalizes it to run_command BEFORE the gate, so
    # the gate sees the corrected params. Direct call here documents the
    # exact-match contract.
    assert ActionMixin._effective_shell_command(
        "job_submit", {"tool": "run-command", "params": {"command": "echo hi"}}) is None


# ── 4. Binary attachment reference is actionable ─────────────────────

def test_attach_bin_image_reference_is_actionable():
    """The image attachment reference must tell the model to call
    image-analysis with the path — not ask the user to re-attach."""
    import inspect
    from ollama_agent import commands
    src = inspect.getsource(commands.CommandMixin.do_attach_bin)
    assert "image-analysis" in src
    assert "Do NOT ask the user to re-attach" in src
