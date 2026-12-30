"""Skills invocation must not depend on tool mode — SKILLS-MODE-INDEPENDENCE.md.

Field case 2026-12-30: in native-tools mode the model fabricated a native
tool_call render to llm_query instead of invoking the architect skill. Root
cause was prompt-side: AGENT_NATIVE_TOOLS_RULES said "ALL actions via native
tool calls / no text formats" while the skills section teaches the text-block
format — the model read skill invocations as inert and improvised tool
substitutes. Fix: explicit text-channel exemption for skills in both native
rules variants + a mode-aware overlay in skills_system_prompt (carve-out +
skills-win-over-tool-substitutes arbitration).
"""
import pytest

from ollama_agent.constants import (
    AGENT_NATIVE_TOOLS_RULES,
    AGENT_NATIVE_TOOLS_RULES_HYBRID,
)
from ollama_agent.skills import skills_schemas, skills_system_prompt
from ollama_agent.system_prompt import build_system_prompt


# ── native skill schemas (NATIVE-SKILL-CALLS) ─────────────────────────

def test_skills_schemas_wire_shape():
    schemas = skills_schemas()
    names = [s["function"]["name"] for s in schemas]
    assert "architect" in names and "code-review" in names
    arch = next(s for s in schemas if s["function"]["name"] == "architect")
    assert arch["type"] == "function"
    assert arch["function"]["description"].startswith("Skill:")
    params = arch["function"]["parameters"]
    assert params["properties"]["task"]["type"] == "string"
    assert params["required"] == ["task"]


def test_skills_schemas_enabled_names_filter():
    names = [s["function"]["name"] for s in skills_schemas(enabled_names=["architect"])]
    assert names == ["architect"]


def test_session_schemas_include_skills_when_skills_on():
    from ollama_agent.session import ChatSession
    s = ChatSession.__new__(ChatSession)
    s.tools = True; s.skills = True
    s._native_solicit = True; s._native_channel = "tools"
    s.workdir = "."
    object.__setattr__(s, "_vision_native_flag", False)
    names = [x["function"]["name"] for x in s._native_tools_schemas()]
    assert "architect" in names and names.count("architect") == 1
    assert "run_command" in names  # tools preserved


def test_session_schemas_no_skills_when_skills_off():
    from ollama_agent.session import ChatSession
    s = ChatSession.__new__(ChatSession)
    s.tools = True; s.skills = False
    s._native_solicit = True; s._native_channel = "tools"
    s.workdir = "."
    object.__setattr__(s, "_vision_native_flag", False)
    names = [x["function"]["name"] for x in s._native_tools_schemas()]
    assert "architect" not in names


def test_native_call_skill_first_conversion():
    from ollama_agent.actions import ActionMixin
    ex = ActionMixin.__new__(ActionMixin)
    out = ex._native_to_skill_or_tool([
        {"name": "architect", "params": {"task": "x"}},
        {"name": "run_command", "params": {"command": "ls"}},
        {"name": "_text_action_mixing", "params": {"_raw": "WRITE:x"}},
    ])
    assert [(a["type"], a["name"]) for a in out] == [
        ("skill", "architect"), ("tool", "run_command"), ("tool", "_text_action_mixing")]
    sk = out[0]
    assert sk["params"] == {"task": "x"} and sk["closed"] and sk["native"] and sk["params_explicit"]


def test_native_call_unknown_name_stays_tool():
    from ollama_agent.actions import ActionMixin
    ex = ActionMixin.__new__(ActionMixin)
    out = ex._native_to_skill_or_tool([{"name": "no_such_thing", "params": {}}])
    assert out[0]["type"] == "tool"


def test_skill_action_loop_signature():
    from ollama_agent.session import ChatSession
    s = ChatSession.__new__(ChatSession)
    sig = s._action_signature({"type": "skill", "name": "architect",
                              "params": {"task": "x"}})
    assert sig is not None and sig[0] == "skill" and sig[1] == "architect"


# ── constants: exemption in both native rules variants ─────────────────

def test_native_tools_rules_exempt_skills():
    assert "Skills are the ONE exception" in AGENT_NATIVE_TOOLS_RULES
    assert "text channel" in AGENT_NATIVE_TOOLS_RULES
    assert "matching EOF marker" in AGENT_NATIVE_TOOLS_RULES


def test_default_call_unchanged():
    """No-arg (text mode) output keeps the legacy shape — no overlay."""
    p = skills_system_prompt()
    assert p.startswith("You have access to the following skills.")
    assert "SKILL CHANNEL" not in p
    assert "SKILLS WIN OVER TOOL SUBSTITUTES" not in p


def test_hybrid_rules_either_channel():
    assert "EITHER channel" in AGENT_NATIVE_TOOLS_RULES_HYBRID
    assert "never both" in AGENT_NATIVE_TOOLS_RULES_HYBRID
    assert "never route skills through native tool calls" not in AGENT_NATIVE_TOOLS_RULES_HYBRID


def test_native_overlay_precedes_activation_rules():
    p = skills_system_prompt(native_tools="tools")
    i_nat = p.find("SKILLS VIA NATIVE TOOL CALLS")
    i_win = p.find("SKILLS WIN OVER TOOL SUBSTITUTES")
    i_you = p.find("You have access")
    assert 0 <= i_nat < i_win < i_you
    assert "text-block" in p  # text channel still documented


def test_hybrid_overlay_precedes_activation_rules():
    p = skills_system_prompt(native_tools="hybrid")
    i_either = p.find("SKILLS ON EITHER CHANNEL")
    i_win = p.find("SKILLS WIN OVER TOOL SUBSTITUTES")
    assert 0 <= i_either < i_win
    assert "never emit both" in p


def test_native_overlay_content():
    p = skills_system_prompt(native_tools="tools")
    assert "native tool schema" in p
    assert "improvise an equivalent tool flow" in p


def test_skills_win_over_tool_substitutes_named():
    p = skills_system_prompt(native_tools="hybrid")
    assert "architect" in p  # the field-case skill is named as the example


def test_empty_registry_no_overlay_noise():
    import ollama_agent.skills as sk
    saved = dict(sk._registry)
    try:
        sk._registry.clear()
        assert sk.skills_system_prompt() == ""
        assert sk.skills_system_prompt(native_tools=True) == ""
    finally:
        sk._registry.update(saved)


# ── composed prompt: overlay lands in the right modes only ─────────────

def test_composed_native_tools_skills_prompt_has_overlay():
    p = build_system_prompt(".", agent=True, tools=True, skills=True,
                            native_tools=True, native_channel="tools")
    assert "SKILLS VIA NATIVE TOOL CALLS" in p
    assert "SKILLS WIN OVER TOOL SUBSTITUTES" in p
    assert "Skills are the ONE exception" in p  # constants exemption
    assert "ALSO ship as native tool schemas" in p


def test_composed_hybrid_prompt_has_overlay():
    p = build_system_prompt(".", agent=True, tools=True, skills=True,
                            native_tools=True, native_channel="hybrid")
    assert "SKILLS ON EITHER CHANNEL" in p
    assert "SKILLS WIN OVER TOOL SUBSTITUTES" in p
    assert "EITHER channel" in p  # hybrid constants wording


def test_composed_text_mode_no_overlay():
    p = build_system_prompt(".", agent=True, tools=True, skills=True,
                            native_tools=False)
    assert "SKILLS VIA NATIVE TOOL CALLS" not in p


def test_tools_only_prompt_has_no_skills_section():
    p = build_system_prompt(".", agent=True, tools=True, skills=False,
                            native_tools=True)
    assert "SKILLS VIA NATIVE TOOL CALLS" not in p
    assert "You have access to the following skills" not in p


def test_skills_only_text_mode_unchanged():
    p = build_system_prompt(".", agent=True, tools=False, skills=True,
                            native_tools=False)
    assert "You have access to the following skills" in p
    assert "SKILLS VIA NATIVE TOOL CALLS" not in p


def test_agent_only_prompt_has_no_overlay_or_skills():
    p = build_system_prompt(".", agent=True, tools=False, skills=False)
    assert "SKILLS VIA NATIVE TOOL CALLS" not in p
    assert "You have access to the following skills" not in p
