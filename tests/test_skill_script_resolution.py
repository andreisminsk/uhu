"""Regression tests for skill script path resolution (uhu-BUG-REPORT.md).

Kit-style directory skills (e.g. papercraft loaded from extra_skills_dirs)
list scripts as workdir-relative paths in the invocation observation while
the playbook text says kit-relative "scripts/foo.py". Models didn't
reconcile the two strings and hunted the filesystem instead of running the
handed path. These tests pin the fixes:

1. The observation frames the script list as pre-resolved.
2. Base-path (_rewrite_paths) substitutions are announced, not silent.
3. The native run_command tool rewrites skill script refs (previously only
   RUN: blocks did, via CommandRunner.preprocess).
4. RUN: block rewrites are announced in the observation.
5. validate_scripts checks existence against workdir, not process cwd.
"""

import os
import sys

import pytest

from ollama_agent.skills import register, unregister
from ollama_agent.skills.base import MarkdownSkill


@pytest.fixture
def kit_skill(tmp_path):
    """Kit-style skill living OUTSIDE the workdir, like extra_skills_dirs."""
    workdir = tmp_path / "project"
    workdir.mkdir()
    skill_dir = tmp_path / "skills-repo" / "creativity" / "papercraft"
    scripts_dir = skill_dir / "scripts"
    scripts_dir.mkdir(parents=True)
    (scripts_dir / "kit_root.py").write_text("print('hello-from-skill')\n", encoding="utf-8")

    skill = MarkdownSkill(
        name="papercraft-test",
        description="test kit skill",
        system_prompt="Step 1: run scripts/kit_root.py to locate the kit.",
        scripts={"kit_root": os.path.join("scripts", "kit_root.py")},
        references=[],
        skill_dir=str(skill_dir),
        base_paths=[],
    )
    register(skill)
    yield skill, str(workdir), str(skill_dir)
    unregister("papercraft-test")


def test_observation_frames_scripts_as_preresolved(kit_skill):
    skill, workdir, skill_dir = kit_skill
    obs = skill.execute({}, workdir=workdir)
    assert "pre-resolved" in obs
    assert "EXACTLY as listed" in obs
    assert "kit-relative" in obs
    assert "[MISSING]" not in obs


def test_observation_anchors_kit_location(kit_skill):
    """The observation must state where the kit lives — without it the model
    hunts the filesystem for kit files (assets, lib, templates), not just
    scripts (field-found 2026-12-06: find_file for paperkit-3d.js in ~/.uhu
    and the whole uhu repo)."""
    skill, workdir, skill_dir = kit_skill
    obs = skill.execute({}, workdir=workdir)
    assert f"Kit location (skill directory): {skill_dir}" in obs
    assert "Do NOT search the filesystem for kit files" in obs


def test_observation_lists_resolved_workdir_relative_path(kit_skill):
    skill, workdir, skill_dir = kit_skill
    obs = skill.execute({}, workdir=workdir)
    resolved = skill.resolve_script_path("kit_root", workdir=workdir)
    assert resolved in obs
    assert resolved.startswith("..")  # kit outside workdir, like the bug report


def test_base_paths_rewrite_announced(tmp_path):
    skill = MarkdownSkill(
        name="basepaths-test",
        description="",
        system_prompt="See /Users/andreis/HermesArea/RUNBOOK.md for details.",
        skill_dir=str(tmp_path),
        base_paths=["/Users/andreis/HermesArea/"],
    )
    obs = skill.execute({}, workdir=str(tmp_path))
    assert "note: absolute paths originally written as /Users/andreis/HermesArea/" in obs
    assert "re-pointed to the current workdir" in obs
    # The prompt itself was rewritten to the workdir
    assert str(tmp_path) in obs


def test_run_command_rewrites_skill_script_refs(kit_skill, monkeypatch):
    from ollama_agent.tools.run_command import RunCommandTool
    skill, workdir, skill_dir = kit_skill
    # Pin to cmd.exe routing: on non-Latin codepage machines (e.g. the dev
    # box) run_command routes through PowerShell, whose parser rejects a
    # leading quoted exe path — unrelated to what this test pins.
    monkeypatch.setattr(RunCommandTool, "_needs_powershell_fallback",
                        staticmethod(lambda: False))
    # No quotes around the exe: run_command passes the command as one argv
    # element to `cmd /c`, so subprocess quotes the whole string and cmd.exe
    # mis-parses inner quotes. The path has no spaces, so bare is safe.
    params = {"command": f"{sys.executable} scripts/kit_root.py"}
    if sys.platform == "win32":
        params["shell"] = "cmd"
    result = RunCommandTool().execute(params, workdir=workdir)
    assert "hello-from-skill" in result
    assert "note: skill script path(s) rewritten" in result
    assert "scripts/kit_root.py →" in result


def test_run_command_no_rewrite_when_already_resolved(kit_skill, monkeypatch):
    from ollama_agent.tools.run_command import RunCommandTool
    skill, workdir, skill_dir = kit_skill
    monkeypatch.setattr(RunCommandTool, "_needs_powershell_fallback",
                        staticmethod(lambda: False))
    resolved = skill.resolve_script_path("kit_root", workdir=workdir)
    params = {"command": f"{sys.executable} {resolved}"}
    if sys.platform == "win32":
        params["shell"] = "cmd"
    result = RunCommandTool().execute(params, workdir=workdir)
    assert "hello-from-skill" in result
    assert "rewritten" not in result


def test_preprocess_returns_rewrite_notes(kit_skill):
    from ollama_agent.command_runner import CommandRunner
    skill, workdir, skill_dir = kit_skill
    runner = CommandRunner(workdir)
    cmd, skip, notes = runner.preprocess("python scripts/kit_root.py", "", workdir)
    assert skip is None
    assert len(notes) == 1
    resolved = notes[0].split(" → ")[1]
    assert cmd == f"python {resolved}"


def test_run_block_announces_rewrite_in_observation(kit_skill):
    from ollama_agent.command_runner import CommandRunner
    skill, workdir, skill_dir = kit_skill
    runner = CommandRunner(workdir)
    obs = runner.run(
        f'"{sys.executable}" scripts/kit_root.py',
        run_lang="",
        workdir=workdir,
        confirm_fn=lambda *a, **k: True,
    )
    assert obs is not None
    assert "note: skill script path(s) rewritten" in obs
    assert "hello-from-skill" in obs


def test_validate_scripts_checks_against_workdir_not_cwd(kit_skill, monkeypatch):
    skill, workdir, skill_dir = kit_skill
    # Process cwd != workdir — old code checked the workdir-relative path
    # against the process cwd and reported a false [MISSING]
    monkeypatch.chdir(skill_dir)
    results = {name: exists for name, _, exists in skill.validate_scripts(workdir)}
    assert results["kit_root"] is True
