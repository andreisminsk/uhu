"""ChatSession: the main interactive chat loop with agentic capabilities."""

import hashlib
import json
import logging
import os
import re
import sys
from collections import Counter
from datetime import datetime

logger = logging.getLogger(__name__)

from .constants import AGENT_SYSTEM_PROMPT, AGENT_TOOLS_RULES, AGENT_CALL_RULE, get_platform_shell_guidance, get_platform_info, ANSI_LIGHT_GRAY, ANSI_AGENT, ANSI_RESET, MAX_IDENTICAL_ACTION_REPEATS, LOOP_NUDGE_THRESHOLD, RUN_COMMAND_CATEGORIES, MAX_CONSECUTIVE_EMPTY_RUN, MAX_FEEDBACK_ROUNDS, CROSS_SEND_LOOP_WARN_THRESHOLD, BIN_IMAGE_EXTENSIONS, IMAGE_MIME_TYPES

# Cross-send loop radar (field, 2026-11-08, beam:cloud): identical "You: ?"
# re-prompts re-executed the same read-only action forever — a per-send
# signature dict saw the action "once" every time, below every threshold.
# The radar counts action signatures ACROSS sends and warns (soft, never
# skips): legitimate re-runs exist — files change on disk between prompts.
# Decay rule: if the workdir fingerprint changed since the previous send,
# the re-run may be justified, so prior counts decay by one instead of
# growing (persistent looping would still climb: warn → warn+1 → ...).
CROSS_SEND_LOOP_WARN_THRESHOLD = 3
from .actions import agent_print, tool_print
from .display import neutralize_screen_controls
from .parser import parse_actions
from . import sound
from .input_utils import read_full_input, _reconfigure_stdout
from .utils import check_for_update, get_local_version, get_last_check_error
from .platform import terminal
from .commands import CommandMixin, DISPATCH_CONTINUE, DISPATCH_BREAK, DISPATCH_WORKDIR_SWITCH
from .actions import ActionMixin
from .persistence import PersistenceMixin


# ── Wrap-up classification (feedback-loop tail) ────────────────────────────
# Warning-shaped observations produced by a wrap-up WITHOUT executed actions:
# missing-EOF, risky parse markers, lost-native, mimicry/incomplete-format
# breakers, placeholder warnings. These were historically log-only and
# appended after the last model call — the user saw nothing and the model
# never got to act. Ordinary tool/read/run results, by contrast, are already
# console-echoed by their executors and consumed as history observations;
# re-printing them duplicated scrollback and a grace call burned a wasted
# model round. (field, 2026-11-08)
_WARN_OBS_PREFIX_RE = re.compile(r"^\[\s*(?:⚠|SYSTEM (?:WARNING|ESCALATION))")

# Content already printed to console by an executor/process_actions itself.
_OBS_ECHOED_RE = re.compile(
    r"uses placeholder '"                        # placeholder warnings: printed in process_actions
    r"|\[Note: "                                 # batch-write note: printed in process_actions
    r"|\[File: "                                 # read results: echoed by execute_read
    r"|\[TOOL \S+\]: |\[TOOL FAILED"            # tool results/failures: echoed by execute_tool
    r"|\[Run "                                   # run results: echoed by CommandRunner
    r"|Rolled back "                             # rollback: printed in process_actions
)


def _is_warning_only_observation(obs):
    """True if obs starts with a system-warning marker ([SYSTEM WARNING/…,
    [⚠ …). Gates the _feedback_loop wrap-up's console re-print and grace
    model call to genuinely unconsumed warnings (see block comment above)."""
    return bool(_WARN_OBS_PREFIX_RE.match(obs))


def _obs_already_echoed(obs):
    """True if obs' relevant content was already printed to console by its
    executor (results, skips, notes) — suppress the wrap-up re-print."""
    return bool(_OBS_ECHOED_RE.search(obs))


class ChatSession(CommandMixin, ActionMixin, PersistenceMixin):
    """Encapsulates all state and logic for an interactive Ollama chat session."""
    def __init__(self, host, model, ctx_size, stream=True, log_path=None,
                sessions_dir=None, agent=True, workdir=".", autosave=True,
                tools=True, skills=False, skills_dir="./.skills", cache_files=True,
                thinking=True, quiet=False, mcp=False, api_type="ollama", api_key=None,
                tpm_limit=None, max_context=None, no_llm_parsing=False,
                openai_extra_body=None, temperature=None, max_rounds=None,
                think_level=None, top_p=None, max_out=None, tools_mode="hybrid",
                top_k=None, min_p=None, presence_penalty=None, repeat_penalty=None,
                vision_mode="tools", auto_compact="off"):
        _reconfigure_stdout()
        self.quiet = quiet
        
        self._api_type = api_type
        # Retain construction params for runtime backend switching (/llm command)
        self._host = host
        self._api_key = api_key
        self._thinking = thinking
        self._tpm_limit = tpm_limit
        self._max_context = max_context
        self._extra_body_path = openai_extra_body
        # Sampling temperature — None = backend default (0.0 Ollama / not sent OpenAI)
        self._temperature = temperature
        # Top-p (nucleus) sampling — None = don't send the param (model/provider default)
        self._top_p = top_p
        # Extended sampling params — None = don't send (model/provider default)
        self._top_k = top_k
        self._min_p = min_p
        self._presence_penalty = presence_penalty
        self._repeat_penalty = repeat_penalty
        # Extended sampling params — None = don't send (model/provider default)
        self._top_k = top_k
        self._min_p = min_p
        self._presence_penalty = presence_penalty
        self._repeat_penalty = repeat_penalty
        # Thinking effort — None = omit the param (model default)
        self._think_level = think_level
        # Output cap per model call (--max-out; OpenAI-compatible only). None =
        # 16384 default, 0 = omit the cap (server default applies).
        self._max_out = max_out

        self.client = None  # Deprecated: use _backend instead
        self.model = model
        self.ctx_size = ctx_size
        # Tools mode (NATIVE-TOOLS-SWITCH-ARCH, session 2): --tools-mode tri-state.
        #   "native" — single-channel: all actions via tool calls, text-block
        #              docs stripped from the prompt.
        #   "hybrid" (default) — native tools solicited; text blocks (FILE/WRITE/
        #              EDIT) preferred for file content (transparency: diffs,
        #              review, rollback, caching); file tools included as backup.
        #   "text"    — no tools param, full text-protocol prompt (legacy mode).
        # The merge catch for unsolicited native calls (beam/mistral-class
        # reflex) stays active in ALL modes. Run-specific: CLI flag only,
        # no config fallback (owner decision — session 2).
        self.tools_mode = tools_mode
        self._native_channel = "tools" if tools_mode == "native" else tools_mode
        api_type_native = api_type == "openai"  # native tools assumed on OpenAI-compatible backends
        # Probe verdict (Ollama only): True = /api/tags says 'tools'; False =
        # /api/tags reachable but no capability; None = probe failed/skipped.
        self._native_probe = self._model_supports_tools(host, model, api_type_is_openai=api_type_native)
        # None (OpenAI path, no probe) counts as supported — a server that
        # can't honor the tools param simply ignores it. NOTE: do NOT write
        # `(mode != "text") and probe` here — `True and None` is None (falsy),
        # which silently downgraded --tools-mode native (field case 2026-12).
        self._native_solicit = (tools_mode != "text") and (
            self._native_probe is True or (api_type_native and self._native_probe is None))
        self._native_downgrade = (tools_mode in ("native", "hybrid") and not self._native_solicit)
        # Channel-mixing counter (hybrid mode): marker-name steering events.
        # 1st → yellow warning; 3rd → persistent notice suggesting --tools-mode native.
        self._mix_events = 0
        # Accumulated output tokens for the session (reset by /reset, /restore, /llm)
        self._output_tokens_total = 0
        self.stream = stream
        self.agent = agent
        self.tools = tools
        # Tools mode retained for /llm backend swaps (re-evaluated per model).
        self.native_tools = tools_mode != "text"
        # Vision mode (--vision-mode native|tools, VISION-NATIVE.md): in native
        # mode the main model sees embedded images/PDF/audio directly; embed-bin
        # tool + prompt re-ranking; image-analysis demoted to fallback. No
        # capability probing — the user picks the mode explicitly (2026-12-20).
        # Accepts the mode string; a bool is tolerated for programmatic callers
        # (True == "native") so tests/embedding code keep working.
        self.vision_mode = ("native" if vision_mode else "tools") \
            if isinstance(vision_mode, bool) else (vision_mode or "tools")
        self._vision_degraded = False  # Step 4: sticky hard-reject degrade
        self.mcp = mcp
        self.skills = skills
        self.skills_dir = skills_dir
        self.workdir = os.path.abspath(workdir)
        self.autosave = autosave
        self.sessions_dir = sessions_dir or os.path.join(os.path.abspath(self.workdir), ".uhu", ".sessions")

        self.history = []
        self.pending_content = []
        self.pending_embeds = []
        # Native tool_calls from the last model call (Phase 5,
        # NATIVE-TOOL-CALLS-ARCH) — snapshotted in _call_model, consumed by
        # process_actions exactly once per action round.
        self._pending_native_calls = None
        # ApprovalGate is the single source of truth for auto-approval state.
        # Legacy attribute access (self.auto_all, etc.) is delegated via __getattr__/__setattr__.
        from .approval import ApprovalGate
        self._approval = ApprovalGate(self.workdir, quiet=self.quiet)
        self._active_skill = None
        self.show_diff = False

        # Connect MCP servers and register their tools BEFORE create_backend
        # (field bug, 2026-11-08, SANDBOX glm-5.3-flash:cloud --mcp hybrid):
        # _native_tools_schemas() snapshots the registry when the backend is
        # created; MCP tools registered only later were absent from the wire
        # tools array (and the native prompt carries no per-tool prose), so the
        # model correctly reported "No GitHub MCP server is wired into this
        # session". ApprovalGate must exist first — always_runs delegation.
        if self.mcp:
            from .tools.mcp import MCPManager
            # --mcp may be True (all servers) or a server-name list/string
            # (--mcp a,b — only those; unknown names warn and are skipped).
            from .tools.mcp import parse_mcp_filter
            self._mcp_manager = MCPManager(workdir=self.workdir, quiet=self.quiet,
                                            server_filter=parse_mcp_filter(self.mcp))
            mcp_tools = self._mcp_manager.load_and_connect()
            if mcp_tools:
                from .tools import register
                for tool in mcp_tools:
                    register(tool)
                    if getattr(tool, 'auto_approve', False):
                        self.always_runs.add(tool.name)
            agent_print(f"[MCP] {len(mcp_tools)} tool(s) registered from {len(self._mcp_manager.transports)} server(s)")

        # Initialize LLM backend (native Ollama or OpenAI-compatible) — after
        # tools/native_solicit are set AND MCP tools are registered:
        # _native_tools_schemas() reads them.
        from .backends import create_backend
        self._backend = create_backend(
            api_type=api_type,
            host=host,
            model=model,
            ctx_size=ctx_size,
            thinking=thinking,
            api_key=api_key,
            tpm_limit=tpm_limit,
            max_context=max_context,
            extra_body_path=openai_extra_body,
            temperature=temperature,
            top_p=top_p,
            top_k=top_k, min_p=min_p,
            presence_penalty=presence_penalty, repeat_penalty=repeat_penalty,
            think_level=think_level,
            max_out=max_out,
            tools_schemas=self._native_tools_schemas(),
            quiet=quiet
        )
        self.cache_files = cache_files
        # Max feedback-loop rounds per message. None = per-mode defaults
        # (3 interactive via MAX_FEEDBACK_ROUNDS, 7 one-shot in run_once).
        # Set by --max-rounds CLI flag; changeable mid-session via /max-rounds.
        self.max_rounds = max_rounds
        # Auto-compaction at 95% context pressure (--auto-compact / /auto-compact).
        # "off" (default) = warn only; "on" = run do_compact() automatically.
        self.auto_compact = auto_compact
        self.thinking = thinking
        self.autosave_name = None
        self._pasted_images = []  # tracks clipboard-pasted image paths

        os.makedirs(self.sessions_dir, exist_ok=True)

        # Job manager for background tasks
        from .jobs import JobManager
        from .tools.jobs import set_active_manager
        self._job_manager = JobManager(workdir=self.workdir)
        self._job_manager.load_state()
        set_active_manager(self._job_manager)

        # Load persistent auto-approval settings from project config
        self._load_coder_config()

        # LLM fallback parser config
        from .tools._config import load_config as _load_cfg
        _cfg = _load_cfg(self.workdir)
        _parser_cfg = _cfg.get("llm_parser", {})
        self._llm_parser_enabled = _parser_cfg.get("enabled", False) and not no_llm_parsing
        self._llm_parser_model = _parser_cfg.get("model", "") or model
        self._llm_parser_base_url = _parser_cfg.get("base_url", "") or host
        self._llm_parser_timeout = _parser_cfg.get("timeout", 60)
        self._llm_parser_api_type = _parser_cfg.get("api_type", "ollama")
        self._llm_parser_api_key = _parser_cfg.get("api_key", "ollama")

        # 'd' confirmation option — optional LLM explainer (independent action
        # analysis without project context). Shares the llm_parser section
        # (model/base_url/timeout/api_type/api_key) but is enabled separately
        # via "explain": true, so verifying parses and explaining actions
        # can be toggled independently.
        if _parser_cfg.get("explain", False):
            self._approval._explain_cfg = {
                "enabled": True,
                "model": self._llm_parser_model,
                "base_url": self._llm_parser_base_url,
                "timeout": self._llm_parser_timeout,
                "api_type": self._llm_parser_api_type,
                "api_key": self._llm_parser_api_key,
            }

        # 'warn' sound threshold — extra warning at 'done' when the context
        # exceeds this many tokens (chars/4 estimate, same as context checks).
        # Absolute check, unlike the %-based _check_context_pressure: on huge
        # context windows (e.g. 1M tokens) the %-warnings never fire, while
        # token spend may already be very large. Configurable via the
        # "sound" section of .ollama_agent.json.
        self._sound_warn_context_tokens = _cfg.get("sound", {}).get("context_warn_tokens", 131072)  # 128K

        if self.autosave:
            project_name = os.path.basename(self.workdir) or "session"
            self.autosave_name = f"{project_name}_{datetime.now().strftime('%Y%m%d_%H%M')}"

        # Load custom skills from multiple directories BEFORE building system prompt.
        # Precedence (first match wins on name collision — see dev-docs/UHU-HOME-ARCH.md):
        #   1. workdir skills_dir (default ./.skills) — project-specific
        #   2. ~/.uhu/skills — user-global
        #   3. extra_skills_dirs from config — external skill repos
        if self.skills:
            from .skills import load_skills_from_dir
            from .home import uhu_home
            skill_sources = []
            sd = os.path.join(self.workdir, self.skills_dir) if not os.path.isabs(self.skills_dir) else self.skills_dir
            skill_sources.append((sd, self.skills_dir))
            skill_sources.append((os.path.join(uhu_home(), "skills"), "~/.uhu/skills"))
            for extra in (_cfg.get("extra_skills_dirs") or []):
                skill_sources.append((os.path.expanduser(extra), extra))

            total_loaded = 0
            all_errors = []
            for skills_dir_abs, label in skill_sources:
                if not os.path.isdir(skills_dir_abs):
                    continue
                loaded, errors = load_skills_from_dir(skills_dir_abs, workdir=self.workdir, skip_duplicates=True)
                total_loaded += loaded
                all_errors.extend(errors)
                if loaded and not self.quiet:
                    agent_print(f"[Loaded {loaded} custom skill(s) from {label}]")
            if all_errors and not self.quiet:
                for err in all_errors:
                    agent_print(f"[Skill load warning: {err}]")
                agent_print()

        # Resolve the active backend kind for the vision capability matrix
        # (VISION-NATIVE.md Step 1): openai vs ollama. Recomputed on /llm swaps
        # in _rebuild_backend.
        self._backend_kind = "openai" if api_type == "openai" else "ollama"

        # Build system prompt via centralized builder
        from .system_prompt import build_system_prompt, get_memory_warnings
        system_prompt = build_system_prompt(
            self.workdir, agent=self.agent, tools=self.tools, skills=self.skills,
            native_tools=self._native_solicit, native_channel=self._native_channel,
            vision_native=self.vision_native
        )
        if system_prompt:
            self.history.append({"role": "system", "content": system_prompt})
        # Pre-flight native-tools probe (OpenAI backends, field case 2026-12-18,
        # fifth report): detect servers that reject the tools param BEFORE the
        # first user message. Without it, the first response is generated blind
        # — the hybrid prompt stripped the text TOOL: docs, the native schemas
        # were rejected mid-call — and the model correctly reports "the
        # image-analysis tool isn't available in this session", falling back
        # to shell workarounds. The post-call degrade in _call_model remains
        # as the backstop (probe failure, mid-session drops).
        self._probe_native_tools()
        if not self.quiet:
            for w in get_memory_warnings(self.workdir):
                agent_print(f"[⚠ {w}]")
            # Native-mode schema audit: tools with params but no parameters
            # attribute would ship empty schemas — surface the gap at start.
            if getattr(self, '_native_solicit', False):
                from .tools import audit_tools_schemas
                for w in audit_tools_schemas(self.workdir):
                    agent_print(f"[⚠ native tools: {w}]")

        # Auto-create parent directory for log file
        if log_path:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
        self.log_file = open(log_path, "a", encoding="utf-8") if log_path else None
        if self.log_file:
            self.log_file.write(f"\n{'='*60}\n")
            self.log_file.write(
                f"Session: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | "
                f"model: {self.model} | ctx: {self.ctx_size} | agent: {self.agent}\n"
            )
            self.log_file.write(f"{'='*60}\n\n")
            self.log_file.flush()
        logger.info("Session started | model=%s | ctx=%d | agent=%s | stream=%s | tools=%s | skills=%s | thinking=%s",
                    self.model, self.ctx_size, self.agent, self.stream, self.tools, self.skills, self.thinking)

    def _log(self, role, content):
        if self.log_file:
            # Strip lone surrogates that can't be encoded as UTF-8
            safe = content.encode('utf-8', 'surrogatepass').decode('utf-8', 'replace') if content else content
            self.log_file.write(f"[{datetime.now().strftime('%H:%M:%S')}] {role.upper()}:\n{safe}\n\n")
            self.log_file.flush()
        if role == "system":
            logger.debug("[%s] %s", role, content[:200])
        elif role in ("user", "assistant"):
            logger.debug("[%s] %s", role, content[:200])

    def _check_version(self):
        """Check GitHub for a newer version. Always prints a status line.

        - Update available: warning with both versions
        - Up to date: current version confirmed against latest
        - Missing pieces: 'n/a' for any unknown version
        """
        current = get_local_version()
        # Sentinel "0" lets the fetch proceed even when local version is unknown
        latest, is_newer = check_for_update(current if current else "0")
        current_disp = f"v{current}" if current else "n/a"
        latest_disp = f"v{latest}" if latest else "n/a"
        if current and latest and is_newer:
            agent_print(f"[⚠ Update available: {current_disp} → {latest_disp}. Run 'git pull' to update.]")
        elif current and latest:
            agent_print(f"[Version check: up to date ({current_disp}, latest {latest_disp})]")
        else:
            reason = get_last_check_error() if not latest else None
            suffix = f" — {reason}" if reason else ""
            agent_print(f"[Version check: local {current_disp} | latest {latest_disp}{suffix}]")

    # Maximum response length in characters before truncating.
    # Prevents runaway repetitive output from consuming all context.
    # The model rarely needs more than ~30k chars; beyond that it's usually
    # stuck in a repetitive loop.
    # ── Model interaction ──────────────────────────────────────────────

    # Native tool_call rendering limit (Phase 4 display spec — "truncated per
    # observation limits"): args JSON shown in console/history is capped.
    NATIVE_CALL_ARGS_DISPLAY_CHARS = 2000
    # Console shows a compact preview; the full (2000-capped) faithful text
    # still goes into history/log. Reason: pretty-printed args are 60-80
    # wrapped terminal rows per call — across a long session this cycled
    # macOS Terminal's fixed scrollback buffer (default 10k lines) and
    # pushed the conversation out of view. Audit completeness lives in
    # history/log; the console only needs enough to judge the action.
    NATIVE_CALL_CONSOLE_PREVIEW_CHARS = 600
    # Per-line value elision for the console preview. json.dumps(indent=2)
    # puts giant values (write_file content) on ONE line — a raw
    # line-boundary cut then collapses to a bare "{" (field-found
    # 2026-11-08: 2461-char content line → preview showed "{" only, the
    # path key invisible). Eliding long lines first keeps every param KEY
    # visible under the cap.
    NATIVE_CALL_PREVIEW_VALUE_CHARS = 160
    # Console-only accent for native tool_call listings — bold bright green,
    # brighter than the AI-output green, so the structured channel stands out.
    # History/log text stays uncolored (faithful record).
    NATIVE_COLOR = "\033[1;92m"

    def _compact_preview(self, args_json):
        """Elide over-long value lines so the preview shows all param keys.

        Console-only compaction — the faithful (2000-capped) args_json still
        goes to history/log untouched. Lines longer than
        NATIVE_CALL_PREVIEW_VALUE_CHARS are cut with a per-line "+N" marker,
        which keeps the subsequent line-boundary cap from ever collapsing to
        a useless fragment when one value dwarfs the rest.
        """
        cap = self.NATIVE_CALL_PREVIEW_VALUE_CHARS
        out_lines = []
        for line in args_json.splitlines():
            if len(line) > cap:
                out_lines.append(line[:cap] + f"…[+{len(line) - cap} chars]")
            else:
                out_lines.append(line)
        return "\n".join(out_lines)

    def _render_native_calls(self, content, native_calls):
        """Phase 4 — faithful rendering of native tool_calls.

        The model emitted structured message.tool_calls instead of (or in
        addition to) text. Per the transparency rule, console display and the
        assistant message stored in history show exactly what the model sent —
        never rendered text the model never produced. Empty content +
        tool_calls renders only the native listing, so the user sees why the
        assistant message is empty.
        """
        if not native_calls:
            return content
        total = len(native_calls)
        sections = []
        for i, tc in enumerate(native_calls, 1):
            name = tc.get("name") or "?"
            try:
                args_json = json.dumps(tc.get("params") or {}, indent=2,
                                       ensure_ascii=False, default=str)
            except Exception:
                args_json = str(tc.get("params") or {})
            n_chars = len(args_json)
            # Console preview — built from the FULL args (before the history
            # truncation below): per-line value elision keeps every param KEY
            # visible, then a line-boundary cap bounds scrollback. Field fix
            # (2026-11-08): the 2000-char history cut is mid-line — building
            # the preview from the truncated text dropped later keys entirely
            # (path invisible after a giant content value).
            preview = self._compact_preview(args_json)
            if len(preview) > self.NATIVE_CALL_CONSOLE_PREVIEW_CHARS:
                cut = preview.rfind("\n", 0, self.NATIVE_CALL_CONSOLE_PREVIEW_CHARS)
                preview = preview[:cut if cut > 0 else self.NATIVE_CALL_CONSOLE_PREVIEW_CHARS]
                preview += f"\n[... {n_chars} chars total — full args in history (FILE log / assistant message)]"
            elif preview != args_json:
                preview += "\n[... long values elided for preview — full args in history (FILE log / assistant message)]"
            # History/log — faithful 2000-capped record (render-recovery source)
            if n_chars > self.NATIVE_CALL_ARGS_DISPLAY_CHARS:
                args_json = (args_json[:self.NATIVE_CALL_ARGS_DISPLAY_CHARS]
                             + f"\n[... {n_chars} chars total, truncated for display]")
            sections.append(f"[native tool_call {i}/{total}: {name}]\n{args_json}")
            # Native-call render: the MODEL's emission, not agent voice —
            # print directly in NATIVE_COLOR, no [AGENT] prefix.
            print(self.NATIVE_COLOR + f"[native tool_call {i}/{total}: {name}]" + ANSI_RESET)
            print(self.NATIVE_COLOR + preview + ANSI_RESET + "\n")
        native_text = "\n\n".join(sections)
        return (content + "\n\n" + native_text) if content else native_text

    def _take_asst_entry(self):
        """Return (and detach) the as-is assistant entry for the last model
        call — see AS-IS-HISTORY-ARCH. Detaching guarantees one entry per
        model call; defensive fallback returns a plain empty-text entry when
        no entry was captured (every append site directly follows a model
        call, so this should not occur in practice)."""
        entry = getattr(self, '_last_asst_entry', None)
        self._last_asst_entry = None
        if entry is not None:
            return entry
        return {"role": "assistant", "content": ""}

    def _native_tools_schemas(self):
        """Tools array for native solicitation, or None in text mode.

        Only when tools mode is on AND solicitation is active. Channel policy
        ("tools"/"hybrid") tunes the exclusion set — see NATIVE-TOOLS-SWITCH-ARCH.
        """
        if not (self.tools and getattr(self, '_native_solicit', False)):
            return None
        from .tools import tools_schemas
        schemas = tools_schemas(workdir=self.workdir,
                                channel=getattr(self, '_native_channel', 'tools'),
                                vision_native=self.vision_native)
        # NATIVE-SKILL-CALLS: enabled skills ship as native tool schemas too —
        # the model's strongest steering signal is the tools array; without a
        # schema, explicit skill requests resolve to lookalike tools (field
        # 2026-12-30: llm_query instead of the architect skill).
        if self.skills:
            from .skills import skills_schemas
            for s in skills_schemas():
                names = {x.get("function", {}).get("name") for x in schemas}
                sname = s.get("function", {}).get("name")
                if sname and sname in names:
                    continue  # collision: a tool already owns this name — tool wins
                schemas.append(s)
            if not schemas:
                schemas = skills_schemas()
        return schemas or None

    @staticmethod
    def _model_supports_tools(host, model, api_type_is_openai=False):
        """Check the model's 'tools' capability via /api/tags (cached per host).

        Ollama backends: probe /api/tags capabilities — native solicitation is
        only worthwhile for tool-capable models. Probe failure degrades to
        False (text mode) — never block session start.

        OpenAI-compatible backends (api_type_is_openai): /api/tags is an
        Ollama-only endpoint; llama.cpp/vLLM/LM Studio servers can't answer it.
        Assume native tools ARE supported so --tools-mode native/hybrid works
        as requested — a non-tool-calling server simply ignores the `tools`
        param. Probe skipped entirely (no wasted 10s timeout per host).

        Return value: bool supported OR None (probe skipped — OpenAI path).
        """
        if api_type_is_openai:
            return None  # no probe; solicitation decided by caller
        cache = ChatSession._tools_cap_cache
        key = (host, model)
        if key in cache:
            return cache[key]
        try:
            import json as _json
            import urllib.request as _ur
            with _ur.urlopen(host.rstrip("/") + "/api/tags", timeout=10) as resp:
                data = _json.loads(resp.read().decode("utf-8"))
            caps = []
            for m in data.get("models", []):
                if m.get("name") == model or m.get("model") == model:
                    caps = m.get("capabilities") or []
                    break
            supported = "tools" in caps
        except Exception:
            supported = False
        cache[key] = supported
        return supported

    _tools_cap_cache = {}

    def _call_model(self):
        """Call the model. Delegates to backend."""
        result = self._backend.call(self.history, stream=self.stream)
        content, eval_count = result[0], result[1]
        # Sticky tools-drop degrade (field case 2026-12-18, gpt-6.3-astra): the
        # server rejected the tools param in /v1/chat/completions — the backend
        # fell back to the text protocol for the rest of the session. But the
        # hybrid/native system prompt STRIPPED the text TOOL: protocol docs
        # (they were replaced by native schemas the server just refused), so
        # without a rebuild the model literally doesn't know how to call tools
        # ("I don't see tools"). Degrade fully: flip solicitation off, rebuild
        # the system prompt in text mode, and re-inject it. One-time; a fresh
        # backend via /llm resets the drop and the notice.
        if getattr(self._backend, '_tools_dropped', False) and not getattr(self, '_tools_drop_notified', False):
            self._apply_tools_drop_degrade()
        # Phase 5 — snapshot native tool_calls for the process_actions merge.
        # Consumed exactly once per action round; /reset, /restore and /llm
        # swaps never leak stale calls into a later merge.
        native = getattr(self._backend, 'last_tool_calls', None) or []
        # NATIVE-TOOLS-SWITCH-ARCH: snapshot unconditionally — the merge catch
        # is always active. --tools-mode text gates SOLICITATION only.
        # (The former deprecated --no-native-tools alias was removed 2026-11-08.)
        self._pending_native_calls = list(native)
        # Loss-detector signal (prose false-positive fix): True only when uhu
        # itself rendered native sections into this response — never set by
        # model/user prose quoting the render format.
        self._native_rendered_last_call = bool(native)
        # As-is history (AS-IS-HISTORY-ARCH): the model-facing record stores
        # this turn exactly as the model emitted it — text content PRE-render
        # plus native tool_calls as structured data. uhu's render text never
        # enters history; it is display/processing-only. This removes the
        # copyable pattern that taught degraded models to imitate the display
        # format instead of emitting actions.
        self._last_asst_entry = {"role": "assistant", "content": content}
        if native:
            self._last_asst_entry["native_tool_calls"] = [dict(tc) for tc in native]
        if native:
            content = self._render_native_calls(content, native)
        else:
            # Field-found transparency gap (beam:cloud): output tokens consumed
            # with nothing rendered anywhere — likely hidden reasoning or a
            # server-dropped tool call. Never let token spend be invisible.
            # NOTE: the value returned by _call_model is prompt_eval_count
            # (exact ctx total), NOT output tokens — gating on it would fire
            # on every empty reply. Gate on last_output_tokens instead.
            out_n = getattr(self._backend, 'last_output_tokens', None) or 0
            if (not content and out_n >= 10
                    and not getattr(self._backend, 'last_thinking_chars', 0)
                    and getattr(self._backend, 'last_reasoning_tokens', None) is None):
                agent_print(
                    f"[note: model generated {out_n} output tokens with no visible "
                    f"output — likely hidden reasoning or a dropped tool call. "
                    f"Try /think off to isolate the channel.]\n")
        # Accumulate session output-token total (reset by /reset, /restore, /llm)
        out_tokens = getattr(self._backend, 'last_output_tokens', None)
        if out_tokens:
            self._output_tokens_total = getattr(self, '_output_tokens_total', 0) + out_tokens
        return content, eval_count

    def _degrade_system_prompt_to_text(self, reinject=True):
        """Rebuild the system prompt in text-protocol mode after a tools drop.

        The hybrid/native prompt strips the text TOOL: protocol docs (native
        schemas were supposed to carry them). With solicitation dead, the
        model has no way to learn the text protocol — rebuild history[0] in
        text mode (native_tools=False). Mid-conversation (reinject=True) the
        rebuilt prompt is also re-injected as a fresh system message + ack so
        the model immediately knows the TOOL: format (do_sober pattern); at
        session start (reinject=False, pre-flight probe) history[0] alone is
        enough — no conversation exists to refocus.
        """
        from .system_prompt import build_system_prompt
        new_prompt = build_system_prompt(
            self.workdir, agent=self.agent, tools=self.tools, skills=self.skills,
            native_tools=False, native_channel="text"
        )
        if not new_prompt:
            return
        if self.history and self.history[0].get("role") == "system":
            self.history[0]["content"] = new_prompt
        else:
            self.history.insert(0, {"role": "system", "content": new_prompt})
        if reinject:
            self.history.append({"role": "system", "content": new_prompt})
            self.history.append({"role": "assistant",
                                 "content": "Understood. I will use TOOL: text blocks for all tool calls from now on."})

    def _apply_tools_drop_degrade(self, reinject=True):
        """Full text-protocol degrade after the server rejected the tools param.

        Flips solicitation off, marks the downgrade, rebuilds the system
        prompt in text mode, and prints the one-time notice. Idempotence is
        the caller's job (check _tools_drop_notified first).
        """
        self._tools_drop_notified = True
        self._native_solicit = False
        self._native_downgrade = True
        self._degrade_system_prompt_to_text(reinject=reinject)
        agent_print("[⚠ native tools rejected by server — switched to text protocol "
                    "(FILE/WRITE/EDIT/RUN + TOOL: blocks) for this session]")

    def _probe_native_tools(self):
        """Pre-flight probe: does the server accept the tools param?

        OpenAI-compatible backends solicit native tools optimistically (no
        /api/tags capability probe exists there) — but some models reject
        function tools outright in /v1/chat/completions (field case:
        gpt-6.3-astra). Detect it with one minimal completion BEFORE the
        first user message, so the text-protocol degrade lands in time
        instead of after a blind first response. Costs one tiny request per
        session start; on any probe failure the post-call backstop in
        _call_model remains.
        """
        if getattr(self, "_api_type", None) != "openai":
            return
        if not (getattr(self, "tools", False) and getattr(self, "_native_solicit", False)):
            return
        backend = getattr(self, "_backend", None)
        if backend is None or not getattr(backend, "_tools_schemas", None):
            return
        if not hasattr(backend, "_call_create"):
            return
        # Local models can take a while to load — announce the probe so the
        # startup doesn't look hung (field case 2026-12-19: local llama.cpp
        # server, user saw a frozen console before the first prompt).
        if not self.quiet:
            agent_print("[Probing native tools support — one tiny model call, please wait...]")
        try:
            backend._call_create(
                [{"role": "user", "content": "Reply with exactly: OK"}], stream=False)
        except Exception:
            if not self.quiet:
                agent_print("[Probe failed — post-call backstop remains active]")
            return  # probe failed — post-call backstop remains
        if not self.quiet:
            agent_print("[Probe complete]")
        if getattr(backend, "_tools_dropped", False) and not getattr(self, "_tools_drop_notified", False):
            self._apply_tools_drop_degrade(reinject=False)

    def _rebuild_backend(self, api_type=None, model=None, ctx_size=None,
                         host=None, api_key=None, extra_body_path=None,
                         think_level=None):
        """Swap the LLM backend at runtime. History and running jobs are untouched."""
        from .backends import create_backend
        api_type = api_type or self._api_type
        model = model or self.model
        ctx_size = ctx_size if ctx_size is not None else self.ctx_size
        host = host or self._host
        api_key = api_key or self._api_key
        think_level = think_level if think_level is not None else self._think_level
        # extra_body_path is used as-is: None = no extra body, path = load file

        # Reset session output-token total — fresh backend, fresh stats
        self._output_tokens_total = 0
        # Native tool_calls are per-call state — old backend's calls must not
        # leak into the new backend's first-round merge
        self._pending_native_calls = None
        # New model, new behavior — clear cross-message loop counts too.
        self._cross_sig_rounds = {}
        # Tools-drop degrade state is per-backend: a fresh backend re-solicits
        # (the new model may accept function tools), so reset the notice and
        # the degraded prompt. The next _call_model re-evaluates the drop.
        self._tools_drop_notified = False
        # Re-evaluate native solicitation for the NEW model (capability may
        # differ), then pass the schemas to the fresh backend.
        # OpenAI-compatible backends: /api/tags is Ollama-only — no probe,
        # solicit when the mode asked for it (server just ignores `tools`).
        api_type_native = self._api_type == "openai"
        self._native_probe = self._model_supports_tools(host, model, api_type_native)
        self._native_solicit = (getattr(self, 'tools_mode', 'hybrid') != "text") and (
            self._native_probe is True or (api_type_native and self._native_probe is None))
        self._native_downgrade = (getattr(self, 'tools_mode', 'hybrid') in ("native", "hybrid")
                                  and not self._native_solicit)
        # Backend kind drives the embed-bin capability matrix (VISION-NATIVE.md);
        # a swap between api types changes what embed-bin can do natively.
        self._backend_kind = "openai" if api_type == "openai" else "ollama"
        # Vision hard-reject degrade is per-backend (Step 4) — same rule as
        # _tools_drop_notified: a fresh backend re-solicits.
        self._vision_degraded = False

        self._backend = create_backend(
            api_type=api_type, host=host, model=model, ctx_size=ctx_size,
            thinking=self._thinking, api_key=api_key,
            tpm_limit=self._tpm_limit, max_context=self._max_context,
            extra_body_path=extra_body_path,
            temperature=self._temperature,
            top_p=self._top_p,
            top_k=getattr(self, "_top_k", None),
            min_p=getattr(self, "_min_p", None),
            presence_penalty=getattr(self, "_presence_penalty", None),
            repeat_penalty=getattr(self, "_repeat_penalty", None),
            think_level=think_level,
            max_out=getattr(self, "_max_out", None),
            tools_schemas=self._native_tools_schemas(),
            quiet=self.quiet
        )
        self.model = model
        self.ctx_size = ctx_size
        self._api_type = api_type
        self._host = host
        self._think_level = think_level
        self._api_key = api_key
        self._extra_body_path = extra_body_path or None
        self._log("system", f"[Backend switched: api={api_type} model={model} ctx={ctx_size} host={host} extra_body={extra_body_path or 'off'}]")
        self._log("system", f"[/llm model: {self.model} | ctx: {self.ctx_size}]")
        # Fresh backend — re-probe: the new model may accept or reject the
        # tools param (degrade state was reset above).
        self._probe_native_tools()

    def _vision_fallback_reanalyze(self, failed_msg):
        """Vision-native hard-reject fallback (Vision-NATIVE.md Step 4): route
        the rejected message's binaries through image-analysis (images) / a
        note (audio/pdf unsupported on this backend) and append the results
        as a user message, so the user's turn is not lost."""
        results = []
        for path in (failed_msg.get("bin_paths") or []):
            if not path or not os.path.isfile(path):
                results.append(f"[image-analysis fallback: file no longer exists: {path}]")
                continue
            ext = os.path.splitext(path)[1].lower()
            if ext not in BIN_IMAGE_EXTENSIONS:
                results.append(f"[image-analysis fallback: not an image ({ext}) — "
                               f"no fallback available for this kind on this backend]")
                continue
            try:
                from .tools import get as get_tool
                tool = get_tool("image-analysis")
                if tool is None:
                    results.append("[image-analysis fallback: tool not registered]")
                    continue
                out = tool.execute({"path": path}, workdir=self.workdir)
                results.append(f"[image-analysis fallback: {os.path.basename(path)}]\n{out}")
            except Exception as ex:
                results.append(f"[image-analysis fallback failed for {path}: {ex}]")
        if not results:
            # No bin_paths (e.g. legacy /embed-bin message): synthesize from mimes
            mimes = failed_msg.get("image_mimes") or []
            results.append(f"[image-analysis fallback: {len(mimes)} embedded image(s) could not "
                           f"be re-analyzed — no disk path recorded. Re-request with a path.]")
        text = "\n\n".join(results)
        self.history.append({"role": "user", "content": text})
        self._log("system", "[/vision-mode fallback observation appended]")

    @property
    def vision_native(self):
        """True when the active vision mode is native multimodal input."""
        return getattr(self, "vision_mode", "tools") == "native"

    def _on_image_paste(self, path):
        """Alt+V clipboard image in native multimodal mode (Step 7).

        Queue the saved screenshot as a real embed — the same pending_embeds
        entry /embed-bin builds — so the vision-capable main model sees the
        pixels directly instead of a text-only path reference. Returns True
        when it took the paste; False (non-native mode, unreadable file) keeps
        the legacy `[Pasted image: <path>]` reference behavior.
        """
        if not self.vision_native:
            return False
        from .tools.embed_utils import read_for_embed
        b64, size, mime, err = read_for_embed(path, self.workdir)
        if err or not b64 or mime not in IMAGE_MIME_TYPES:
            return False
        self.pending_embeds.append({"filename": os.path.basename(path), "mime": mime,
                                    "size": size, "base64": b64, "path": path})
        agent_print(f"[Pasted image embedded: {os.path.basename(path)} ({mime}) — type your "
                    f"question or press Enter to send as-is]\n")
        return True

    def _drain_embeds(self):
        """Drain pending_embeds → (images, mimes); factored for the Step 3
        synthetic embed message (VISION-NATIVE.md)."""
        images = [e["base64"] for e in self.pending_embeds]
        image_mimes = [e.get("mime", "image/jpeg") for e in self.pending_embeds]
        embed_count = len(self.pending_embeds)
        self.pending_embeds.clear()
        return images, image_mimes, embed_count

    def _drain_tool_embeds(self):
        """Drain tool-requested embeds into a synthetic user message.

        Called after a feedback-round's tool-result observation is appended
        and before the next model call: a tool result cannot carry an image
        (tool role is text-only on the OpenAI wire), so embed-bin returns a
        text ack and the harness appends the pixels separately. One message
        per round even when several embeds were requested. Marked _synthetic
        (hidden from transcript display, skipped by /compact summarization).
        """
        if not getattr(self, "pending_embeds", None):
            return None
        drained = list(getattr(self, "pending_embeds", []))
        self.pending_embeds.clear()
        names = ", ".join(e["filename"] for e in drained)
        embed_count = len(drained)
        size_bits = []
        for e in drained:
            size = e.get("size", 0)
            if size < 1024:
                size_bits.append(f"{size} B")
            elif size < 1024 * 1024:
                size_bits.append(f"{size / 1024:.1f} KB")
            else:
                size_bits.append(f"{size / (1024 * 1024):.1f} MB")
        pronoun = "it" if embed_count == 1 else "them"
        # Split by kind (Step 6): images stay in the images/image_mimes shape;
        # PDF/audio go to msg["binaries"] — the OpenAI wire boundary converts
        # them to `file`/`input_audio` parts; native Ollama strips the key.
        img_entries = [e for e in drained if e.get("kind") != "pdf" and e.get("kind") != "audio"]
        bin_entries = [e for e in drained if e.get("kind") in ("pdf", "audio")]
        binaries = [{"kind": e["kind"], "mime": e.get("mime", ""),
                     "data": e.get("base64", ""), "format": e.get("format", "wav"),
                     "filename": e.get("filename", "")}
                    for e in bin_entries]
        msg = {
            "role": "user",
            "content": (f"[{embed_count} embedded file{'s' if embed_count > 1 else ''}: "
                        f"{names} ({', '.join(size_bits)} — you can see {pronoun} directly]"),
            "_synthetic": True,
            # Step 4 fallback: original disk paths; parallel to drained entries.
            "bin_paths": [e.get("path", "") for e in drained],
        }
        if img_entries:
            # Aligned lists from the IMAGE entries only (mixed image+PDF
            # embeds must not shift the MIME parallel list — field-proofed
            # indexing like _build_message).
            msg["images"] = [e["base64"] for e in img_entries]
            msg["image_mimes"] = [e.get("mime", "image/jpeg") for e in img_entries]
        if binaries:
            msg["binaries"] = binaries
        return msg

    def _build_message(self, user_input):
        parts = self.pending_content[:]
        self.pending_content.clear()
        images = [e["base64"] for e in self.pending_embeds]
        image_mimes = [e.get("mime", "image/jpeg") for e in self.pending_embeds]
        embed_count = len(self.pending_embeds)
        self.pending_embeds.clear()
        if user_input:
            parts.append(user_input)
        if embed_count and not user_input.strip():
            parts.append("Describe this image.")
        if embed_count:
            parts.append(f"[{embed_count} image{'s' if embed_count > 1 else ''} attached — you can see and analyze it directly, no need to use image-analysis tool]")
        text = "\n\n".join(parts)
        if not images:
            return text, None, None
        return text, images, image_mimes

    # ── /revert-bin — manual binary eviction (REVERT-BIN.md) ────────────

    _BIN_MSG_KEYS = ("images", "image_mimes", "binaries", "bin_paths")

    @classmethod
    def _msg_carries_bins(cls, msg):
        """True when the history message carries embedded binary fields."""
        return isinstance(msg, dict) and any(msg.get(k) for k in cls._BIN_MSG_KEYS)

    def _strip_binaries_from_message(self, msg):
        """Remove binary fields from one history message, append a tombstone.

        Keeps the message's text; removes images/image_mimes/binaries/bin_paths
        and appends one tombstone line per removed binary so the model's
        dangling reference to the tool ack is corrected, not deleted. Returns
        a human summary line, or None when the message carried no binaries.
        """
        if not self._msg_carries_bins(msg):
            return None
        names, mimes, paths = [], [], []
        # Reconstruct per-binary descriptors for the tombstone: images via
        # aligned image_mimes, PDF/audio via the binaries list, disk paths
        # via bin_paths (parallel to the drained entries).
        img_mimes = msg.get("image_mimes") or []
        for i, b64 in enumerate(msg.get("images") or []):
            names.append(f"image #{i + 1}")
            mimes.append(img_mimes[i] if i < len(img_mimes) else "image/jpeg")
            paths.append(None)
        for b in msg.get("binaries") or []:
            names.append(b.get("filename") or b.get("kind", "binary"))
            mimes.append(b.get("mime", ""))
            paths.append(None)
        disk_paths = msg.get("bin_paths") or []
        # bin_paths is parallel to ALL drained entries (images first, then
        # pdf/audio — _drain_tool_embeds order); align by index.
        for i, p in enumerate(disk_paths):
            if i < len(paths):
                paths[i] = p
        tombstones = []
        for name, mime, path in zip(names, mimes, paths):
            line = f"[binaries removed by /revert-bin: {name} ({mime})"
            if path:
                line += f" — use image-analysis with this path if still needed: {path}"
            line += "]"
            tombstones.append(line)
        for k in self._BIN_MSG_KEYS:
            msg.pop(k, None)
        if tombstones:
            msg["content"] = (msg.get("content") or "").rstrip() + "\n" + "\n".join(tombstones)
        return "\n".join(tombstones)

    def revert_bin(self, all=False):
        """Strip embedded binaries from history — the manual poison cure.

        Local history surgery only (no LLM calls — must work when the
        session is bricked by a 400 hard reject). Default: the LAST
        embed-bearing message; all=True: every embed-bearing message.
        Also clears pending_embeds (unsent embeds re-brick the next send).
        Does NOT touch _vision_degraded (backend capability state, not
        history state — /vision-mode native re-assert clears it).
        """
        summaries = []
        if all:
            for msg in self.history:
                s = self._strip_binaries_from_message(msg)
                if s:
                    summaries.append(s)
        else:
            for msg in reversed(self.history):
                s = self._strip_binaries_from_message(msg)
                if s:
                    summaries.append(s)
                    break
        cleared_pending = 0
        if getattr(self, "pending_embeds", None):
            cleared_pending = len(self.pending_embeds)
            self.pending_embeds.clear()
        if not summaries and not cleared_pending:
            agent_print("[/revert-bin: no embedded binaries in history — nothing to remove]\n")
            self._log("system", "[/revert-bin: no-op]")
            return
        if summaries:
            agent_print("[/revert-bin: removed embedded binaries from "
                        f"{len(summaries)} message{'s' if len(summaries) > 1 else ''}]\n"
                        + "\n".join(summaries) + "\n")
        if cleared_pending:
            agent_print(f"[/revert-bin: cleared {cleared_pending} pending (unsent) embed{'s' if cleared_pending > 1 else ''}]\n")
        self._log("system", f"[/revert-bin: {len(summaries)} message(s) stripped, {cleared_pending} pending embed(s) cleared]")

    # Phrases that suggest the model intends to act but didn't produce action blocks
    _INTENT_PHRASES = (
        "i'll ", "i will ", "i should ", "first, i", "first i",
        "i need to", "i want to", "let's ", "i can ", "going to ",
        "i'm going to", "i would ", "next, i", "now i'll", "now i will",
        "step 1", "step one", "first step",
        # Action-oriented "let me ..." — intent to act. Conversational ones
        # ("let me know/think/see") are excluded via _CONVERSATIONAL_LET_ME.
        "let me check", "let me look", "let me read", "let me run",
        "let me test", "let me verify", "let me fix", "let me write",
        "let me create", "let me update", "let me search", "let me find",
        "let me inspect", "let me analyze", "let me build", "let me implement",
        "let me install", "let me execute", "let me try", "let me debug",
        "let me review", "let me fetch", "let me generate", "let me compile",
        "let me open", "let me download", "let me add", "let me remove",
        "let me compare", "let me examine",
    )

    # "let me" phrases that are conversational, not intent to act
    _CONVERSATIONAL_LET_ME = (
        "let me know", "let me think", "let me see", "let me know if",
        "let me know if you", "let me know when",
    )

    # Phrases indicating task completion — suppress nudge
    _COMPLETION_PHRASES = (
        "complete", "completed", "done", "all set", "all done", "ready to test",
        "ready", "nothing else", "nothing more", "that's it", "you're all set",
        "you're all good", "fully implemented", "built and ready", "no more actions",
        "is implemented", "are implemented", "has been implemented",
        "let me know if you need", "feel free to", "as always",
    )

    def _nudge_if_stuck(self, response_text, had_actions):
        """If the model's response suggests intent to act but produced no actions,
        return a nudge message. Otherwise return None."""
        if had_actions:
            return None
        lower = response_text.lower().strip()
        # Check if the response is short and contains intent phrases
        if len(response_text) < 500:
            # Suppress nudge if completion language is present
            for phrase in self._COMPLETION_PHRASES:
                if phrase in lower:
                    return None
            # Check for "let me" — only nudge if it's intent, not conversational
            has_let_me = "let me " in lower
            if has_let_me:
                # If all "let me" occurrences are conversational, skip
                is_conversational = any(phrase in lower for phrase in self._CONVERSATIONAL_LET_ME)
                if is_conversational:
                    # Only skip if there are no other intent phrases
                    has_other_intent = any(phrase in lower for phrase in self._INTENT_PHRASES)
                    if not has_other_intent:
                        return None
            for phrase in self._INTENT_PHRASES:
                if phrase in lower:
                    return (
                        "[System: You described what you plan to do but didn't produce any "
                        "action blocks. If there's more work to do, use **WRITE:**, **EDIT:**, "
                        "**FILE:**, **RUN:**, or **TOOL:** blocks to perform it. "
                        "If the task is complete, just confirm — no action blocks needed.]"
                    )
        return None

    def _workdir_fingerprint(self):
        """Cheap workdir change detector for cross-send loop-radar decay.

        Samples mtime+size of top-level entries only (shallow, bounded —
        dot-dirs like .uhu/.cache excluded to avoid caching noise). Any
        difference vs the previous send means "disk changed" and decays
        prior per-signature counts by one (see _send): a re-run after a
        change may be legitimate re-verification. Imperfect by design —
        false "changed" slightly undercounts, which errs safe.
        """
        import os
        fp = []
        try:
            with os.scandir(self.workdir) as it:
                for e in it:
                    if e.name.startswith("."):
                        continue
                    try:
                        st = e.stat(follow_symlinks=False)
                        fp.append((e.name, st.st_mtime_ns, st.st_size))
                    except OSError:
                        continue
        except OSError:
            return None
        return tuple(sorted(fp))

    @staticmethod
    def _classify_run_command(cmd):
        """Classify a RUN command into a category for broader loop detection.

        Returns a category string like 'file_listing', 'file_reading', etc.
        or None if the command doesn't fit any known category.
        """
        base = cmd.split()[0].lower().strip('"').strip("'")
        # Strip common extensions
        for ext in ('.exe', '.cmd', '.bat', '.com'):
            if base.endswith(ext):
                base = base[:-len(ext)]
        for category, commands in RUN_COMMAND_CATEGORIES.items():
            if base in commands:
                return category
        return None

    def _action_signature(self, action):
        """Compute a hashable signature for an action to detect loops.

        Returns a tuple identifying the action type and key content.
        Two actions with the same signature are considered identical for
        loop detection purposes. Returns None for unidentifiable actions.

        For RUN commands, similar commands in the same category (e.g., all
        file-listing commands like 'dir', 'ls', 'Get-ChildItem') are grouped
        together so that running 'dir' then 'dir /b' then 'Get-ChildItem'
        counts as repeating the same category of action.
        """
        atype = action.get("type")
        if atype == "run":
            cmd = action.get("code", "").strip()
            if not cmd:
                return None
            # Normalize whitespace for comparison
            cmd = " ".join(cmd.split())
            # Group similar commands by category for broader loop detection
            category = self._classify_run_command(cmd)
            if category:
                return ("run_category", category)
            return ("run", cmd)
        elif atype in ("write", "edit"):
            path = action.get("path", "").strip()
            if not path:
                return None
            content = action.get("code", "")
            content_hash = hashlib.md5(content.encode()).hexdigest()[:8]
            return (atype, path, content_hash)
        elif atype == "read":
            path = action.get("path", "").strip()
            if not path:
                return None
            return ("read", path)
        elif atype in ("tool", "skill"):
            name = action.get("name", "").strip()
            if not name:
                return None
            # Include a hash of the params so that the same tool called with
            # different arguments (e.g., read_file at different offsets) is
            # NOT treated as a repeated/looping action.
            params = action.get("params", {})
            if name == "job_submit":
                # Hash job_submit by type + params to detect identical job submissions
                job_type = params.get("type", params.get("command", ""))
                return (atype, name, job_type)
            param_str = json.dumps(params, sort_keys=True, ensure_ascii=False)
            param_hash = hashlib.md5(param_str.encode()).hexdigest()[:8]
            return (atype, name, param_hash)
        return None

    def _play_done_sound(self):
        """Play the 'done' sound; add a 'warn' sound if context is large.

        The percentage-based warnings in _check_context_pressure only fire
        relative to --ctx; this check is absolute (default 128K tokens,
        configurable via sound.context_warn_tokens in .ollama_agent.json)
        so oversized contexts are flagged even on huge-context models.
        """
        sound.play("done")
        threshold = self._sound_warn_context_tokens
        if not threshold or threshold <= 0:
            return
        try:
            # Prefer the exact prompt-token count from the last API call
            # (includes system prompt + tool definitions); fall back to the
            # crude chars/4 estimate over history only.
            exact = getattr(self, "_last_exact_tokens", None)
            if exact is not None:
                total_tokens = int(exact)
            else:
                total_tokens = int(sum(len(m["content"]) / 4 for m in self.history))
        except Exception:
            return
        if total_tokens >= threshold:
            agent_print(
                f"[⚠ Context ~{total_tokens:,} tokens — large; consider /compact]\n"
            )
            sound.play("warn")

    def _check_context_pressure(self):
        """Check context usage and take action if needed.

        - At 85%: print a strong warning suggesting /compact
        - At 95%: auto-compact to prevent context overflow — only when
          auto_compact is "on" (--auto-compact / /auto-compact); with the
          default "off" a stronger warning is printed instead

        Returns True if context is OK, False if auto-compaction was performed.
        """
        total_tokens = int(sum(len(m["content"]) / 4 for m in self.history))
        pct = total_tokens / self.ctx_size * 100

        if pct >= 95:
            if getattr(self, "auto_compact", "off") == "on":
                logger.warning("Context at %d%% — auto-compacting", int(pct))
                agent_print(f"\n[\u26a0 Context at {pct:.0f}% — auto-compacting to prevent overflow]\n")
                self.do_compact()
                return False
            logger.warning("Context at %d%% — auto-compact is off", int(pct))
            agent_print(f"\n[\u26a0 Context at {pct:.0f}% — near overflow. Auto-compact is off: run /compact, or enable with /auto-compact on]\n")
        elif pct >= 85:
            logger.warning("Context at %d%% — consider /compact", int(pct))
            agent_print(f"\n[\u26a0 Context at {pct:.0f}% — consider /compact to free up space]\n")
        return True

    def _format_job_notifications(self):
        """Drain job notifications and format them as a system message.

        Returns the formatted string, or None if there are no notifications.
        """
        if not hasattr(self, '_job_manager') or not self._job_manager:
            return None
        notifications = self._job_manager.drain_notifications()
        if not notifications:
            return None
        from .constants import JOB_NOTIFICATION_PREFIX
        lines = []
        for n in notifications:
            etype = n.get("event_type", "")
            jid = n.get("job_id", "")
            msg = n.get("message", "")
            if etype == "completed":
                lines.append(
                    f"{JOB_NOTIFICATION_PREFIX} COMPLETED] {jid} — {msg}. "
                    f"Use TOOL job_result to retrieve output."
                )
            elif etype == "failed":
                lines.append(
                    f"{JOB_NOTIFICATION_PREFIX} FAILED] {jid} — {msg}. "
                    f"Use TOOL job_log to see error details."
                )
            elif etype == "cancelled":
                lines.append(
                    f"{JOB_NOTIFICATION_PREFIX} CANCELLED] {jid} — {msg}."
                )
        return "\n".join(lines) if lines else None

    def _feedback_loop(self, max_rounds=3):
        """Iteratively process actions and call the model for feedback.

        Starts from the last assistant message in history. Up to max_rounds
        feedback iterations are made.

        Read-only rounds (FILE: blocks) now continue the loop so the model
        can act on what it read — previously the loop stopped immediately,
        forcing the user to re-prompt while the model went in circles
        reading without ever making changes.

        A consecutive read-only limit (3) prevents infinite read loops.
        When the model has been reading but not acting, a nudge is added
        to encourage it to proceed with edits/writes.

        Loop detection tracks action signatures across rounds. If the same
        action is repeated LOOP_NUDGE_THRESHOLD times, a warning nudge is
        added. If repeated MAX_IDENTICAL_ACTION_REPEATS times, execution is
        skipped and a strong nudge forces the model to try a different
        approach. This prevents the model from running the same failed
        command or reading the same file over and over.

        When a skill is approved by the user, subsequent WRITE/EDIT/RUN
        actions in the same _send() call are auto-approved via
        _skill_auto_approve (the user has already consented to the skill's
        workflow). The flag is set in execute_skill and cleared in _send's
        finally block.
        """
        consecutive_read_only = 0
        max_consecutive_read_only = 3
        # Cross-send + within-send counts: seeded from the session-level
        # radar (reset by a changed user message, decayed by disk change —
        # see _send), then updated locally as before; this copy is written
        # BACK to the session at loop-nudge points so the next identical
        # re-prompt sees the accumulated count.
        action_sig_rounds = dict(getattr(self, "_cross_sig_rounds", {}))
        # Wasted-round escalation (field, 2026-11-08, beam:cloud): mimicry and
        # other no-action responses parse to ZERO actions, so the existing
        # identical-action repeat guard (which keys on action signatures) never
        # fires. Track hashes of no-action responses instead; an identical
        # repeat escalates the injected warning.
        last_wasted_hash = None
        wasted_repeat = 0
        for round_num in range(max_rounds):
            assistant_msg = self.history[-1]["content"]
            round_label = f"Round {round_num + 1}/{max_rounds}"

            # Drain job notifications and inject as system message
            notif_text = self._format_job_notifications()
            if notif_text:
                self.history.append({"role": "system", "content": notif_text})
                self._log("system", notif_text)
                agent_print(notif_text + "\n")

            # Round-top capture (field hardening): the native snapshot belongs
            # to THIS round's message — pop it once so no intermediate handler
            # can lose it, and pass it explicitly into process_actions instead
            # of reading mutable session state there.
            native_for_round = self._pending_native_calls
            self._pending_native_calls = None
            # Pre-parse actions to detect loops before executing them.
            # Native tool_calls (Phase 5) participate in loop detection — the
            # snapshot corresponds to the message being processed.
            pre_actions = parse_actions(assistant_msg)
            if native_for_round:
                pre_actions += self._native_action_dicts(native_for_round)
            current_sigs = set()
            for a in pre_actions:
                sig = self._action_signature(a)
                if sig is not None:
                    current_sigs.add(sig)

            # Check for loops: how many rounds has each signature been seen?
            # Seed counts include the cross-send radar (identical re-prompts);
            # MAX_IDENTICAL is reached ONLY via repeats within this send —
            # a count that arrived already at the threshold from across sends
            # stays at soft-warning level (legitimate re-runs are never
            # skipped; files change between sends).
            loop_nudge = None
            skip_execution = False
            cross_counts_pre = dict(getattr(self, "_cross_sig_rounds", {}))
            for sig in current_sigs:
                rounds_seen = action_sig_rounds.get(sig, 0) + 1
                preexisting = cross_counts_pre.get(sig, 0)
                # Within-send repeats only may reach the hard skip: a count
                # seeded from the cross-send radar (legitimate re-runs of an
                # identical prompt) can never trigger skip_execution.
                if (rounds_seen - preexisting) >= MAX_IDENTICAL_ACTION_REPEATS:
                    skip_execution = True
                    loop_nudge = (
                        f"⚠️ LOOP DETECTED: You have repeated the same {sig[0]} action "
                        f"{rounds_seen} times across rounds. The action will NOT be executed. "
                        f"STOP repeating and try a DIFFERENT approach. "
                        f"If a RUN command keeps failing, use FILE: to read files instead. "
                        f"If an EDIT keeps failing, re-read the file with FILE: first."
                    )
                    break
                elif (rounds_seen - preexisting) >= LOOP_NUDGE_THRESHOLD:
                    # Within-send delta, not the seeded total: a cross-send
                    # carry-in (legitimate first round of this send) must not
                    # fire the within-send warning; the cross-send radar has
                    # its own soft message below.
                    if loop_nudge is None:
                        loop_nudge = (
                            f"⚠️ WARNING: You have repeated the same {sig[0]} action "
                            f"{rounds_seen} times. Consider trying a different approach."
                        )

            # Cross-send soft radar (see CROSS_SEND_LOOP_WARN_THRESHOLD): the
            # SAME signature repeated across identical re-prompts. Pure soft
            # warning — informs the user+model, never skips execution.
            if not skip_execution and not loop_nudge:
                for sig in current_sigs:
                    n_now = cross_counts_pre.get(sig, 0) + 1
                    if n_now >= CROSS_SEND_LOOP_WARN_THRESHOLD:
                        loop_nudge = (
                            f"⚠ CROSS-SEND REPETITION: the same {sig[0]} action has been "
                            f"repeated {n_now} sends in a row for identical prompts. "
                            f"If files have changed and re-checking is intended, ignore this; "
                            f"otherwise consider a different action or a more specific request."
                        )
                        break

            # Update round counts for current signatures
            for sig in current_sigs:
                action_sig_rounds[sig] = action_sig_rounds.get(sig, 0) + 1

            if skip_execution:
                logger.warning("Loop detected — skipping execution | sig=%s | rounds=%d", sig, rounds_seen)
                # Skipped native calls must not re-merge next round (stale snapshot)
                self._pending_native_calls = None
                # Don't execute — just add the loop nudge and call model again
                agent_print(loop_nudge + "\n")
                self._log("system", loop_nudge)
                self.history.append({"role": "user", "content": loop_nudge})
                try:
                    agent_print()
                    feedback_msg, fb_eval_count = self._call_model()
                    self._log("assistant", feedback_msg)
                    self.history.append(self._take_asst_entry())
                    self.show_ctx(fb_eval_count)
                except KeyboardInterrupt:
                    self._log("system", "[Loop nudge interrupted by user]")
                    agent_print("\n[Loop nudge interrupted]\n")
                    self.history.append({"role": "assistant", "content": "Noted."})
                    return
                except Exception as e:
                    self._log("system", f"[Loop nudge error: {e}]")
                    agent_print(f"\n[Loop nudge error: {e}]\n")
                    self.history.append({"role": "assistant", "content": "Noted."})
                    return
                continue

            # Execute actions normally
            obs, cancelled_run, has_non_read, has_skill = self.process_actions(
                assistant_msg, native_calls=native_for_round)

            # Add loop nudge to observation if at warning level
            if loop_nudge and obs:
                obs += "\n" + loop_nudge
            # Console visibility (field trace, 2026-11-08): executed rounds
            # only echoed tool output — the ⚠ nudge went to history/model but
            # the screen showed nothing, reading as "no warning".
            # (skip_execution prints its own nudge below.)
            if loop_nudge and not skip_execution:
                agent_print(loop_nudge + "\n")
                self._log("system", loop_nudge)

            # Wasted-round tracking: zero parsed actions + a truthy observation
            # means a warning-only round (mimicry breaker, incomplete-format,
            # lost-native). Console visibility: these returns were log-only —
            # the user saw nothing while the loop burned rounds. On an
            # IDENTICAL repeat, escalate the warning sharply.
            if not current_sigs:
                if obs:
                    h = hashlib.sha1(assistant_msg.encode("utf-8", "replace")).hexdigest()
                    if h == last_wasted_hash:
                        wasted_repeat += 1
                        esc = (
                            "[SYSTEM ESCALATION: This is the same response as the previous "
                            f"round, repeated {wasted_repeat + 1}x with NO executable action — "
                            "the previous warning was ignored. Action-like text quoted from "
                            "uhu's internal record (native tool_call render sections) is NOT "
                            "an action and will never execute. Choose ONE: (1) emit a real "
                            "structured tool call on the native channel, (2) emit a properly "
                            "formatted action block (marker + json content block + matching "
                            "EOF marker), or (3) give your final answer as plain prose with "
                            "NO action markers at all.]")
                        obs = obs + "\n" + esc
                        agent_print(esc + "\n")
                    else:
                        wasted_repeat = 0
                        # Visibility for warning-only rounds: re-print only if
                        # no executor echoed this content already (ordinary
                        # tool/read/run results get console-echoed at execution
                        # time — re-printing them here duplicated scrollback with
                        # an untruncated [AGENT] copy; field, 2026-11-08).
                        if _obs_already_echoed(obs):
                            agent_print("[warning-only round — details in history/log]\n")
                        else:
                            agent_print(neutralize_screen_controls(
                                self._truncate_for_console(obs)) + "\n")
                    last_wasted_hash = h
                else:
                    last_wasted_hash = None
                    wasted_repeat = 0
            else:
                last_wasted_hash = None
                wasted_repeat = 0

            if not obs:
                # No actions produced — check if model seems stuck and nudge
                is_last_round = (round_num == max_rounds - 1)
                nudge = self._nudge_if_stuck(assistant_msg, had_actions=False)
                if nudge and not is_last_round:
                    # Not the last round — nudge the model to act
                    agent_print(nudge + "\n")
                    self._log("system", nudge)
                    self.history.append({"role": "user", "content": nudge})
                    try:
                        agent_print(f"⟳ {round_label} — nudging model...")
                        feedback_msg, fb_eval_count = self._call_model()
                        self._log("assistant", feedback_msg)
                        self.history.append(self._take_asst_entry())
                        self.show_ctx(fb_eval_count)
                        # Process the nudged response
                        continue
                    except KeyboardInterrupt:
                        self._log("system", "[Nudge interrupted by user]")
                        agent_print("\n[Nudge interrupted]\n")
                        self.history.append({"role": "assistant", "content": "Noted."})
                        return
                    except Exception as e:
                        self._log("system", f"[Nudge error: {e}]")
                        agent_print(f"\n[Nudge error: {e}]\n")
                        self.history.append({"role": "assistant", "content": "Noted."})
                        return
                if is_last_round and nudge:
                    # Model is stuck on last round — skip to max rounds message
                    continue
                else:
                    self._play_done_sound()
                    agent_print("Done — no more actions\n")
                    # Early-return path: drain tool-requested embeds before
                    # the turn ends, so embed ack + 'Done' still lands the
                    # pixels in history (the next user turn sees them).
                    synthetic = self._drain_tool_embeds()
                    if synthetic:
                        self.history.append(synthetic)
                    return
            self._log("system", obs)
            self.history.append({"role": "user", "content": obs})
            if cancelled_run:
                self.history.append({"role": "assistant", "content": "Noted."})
                agent_print("⊘ Cancelled\n")
                return
            if not has_non_read and not has_skill:
                consecutive_read_only += 1
                if consecutive_read_only >= max_consecutive_read_only:
                    # Too many consecutive read-only rounds — stop and nudge
                    self.history.append({"role": "assistant", "content": "Noted."})
                    self._play_done_sound()
                    agent_print(f"⚠  Stopped after {consecutive_read_only} read-only rounds\n")
                    return
                # Read-only observations — call model again so it can act on what it read
                agent_print(f"⟳ {round_label} (reading) — model is gathering information...\n")
                # Add a nudge if the model has been reading without acting
                if consecutive_read_only >= 2:
                    nudge = (
                        "[System: You have read files but not made any changes yet. "
                        "If you have enough information, proceed with WRITE/EDIT/RUN actions now. "
                        "If you need more files, read them, but aim to act soon.]"
                    )
                    self.history[-1]["content"] += "\n" + nudge
            else:
                consecutive_read_only = 0
                agent_print(f"⟳ {round_label} — model continuing...\n")
            # Write back accumulated counts — the next send's identical
            # re-prompt must see the repetition, warn across the boundary.
            self._cross_sig_rounds = dict(action_sig_rounds)
            # Synthetic embed message (VISION-NATIVE.md Step 3): a tool result
            # cannot carry an image — if embed-bin ran this round, drain its
            # pending_embeds into a separate user message BEFORE the model
            # call, so the pixels land in context for this very call.
            synthetic = self._drain_tool_embeds()
            if synthetic:
                self.history.append(synthetic)
            # Call model for feedback (whether read-only or not)
            self._check_context_pressure()
            try:
                agent_print()
                feedback_msg, fb_eval_count = self._call_model()
                self._log("assistant", feedback_msg)
                self.history.append(self._take_asst_entry())
                self.show_ctx(fb_eval_count)
            except KeyboardInterrupt:
                self._log("system", "[Feedback interrupted by user]")
                agent_print("\n[Feedback interrupted]\n")
                self.history.append({"role": "assistant", "content": "Noted."})
                return
            except Exception as e:
                # Hard-reject ladder (REVERT-BIN.md Step 3): a model-initiated
                # embed-bin mid-loop lands the synthetic message here — without
                # the ladder the 400 leaves the poisoned message in history and
                # bricks the session. rerun=False: the ladder only answers the
                # fallback observation; THIS loop continues and processes the
                # response (a nested loop would double-process it — field
                # 2026-12-26: double "Done — no more actions").
                if self._handle_vision_hard_reject(e, rerun=False):
                    continue
                self._log("system", f"[Feedback error: {e}]")
                agent_print(f"\n[Feedback error: {e}]\n")
                self.history.append({"role": "assistant", "content": "Noted."})
                return
        # Exhausted max rounds — process any remaining actions but don't call model again.
        # The last response's native calls were captured by its round's round-top
        # pop only inside the loop — this final response never got a round, so
        # pop and pass explicitly.
        wrapup_native = self._pending_native_calls
        self._pending_native_calls = None
        assistant_msg = self.history[-1]["content"]
        # NOTE the unpack order: process_actions returns (result,
        # user_cancelled_run, has_executed_non_read, has_skill). The old
        # code bound element 2 (user_cancelled_run — almost always False)
        # into wrap_ran_non_read, so EVERY non-empty wrap-up obs — including
        # ordinary read-only tool results — entered the warning-only print
        # + grace-round branch (field trace, 2026-11-08: duplicated full
        # file dump + wasted grace call).
        obs, _wrap_cancelled, wrap_ran_non_read, _wrap_skill = self.process_actions(
            assistant_msg, native_calls=wrapup_native)
        if obs:
            self._log("system", obs)
            self.history.append({"role": "user", "content": obs})
            if not wrap_ran_non_read and _is_warning_only_observation(obs):
                # Warning-only wrap-up (mimicry breaker, incomplete format —
                # field, 2026-11-08, beam:cloud): two gaps closed here.
                # 1. Visibility: these observations were log/history-only —
                #    the user saw nothing while the turn ended as if fine.
                #    Console echo: truncated + screen-control-neutralized
                #    (executors already echoed ordinary results in full).
                if not _obs_already_echoed(obs):
                    agent_print(neutralize_screen_controls(
                        self._truncate_for_console(obs)) + "\n")
                # 2. Consumability: the warning was appended AFTER the last
                #    model call, so the model could never act on it — its
                #    fixed-but-botched action (echoed as render text with zero
                #    native calls) was silently lost. Grant ONE grace call so
                #    the feedback is actually received; strictly once.
                try:
                    self._check_context_pressure()
                    agent_print("⟳ Grace round — last response had no executable action; model called once more to act on the warning...\n")
                    grace_msg, grace_eval_count = self._call_model()
                    self._log("assistant", grace_msg)
                    self.history.append(self._take_asst_entry())
                    self.show_ctx(grace_eval_count)
                    grace_native = self._pending_native_calls
                    self._pending_native_calls = None
                    gobs, _g_cancelled, g_non_read, _ = self.process_actions(grace_msg, native_calls=grace_native)
                    if gobs:
                        self._log("system", gobs)
                        self.history.append({"role": "user", "content": gobs})
                        if not g_non_read and _is_warning_only_observation(gobs):
                            # Warning-only grace result — surface it (truncated,
                            # neutralized) unless an executor already echoed it.
                            if not _obs_already_echoed(gobs):
                                agent_print(neutralize_screen_controls(
                                    self._truncate_for_console(gobs)) + "\n")
                        else:
                            agent_print("✓ Grace round executed the pending action(s)\n")
                except KeyboardInterrupt:
                    self._log("system", "[Grace round interrupted by user]")
                    agent_print("\n[Grace round interrupted]\n")
                    self.history.append({"role": "assistant", "content": "Noted."})
                except Exception as e:
                    # Hard-reject ladder (REVERT-BIN.md Step 3): same
                    # coverage as the feedback-loop call site above, with
                    # the full re-run (the grace round is outside the loop,
                    # nothing continues on its own). Handled → the re-run
                    # completed the turn; return — skip the max-rounds
                    # wrap-up (no spurious "Noted." + "Max feedback rounds"
                    # after a finished turn). Defensive: history[-1] at the
                    # grace call is the text-only wrap-up observation, so
                    # carries_bins is normally False here — kept for the
                    # day the wrap-up drains embeds before the call.
                    if self._handle_vision_hard_reject(e):
                        return
                    self._log("system", f"[Grace round error: {e}]")
                    agent_print(f"\n[Grace round error: {e}]\n")
                    self.history.append({"role": "assistant", "content": "Noted."})
        self.history.append({"role": "assistant", "content": "Noted."})
        self._play_done_sound()
        agent_print(f"Max feedback rounds ({max_rounds}) reached — send a message to continue\n")

    def _send(self, message, images=None, max_rounds=None, image_mimes=None):
        # Resolve feedback rounds: explicit arg > session setting (--max-rounds
        # or /max-rounds) > MAX_FEEDBACK_ROUNDS default (3).
        if max_rounds is None:
            max_rounds = getattr(self, "max_rounds", None) or MAX_FEEDBACK_ROUNDS
        # Privacy egress net — redact secret-shaped content from the outgoing
        # user message (covers pasted secrets, command output quoted by the user,
        # and anything else headed to the LLM / session autosave)
        try:
            from .privacy import PrivacyGate
            from .tools._config import load_config
            _gate = PrivacyGate(load_config(self.workdir))
            if _gate.enabled:
                _red, _n = _gate.redact(message)
                if _n:
                    agent_print(f"[Privacy: redacted {_n} secret-shaped value(s) from outgoing message]")
                    message = _red
        except Exception:
            pass
        # Cross-send loop radar state: counts keyed by action signature.
        # A DIFFERENT user message (new instruction) resets them — fresh
        # legitimacy for a fresh task; an identical re-prompt keeps them.
        self._cross_sig_rounds = getattr(self, "_cross_sig_rounds", {})
        if (getattr(self, "_last_send_user_msg", None) or "").strip().lower() != (message or "").strip().lower():
            self._cross_sig_rounds = {}
        else:
            # Decay on disk change (field note, 2026-11-08): between two
            # identical re-prompts the workdir may legitimately have changed
            # (user edited files, jobs finished) — the repeat is then plausibly
            # re-verification, not a loop. Fingerprint check is cheap (top-
            # level mtimes), tolerant of noise otherwise.
            fp_now = self._workdir_fingerprint()
            if fp_now != getattr(self, "_last_workdir_fp", fp_now):
                # Decay by TWO: one disk-change event discounts a full prior
                # repetition — after a change the next identical re-run counts
                # nearly fresh (3→1, so one more run stays below the warn
                # threshold). Decay-by-1 would be cancelled out by the send's
                # own +1 and the warning would never clear.
                for k in list(self._cross_sig_rounds):
                    self._cross_sig_rounds[k] = max(0, self._cross_sig_rounds[k] - 2)
                    if self._cross_sig_rounds[k] == 0:
                        del self._cross_sig_rounds[k]
            self._last_workdir_fp = fp_now
        self._last_send_user_msg = message
        self._log("user", message)
        msg = {"role": "user", "content": message}
        if images:
            msg["images"] = images
            # MIME per image (parallel to "images") — the OpenAI wire
            # boundary needs it for the data-URI type; native Ollama
            # ignores it (stripped in its sanitizer). Absent for restored
            # sessions from before this key existed → jpeg fallback.
            if image_mimes:
                msg["image_mimes"] = image_mimes
        self.history.append(msg)
        history_len_before = len(self.history)
        # When skills mode is active, auto-approve all actions — the user has
        # opted into the skill's workflow by enabling --skills
        try:
            # Drain job notifications before calling the model
            notif_text = self._format_job_notifications()
            if notif_text:
                self.history.append({"role": "system", "content": notif_text})
                self._log("system", notif_text)
                agent_print(notif_text + "\n")
            agent_print()
            assistant_msg, prompt_eval_count = self._call_model()
            self._log("assistant", assistant_msg)
            self.history.append(self._take_asst_entry())
            self.show_ctx(prompt_eval_count)
            self._check_context_pressure()
            self._feedback_loop(max_rounds=max_rounds)
            if self.autosave and self.autosave_name:
                self._do_autosave()
        except KeyboardInterrupt:
            self._log("system", "[Interrupted by user]")
            logger.info("User interrupted _send (Ctrl+C)")
            agent_print("\n[Interrupted]\n")
            while len(self.history) > history_len_before:
                self.history.pop()
        except Exception as e:
            # Hard reject (400) on a message carrying embedded binaries —
            # the vision-native fallback ladder (VISION-NATIVE.md Step 4,
            # factored into _handle_vision_hard_reject so the feedback loop
            # and grace round share it — REVERT-BIN.md Step 3).
            if self._handle_vision_hard_reject(e):
                return
            self._log("system", f"[Error: {e}]")
            logger.exception("Error in _send: %s", e)
            agent_print(f"\n[Error: {e}]\n")
            while len(self.history) > history_len_before:
                self.history.pop()
        finally:
            # _skill_auto_approve persists across continuation messages.
            # It is reset in run() for new substantive user messages.
            pass

    def _handle_vision_hard_reject(self, e, rerun=True):
        """Vision-native hard-reject fallback ladder (VISION-NATIVE.md Step 4).

        Detects a 400 on a message carrying embedded binaries, pops the
        rejected message, sets the sticky _vision_degraded flag, reinjects
        a system-prompt correction, and appends a text-only image-analysis
        observation via _vision_fallback_reanalyze (paths recorded by
        bin_paths at embed time). Returns True when it handled the error
        (the caller must NOT run the plain-error path); False otherwise.

        Shared by _send, the feedback-loop model call, and the grace round
        (REVERT-BIN.md Step 3) — previously only _send had the ladder, so a
        model-initiated embed-bin mid-loop left the poisoned synthetic
        message in history and bricked the session.

        rerun=True (the _send / grace-round path): re-run the full turn —
        model call + feedback loop. rerun=False (the feedback-loop call
        site): model call only — the outer loop continues and processes
        the response itself; a nested feedback loop would double-process
        the same assistant message (field 2026-12-26: double
        "Done — no more actions").
        """
        err_msg = str(e)
        last_msg = self.history[-1] if self.history else {}
        carries_bins = bool(last_msg.get("images") or last_msg.get("image_mimes")
                            or last_msg.get("binaries"))
        if "400" not in err_msg or not carries_bins:
            return False
        failed = self.history.pop()  # remove the rejected message
        self._log("system", f"[Server rejected embedded binary: {e}]")
        if not self.vision_native:
            # Legacy path (user-side /embed-bin, mode off): unchanged notice.
            agent_print("\n[Error: This model does not support images. "
                        "Use a vision-capable model or /attach-bin with --tools instead. "
                        "Recover history with /revert-bin.]\n")
        elif not getattr(self, "_vision_degraded", False):
            # First rejection: sticky degrade + auto re-run through
            # image-analysis (path recorded by bin_paths at embed time).
            self._vision_degraded = True
            agent_print("[⚠ native multimodal input rejected by server — "
                        "switched to image-analysis fallback for this session]\n")
            self._reinject_system_prompt(
                "Native multimodal input was rejected by the server. "
                "Use the image-analysis tool for images instead of embed-bin.")
            self._vision_fallback_reanalyze(failed)
            # Respond to the fallback observation — it just became the
            # last user message. rerun=False stops here: the outer
            # feedback loop continues and processes this response.
            try:
                assistant_msg, prompt_eval_count = self._call_model()
                self._log("assistant", assistant_msg)
                self.history.append(self._take_asst_entry())
                self.show_ctx(prompt_eval_count)
                self._check_context_pressure()
                if rerun:
                    self._feedback_loop(max_rounds=self.max_rounds or 3)
                if self.autosave and self.autosave_name:
                    self._do_autosave()
            except KeyboardInterrupt:
                self._log("system", "[Interrupted by user]")
                agent_print("\n[Interrupted]\n")
            return True
        else:
            # Already degraded: plain notice, turn dropped (model was
            # told image-analysis is its path).
            agent_print("\n[Error: server rejected embedded binary again "
                        "— message dropped; use the image-analysis tool. "
                        "Recover history with /revert-bin.]\n")
        return True


    # ── One-shot mode ────────────────────────────────────────────────────

    def run_once(self, prompt):
        """Execute a single prompt with full feedback loop and exit.

        One-shot mode: auto-approves all actions, runs the feedback loop,
        then exits. No interactive input needed.
        """
        # Auto-approve all actions for non-interactive mode
        self.auto_all = True
        try:
            # One-shot default is 7 rounds; --max-rounds overrides it.
            self._send(prompt, max_rounds=self.max_rounds or 7)
        finally:
            self.shutdown_mcp()

    def shutdown_mcp(self):
        """Close MCP server connections (stdio subprocesses, HTTP sessions)."""
        manager = getattr(self, '_mcp_manager', None)
        if manager is not None:
            try:
                manager.close_all()
            except Exception:
                pass

    # ── Main loop ──────────────────────────────────────────────────────

    def run(self):
        """Main interactive loop."""
        info = get_platform_info()
        # Show backend info
        backend_info = f"API: {self._api_type}"
        if hasattr(self._backend, 'client') and hasattr(self._backend.client, '_client'):
            backend_info += f" | {self._backend.client._client.base_url}"
        think_part = f" | Think: {self._think_level}" if getattr(self, '_think_level', None) else ""
        topp_part = f" | TopP: {self._top_p}" if getattr(self, '_top_p', None) is not None else ""
        native_part = ""
        if self.tools:
            if getattr(self, '_native_solicit', False):
                native_part = f" | Native tools: on ({getattr(self, 'tools_mode', 'hybrid')})"
            else:
                native_part = " | Native tools: off (text protocol)"
                mode_requested = getattr(self, 'tools_mode', 'hybrid')
                if getattr(self, '_native_downgrade', False):
                    if getattr(self, '_tools_drop_notified', False):
                        why = "server rejected the tools param"
                    else:
                        probe = getattr(self, '_native_probe', None)
                        if probe is None:
                            why = f"{self._api_type} backend — /api/tags probe not applicable"
                        else:
                            why = "model lacks 'tools' capability on /api/tags"
                    agent_print(f"[⚠ --tools-mode {mode_requested} downgraded to text protocol: {why}]")
        agent_print(f"Connected | {backend_info} | Model: {self.model} | "
              f"Context: {self.ctx_size}{think_part}{topp_part} | Stream: {self.stream} | Agent: {self.agent} | "
              f"Tools: {self.tools}{native_part} | Skills: {self.skills} | Thinking: {self.thinking} | "
              f"Cache: {self.cache_files} | Autosave: {self.autosave} | "
              f"Auto-compact: {getattr(self, 'auto_compact', 'off')} | "
              f"Vision: {getattr(self, 'vision_mode', 'tools')}")
        agent_print(f"Platform: {info['platform_label']} | Shell: {info['shell_label']}")
        if self.agent:
            agent_print(f"Workdir: {self.workdir}")
        if self.log_file:
            agent_print(f"Logging to: {self.log_file.name}")
        agent_print("Type /help for available commands.")
        if not self.quiet:
            self._check_version()
        agent_print()
        try:
            while True:
                try:
                    _input_result = read_full_input("You: ", multiline=True, color=ANSI_LIGHT_GRAY,
                                                    on_image_paste=self._on_image_paste)
                    user_input = _input_result.strip()
                    _was_paste = getattr(_input_result, 'was_paste', False)

                    # Check for pasted image reference from Alt+V clipboard paste
                    if user_input.startswith("[Pasted image:") and "]" in user_input:
                        import re as _re
                        _m = _re.match(r'\[Pasted image:\s*(.+?)\]', user_input)
                        if _m:
                            _img_path = _m.group(1).strip()
                            self._pasted_images.append(_img_path)
                            # Add to pending_content so the model knows the path
                            self.pending_content.append(
                                f"[Pasted image saved to: {_img_path}]"
                            )
                            hint = (
                                f"[Pasted image saved: {_img_path}]\n"
                                f"To analyze it, say: \"analyze the pasted image\" "
                                f"or \"what's in the pasted image?\"\n"
                            )
                            agent_print(hint)
                            continue
                    if user_input:
                        logger.debug("User input: %s", user_input[:100])
                except (KeyboardInterrupt, EOFError):
                    has_jobs, job_count = self._has_active_jobs()
                    if has_jobs:
                        sound.play("question")
                        try:
                            ans = read_full_input(
                                f"\n{job_count} job(s) still running/pending. Exit anyway? (y/N): "
                            ).strip().lower()
                        except (KeyboardInterrupt, EOFError):
                            ans = "y"
                        if ans != "y":
                            agent_print("[Cancelled]\n")
                            continue
                    if not self.autosave:
                        msgs = [m for m in self.history if m["role"] != "system"]
                        if msgs:
                            agent_print("\n[Session not saved — use /save before exiting]")
                    agent_print("\nBye.")
                    break
                except UnicodeEncodeError as e:
                    agent_print(f"\n[Input encoding error: {e}]")
                    agent_print("[If this involved emoji or special characters, try pasting without them or use /attach]\n")
                    continue
                except Exception as e:
                    agent_print(f"\n[Input error: {type(e).__name__}: {e}]")
                    continue
                if not user_input:
                    if self.pending_content or self.pending_embeds:
                        # Empty Enter sends pending content and/or embeds
                        # as-is (Alt+V native paste and /embed-bin both print
                        # "press Enter to send as-is" — _build_message("")
                        # appends "Describe this image." when only embeds
                        # are pending, so the turn is never lost).
                        text, images, mimes = self._build_message("")
                        self._send(text, images=images, image_mimes=mimes)
                    continue
                if user_input.count("\n") >= 1 and _was_paste:
                    line_count = user_input.count("\n") + 1
                    # Paste erasure is now handled inside read_full_input
                    # (cursor-up + clear-to-end-of-screen), because readline
                    # clobbers DECSC/DECRC cursor save/restore used here.
                    # On Windows, erasure is still handled below.
                    if terminal.is_windows:
                        sys.stdout.write("\033[A\033[2K\rYou: ")
                        sys.stdout.flush()
                    # Control characters and lone surrogates are already
                    # stripped by _sanitize_input in read_full_input.
                    self.pending_content.append(f"[Pasted text ({line_count} lines)]\n{user_input}")
                    agent_print(f"[Pasted text ({line_count} lines)]\n")
                    continue
                result = self._dispatch_command(user_input)
                if result == DISPATCH_BREAK:
                    break
                if result == DISPATCH_CONTINUE:
                    continue
                if result == DISPATCH_WORKDIR_SWITCH:
                    return self._workdir_switch_target
                # Fall through: not a command — send to model
                # Reset skill auto-approve for new substantive user messages.
                # Short continuations like "?" after max feedback rounds keep the flag.
                if len(user_input.strip()) > 2:
                    self._skill_auto_approve = False
                    self._active_skill = None
                text, images, mimes = self._build_message(user_input)
                self._send(text, images=images, image_mimes=mimes)
        finally:
            if hasattr(self, '_job_manager') and self._job_manager:
                self._job_manager.shutdown()
                self._job_manager.save_state()
            self.shutdown_mcp()
            if self.log_file:
                self.log_file.close()
            logger.info("Session ended")
