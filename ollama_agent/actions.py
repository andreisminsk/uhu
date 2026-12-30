"""Action execution: WRITE, EDIT, RUN, FILE, TOOL blocks from LLM output."""

import json
import os
import queue as _queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from .constants import SAFE_TOOLS, SKIP_EXT
from .constants import MAX_CONSOLE_DISPLAY_CHARS, MAX_BATCH_WRITES
from .constants import ANSI_AGENT
from .approval import ApprovalGate
from .command_runner import CommandRunner, _fix_win_backslash_quote
from .display import agent_print, tool_print, show_diff_colored, neutralize_screen_controls
from .file_executor import FileExecutor, FileCache, RollbackManager
from .observation import truncate_observations
from .parser import parse_actions, _PATH_SIGNAL, _BASH_BLOCK, _compute_masked_lines, find_risky_markers
from .safety import CommandSafetyGate, get_base_command, resolve_tool_name
from .skills.base import PromptOnlySkill, MarkdownSkill

class ActionMixin:
    """Action execution methods for ChatSession: WRITE, EDIT, RUN, FILE, TOOL."""

    # Names that are obviously placeholders, not real file paths or tool/skill names
    _PLACEHOLDER_NAMES = {"path", "name", "filepath", "filename", "file_path", "file_name", "skill", "skill_name"}

    # Safety gate — extracted to safety.py for testability
    _safety = CommandSafetyGate()

    # Approval gate — lazily initialized per-instance
    _approval = None

    # ── Approval state delegation ───────────────────────────────────────
    # ApprovalGate is the single source of truth. These __getattr__/__setattr__
    # hooks delegate legacy attribute names (auto_all, auto_writes, etc.) to
    # the gate, so existing code and tests work without mirroring state.

    _APPROVAL_ATTRS = frozenset({
        'auto_all', 'auto_writes', 'always_writes',
        'auto_run_prefixes', 'always_runs', '_skill_auto_approve',
    })

    def __getattr__(self, name):
        # Only called when normal attribute lookup fails.
        if name in self._APPROVAL_ATTRS:
            return getattr(self._get_approval(), name)
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")

    def __setattr__(self, name, value):
        if name in self._APPROVAL_ATTRS:
            approval = self.__dict__.get('_approval')
            if approval is not None:
                setattr(approval, name, value)
                return
        object.__setattr__(self, name, value)

    @staticmethod
    def _load_tools_module():
        """Import the tool registry, self-healing if sys.modules was poisoned.

        Returns (get, all_tools) on success, or (None, error_str) on failure.
        A stubbed ollama_agent.tools in sys.modules (e.g. from py_compile 'run'
        code that replaced it with a bare ModuleType) lacks 'get' and __file__.
        In that case, evict the stub and re-import from disk.
        """
        import importlib
        import sys
        tools_mod = sys.modules.get("ollama_agent.tools")
        if tools_mod is not None and (
            not hasattr(tools_mod, "get") or getattr(tools_mod, "__file__", None) is None
        ):
            # Poisoned stub — evict and re-import
            for _name in [n for n in sys.modules if n == "ollama_agent.tools" or n.startswith("ollama_agent.tools.")]:
                del sys.modules[_name]
        try:
            mod = importlib.import_module("ollama_agent.tools")
            return mod.get, mod.all_tools
        except Exception as e:
            return None, f"{type(e).__name__}: {e}"

    def _check_command_safety(self, cmd):
        """Check a command for safety. Delegates to CommandSafetyGate."""
        return self._safety.check(cmd)

    @staticmethod
    def _effective_shell_command(tool_name, params):
        """Extract the shell command a tool call will execute, or None.

        Returns the command string for safety gating:
        - run_command: params['command']
        - job_submit subprocess mode: params['command']
        - job_submit tool-wrap mode wrapping run_command: params['params']['command']
        None for tools that don't execute shell commands (no gate needed).
        """
        if tool_name == "run_command":
            return params.get("command", "")
        if tool_name == "job_submit":
            if params.get("command"):
                return params["command"]
            if params.get("tool") == "run_command":
                inner = params.get("params") or {}
                if isinstance(inner, dict):
                    return inner.get("command", "")
        return None

    @staticmethod
    def _get_base_command(cmd):
        """Extract the base command name from a shell command string."""
        return get_base_command(cmd)

    def _is_safe_command(self, cmd):
        """Check if a command is considered safe/read-only (no confirmation needed)."""
        return self._safety.is_safe(cmd)

    def _show_diff_colored(self, diff_text):
        """Display a diff or detail text with color coding."""
        show_diff_colored(diff_text)

    @staticmethod
    def _truncate_for_console(text, limit=MAX_CONSOLE_DISPLAY_CHARS):
        """Truncate text for console display, adding a note if truncated."""
        if len(text) <= limit:
            return text
        return text[:limit] + f"\n[... {len(text)} chars total, truncated for display]"

    def _get_approval(self):
        """Get the ApprovalGate (created eagerly in ChatSession.__init__)."""
        if self._approval is None:
            self._approval = ApprovalGate(self.workdir, quiet=getattr(self, 'quiet', False))
        return self._approval

    def _confirm_or_auto(self, prompt, path=None, cmd=None, diff_text=None, force_confirm=False):
        """Confirm an action. Delegates to ApprovalGate (single source of truth)."""
        return self._get_approval().confirm(
            prompt, path=path, cmd=cmd, diff_text=diff_text, force_confirm=force_confirm
        )

    def _coder_config_path(self):
        """Return the path to the project's persistent auto-approval config."""
        return self._get_approval().config_path()

    def _load_coder_config(self):
        """Load persistent auto-approval settings. Delegates to ApprovalGate."""
        self._get_approval().load_config()

    def _save_coder_config(self):
        """Save persistent auto-approval settings. Delegates to ApprovalGate."""
        self._get_approval().save_config()

    # ── File executor delegation ────────────────────────────────────────

    _file_executor = None  # lazily initialized per-instance

    def _get_file_executor(self):
        """Get or create the FileExecutor for this instance."""
        if self._file_executor is None:
            self._file_executor = FileExecutor(
                workdir=self.workdir,
                ctx_size=self.ctx_size,
                cache=FileCache(self.workdir, enabled=self.cache_files),
                rollback=RollbackManager(self.workdir),
                confirm_fn=self._confirm_or_auto,
                show_diff=self.show_diff,
                log_fn=self._log,
            )
        return self._file_executor

    def _cache_file(self, path, content):
        """Delegate to FileCache."""
        return self._get_file_executor().cache.cache(path, content)

    def _save_pre_edit(self, path, pre_edit_content):
        """Delegate to RollbackManager."""
        self._get_file_executor().rollback.save(path, pre_edit_content)

    def _rollback_edits(self, modified, created):
        """Delegate to RollbackManager."""
        self._get_file_executor().rollback.rollback(modified, created)

    def _pre_cache_tool_target(self, tool_name, params):
        """Cache files that will be modified by file-modifying tools.

        Caches the current content of the target file(s) before the tool
        executes, so previous versions are preserved in .uhu/.cache/.
        """
        cache = self._get_file_executor().cache
        if not cache.enabled:
            return

        paths_to_cache = []
        if tool_name == "write_file":
            paths_to_cache.append(params.get("path", ""))
        elif tool_name == "replace_in_file":
            paths_to_cache.append(params.get("path", ""))
        elif tool_name == "move_file":
            # Cache source (will be removed) and destination (will be overwritten)
            paths_to_cache.append(params.get("source", ""))
            paths_to_cache.append(params.get("destination", ""))
        elif tool_name == "copy_file":
            # Cache destination (will be overwritten)
            paths_to_cache.append(params.get("destination", ""))

        for path in paths_to_cache:
            if not path:
                continue
            full_path = os.path.join(self.workdir, path) if not os.path.isabs(path) else path
            if os.path.isfile(full_path):
                try:
                    with open(full_path, "r", encoding="utf-8", errors="replace") as f:
                        content = f.read()
                    file_url = cache.cache(path, content)
                    if file_url:
                        agent_print(f"[Pre-cached: {path} -> {file_url}]\n")
                except Exception:
                    pass

    def execute_write(self, action):
        """Execute a WRITE action. Delegates to FileExecutor."""
        return self._get_file_executor().execute_write(action)

    def execute_edit(self, action):
        """Execute an EDIT action. Delegates to FileExecutor."""
        return self._get_file_executor().execute_edit(action)

    def execute_read(self, action):
        """Execute a FILE: read action. Delegates to FileExecutor."""
        return self._get_file_executor().execute_read(action)

    def execute_run(self, action):
        """Execute a shell command. Delegates to CommandRunner."""
        runner = CommandRunner(self.workdir, safety=self._safety)
        return runner.run(
            cmd=action["code"],
            run_lang=action.get("lang", ""),
            workdir=self.workdir,
            confirm_fn=self._confirm_or_auto,
        )

    def execute_tool(self, action):
        """Execute a tool invocation action."""
        get_tool, all_tools = self._load_tools_module()
        if get_tool is None:
            msg = (
                f"[TOOL FAILED: {action['name']} — tool registry unavailable "
                f"(ollama_agent.tools failed to import: {all_tools}). "
                f"Restart the session to recover.]"
            )
            tool_print(msg + "\n")
            return msg
        tool_name = action["name"]
        params = action.get("params", {})
        json_error = action.get("json_error")
        if json_error:
            msg = (
                f"[TOOL FAILED: {tool_name} — malformed JSON in parameters: {json_error}. "
                f"Please fix the JSON syntax and retry. "
                f"Use: **TOOL:`{tool_name}`** then a ```json block with valid JSON, then **EOF:`{tool_name}`**]"
            )
            tool_print(msg + "\n")
            return msg
        # Channel-mixing steering (session 2, hybrid-with-backup): the
        # normalizer degraded a text-action marker in the native name slot
        # to a synthetic entry. Give the model the steering observation —
        # re-emit as a text block or call the backup tool — instead of the
        # generic Unknown-tool error. The _raw preview carries the marker.
        if tool_name == "_text_action_mixing":
            raw = str(params.get("_raw", ""))[:80]
            marker = raw.strip().split(":", 1)[0].split("`", 1)[0].upper() if raw else ""
            backup = {"WRITE": "write_file", "EDIT": "replace_in_file", "FILE": "read_file"}.get(marker, "run_command")
            msg = (
                f"[TOOL FAILED: channel mixing — you put a {marker or 'text'} action block "
                f"('{raw}') inside a native tool call. {marker or 'Text'} blocks are not tools. "
                f"NEXT RESPONSE: choose exactly one channel. "
                f"Option A: output the full {marker or 'text'} block as normal assistant text only "
                f"(do not call any tool; include the matching EOF marker). "
                f"Option B: call the native tool '{backup}' with JSON parameters only "
                f"(do not include {marker or 'text'} block syntax in the tool call).]"
            )
            tool_print(msg + "\n")
            return msg
        if tool_name == "_malformed_native_call":
            raw = str(params.get("_raw", ""))[:80]
            msg = (
                f"[TOOL FAILED: malformed native tool call — the tool name slot contains a text blob "
                f"('{raw}...'). Emit a clean native tool call (short name + JSON params), "
                f"or use text action blocks for file/shell operations.]"
            )
            tool_print(msg + "\n")
            return msg
        all_tool_names = [t.name for t in all_tools()]
        tool, corrected_name, error_msg = resolve_tool_name(tool_name, all_tool_names, get_tool, self.workdir)
        if not tool:
            tool_print(error_msg + "\n")
            return error_msg
        if corrected_name != tool_name:
            agent_print(f"[Auto-corrected tool name: '{tool_name}' → '{corrected_name}']")
            tool_name = corrected_name
        # job_submit tool-wrap mode: normalize the WRAPPED tool name too (field
        # case 2026-12-18, gpt-6.3-astra: "image_analysis" → "image-analysis").
        # Done here — BEFORE the safety gate — so _effective_shell_command's
        # exact `params.get("tool") == "run_command"` check stays exact and
        # the gate can't be bypassed via name variants.
        if tool_name == "job_submit" and isinstance(params.get("params"), dict) and params.get("tool"):
            wrapped = params["tool"]
            if wrapped != "run_command" and get_tool(wrapped) is None:
                all_names = [t.name for t in all_tools()]
                w_tool, w_corrected, _w_err = resolve_tool_name(wrapped, all_names, get_tool, self.workdir)
                if w_tool is not None and w_corrected != wrapped:
                    params = dict(params)
                    params["tool"] = w_corrected
                    agent_print(f"[Auto-corrected wrapped tool name: '{wrapped}' → '{w_corrected}']")
        params_preview = json.dumps(params, ensure_ascii=False)
        if len(params_preview) > 60:
            params_preview = params_preview[:57] + "..."
        # Build extra details from tool if available (e.g. image-analysis shows model/base_url)
        tool_extra_details = ""
        if hasattr(tool, 'get_details'):
            try:
                tool_extra_details = tool.get_details(params, self.workdir) or ""
            except Exception:
                pass

        # Safety check for shell-executing tools — block/warn on dangerous
        # commands. Covers run_command directly, and job_submit in both modes:
        # subprocess ('command' param) and tool-wrap ('tool': 'run_command'),
        # which otherwise bypass the gate by running in a worker thread.
        safety_confirmed = False
        shell_cmd = self._effective_shell_command(tool_name, params)
        if shell_cmd is not None:
            safety_level, safety_msg = self._check_command_safety(shell_cmd)
            if safety_level == 'blocked':
                agent_print(f"⛔ {safety_msg}\n")
                return None
            safety_confirmed = False
            if safety_level == 'warning':
                agent_print(f"{safety_msg}")
                params_details = f"[Tool details]\n  name: {tool_name}\n  params:\n{json.dumps(params, indent=4, ensure_ascii=False)}{tool_extra_details and chr(10) + tool_extra_details}"
                if not self._confirm_or_auto(f"[CONFIRM DESTRUCTIVE] {tool_name}({params_preview})", cmd=shell_cmd, diff_text=params_details, force_confirm=True):
                    agent_print("[Skipped]\n")
                    return None
                safety_confirmed = True
            elif safety_level == 'chain':
                agent_print(f"{safety_msg}")
                params_details = f"[Tool details]\n  name: {tool_name}\n  params:\n{json.dumps(params, indent=4, ensure_ascii=False)}{tool_extra_details and chr(10) + tool_extra_details}"
                if not self._confirm_or_auto(f"[TOOL] {tool_name}({params_preview})", cmd=shell_cmd, diff_text=params_details):
                    agent_print("[Skipped]\n")
                    return None
                safety_confirmed = True

        # Privacy gate — sensitive files must not enter LLM context without confirmation.
        # Runs BEFORE the auto-safe branch: read tools are auto-approved, so this is
        # the only place to intercept them. Cloud models (proxied via ollama.com or
        # direct OpenAI-compatible endpoints) send content off-machine.
        if tool_name in ("read_file", "peek_file", "search_in_files") and params.get("path"):
            from .privacy import PrivacyGate
            from .tools._config import load_config
            gate = PrivacyGate(load_config(self.workdir))
            if gate.enabled:
                target = params["path"]
                if os.path.isfile(os.path.join(self.workdir, target)) or os.path.isfile(target):
                    decision = gate.check_path(target, self.workdir)
                    if decision.action == "block":
                        msg = (f"[TOOL FAILED: {tool_name} — '{target}' is a sensitive file "
                               f"({decision.reason}) and privacy mode is strict. "
                               f"Ask the user to read it manually if needed.]")
                        tool_print(msg + "\n")
                        return msg
                    if decision.action == "confirm":
                        if not self._confirm_or_auto(f"[SENSITIVE FILE] read {target}", force_confirm=True):
                            msg = f"[TOOL FAILED: {tool_name} — reading '{target}' declined by user (sensitive file: {decision.reason})]"
                            tool_print(msg + "\n")
                            return msg
                        agent_print(f"[Privacy: user approved reading sensitive file '{target}']")
                    elif decision.action == "redact":
                        agent_print(f"[Privacy: '{target}' will be redacted (sensitive file: {decision.reason})]")

        # Auto-approve safe tools (read-only, no side effects)
        # py_compile is auto-safe only for syntax/import actions (not 'run', which executes code)
        # Skip general confirmation if already confirmed by safety check above
        if safety_confirmed:
            pass
        elif tool_name in SAFE_TOOLS or (tool_name == "py_compile" and params.get("action") in ("syntax", "import")):
            agent_print(f"[auto-safe: {tool_name}] [TOOL] {tool_name}({params_preview})")
        elif tool_name == "ui_automation" and (
                params.get("action", "capture") == "list_windows"
                or (params.get("action", "capture") == "capture" and not params.get("keys"))):
            agent_print(f"[auto-safe: {tool_name}] [TOOL] {tool_name}({params_preview})")
        else:
            params_details = f"[Tool details]\n  name: {tool_name}\n  params:\n{json.dumps(params, indent=4, ensure_ascii=False)}{tool_extra_details and chr(10) + tool_extra_details}"
            if not self._confirm_or_auto(f"[TOOL] {tool_name}({params_preview})", cmd=tool_name, diff_text=params_details):
                agent_print("[Skipped]\n")
                return None
        # Check for missing required parameters
        if not params:
            tool_params = getattr(tool, 'parameters', {})
            required = [k for k, v in tool_params.items() if v.get("required", False)]
            if required:
                param_hint = ", ".join(f'"{r}": ...' for r in required)
                msg = (
                    f"[TOOL FAILED: {tool_name} — missing required parameters: {', '.join(required)}. "
                    f"Use: **TOOL:`{tool_name}`** then a ```json block with "
                    f"{{{param_hint}}}, then **EOF:`{tool_name}`**]"
                )
                agent_print(msg + "\n")
                return msg
            # Empty params with no required fields — only suspicious if the model
            # provided no JSON block at all (likely parser truncation). An explicit
            # empty {} block is legitimate for parameterless tools (sys_info, job_list).
            if not action.get("params_explicit", False):
                warn = (f"[⚠ PARSING WARNING: {tool_name} was invoked with empty parameters. "
                        f"This usually means the TOOL block was truncated during parsing "
                        f"(e.g. an EOF marker appeared inside the JSON content). "
                        f"Please re-issue the TOOL call with valid JSON parameters in a "
                        f"```json block between the TOOL and EOF markers.]")
                agent_print(warn + "\n")
                return warn
        # Pre-cache files that will be modified by file-modifying tools
        _FILE_MODIFYING_TOOLS = {"write_file", "replace_in_file", "move_file", "copy_file"}
        if tool_name in _FILE_MODIFYING_TOOLS and self.cache_files:
            self._pre_cache_tool_target(tool_name, params)

        try:
            # Opt-in context kwarg (VISION-NATIVE.md Step 3): tools that
            # declare wants_context get a context dict from the session —
            # the exact (params, workdir) call signature is unchanged for
            # every other tool.
            wants = getattr(tool, "wants_context", None)
            if wants:
                context = self._tool_context({
                    name: getattr(self, name, None) for name in wants})
                result = tool.execute(params, workdir=self.workdir, context=context)
            else:
                result = tool.execute(params, workdir=self.workdir)
            msg = f"[TOOL {tool_name}]: {result}"
            # Console echo: neutralize screen-control escapes (flood guard) —
            # captured observation (msg) keeps raw bytes for the model/log.
            tool_print(neutralize_screen_controls(self._truncate_for_console(msg)) + "\n")
            return msg
        except SystemExit as e:
            # Defense-in-depth: tools that exec user/model code (py_compile,
            # llm tools) may trigger sys.exit() inside the executed code.
            # SystemExit is a BaseException — without this handler it would
            # terminate the whole agent process.
            msg = (f"[TOOL FAILED: {tool_name} — SystemExit({e.code}) raised inside tool "
                   f"(executed code called sys.exit). Converted to failure, session continues.]")
            tool_print(msg + "\n")
            return msg
        except Exception as e:
            msg = f"[TOOL FAILED: {tool_name}: {e}]"
            tool_print(msg + "\n")
            return msg

    def _tool_context(self, data):
        """Build the opt-in tool context dict (VISION-NATIVE.md Step 3).

        Fills backend_kind from the session's active backend so embed-bin
        validates against the right capability matrix row.
        """
        data["backend_kind"] = getattr(self, "_backend_kind", "openai")
        return data

    def execute_skill(self, action):
        """Execute a skill invocation action."""
        from .skills import get as get_skill
        skill_name = action["name"]
        params = action.get("params", {})
        json_error = action.get("json_error")
        if json_error:
            msg = (
                f"[SKILL FAILED: {skill_name} — malformed JSON in parameters: {json_error}. "
                f"Please fix the JSON syntax and retry. "
                f"Use: **SKILL:`{skill_name}`** then a ```json block with valid JSON, then **EOF:`{skill_name}`**]"
            )
            tool_print(msg + "\n")
            return msg
        skill = get_skill(skill_name)
        if not skill:
            msg = f"[SKILL FAILED: Unknown skill '{skill_name}']"
            tool_print(msg + "\n")
            return msg
        params_preview = json.dumps(params, ensure_ascii=False)
        if len(params_preview) > 60:
            params_preview = params_preview[:57] + "..."
        params_details = f"[Skill details]\n  name: {skill_name}\n  description: {skill.description}\n  params:\n{json.dumps(params, indent=4, ensure_ascii=False)}"
        if hasattr(skill, 'scripts') and skill.scripts:
            script_list = ", ".join(skill.scripts.keys())
            params_details += f"\n  scripts: {script_list}"
            # Validate scripts exist and show resolved paths
            if hasattr(skill, 'validate_scripts'):
                validation = skill.validate_scripts(workdir=self.workdir)
                missing = [(sn, sp) for sn, sp, ex in validation if not ex]
                if missing:
                    missing_desc = ", ".join(f"{sn} ({sp})" for sn, sp in missing)
                    params_details += f"\n  ⚠ MISSING SCRIPTS: {missing_desc}"
        if not self._confirm_or_auto(f"[SKILL] {skill_name}({params_preview})", cmd=skill_name, diff_text=params_details):
            agent_print("[Skipped]\n")
            return None
        # Skill approved — auto-approve subsequent actions in this skill's workflow
        self._skill_auto_approve = True
        self._active_skill = skill
        # Show explicit skill invocation indicator
        skill_type = "prompt-only" if isinstance(skill, PromptOnlySkill) else "markdown"
        desc_preview = skill.description[:80] + "..." if len(skill.description) > 80 else skill.description
        agent_print(f"\n{'='*60}")
        agent_print(f"⚡ SKILL INVOKED: {skill_name} ({skill_type})")
        agent_print(f"  Description: {desc_preview}")
        if params:
            param_items = ", ".join(f"{k}={v!r}" for k, v in params.items())
            agent_print(f"  Params: {param_items}")
        if hasattr(skill, 'scripts') and skill.scripts:
            # Show resolved workdir-relative paths
            resolved_scripts = []
            for sn in skill.scripts:
                if hasattr(skill, 'resolve_script_path'):
                    rp = skill.resolve_script_path(sn, workdir=self.workdir)
                    resolved_scripts.append(f"{sn} → {rp}" if rp else f"{sn} [MISSING]")
                else:
                    resolved_scripts.append(sn)
            agent_print(f"  Scripts: {', '.join(resolved_scripts)}")
        agent_print(f"{'='*60}\n")
        try:
            result = skill.execute(params, workdir=self.workdir, session=self)
            # For built-in (non-Markdown) skills, prepend the system_prompt
            # since it's no longer in the system prompt (lazy loading).
            # MarkdownSkill already includes its instructions in execute().
            if not isinstance(skill, PromptOnlySkill) and not isinstance(skill, MarkdownSkill):
                if hasattr(skill, 'system_prompt') and skill.system_prompt:
                    result = f"{skill.system_prompt}\n\n---\n\n{result}"
            agent_print(f"\n{'─'*60}")
            agent_print(f"⚡ SKILL RESULT: {skill_name} ({skill_type})")
            tool_print(neutralize_screen_controls(self._truncate_for_console(result)))
            agent_print(f"{'─'*60}\n")
            msg = f"⚡ [SKILL {skill_name} ({skill_type})]: {result}"
            return msg
        except SystemExit as e:
            msg = f"[SKILL FAILED: {skill_name} — SystemExit({e.code}) raised inside skill, session continues]"
            tool_print(msg + "\n")
            return msg
        except Exception as e:
            agent_print(f"\n{'─'*60}")
            agent_print(f"⚡ SKILL FAILED: {skill_name}: {e}")
            agent_print(f"{'─'*60}\n")
            msg = f"[SKILL FAILED: {skill_name}: {e}]"
            tool_print(msg + "\n")
            return msg

    def _native_to_skill_or_tool(self, native_calls):
        """Native tool_calls → skill or tool action dicts (Phase 5 + NATIVE-SKILL-CALLS).

        A native call whose name matches a registered SKILL becomes a skill
        action — native skill schemas (session._native_tools_schemas) invite
        the model to invoke skills via the native channel, and the call must
        route to the skill executor (approval, _skill_auto_approve, lazy-load
        observation), not the tool registry. Skill-wins on collision is safe:
        schemas only ship when --skills is on, and execution engine parses
        skill actions in every mode.
        """
        from .skills import get as get_skill
        out = []
        for tc in native_calls:
            name = tc.get("name")
            if not name:
                continue
            if get_skill(name) is not None:
                out.append({"type": "skill", "name": name,
                            "params": tc.get("params") or {},
                            "closed": True, "native": True,
                            "params_explicit": True})
                continue
            out.append({"type": "tool", "name": name,
                        "params": tc.get("params") or {},
                        "closed": True, "native": True,
                        "params_explicit": True})
        return out

    def _native_action_dicts(self, native_calls):
        """Normalized native tool_calls → tool action dicts (Phase 5).

        Used by the feedback-loop pre-parse (loop detection). closed=True —
        native calls are always complete, so no missing-EOF machinery applies.
        """
        return [
            {"type": "tool", "name": tc["name"], "params": tc.get("params") or {},
             "closed": True, "native": True,
             # Native calls carry explicit params by construction — suppress
             # execute_tool's empty-params truncation warning (a text-parser
             # heuristic) so parameterless tools like list_files run cleanly.
             "params_explicit": True}
            for tc in native_calls if tc.get("name")
        ]

    def _recover_native_from_render(self, response_text):
        """Last-resort recovery: re-parse native calls from the faithful render
        embedded in the response text (field-found loss bug — see
        NATIVE-TOOL-CALLS-ARCH). The render is the history record; recovering
        from it is consistent with the transparency rule.

        Sections look like: "[native tool_call N/M: name]\\n{args json}".
        json.dumps escapes embedded newlines, so args JSON never contains
        blank lines — splitting on blank lines isolates each section.
        Display-truncated args (">2000 chars) fail json.loads and stay
        unrecovered (the lost-calls warning covers those). Recovered calls
        flow through the same approval gate and tool-name resolution as any
        parsed action — no new trust surface.
        """
        if "[native tool_call " not in response_text:
            return []
        recovered = []
        for section in response_text.split("\n\n"):
            m = re.match(r"\[native tool_call \d+/\d+: ([^\]\n]+)\]\n(.*)",
                         section, re.DOTALL)
            if not m:
                continue
            name = m.group(1).strip()
            if not name or name == "?":
                continue
            try:
                params = json.loads(m.group(2).strip())
            except ValueError:
                continue  # truncated or malformed display — unrecoverable
            if isinstance(params, dict):
                recovered.append({"name": name, "params": params})
        return recovered

    def process_actions(self, response_text, native_calls=None):
        if not self.agent and not self.tools and not self.skills:
            if _PATH_SIGNAL.search(response_text) or _BASH_BLOCK.search(response_text):
                agent_print("[hint: response contains **WRITE:**/**EDIT:**/**TOOL:**/**SKILL:** blocks -- add --agent, --tools, and/or --skills to execute them]\n")
            return (None, False, False, False)
        actions = parse_actions(response_text)
        # Detect risky signal-marker patterns inside fenced content
        masked = _compute_masked_lines(response_text)
        risky = find_risky_markers(response_text, masked)
        if risky:
            for w in risky:
                agent_print(f"[⚠ {w}]\n")
            observations_risky = "[⚠ PARSING WARNING: " + " | ".join(risky) + "]"
        else:
            observations_risky = None
        # LLM fallback parsing — triggered when regex parser signals trouble
        llm_parser_warnings = []
        if getattr(self, '_llm_parser_enabled', False):
            from .llm_parser import should_trigger_fallback, llm_parse_actions, compare_and_merge
            # Collect missing_eof_paths early for trigger check
            _missing_eof = [a.get("path") or a.get("name") for a in actions
                           if a.get("type") != "run" and not a.get("closed")]
            if should_trigger_fallback(actions, risky, _missing_eof):
                agent_print("[LLM parser fallback triggered — verifying parse with LLM...]\n")
                llm_actions = llm_parse_actions(
                    self._llm_parser_base_url, self._llm_parser_model,
                    response_text, timeout=self._llm_parser_timeout,
                    api_type=self._llm_parser_api_type,
                    api_key=self._llm_parser_api_key,
                )
                actions, llm_parser_warnings = compare_and_merge(actions, llm_actions)
                for w in llm_parser_warnings:
                    agent_print(f"{w}\n")
        # Phase 5 (NATIVE-TOOL-CALLS-ARCH): merge the last model call's native
        # tool_calls into the action pipeline — one gate, same approval/loop/
        # observation machinery as text-based calls. Dedupe by name+params
        # signature against text-parsed actions (models occasionally emit both
        # channels). Snapshot consumed exactly once per action round. The
        # feedback loop passes the round's snapshot explicitly (native_calls);
        # direct callers fall back to session state.
        if native_calls is None:
            native_pending = getattr(self, '_pending_native_calls', None) or []
            self._pending_native_calls = None
        else:
            native_pending = native_calls or []
        lost_native_warning = None
        if native_pending and self.tools:
            seen_sigs = {
                (a.get("name") or "",
                 json.dumps(a.get("params") or {}, sort_keys=True, default=str))
                for a in actions if a.get("type") == "tool"
            }
            native_actions = []
            for tc in self._native_to_skill_or_tool(native_pending):
                sig = (tc["name"], json.dumps(tc["params"], sort_keys=True, default=str))
                if tc.get("type") == "tool" or tc.get("type") == "skill":
                    if sig in seen_sigs:
                        continue
                    seen_sigs.add(sig)
                native_actions.append(tc)
            if native_actions:
                agent_print(f"[native tool_calls merged into action pipeline: {len(native_actions)}]\n")
                actions.extend(native_actions)
                # Mixing counter (session 2, hybrid-with-backup): text-action
                # markers in the name slot are steering events. 1st → warning;
                # 3rd → suggest --tools-mode native for this model.
                from .tool_calls import looks_like_text_action
                mixed = [tc for tc in native_actions if looks_like_text_action(tc["name"]) or tc["name"] in ("_text_action_mixing", "_malformed_native_call")]
                if mixed:
                    self._mix_events = getattr(self, '_mix_events', 0) + len(mixed)
                    if self._mix_events == len(mixed):
                        agent_print(f"[⚠ channel mixing: text action in the native name slot ({mixed[0]['name'][:60]}) — steering sent]")
                    elif self._mix_events >= 3:
                        agent_print(f"[⚠ channel mixing x{self._mix_events}: this model keeps routing text actions into tool calls — consider --tools-mode native]")
        elif (not native_pending and self.tools
              and getattr(self, '_native_rendered_last_call', False)):
            # Field-found failure mode (see NATIVE-TOOL-CALLS-ARCH): uhu's own
            # faithful render is present but the snapshot was empty at merge
            # time. Gated on the render flag set in _call_model — NOT on a
            # substring search: prose merely quoting "[native tool_call N/M:"
            # (docs, analysis) used to false-positive the lost-calls warning.
            # Recover from the faithful render (the history record); the ⚠
            # warning is the last resort for calls that can't be recovered
            # (display-truncated args).
            recovered = self._recover_native_from_render(response_text)
            if recovered:
                agent_print(f"[native tool_calls recovered from render: {len(recovered)}]\n")
                seen_sigs = {
                    (a.get("name") or "",
                     json.dumps(a.get("params") or {}, sort_keys=True, default=str))
                    for a in actions if a.get("type") == "tool"
                }
                native_actions = []
                for tc in self._native_to_skill_or_tool(recovered):
                    sig = (tc["name"], json.dumps(tc["params"], sort_keys=True, default=str))
                    if tc.get("type") == "tool" or tc.get("type") == "skill":
                        if sig in seen_sigs:
                            continue
                        seen_sigs.add(sig)
                    native_actions.append(tc)
                if native_actions:
                    agent_print(f"[native tool_calls merged into action pipeline: {len(native_actions)}]\n")
                    actions.extend(native_actions)
            else:
                lost_native_warning = (
                    "[⚠ Native tool_calls were rendered with this response but vanished "
                    "before the action pipeline (args truncated or unrecoverable). "
                    "No execution happened — please report the session log to the uhu project.]")
                agent_print(lost_native_warning + "\n")
        if not actions:
            # Check if the model wrote signal lines but with incomplete format
            if _PATH_SIGNAL.search(response_text):
                return ("[SYSTEM WARNING: Tool/action signal detected but block format is incomplete. "
                        "For TOOL blocks, use: **TOOL:`tool_name`** then a ```json block with params, then **EOF:`tool_name`**. "
                        "For RUN blocks, use **RUN:** then a ```cmd (or bash/powershell) block with the command. "
                        "Do NOT write bare signal lines without content blocks.]", False, False, False)
            if lost_native_warning:
                return (lost_native_warning, False, True, False)
            # Render-mimicry breaker (field, 2026-11-08, beam:cloud): a degraded
            # all-native session taught the model uhu's own display record — it
            # echoed "[native tool_call 1/1: name]" sections as plain text
            # (degenerate 1/1 numbering, inline-glued after prose), nothing
            # executed, rounds burned to "Done". Nudge back to executable forms.
            # Shape-gated: a REAL render (or its echo) is a header line
            # followed by newline + JSON args block. Prose mentions — digit
            # placeholders or header-only examples in docs/analysis (both
            # reproduced live, firing the digits-only version on the session
            # assistant itself) — lack the shape and pass.
            if re.search(r"\[native tool_call \d+/\d+: \w+\]\s*\n\s*[\{\[]", response_text):
                return ("[SYSTEM WARNING: This response imitates uhu's internal execution "
                        "record — bracketed native-call headers followed by JSON arguments "
                        "are how EXECUTED calls appear in history, not an action. Nothing "
                        "was executed. Emit a real action: a structured tool call on the "
                        "native channel, a properly formatted action block (marker + json "
                        "content block + matching EOF marker), or plain prose with no "
                        "action markers at all.]", False, False, False)
            return (None, False, False, False)
        modified = set()
        created = set()
        # Scope rollback snapshots to this action round — a failure must
        # never revert files further back than this round's starting state.
        self._get_file_executor().rollback.begin_round()
        observations = []
        missing_eof_paths = []
        user_cancelled_run = False
        has_executed_non_read = False
        has_executed_skill = False
        total_read_chars = 0
        max_total_read_chars = min(self.ctx_size, 200000)
        placeholder_warnings = []
        write_count = 0
        for action in actions:
            action_path = action.get("path") or action.get("name")
            if action_path and action_path.lower().strip() in self._PLACEHOLDER_NAMES:
                placeholder_warnings.append(
                    f"[SYSTEM WARNING: {action['type'].upper()} block uses placeholder '{action_path}' "
                    f"instead of a real file path or tool name. "
                    f"Use actual values like **{action['type'].upper()}:`src/app.py`**]"
                )
                continue
            if action["type"] == "write":
                if not self.agent:
                    observations.append(f"[Skipped: WRITE {action['path']} — add --agent to execute]")
                    continue
                path = action["path"]
                if path not in modified and path not in created:
                    full_path = os.path.join(self.workdir, path) if not os.path.isabs(path) else path
                    if os.path.isfile(full_path):
                        try:
                            with open(full_path, "r", encoding="utf-8", errors="replace") as f:
                                self._save_pre_edit(path, f.read())
                            modified.add(path)
                        except Exception:
                            modified.add(path)
                    else:
                        created.add(path)
                obs = self.execute_write(action)
                if obs is None:
                    observations.append(f"[Skipped: WRITE {action['path']}]")
                else:
                    has_executed_non_read = True
                    write_count += 1
                if not action.get("closed"):
                    missing_eof_paths.append(action["path"])
            elif action["type"] == "edit":
                if not self.agent:
                    observations.append(f"[Skipped: EDIT {action['path']} — add --agent to execute]")
                    continue
                path = action["path"]
                if path not in modified and path not in created:
                    full_path = os.path.join(self.workdir, path) if not os.path.isabs(path) else path
                    if os.path.isfile(full_path):
                        try:
                            with open(full_path, "r", encoding="utf-8", errors="replace") as f:
                                self._save_pre_edit(path, f.read())
                            modified.add(path)
                        except Exception:
                            modified.add(path)
                obs = self.execute_edit(action)
                if obs is None:
                    observations.append(f"[Skipped: EDIT {action['path']}]")
                else:
                    has_executed_non_read = True
                    write_count += 1
                if not action.get("closed"):
                    missing_eof_paths.append(action["path"])
            elif action["type"] == "read":
                if total_read_chars >= max_total_read_chars:
                    observations.append(f"[Skipped: READ {action['path']} — total read size limit ({max_total_read_chars} chars) reached]")
                    if not action.get("closed"):
                        missing_eof_paths.append(action["path"])
                    continue
                if not self.agent:
                    observations.append(f"[Skipped: READ {action['path']} — add --agent to execute]")
                    if not action.get("closed"):
                        missing_eof_paths.append(action["path"])
                    continue
                obs = self.execute_read(action)
                if obs:
                    total_read_chars += len(obs)
                    if total_read_chars > max_total_read_chars:
                        excess = total_read_chars - max_total_read_chars
                        obs = obs[:-excess] + "\n[... truncated to fit read size limit]"
                        total_read_chars = max_total_read_chars
                if not action.get("closed"):
                    missing_eof_paths.append(action["path"])
            elif action["type"] == "tool":
                if not self.tools:
                    observations.append(f"[Skipped: TOOL {action['name']} — add --tools to execute]")
                    continue
                obs = self.execute_tool(action)
                if obs is None:
                    observations.append(f"[Skipped: TOOL {action['name']}]")
                else:
                    has_executed_non_read = True
                if not action.get("closed"):
                    missing_eof_paths.append(action["name"])
            elif action["type"] == "skill":
                if not self.skills:
                    observations.append(f"[Skipped: SKILL {action['name']} — add --skills to execute]")
                    continue
                obs = self.execute_skill(action)
                if obs is None:
                    observations.append(f"[Skipped: SKILL {action['name']}]")
                else:
                    has_executed_skill = True
                if not action.get("closed"):
                    missing_eof_paths.append(action["name"])
            else:
                if not self.agent:
                    cmd_preview = action["code"][:60]
                    observations.append(f"[Skipped: RUN {cmd_preview} — add --agent to execute]")
                    continue
                obs = self.execute_run(action)
                if obs is None:
                    user_cancelled_run = True
                    cmd_preview = action["code"][:60]
                    observations.append(f"[Skipped: RUN {cmd_preview}]")
                else:
                    has_executed_non_read = True
                    # Suggest FILE: for failed file-reading commands
                    cmd = action["code"].strip()
                    cmd_base = self._get_base_command(cmd).lower()
                    if cmd_base in ('type', 'cat', 'less', 'more', 'head', 'tail'):
                        run_failed = (
                            obs.startswith('[Run failed:') or
                            obs.startswith('[Run killed]') or
                            (obs.startswith('[Run rc=') and not obs.startswith('[Run rc=0]'))
                        )
                        if run_failed:
                            parts = cmd.split(None, 1)
                            if len(parts) > 1:
                                file_path = parts[1].strip().strip('"').strip("'")
                                # Remove trailing arguments (e.g., "type file.txt | more")
                                if ' ' in file_path and os.path.sep not in file_path and not file_path.startswith('-'):
                                    first_token = file_path.split()[0]
                                    if '.' in first_token or os.path.sep in first_token:
                                        file_path = first_token
                                obs += (
                                    f"\n[Tip: Use **FILE:**`{file_path}` with **EOF:**`{file_path}` "
                                    f"to read files directly — more reliable than RUN: {cmd_base}]"
                                )
            if obs:
                observations.append(obs)
                if action["type"] in ("write", "edit") and ("FAILED" in obs or "failed" in obs):
                    if modified or created:
                        n_modified = len(modified)
                        n_created = len(created)
                        self._rollback_edits(modified, created)
                        msg = f"[Rolled back {n_modified} modified, {n_created} created file(s) after {action['type']} failure]"
                        # Surface nearest cached copies so recovery is one `cp`
                        # instead of multi-round cache forensics.
                        cache = self._get_file_executor().cache
                        cache_hints = []
                        for p in sorted(modified | created):
                            uri = cache.latest_uri(p)
                            if uri:
                                cache_hints.append(f"{p} → {uri}")
                        if cache_hints:
                            msg += " Nearest cached copies: " + "; ".join(cache_hints)
                        agent_print(msg + "\n")
                        observations.append(msg)
                    break
        if missing_eof_paths:
            observations.append(
                f"[SYSTEM WARNING: Missing **EOF:** markers for: {', '.join(missing_eof_paths)}. "
                f"Always conclude file blocks with **EOF:`filename`** (using the same path as the opening marker) to prevent truncation or merging.]"
            )
        if write_count > MAX_BATCH_WRITES:
            note = f"[Note: {write_count} file changes in this round. Prefer {MAX_BATCH_WRITES} or fewer per round for reviewability.]"
            agent_print(note + "\n")
            observations.append(note)
        if placeholder_warnings:
            for w in placeholder_warnings:
                agent_print(w + "\n")
            observations.extend(placeholder_warnings)
        if observations_risky:
            observations.append(observations_risky)
        for w in llm_parser_warnings:
            observations.append(w)
        result = truncate_observations(observations)
        return (result, user_cancelled_run, has_executed_non_read, has_executed_skill)
