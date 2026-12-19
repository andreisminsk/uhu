"""Tests for AGENTS.md loading (cross-tool agent instructions convention).

AGENTS.md in the workdir is injected into the system prompt like
PROJ-MEMORY.md — project-scope, read-only (no /memorize, no /compact).
"""

import os

import pytest

from ollama_agent.memory import (
    AGENTS_MD_FILENAME, build_memory_prompt, load_agents_md,
)
from ollama_agent.system_prompt import build_system_prompt


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    """Isolated workdir with no PROJ/AGENT memory files."""
    monkeypatch.chdir(tmp_path)
    return str(tmp_path)


def test_absent_file_returns_none(workdir):
    assert load_agents_md(workdir) is None


def test_load_returns_content(workdir):
    with open(os.path.join(workdir, AGENTS_MD_FILENAME), "w", encoding="utf-8") as f:
        f.write("# Agent instructions\n\nUse pytest.\n")
    assert "Use pytest." in load_agents_md(workdir)


def test_injected_into_memory_prompt(workdir):
    with open(os.path.join(workdir, AGENTS_MD_FILENAME), "w", encoding="utf-8") as f:
        f.write("Run tests with pytest -x.\n")
    prompt, warnings = build_memory_prompt(workdir)
    assert "AGENTS.md" in prompt
    assert "Run tests with pytest -x." in prompt
    assert warnings == []


def test_verbatim_not_section_parsed(workdir):
    # Free-form markdown: headings/bullets pass through untouched — the
    # file's own structure carries the meaning, uhu must not reformat it.
    body = "## Setup\n\n1. Install deps\n2. Run migrations\n\n- bullet one\n"
    with open(os.path.join(workdir, AGENTS_MD_FILENAME), "w", encoding="utf-8") as f:
        f.write(body)
    prompt, _ = build_memory_prompt(workdir)
    assert body.strip() in prompt


def test_size_warning(workdir):
    with open(os.path.join(workdir, AGENTS_MD_FILENAME), "w", encoding="utf-8") as f:
        f.write("line\n" * 45)  # over warn_threshold (40), under max_lines (50)
    _, warnings = build_memory_prompt(workdir)
    assert any("AGENTS.md is getting large" in w for w in warnings)


def test_size_critical(workdir):
    with open(os.path.join(workdir, AGENTS_MD_FILENAME), "w", encoding="utf-8") as f:
        f.write("line\n" * 55)  # over max_lines (50)
    _, warnings = build_memory_prompt(workdir)
    assert any("AGENTS.md is at capacity" in w for w in warnings)


def test_in_system_prompt(workdir):
    with open(os.path.join(workdir, AGENTS_MD_FILENAME), "w", encoding="utf-8") as f:
        f.write("Always run lint before commit.\n")
    prompt = build_system_prompt(workdir, agent=True, tools=False, skills=False)
    assert "Always run lint before commit." in prompt


def test_absent_not_in_system_prompt(workdir):
    prompt = build_system_prompt(workdir, agent=True, tools=False, skills=False)
    assert "AGENTS.md" not in prompt


def test_coexists_with_proj_memory(workdir):
    with open(os.path.join(workdir, "PROJ-MEMORY.md"), "w", encoding="utf-8") as f:
        f.write("# Project Memory\n\n## Conventions\n- Use black for formatting\n")
    with open(os.path.join(workdir, AGENTS_MD_FILENAME), "w", encoding="utf-8") as f:
        f.write("Use pytest.\n")
    prompt, _ = build_memory_prompt(workdir)
    assert "Project Memory" in prompt
    assert "Use black for formatting" in prompt
    assert "Use pytest." in prompt
