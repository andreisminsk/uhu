"""Tests for the image-analysis workflow guidance in tool prompts.

Field case 2026-12-18 (fourth report, gpt-6.3-astra): the model refused to
analyze an image by path and demanded the user run /attach-bin first —
taught by the tool prompts' own guidance ("use /attach-bin ... before using
image-analysis"). /attach-bin only adds a chat-context reference; the tool
reads files from disk itself. The prompts must say the opposite.
"""

from ollama_agent.tools import tools_system_prompt, tools_native_prompt
from ollama_agent.tools.image_analysis import ImageAnalysisTool


def test_text_prompt_does_not_demand_attach_bin():
    p = tools_system_prompt()
    # The old phrasing taught the model to demand /attach-bin first
    assert "before using image-analysis" not in p
    # New guidance: path is enough, never ask the user to attach
    assert "NOT required" in p
    assert "NEVER ask the user" in p


def test_native_prompt_does_not_demand_attach_bin():
    for channel in ("tools", "hybrid"):
        p = tools_native_prompt(channel=channel)
        assert "before using image-analysis" not in p
        assert "NOT required" in p
        assert "NEVER ask the user" in p


def test_tool_docs_do_not_demand_attach_bin():
    t = ImageAnalysisTool()
    for doc in (t.system_prompt, t.parameters["path"]["description"]):
        assert "use /attach-bin first" not in doc.lower()
    assert "do NOT ask the user" in t.system_prompt
    assert "NOT required" in t.parameters["path"]["description"]


def test_attach_bin_reference_still_actionable():
    """The /attach-bin message itself (fixed earlier) still tells the model
    to act on the path — regression guard for the earlier fix."""
    import inspect
    from ollama_agent import commands
    src = inspect.getsource(commands.CommandMixin.do_attach_bin)
    assert "Do NOT ask the user to re-attach" in src
