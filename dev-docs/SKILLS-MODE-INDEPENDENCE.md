# Skills invocation must not depend on tool mode

Date: 2026-12-30
Status: implemented (wave 1: prompt-side exemption; wave 2: native skill schemas)

## Field case (2026-12-30)

User asked: "Use Architect skill to diagnose ... repeating write failures".
Skills mode was ON; --skills had loaded the built-in architect skill. The model
instead emitted a fabricated native tool_call render to llm_query (bracketed
header + JSON args as plain text — the degenerate echo shape that
process_actions' anti-echo guard warns about after the fact). No skill was
invoked, the turn produced nothing.

## Root cause: prompt-side, not execution-side

Execution was never mode-gated: process_actions executes {"type": "skill"}
actions whenever session.skills is True. The dependence was entirely in the
system prompt:

1. AGENT_NATIVE_TOOLS_RULES (native-tools "tools" channel) opens with
   "ALL actions — file reads, writes, edits, shell commands — go through
   native tool calls ... Do NOT use text action formats". The skills section
   (skills_system_prompt) teaches the **SKILL:`name`** + json + EOF text-block
   format — a literal contradiction for small models. The anti-echo guard's
   own warning (process_actions ~line 724) even tells the model to emit "a
   properly formatted action block (marker + json content block + matching
   EOF marker)" — which skills do require.
2. hybrid variant (AGENT_NATIVE_TOOLS_RULES_HYBRID) enumerates the one-channel
   choice as TEXT vs NATIVE with skills never mentioned — same ambiguity.
3. tools_native_prompt "WHEN TO USE TOOLS" bullets push tools unconditionally
   with no skills arbitration; skills_system_prompt's "Use tools only when NO
   skill matches" line sits last, after thousands of tokens of tool rules —
   recency bias favors tools. llm_query with an architect system prompt is a
   plausible-looking shortcut past the skill channel.

## Fix (3 pieces, all prompt-side)

1. constants.py — both native rules variants gain an explicit exemption:
   skills are invoked on the text channel, the SKILL block format stays
   executable, native mode does not cover skills.
2. skills/__init__.py skills_system_prompt() — gains a native_tools=False
   param. When native tools are active it emits, before the activation rules:
   a) a text-channel exemption line for skills, b) an arbitration rule — if a
   skill matches the request, invoke the skill instead of improvising an
   equivalent tool flow (llm_query/architect case), tools only after the
   skill has run or when no skill matches.
3. system_prompt.py build_system_prompt — passes native_tools down to
   skills_system_prompt(). All four call sites (session init, /llm swap,
   /native-tools rebuild, restore) flow through build_system_prompt, so the
   one-hop change covers every rebuild path.

## Invariants / test anchors

- skills_system_prompt() default call (no args) is unchanged in wording order —
  no native section, legacy tests on exact prompt shape keep passing.
- With native_tools=True the new section is inserted ahead of the activation
  rules; tests assert marker text + ordering.
- Non-skill modes untouched: tools-only, agent-only prompts byte-identical.

## Wave 2 — native skill schemas (field 2026-12-30, second report)

After 3.5.2 the failure changed shape: the model now made a REAL native tool
call — to llm_query with an architect-style system prompt — instead of the
requested architect skill. The merge pipeline executed it ([native tool_calls
merged into action pipeline: 1]). Prompt text lost to the strongest signal:
the actual tools array sent on the wire.

Meet-the-model-where-it-is fix: skills ship as native tool schemas.

1. skills/__init__.py: skills_schemas() — flat-params → JSON Schema per skill
   (mirror of the tools builder; description prefixed "Skill: "; float→number
   alias mapped). Skills without a parameters attribute ship an empty schema.
2. session._native_tools_schemas(): when self.skills, skill schemas are
   appended to the tools array (tool-name collision: tool wins, skill schema
   dropped — rare and safe).
3. actions.py: merge step and render-recovery path convert native calls whose
   name matches a registered skill into {"type": "skill"} actions via
   _native_to_skill_or_tool() — they then flow through the standard skill
   approval gate, _skill_auto_approve workflow unlock, and observation path.
   _native_action_dicts is now used only by the feedback-loop pre-parse
   (loop detection), where tool/skill signatures hash identically by design.
4. Prompt overlay reworded: "SKILLS VIA NATIVE TOOL CALLS (preferred)" + text
   block documented as the always-parsed alternative; SKILLS WIN OVER TOOL
   SUBSTITUTES retained and names the exact llm_query-instead-of-architect
   failure.

Loop detection needs no changes: _action_signature hashes (atype, name,
param_hash) for both tool and skill actions.
