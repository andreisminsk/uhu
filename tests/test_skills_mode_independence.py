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
from ollama_agent.skills import skills_system_prompt
from ollama_agent.system_prompt import build_system_prompt


# ── constants: exemption in both native rules variants ─────────────────

def test_native_tools_rules_exempt_skills():
    assert "Skills are the ONE exception" in AGENT_NATIVE_TOOLS_RULES
    assert "text channel" in AGENT_NATIVE_TOOLS_RULES
    assert "matching EOF marker" in AGENT_NATIVE_TOOLS_RULES


def test_hybrid_rules_exempt_skills():
    assert "Skills are separate from both channels" in AGENT_NATIVE_TOOLS_RULES_HYBRID
    assert "EXCEPTED from the" in AGENT_NATIVE_TOOLS_RULES_HYBRID
    assert "never route skills through native tool calls" in AGENT_NATIVE_TOOLS_RULES_HYBRID


# ── skills_system_prompt: mode-aware overlay ────────────────────────────

def test_default_call_unchanged():
    """No-arg (text mode) output keeps the legacy shape — no overlay."""
    p = skills_system_prompt()
    assert p.startswith("You have access to the following skills.")
    assert "SKILL CHANNEL" not in p
    assert "SKILLS WIN OVER TOOL SUBSTITUTES" not in p


def test_native_overlay_precedes_activation_rules():
    p = skills_system_prompt(native_tools=True)
    i_chan = p.find("SKILL CHANNEL")
    i_win = p.find("SKILLS WIN OVER TOOL SUBSTITUTES")
    i_you = p.find("You have access")
    assert 0 <= i_chan < i_win < i_you
    assert "EXEMPT from native" in p


def test_native_overlay_content():
    p = skills_system_prompt(native_tools=True)
    assert "mode-independent" in p
    assert "improvise an equivalent tool flow" in p


def test_skills_win_over_tool_substitutes_named():
    p = skills_system_prompt(native_tools=True)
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
    assert "SKILL CHANNEL" in p
    assert "SKILLS WIN OVER TOOL SUBSTITUTES" in p
    assert "Skills are the ONE exception" in p  # constants exemption


def test_composed_hybrid_prompt_has_overlay():
    p = build_system_prompt(".", agent=True, tools=True, skills=True,
                            native_tools=True, native_channel="hybrid")
    assert "SKILL CHANNEL" in p
    assert "Skills are separate from both channels" in p


def test_composed_text_mode_no_overlay():
    p = build_system_prompt(".", agent=True, tools=True, skills=True,
                            native_tools=False)
    assert "SKILL CHANNEL" not in p


def test_tools_only_prompt_has_no_skills_section():
    p = build_system_prompt(".", agent=True, tools=True, skills=False,
                            native_tools=True)
    assert "SKILL CHANNEL" not in p
    assert "You have access to the following skills" not in p


def test_skills_only_text_mode_unchanged():
    p = build_system_prompt(".", agent=True, tools=False, skills=True,
                            native_tools=False)
    assert "You have access to the following skills" in p
    assert "SKILL CHANNEL" not in p


def test_agent_only_prompt_has_no_overlay_or_skills():
    p = build_system_prompt(".", agent=True, tools=False, skills=False)
    assert "SKILL CHANNEL" not in p
    assert "You have access to the following skills" not in p
