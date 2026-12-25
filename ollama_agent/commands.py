"""Slash-command handlers for ChatSession."""

import logging
import os
import re
import sys

from .constants import MIME_TYPES, IMAGE_MIME_TYPES, SKIP_EXT, MODEL_TEMPERATURE
from .actions import agent_print, tool_print
from .input_utils import read_full_input
from . import sound

logger = logging.getLogger(__name__)

# Sentinels for command dispatch return values
DISPATCH_CONTINUE = "continue"
DISPATCH_BREAK = "break"
DISPATCH_WORKDIR_SWITCH = "workdir_switch"


def _unquote_path(raw):
    """Strip one layer of matching outer quotes from a path argument.

    Shared by /attach-bin and /embed-bin. Only a PAIR of identical quotes is
    removed — a lone leading or trailing quote is kept, since it may be a
    legitimate part of a filename.
    """
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
        return raw[1:-1]
    return raw


class CommandMixin:
    """Slash-command handlers: /help, /attach, /search, /peek, /ls, /md, /auto, /compact, /multiline."""

    def do_jobs(self, *args):
        """List all jobs."""
        if not hasattr(self, '_job_manager') or not self._job_manager:
            agent_print("[No job manager]\n")
            return
        jobs = self._job_manager.list_jobs()
        if not jobs:
            agent_print("[No jobs]\n")
            return
        agent_print(f"Jobs ({len(jobs)}):")
        for j in jobs:
            status = j["status"]
            progress = f" ({j['progress']:.0%})" if j.get("progress", 0) > 0 else ""
            elapsed = j.get("elapsed", "")
            tool_print(f"  {j['id']}: {status}{progress} — {j['name']} {elapsed}")
        agent_print()

    def do_skills(self):
        """List available skills."""
        from .skills import all_skills
        skills = all_skills()
        if not skills:
            agent_print("[No skills available]\n")
            return
        agent_print(f"Available skills ({len(skills)}):")
        for s in skills:
            param_str = ""
            if s.parameters:
                param_parts = []
                for pname, pinfo in s.parameters.items():
                    req = "required" if pinfo.get("required") else "optional"
                    ptype = pinfo.get("type", "any")
                    pdesc = pinfo.get("description", "")
                    param_parts.append(f"      {pname} ({ptype}, {req}): {pdesc}")
                param_str = "\n" + "\n".join(param_parts)
            extras = ""
            if s.scripts:
                extras += f" [{len(s.scripts)} script(s)]"
            if s.references:
                extras += f" [{len(s.references)} ref(s)]"
            if s.skill_dir:
                extras += f" (from {os.path.relpath(s.skill_dir, self.workdir)})"
            tool_print(f"  {s.name}: {s.description}{extras}{param_str}")
        agent_print()

    def show_ctx(self, exact_tokens=None):
        backend = getattr(self, '_backend', None)
        # Output-token stats from the last model call, when reported by the API
        # (Ollama: eval_count; OpenAI: usage.completion_tokens)
        output_tokens = getattr(backend, 'last_output_tokens', None)
        if output_tokens:
            total_out = getattr(self, '_output_tokens_total', 0)
            # Reasoning breakdown when the API reports it: (content|reasoning).
            # `is not None` shows (58|0) when the model simply didn't reason —
            # OpenAI always reports the field; Ollama leaves it None.
            reasoning = getattr(backend, 'last_reasoning_tokens', None)
            # Generation speed when measurable: exact server-side tok/s on
            # native Ollama (eval_count / eval_duration); wall-clock estimate
            # on OpenAI-compatible endpoints (includes queue/reasoning time,
            # so shown with ~ like the ctx estimate).
            tps_part = ""
            tps = getattr(backend, 'last_tokens_per_second', None)
            if tps and tps > 0:
                prefix = "" if getattr(self, '_api_type', '') == 'ollama' else "~"
                tps_part = f" | {prefix}{tps:.1f} tok/s"
            # tok/s goes after the session total: [out: N tokens | session: T | X tok/s]
            if reasoning is not None:
                out_msg = f"[out: {output_tokens} tokens ({output_tokens - reasoning}|{reasoning}) | session: {total_out}{tps_part}]"
            else:
                out_msg = f"[out: {output_tokens} tokens | session: {total_out}{tps_part}]"
            agent_print(out_msg)
            self._log("system", out_msg)
        if exact_tokens is not None:
            total_tokens = exact_tokens
            source = ""
            # Track the last exact count so _play_done_sound warns on the
            # real context size instead of the crude chars/4 estimate.
            self._last_exact_tokens = exact_tokens
        else:
            total_tokens = int(sum(len(m["content"]) / 4 for m in self.history))
            source = "~"
        pct = total_tokens / self.ctx_size * 100
        bar_len = 20
        filled = int(bar_len * pct / 100)
        bar = "█" * filled + "░" * (bar_len - filled)
        warning = " ⚠ Consider '/compact'" if pct >= 80 else ""
        # Cached-token (KV-cache) stats from the last model call, when the
        # API reports them. % is relative to that call's prompt tokens —
        # shown only with exact server stats, never with the ~ estimate.
        cached_part = ""
        cached = getattr(backend, 'last_cached_tokens', None)
        if cached and exact_tokens:
            cached_part = f" | cached: {cached} ({cached / exact_tokens * 100:.0f}%)"
        ctx_msg = f"[ctx: {bar} {source}{total_tokens}/{self.ctx_size} ({pct:.1f}%){cached_part}{warning}]"
        agent_print(ctx_msg)
        self._log("system", ctx_msg)
        # Show ollama balance indicator if using native Ollama API
        if getattr(self, '_api_type', '') == 'ollama':
            try:
                from .ollama_balance import get_balance_indicator
                bal = get_balance_indicator(self.workdir)
                if bal:
                    indicator = bal.format_indicator()
                    if indicator:
                        agent_print(indicator)
                        self._log("system", indicator)
            except Exception:
                pass
        agent_print()  # blank line after indicators
        # Show running/pending jobs summary if any
        if hasattr(self, '_job_manager') and self._job_manager:
            jobs = self._job_manager.list_jobs()
            active = [j for j in jobs if j.get("status") in ("pending", "running")]
            if active:
                running = sum(1 for j in active if j.get("status") == "running")
                pending = sum(1 for j in active if j.get("status") == "pending")
                parts = []
                if running:
                    parts.append(f"{running} running")
                if pending:
                    parts.append(f"{pending} pending")
                job_msg = f"[jobs: {', '.join(parts)}]"
                agent_print(job_msg + "\n")
                self._log("system", job_msg)

    def do_help(self):
        mode_parts = []
        if self.agent:
            mode_parts.append("agent")
        if self.tools:
            mode_parts.append("tools")
        if self.skills:
            mode_parts.append("skills")
        mode_str = f" | Mode: {'+'.join(mode_parts)}" if mode_parts else ""

        agent_print(
            f"Available commands{mode_str}:\n"
            "\n"
            "  /help                        Show this help message\n"
            "  /reset                       Clear conversation history (keeps system prompt)\n"
            "  /history                     Show context usage bar\n"
            "  /v, /ver, /version           Show version\n"
            "  /sober                       Re-inject system prompt to refocus the model\n"
            "  /nudge                       Inject [SYSTEM WARNING] and re-call the model\n"
            "  /compact                     Summarize history into a compact briefing\n"
            "  /compact force               Force compaction even if all messages fit the recent budget\n"
            "  /compact memory [project|agent]   Compact memory file using LLM\n"
            "  /auto                        Toggle auto-all mode / show approval settings\n"
            "  /auto reset                  Clear session auto-approvals\n"
            "  /auto reset always           Clear persistent (always) approvals\n"
            "  /auto reset all              Clear both session and persistent approvals\n"
            "  /auto-compact [on|off]       Show/toggle auto-compaction at 95% context pressure (default: off; this session only)\n"
             "  /diff                        Toggle auto-diff for edits (press d at any prompt for on-demand)\n"
            "  /timeout [sec|reset]         Show/set the active model-call timeout (this session only)\n"
            "  /temperature [val|reset]     Show/set sampling temperature 0.0-2.0 (this session only)\n"
            "  /top-p [val|reset]           Show/set top-p (nucleus) sampling 0.0-1.0 (this session only)\n"
            "  /top-k [val|reset]           Show/set top-k sampling 0-200 (this session only)\n"
            "  /min-p [val|reset]           Show/set min-p sampling 0.0-1.0 (native Ollama only)\n"
            "  /presence-penalty [val|reset]  Show/set presence penalty -2.0-2.0 (this session only)\n"
            "  /repeat-penalty [val|reset]  Show/set repetition penalty 0.5-2.0 (native Ollama only)\n"
            "  /think-level [lvl|reset]     Show/set thinking effort: off, low, medium, high, max (this session only)\n"
            "  /max-rounds [N|reset]        Show/set max feedback-loop rounds per message 1-20 (this session only)\n"
            "  /sound                       Toggle event sounds (done/question) on/off\n"
            "  /vision-mode [native|tools|status]  How the model sees images/PDF/audio: native (directly, embed-bin tool) or tools (image-analysis)\n"
            "  /llm [--api-openai|--api-ollama] [--model <name>] [--ctx <size>] [--host <url>] [--api-key <key>] [--extra-body <path>]\n"
            "                               Switch LLM backend at runtime (history preserved)\n"
            "  /pid                         Show current and parent process IDs\n"
            "  /workdir [path]              Show or switch working directory (resets context)\n"
            "  /memorize [project|agent] <text>  Add entry to permanent memory\n"
            "  /migrate                     Copy workdir config/secrets to ~/.uhu (copy, never move)\n"
            "\n"
            "  /m, /multiline               Enter multiline mode (empty line or /end to submit)\n"
            "  /attach <path|glob|dir> [L<start>-<end>]\n"
            "                               Attach file(s) to next message\n"
            "  /attach-bin <path>           Attach binary file reference (image, audio, PDF, etc.)\n"
            "  /embed-bin <path>            Embed image directly into next message (for vision models)\n"
            "  /revert-bin [all]            Remove embedded binaries from history (last message / all)\n"
            "  /search <pattern> <glob>     Grep for pattern across files\n"
            "  /peek <path>                 Show head+tail of a file\n"
            "  /cat <path>                  Dump text file content to console\n"
            "  /ls [path]                   List directory contents\n"
            "  /tree [plain]                Show directory tree (plain = flat relative paths)\n"
            "  /md <path>                   Create a directory\n"
            "\n"
            "  /skills                      List available skills\n"
            "  /jobs                        List all background jobs\n"
            "\n"
            "  /save [name]                 Save session\n"
            "  /restore [name|number]        Restore a saved session\n"
            "  /sessions                    List all saved sessions\n"
            "\n"
            "  exit, /exit, /bye, bye       Exit the session\n"
        )

        llm_parser_status = "on" if getattr(self, '_llm_parser_enabled', False) else "off"
        agent_print(f"  LLM fallback parser: {llm_parser_status} (configure via llm_parser in .ollama_agent.json, --no-llm-parsing to disable)\n")

        if self.agent:
            agent_print(
                "\n"
            "Agent mode (--agent) is active. The model can:\n"
            "  **WRITE:`path`** ... **EOF:`path`**   Create or overwrite files\n"
            "  **EDIT:`path`** ... **EOF:`path`**   Search/replace edits to existing files\n"
            "  **FILE:`path`** ... **EOF:`path`**   Read files into context\n"
            "  **RUN:** + fenced shell block            Execute shell commands\n"
            "  **TOOL:`name`** + JSON params + **EOF:`name`**  Invoke a tool\n"
            "\n"
            "Confirmation options: y (once), auto (this session), all (everything this session),\n"
            "  always (all sessions, saved to .uhu/coderconfig.json), d (show diff), N (skip)\n"
            )
        if self.tools:
            agent_print(
                "\n"
            "Tools mode (--tools) is active. The model can invoke tools:\n"
            "  **TOOL:`name`** + JSON params + **EOF:`name`**\n"
            "  Available tools: web_search, web_fetch, image-analysis, llm_query, google_calendar\n"
            )
        if self.skills:
            agent_print(
                "\n"
                "Skills mode (--skills) is active. The model can invoke skills:\n"
                "  **SKILL:`name`** + JSON params + **EOF:`name`**\n"
                "  Built-in skills: code-review, test-gen, doc-gen, plan\n"
                "  Use /skills to list all available skills\n"
            )

    def do_multiline(self):
        """Enter multiline mode using prompt_toolkit for rich editing.

        Falls back to the legacy readline-based loop if prompt_toolkit is
        unavailable or stdin is not a tty.
        """
        from .input_utils import _try_prompt_toolkit_input

        agent_print("[Multiline mode — type freely, Enter on empty line or /end to submit, Ctrl+C to cancel]")

        # Try prompt_toolkit first (rich editing, history, arrow keys)
        if sys.stdin.isatty():
            try:
                result = _try_prompt_toolkit_input(">>> ", multiline_mode="free_form")
                if result is not None:
                    # Strip trailing /end if present
                    result = result.rstrip()
                    if result.endswith("/end"):
                        result = result[:-4].rstrip()
                    if not result:
                        agent_print("[Empty input]\n")
                        return None
                    line_count = result.count("\n") + 1
                    agent_print(f"[Multiline: {line_count} line(s)]\n")
                    return result
            except KeyboardInterrupt:
                agent_print("\n[Cancelled]\n")
                return None
            except EOFError:
                agent_print("\n[Cancelled]\n")
                return None

        # Fallback: legacy readline-based loop (non-tty or no prompt_toolkit)
        lines = []
        while True:
            try:
                if sys.stdin.isatty():
                    prompt_str = "... " if lines else ">>> "
                    line = input(prompt_str)
                else:
                    line = sys.stdin.readline()
                    if not line:
                        break
                    line = line.rstrip('\n\r')
            except KeyboardInterrupt:
                agent_print("\n[Cancelled]\n")
                return None
            except EOFError:
                if not lines:
                    agent_print("\n[Cancelled]\n")
                    return None
                break
            stripped = line.strip()
            if stripped == "/end":
                break
            if stripped == "" and lines:
                break
            lines.append(line)
        if not lines:
            agent_print("[Empty input]\n")
            return None
        text = "\n".join(lines)
        agent_print(f"[Multiline: {len(lines)} line(s)]\n")
        return text

    def do_version(self):
        """Show version — uhu-ver.txt, or package metadata for pip installs."""
        from .utils import get_local_version
        version = get_local_version()
        if version:
            agent_print(f"uhu v{version}\n")
        else:
            agent_print("[Version not found]\n")

    def do_sober(self):
        """Re-inject the system prompt to refocus the model."""
        sys_msgs = [m for m in self.history if m["role"] == "system"]
        if not sys_msgs:
            agent_print("[No system prompt found in context]\n")
            return
        system_content = sys_msgs[0]["content"]
        self.history.append({"role": "system", "content": system_content})
        self.history.append({"role": "assistant", "content": "Understood. I will follow all instructions above carefully."})
        agent_print(f"[System prompt re-injected ({len(system_content)} chars)]\n")
        self.show_ctx()

    # Synthetic embed messages (VISION-NATIVE.md): carry pixels only, no
    # reasoning — hidden from transcript-like paths (compact, save stripping
    # keeps them as placeholders in Step 5).
    @staticmethod
    def _is_synthetic_embed(m):
        return bool(m.get("_synthetic"))

    def do_auto_compact(self, args_str=""):
        """Show or set auto-compaction at 95% context pressure.

        /auto-compact            → show current state
        /auto-compact on|off     → enable/disable for this session (no persistence)
        """
        args = (args_str or "").strip().lower()
        if args in ("", "status"):
            state = getattr(self, "auto_compact", "off")
            agent_print(f"[auto-compact: {state} — compaction at 95% context pressure is "
                        f"{'ENABLED' if state == 'on' else 'disabled (warn only)'}]\n")
        elif args in ("on", "off"):
            self.auto_compact = args
            agent_print(f"[auto-compact: {args}]\n")
        else:
            agent_print(f"[Invalid value: {args!r} — use on or off]\n")

    def do_compact(self, args_str=""):
        # Handle memory compaction: /compact memory [project|agent]
        # /compact force — compact even when every message fits the recent
        # budget (huge-context models may need compaction far below the
        # 30%-of-ctx budget threshold).
        args = (args_str or "").strip().lower()
        force = False
        if args.startswith("force"):
            force = True
            args = args[len("force"):].strip()
        if args.startswith("memory"):
            scope = "project"
            remainder = args[len("memory"):].strip()
            if remainder == "agent":
                scope = "agent"
            elif remainder == "project":
                scope = "project"
            from .memory import compact_memory, load_memory
            sections = load_memory(scope, self.workdir)
            if not sections:
                label = "Project" if scope == "project" else "Agent"
                agent_print(f"[{label} memory is empty — nothing to compact]\n")
                return
            agent_print(f"[Compacting {scope} memory...]")
            try:
                new_lines = compact_memory(scope, self.workdir)
                agent_print(f"[Memory compacted: {new_lines} lines]\n")
            except RuntimeError as e:
                agent_print(f"[Error compacting memory: {e}]\n")
            return

        # Synthetic embed messages (VISION-NATIVE.md): carry pixels only, no
        # reasoning — excluded from compaction summarization (the pixels stay
        # in context by the no-eviction decision; /compact only frees text).
        if not self.history:
            agent_print("[Nothing to compact]\n")
            return
        msgs = [m for m in self.history if m["role"] != "system"
                and not self._is_synthetic_embed(m)]
        if not msgs:
            agent_print("[Nothing to compact]\n")
            return
        agent_print("[Compacting context...]\n")

        # Two-tier strategy: keep recent messages verbatim, summarize older ones.
        # Reserve 30% of context for recent messages, try to summarize the rest.
        # Token estimate: tokens ≈ len(content) / 4, so chars = tokens * 4
        total_chars = sum(len(m["content"]) for m in msgs)
        recent_budget = int(self.ctx_size * 0.3 * 4)  # 30% of ctx in chars

        # Collect recent messages (from newest backward) that fit in budget
        recent_msgs = []
        recent_chars = 0
        for m in reversed(msgs):
            if recent_chars + len(m["content"]) > recent_budget:
                break
            recent_msgs.insert(0, m)
            recent_chars += len(m["content"])

        older_msgs = msgs[:len(msgs) - len(recent_msgs)]
        sys_msgs = [m for m in self.history if m["role"] == "system"]

        if not older_msgs:
            if not force:
                # No older messages to summarize — just keep what we have
                agent_print("[Context is already compact — no older messages to compress]\n")
                self.show_ctx()
                # Synthetic messages counted separately for honesty
                if any(self._is_synthetic_embed(m) for m in self.history):
                    agent_print("[Synthetic embed messages kept — they carry the embedded binaries]\n")
                return
            # Forced compaction: summarize the whole conversation, keep no
            # verbatim tail — the proportional budget is exactly what
            # force overrides.
            older_msgs = msgs
            recent_msgs = []

        # Try to summarize older messages
        summary = None
        if older_msgs:
            # Limit older conversation to 50% of context for summarization input
            max_input_chars = int(self.ctx_size * 0.5 * 4)
            older_parts = []
            older_total = 0
            for m in older_msgs:
                part = f"{m['role'].upper()}: {m['content']}"
                if older_total + len(part) > max_input_chars:
                    older_parts.insert(0, "[... earliest conversation truncated ...]\n")
                    break
                older_parts.insert(0, part)
                older_total += len(part)
            conversation_text = "\n".join(older_parts)
            summary_prompt = (
                "Summarize the following conversation into a concise but complete briefing. "
                "Preserve all key facts, decisions, code, file paths, and conclusions. "
                "Write it as a compact context block, not as a narrative:\n\n" + conversation_text
            )
            try:
                summary, _ = self._backend.call(
                    [{"role": "user", "content": summary_prompt}],
                    stream=False,
                )
                # Sanity check: if summary is too short or looks like a chat response, discard it
                if not summary or len(summary) < 100 or summary.strip().endswith("?"):
                    summary = None
            except Exception as e:
                self._log("system", f"[/compact summary failed: {e}]")
                summary = None

        # Rebuild history
        synths = [m for m in self.history if self._is_synthetic_embed(m)]
        self.history.clear()
        self.history.extend(sys_msgs)
        if summary:
            self.history.append({"role": "user", "content": f"[Conversation summary]\n{summary}"})
            self.history.append({"role": "assistant", "content": "Understood. Ready to continue."})
            self._log("system", f"[/compact summary]\n{summary}")
            agent_print(f"Summary of older messages:\n{summary}\n")
        else:
            # Summarization failed or produced garbage — drop older messages with a note
            self.history.append({"role": "user", "content": "[Earlier conversation was compacted but could not be summarized. Key context may be lost.]"})
            self.history.append({"role": "assistant", "content": "Understood. I'll work with the remaining context."})
            self._log("system", "[/compact: summary failed or too short, older messages dropped]")
            agent_print("[Could not generate a useful summary — older messages dropped, recent context preserved]\n")

        # Always append recent messages verbatim
        self.history.extend(recent_msgs)
        # Synthetic embed messages survive compaction verbatim (no-eviction
        # decision, VISION-NATIVE.md): captured before the clear (line above),
        # reappended here so the pixels stay in context.
        self.history.extend(synths)

        agent_print(f"[Compacted: {len(older_msgs)} older messages {'summarized' if summary else 'dropped'}, {len(recent_msgs)} recent messages kept]\n")
        self.show_ctx()
        agent_print("[\u26a0 Note: Context usage above is estimated. It will adjust to actual after your next message.]\n")
        self._do_autosave()

    def do_attach(self, args_str):
        args_str = args_str.strip()
        if not args_str:
            agent_print("[Usage: /attach <path|glob|dir> [L<start>-<end>]]\n")
            return
        m = re.match(r'''["'](.+?)["']\s*(.*)''', args_str)
        if m:
            path, rest = m.group(1), m.group(2)
        else:
            parts = args_str.split()
            path, rest = parts[0], " ".join(parts[1:])
        path = os.path.expanduser(path)
        if not os.path.isabs(path):
            path = os.path.join(self.workdir, path)
        line_range = rest.strip() or None
        import glob as _glob
        files, is_multi = [], False
        if os.path.isdir(path):
            if line_range:
                agent_print("[Line ranges only work with single files]\n")
                return
            for root, _, fnames in os.walk(path):
                for fn in sorted(fnames):
                    if os.path.splitext(fn)[1].lower() not in SKIP_EXT:
                        files.append(os.path.join(root, fn))
            is_multi = True
        elif "*" in path or "?" in path:
            if line_range:
                agent_print("[Line ranges only work with single files]\n")
                return
            files = sorted(_glob.glob(path, recursive=True))
            is_multi = True
        elif os.path.isfile(path):
            files = [path]
        else:
            expanded = _glob.glob(path, recursive=True)
            if expanded:
                if line_range:
                    agent_print("[Line ranges only work with single files]\n")
                    return
                files = sorted(expanded)
                is_multi = True
            else:
                agent_print(f"[File not found: {path}]\n")
                return
        if not files:
            agent_print(f"[No files found: {path}]\n")
            return
        limit = self.ctx_size * 3
        parts, total_chars, skipped, file_info = [], 0, 0, []
        for fpath in files:
            try:
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    all_lines = f.readlines()
            except Exception:
                skipped += 1
                continue
            rel = os.path.relpath(fpath, self.workdir)
            content_raw = "".join(all_lines)
            lines_count = content_raw.count("\n") + (1 if content_raw and not content_raw.endswith("\n") else 0)
            file_info.append((rel, lines_count))
            if not is_multi and line_range:
                rm = re.match(r'[Ll](\d+)-(\d+)', line_range)
                if rm:
                    start, end = int(rm.group(1)) - 1, int(rm.group(2))
                    selected = all_lines[start:end]
                    content = f"[File: {rel} L{start+1}-{end}]\n{''.join(selected)}"
                    agent_print(f"[Attached: {rel} lines {start+1}-{end} ({len(selected)} lines)]\n")
                    self.pending_content.append(content)
                    return
                else:
                    agent_print(f"[Bad range format, use L10-50]\n")
                    return
            if total_chars + len(content_raw) > limit:
                remaining = limit - total_chars
                if remaining > 0:
                    content_raw = content_raw[:remaining]
                    file_info[-1] = (rel + " (truncated)", lines_count)
                else:
                    skipped += 1
                    continue
            total_chars += len(content_raw)
            parts.append(f"[File: {rel}]\n{content_raw}")
        if not parts:
            agent_print(f"[No readable files found in {path}]\n")
            return
        content = "\n".join(parts)
        self.pending_content.append(content)
        if is_multi:
            lines = [f"  {name} ({cnt} lines)" for name, cnt in file_info]
            suffix = f"\n  ... {skipped} file(s) skipped" if skipped else ""
            agent_print(f"[Attached {len(parts)} file(s) from {path}{suffix}]")
            for line in lines:
                tool_print(line)
            agent_print()
        else:
            rel, cnt = file_info[0]
            trunc_note = " (truncated)" if total_chars >= limit else ""
            agent_print(f"[Attached: {rel} ({cnt} lines){trunc_note}]\n")

    def do_search(self, args_str):
        import glob as _glob
        args_str = args_str.strip()
        if not args_str:
            agent_print("[Usage: /search <pattern> <glob_or_path>]\n")
            return
        parts = args_str.split(None, 1)
        if len(parts) < 2:
            agent_print("[Usage: /search <pattern> <glob_or_path>]\n")
            return
        pattern, target = parts[0], parts[1]
        if (target.startswith('"') and target.endswith('"')) or (target.startswith("'") and target.endswith("'")):
            target = target[1:-1]
        target = os.path.expanduser(target)
        if not os.path.isabs(target):
            target = os.path.join(self.workdir, target)
        files = []
        if os.path.isdir(target):
            for root, _, fnames in os.walk(target):
                for fn in fnames:
                    files.append(os.path.join(root, fn))
        elif "*" in target or "?" in target:
            files = _glob.glob(target, recursive=True)
        elif os.path.isfile(target):
            files = [target]
        else:
            files = _glob.glob(os.path.join(".", target), recursive=True)
        if not files:
            agent_print(f"[No files matched: {target}]\n")
            return
        try:
            rx = re.compile(pattern)
        except re.error as e:
            agent_print(f"[Bad pattern: {e}]\n")
            return
        matches = []
        for fpath in sorted(files):
            try:
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    for lineno, line in enumerate(f, 1):
                        if rx.search(line):
                            matches.append(f"{fpath}:{lineno}: {line.rstrip()}")
                            if len(matches) >= 200:
                                break
            except Exception:
                pass
            if len(matches) >= 200:
                break
        if not matches:
            agent_print(f"[No matches for '{pattern}' in {target}]\n")
            return
        total = len(matches)
        if total > 50:
            matches = matches[:50]
            suffix = f"\n... ({total - 50} more matches)"
        else:
            suffix = ""
        output = "\n".join(matches) + suffix
        snippet = f"[Search: '{pattern}' in {target}]\n{output}"
        self.pending_content.append(snippet)
        agent_print(f"[{total} match(es){' (showing 50)' if total > 50 else ''} — staged]\n")

    def do_peek(self, args_str):
        raw = args_str.strip()
        if (raw.startswith('"') and raw.endswith('"')) or (raw.startswith("'") and raw.endswith("'")):
            raw = raw[1:-1]
        path = os.path.expanduser(raw)
        if not os.path.isabs(path):
            path = os.path.join(self.workdir, path)
        if not path:
            agent_print("[Usage: /peek <path>]\n")
            return
        if not os.path.isfile(path):
            agent_print(f"[File not found: {path}]\n")
            return
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
            n = 20
            if len(lines) <= n * 2:
                content = "".join(lines)
            else:
                content = "".join(lines[:n]) + f"\n... ({len(lines) - n*2} lines) ...\n" + "".join(lines[-n:])
            snippet = f"[Peek: {os.path.basename(path)} ({len(lines)} lines total)]\n{content}"
            self.pending_content.append(snippet)
            agent_print(f"[Peeked: {path} ({len(lines)} lines) — staged]\n")
        except Exception as e:
            agent_print(f"[Peek failed: {e}]\n")

    def do_cat(self, args_str):
        """Dump file content to console like Unix cat. Shows error for non-text files."""
        raw = args_str.strip()
        if (raw.startswith('"') and raw.endswith('"')) or (raw.startswith("'") and raw.endswith("'")):
            raw = raw[1:-1]
        path = os.path.expanduser(raw)
        if not os.path.isabs(path):
            path = os.path.join(self.workdir, path)
        if not path:
            agent_print("[Usage: /cat <path>]\n")
            return
        if not os.path.isfile(path):
            agent_print(f"[File not found: {path}]\n")
            return
        # Check extension against known binary types
        _, ext = os.path.splitext(path)
        if ext.lower() in SKIP_EXT:
            agent_print(f"[Error: {os.path.basename(path)} appears to be a binary file ({ext}) — use /attach-bin instead]\n")
            return
        try:
            with open(path, "rb") as f:
                raw_bytes = f.read(8192)
            # Check for null bytes (strong indicator of binary content)
            if b"\x00" in raw_bytes:
                agent_print(f"[Error: {os.path.basename(path)} contains binary data — use /attach-bin instead]\n")
                return
            # Try decoding as UTF-8
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
            tool_print(content, end="" if content.endswith("\n") else "\n")
        except UnicodeDecodeError:
            agent_print(f"[Error: {os.path.basename(path)} is not a valid text file (UTF-8 decode failed) — use /attach-bin instead]\n")
        except Exception as e:
            agent_print(f"[Error reading {path}: {e}]\n")

    def do_ls(self, args_str):
        raw = args_str.strip()
        if (raw.startswith('"') and raw.endswith('"')) or (raw.startswith("'") and raw.endswith("'")):
            raw = raw[1:-1]
        path = os.path.expanduser(raw or ".")
        if not os.path.isabs(path):
            path = os.path.join(self.workdir, path)
        if not os.path.isdir(path):
            if os.path.isfile(path):
                agent_print(f"[Not a directory: {path} (use /peek or /attach)]\n")
            else:
                agent_print(f"[Not found: {path}]\n")
            return
        try:
            entries = sorted(os.listdir(path))
        except Exception as e:
            agent_print(f"[List failed: {e}]\n")
            return
        if not entries:
            agent_print(f"[Empty directory: {path}]\n")
            return
        dirs, files = [], []
        for name in entries:
            full = os.path.join(path, name)
            dirs.append(name + "/") if os.path.isdir(full) else files.append(name)
        lines = (dirs or []) + (files or [])
        agent_print(f"[{path}] ({len(dirs)} dirs, {len(files)} files)")
        for line in lines:
            tool_print(f"  {line}")
        agent_print()

    def do_tree(self, args_str):
        """Show directory tree. Use 'plain' for flat relative paths."""
        raw = args_str.strip()
        plain = raw.lower() == "plain"
        path = self.workdir
        # Skip common noise directories
        skip_dirs = {".git", "__pycache__", "node_modules", ".uhu", ".venv", "venv", ".idea", ".vs"}
        try:
            if plain:
                # Flat list of relative paths
                entries = []
                for root, dirs, files in os.walk(path):
                    dirs[:] = [d for d in dirs if d not in skip_dirs]
                    for f in files:
                        full = os.path.join(root, f)
                        rel = os.path.relpath(full, path).replace("\\", "/")
                        entries.append(rel)
                entries.sort()
                if not entries:
                    agent_print("[Empty directory]\n")
                    return
                agent_print(f"[{path}] ({len(entries)} files, plain)")
                for e in entries:
                    tool_print(f"  {e}")
                agent_print()
            else:
                # Hierarchical tree
                lines = []
                dir_count = 0
                file_count = 0

                def _build_tree(cur_path, prefix):
                    nonlocal dir_count, file_count
                    try:
                        entries = sorted(os.listdir(cur_path))
                    except PermissionError:
                        lines.append(f"{prefix}[permission denied]")
                        return
                    dirs = []
                    files = []
                    for name in entries:
                        full = os.path.join(cur_path, name)
                        if os.path.isdir(full):
                            if name not in skip_dirs:
                                dirs.append(name)
                        else:
                            files.append(name)
                    items = [(d + "/", True) for d in dirs] + [(f, False) for f in files]
                    for i, (name, is_dir) in enumerate(items):
                        is_last = (i == len(items) - 1)
                        connector = "└── " if is_last else "├── "
                        lines.append(f"{prefix}{connector}{name}")
                        if is_dir:
                            dir_count += 1
                            extension = "    " if is_last else "│   "
                            _build_tree(os.path.join(cur_path, name), prefix + extension)
                        else:
                            file_count += 1

                lines.append(os.path.basename(path) + "/")
                _build_tree(path, "")
                agent_print(f"[{path}] ({dir_count} dirs, {file_count} files)")
                for line in lines:
                    tool_print(f"  {line}")
                agent_print()
        except Exception as e:
            agent_print(f"[Tree failed: {e}]\n")

    def do_md(self, args_str):
        raw = args_str.strip()
        if (raw.startswith('"') and raw.endswith('"')) or (raw.startswith("'") and raw.endswith("'")):
            raw = raw[1:-1]
        path = os.path.expanduser(raw)
        if not path:
            agent_print("[Usage: /md <path>]\n")
            return
        if not os.path.isabs(path):
            path = os.path.join(self.workdir, path)
        if os.path.isdir(path):
            agent_print(f"[Already exists: {path}]\n")
            return
        try:
            os.makedirs(path, exist_ok=True)
            agent_print(f"[Created: {path}]\n")
        except Exception as e:
            agent_print(f"[mkdir failed: {e}]\n")

    def do_attach_bin(self, args_str):
        """Attach a binary file reference (not content) to the next message."""
        raw = _unquote_path(args_str.strip())
        if not raw:
            agent_print("[Usage: /attach-bin <path>]\n")
            return
        path = os.path.expanduser(raw)
        if not os.path.isabs(path):
            path = os.path.join(self.workdir, path)
        path = os.path.normpath(path)
        if not os.path.isfile(path):
            agent_print(f"[File not found: {path}]\n")
            return
        ext = os.path.splitext(path)[1].lower()
        mime = MIME_TYPES.get(ext)
        if not mime:
            agent_print(f"[Unknown binary type: {ext} — supported: {', '.join(sorted(set(MIME_TYPES.keys())))}]\n")
            return
        size = os.path.getsize(path)
        if size < 1024:
            size_str = f"{size} B"
        elif size < 1024 * 1024:
            size_str = f"{size / 1024:.1f} KB"
        else:
            size_str = f"{size / (1024 * 1024):.1f} MB"
        rel = os.path.relpath(path, self.workdir)
        ref = (
            f"[Binary file: {rel}]\n"
            f"  Path: {path}\n"
            f"  Type: {mime}\n"
            f"  Size: {size_str} ({size} bytes)\n"
            f"  Extension: {ext}"
        )
        if mime.startswith("image/"):
            if self.vision_native:
                ref += (
                    f"\n  This is an image — native multimodal mode is on, so call the "
                    f"`embed-bin` tool with this path to load it into your context."
                )
            else:
                ref += (
                    f"\n  This is an image the model CANNOT see directly — it is a file on disk. "
                    f"To analyze it, call the image-analysis tool with this path. "
                    f"Do NOT ask the user to re-attach it."
                )
        self.pending_content.append(ref)
        agent_print(f"[Binary reference attached: {rel} ({mime}, {size_str})]\n")

    def do_embed_bin(self, args_str):
        """Embed an image file directly into the next message for vision models."""
        import base64
        raw = _unquote_path(args_str.strip())
        if not raw:
            agent_print("[Usage: /embed-bin <path>]\n")
            return
        path = os.path.expanduser(raw)
        if not os.path.isabs(path):
            path = os.path.join(self.workdir, path)
        path = os.path.normpath(path)
        if not os.path.isfile(path):
            agent_print(f"[File not found: {path}]\n")
            return
        ext = os.path.splitext(path)[1].lower()
        mime = MIME_TYPES.get(ext)
        if not mime:
            agent_print(f"[Unknown binary type: {ext} — supported: {', '.join(sorted(set(MIME_TYPES.keys())))}]\n")
            return
        if mime not in IMAGE_MIME_TYPES:
            agent_print(f"[Not an image type: {mime} — /embed-bin only supports image types for vision models]\n")
            return
        # size check + optional downscale (vision_mode.max_side) + base64 —
        # shared with the embed-bin tool via embed_utils so both paths embed
        # identical bytes (Step 7).
        from .tools.embed_utils import read_for_embed
        b64, size, _, err = read_for_embed(path, self.workdir)
        if err:
            agent_print(f"[{err}]\n")
            return
        if size < 1024:
            size_str = f"{size} B"
        elif size < 1024 * 1024:
            size_str = f"{size / 1024:.1f} KB"
        else:
            size_str = f"{size / (1024 * 1024):.1f} MB"
        filename = os.path.basename(path)
        self.pending_embeds.append({"filename": filename, "mime": mime, "size": size, "base64": b64,
                                    "path": path})
        agent_print(f"[Image embedded: {filename} ({mime}, {size_str}) — type your message or press Enter to send as-is]\n")

    def do_revert_bin(self, args_str):
        """Strip embedded binaries from history (REVERT-BIN.md) — manual
        poison cure for a 400 hard-reject brick. Parses the arg and
        delegates to the session-side history surgery (ChatSession.revert_bin
        — distinct name so this parser is not shadowed in the MRO)."""
        arg = args_str.strip().lower()
        if arg and arg not in ("all", "-a"):
            agent_print("[Usage: /revert-bin [all] — remove embedded binaries from history "
                        "(last embed-bearing message, or every message with 'all')]\n")
            return
        self.revert_bin(all=(arg == "all"))

    def do_memorize(self, args_str):
        """Add an entry to permanent memory."""
        from .memory import add_memory_entry, check_memory_size, get_memory_config

        args = args_str.strip()
        if not args:
            agent_print("Usage: /memorize [project|agent] <text>")
            agent_print("  /memorize Use pytest for testing        → adds to project memory")
            agent_print("  /memorize project Use pytest for testing → adds to project memory")
            agent_print("  /memorize agent Always respond in Russian → adds to agent memory\n")
            return

        # Determine scope
        scope = "project"
        text = args
        if args.startswith("project "):
            scope = "project"
            text = args[len("project "):].strip()
        elif args.startswith("agent "):
            scope = "agent"
            text = args[len("agent "):].strip()

        if not text:
            agent_print("[Error: no text to memorize]\n")
            return

        path, section, was_new = add_memory_entry(scope, self.workdir, text)
        label = "Project" if scope == "project" else "Agent"
        if was_new:
            agent_print(f"[{label} memory created: {path}]")
        else:
            agent_print(f"[{label} memory updated: {path}]")
        agent_print(f"  Added to ## {section}: {text}")

        # Size warning
        line_count, warn_level = check_memory_size(scope, self.workdir)
        cfg = get_memory_config(self.workdir)
        if warn_level == 1:
            agent_print(f"  ⚠ Memory is getting large ({line_count}/{cfg['max_lines']} lines). Consider /compact memory.")
        elif warn_level == 2:
            agent_print(f"  ⚠ Memory is at capacity ({line_count}/{cfg['max_lines']} lines). Use /compact memory to free space.")
        agent_print()

    def do_timeout(self, args_str):
        """Show or set the active model-call timeout for this session.

        Only the active mode's timeout is touched: streaming uses
        STREAM_CHUNK_TIMEOUT (idle gap between chunks), blocking uses
        NON_STREAM_TIMEOUT (total call cap). No persistence.
        """
        backend = getattr(self, '_backend', None)
        if backend is None:
            agent_print("[No backend available]\n")
            return
        sub = args_str.strip().lower()
        active = "streaming" if self.stream else "blocking"
        attr = "STREAM_CHUNK_TIMEOUT" if self.stream else "NON_STREAM_TIMEOUT"
        default = getattr(type(backend), attr)
        current = getattr(backend, attr)

        if sub == "":
            agent_print(f"[timeout: {active} mode — {current}s (default {default}s)]\n")
            return
        if sub == "reset":
            setattr(backend, attr, default)
            agent_print(f"[timeout reset to default: {default}s ({active} mode)]\n")
            return
        try:
            val = int(sub)
        except ValueError:
            agent_print(f"[Invalid timeout: {sub!r} — use a number of seconds, or /timeout reset]\n")
            return
        if val <= 0:
            agent_print("[Timeout must be a positive number of seconds]\n")
            return
        setattr(backend, attr, val)
        agent_print(f"[timeout set to {val}s ({active} mode)]\n")

    def do_max_rounds(self, args_str):
        """Show or set the max feedback-loop rounds per message for this session.

        /max-rounds          → show current setting and defaults
        /max-rounds N        → set to N for this session (1-20)
        /max-rounds reset    → back to per-mode defaults (3 interactive, 7 one-shot)

        No persistence — affects every subsequent _send() until changed.
        """
        sub = args_str.strip()
        current = getattr(self, "max_rounds", None)
        if sub == "":
            shown = str(current) if current else "per-mode defaults (3 interactive, 7 one-shot)"
            agent_print(f"[max-rounds: {shown}]\n")
            return
        if sub.lower() == "reset":
            self.max_rounds = None
            agent_print("[max-rounds reset to per-mode defaults (3 interactive, 7 one-shot)]\n")
            return
        try:
            val = int(sub)
        except ValueError:
            agent_print(f"[Invalid value: {sub!r} — use a number 1-20, or /max-rounds reset]\n")
            return
        if not (1 <= val <= 20):
            agent_print("[max-rounds must be between 1 and 20]\n")
            return
        self.max_rounds = val
        agent_print(f"[max-rounds set to {val} (this session)]\n")

    def do_temperature(self, args_str):
        """Show or set the sampling temperature for this session.

        Applies to both API types: native Ollama (options.temperature) and
        OpenAI-compatible (top-level temperature param). No persistence.
        """
        backend = getattr(self, '_backend', None)
        if backend is None:
            agent_print("[No backend available]\n")
            return
        sub = args_str.strip()
        current = getattr(backend, "temperature", None)
        if sub == "":
            shown = current if current is not None else "provider default"
            agent_print(f"[temperature: {shown}]\n")
            return
        if sub.lower() == "reset":
            default = MODEL_TEMPERATURE if self._api_type == "ollama" else None
            self._temperature = default
            backend.temperature = default
            shown = default if default is not None else "provider default"
            agent_print(f"[temperature reset to default: {shown}]\n")
            return
        try:
            val = float(sub)
        except ValueError:
            agent_print(f"[Invalid temperature: {sub!r} — use a number between 0.0 and 2.0, or /temperature reset]\n")
            return
        if not (0.0 <= val <= 2.0):
            agent_print("[Temperature must be between 0.0 and 2.0]\n")
            return
        val = round(val, 3)
        self._temperature = val
        backend.temperature = val
        agent_print(f"[temperature set to {val}]\n")

    def do_think_level(self, args_str):
        """Show or set the thinking effort level for this session.

        Applies to both API types: native Ollama (top-level think param —
        bool False for "off", level string otherwise) and OpenAI-compatible
        (reasoning_effort; "none" for "off"). None = omit → model default.
        """
        backend = getattr(self, '_backend', None)
        if backend is None:
            agent_print("[No backend available]\n")
            return
        sub = args_str.strip().lower()
        current = getattr(backend, "think_level", None)
        if sub == "":
            shown = current if current is not None else "model default"
            agent_print(f"[think level: {shown}]\n")
            return
        if sub == "reset":
            self._think_level = None
            backend.think_level = None
            agent_print("[think level reset to model default]\n")
            return
        if sub not in ("off", "low", "medium", "high", "max"):
            agent_print("[Invalid level: use off, low, medium, high, max, or /think-level reset]\n")
            return
        self._think_level = sub
        backend.think_level = sub
        api_note = "think" if self._api_type == "ollama" else "reasoning_effort"
        agent_print(f"[think level set to {sub} (sends {api_note})]\n")

    def do_top_p(self, args_str):
        """Show or set the top-p (nucleus) sampling for this session.

        Applies to both API types: native Ollama (options.top_p) and
        OpenAI-compatible (top-level top_p param). No persistence.
        """
        backend = getattr(self, '_backend', None)
        if backend is None:
            agent_print("[No backend available]\n")
            return
        sub = args_str.strip()
        current = getattr(backend, "top_p", None)
        if sub == "":
            shown = current if current is not None else "model default"
            agent_print(f"[top-p: {shown}]\n")
            return
        if sub.lower() == "reset":
            self._top_p = None
            backend.top_p = None
            agent_print("[top-p reset to model default]\n")
            return
        try:
            val = float(sub)
        except ValueError:
            agent_print(f"[Invalid top-p: {sub!r} — use a number between 0.0 and 1.0, or /top-p reset]\n")
            return
        if not (0.0 <= val <= 1.0):
            agent_print("[Top-p must be between 0.0 and 1.0]\n")
            return
        val = round(val, 3)
        self._top_p = val
        backend.top_p = val
        agent_print(f"[top-p set to {val}]\n")

    def do_top_k(self, args_str):
        """Show or set the top-k sampling for this session.

        Applies to both API types: native Ollama (options.top_k) and
        OpenAI-compatible (extra_body.top_k for llama.cpp-style servers).
        No persistence.
        """
        backend = getattr(self, '_backend', None)
        if backend is None:
            agent_print("[No backend available]\n")
            return
        sub = args_str.strip()
        current = getattr(backend, "top_k", None)
        if sub == "":
            shown = current if current is not None else "model default"
            agent_print(f"[top-k: {shown}]\n")
            return
        if sub.lower() == "reset":
            self._top_k = None
            backend.top_k = None
            agent_print("[top-k reset to model default]\n")
            return
        try:
            val = int(sub)
        except ValueError:
            agent_print(f"[Invalid top-k: {sub!r} — use an integer 0-200, or /top-k reset]\n")
            return
        if not (0 <= val <= 200):
            agent_print("[Top-k must be between 0 and 200]\n")
            return
        self._top_k = val
        backend.top_k = val
        agent_print(f"[top-k set to {val}]\n")

    def do_min_p(self, args_str):
        """Show or set the min-p sampling for this session.

        Native Ollama API only (options.min_p) — OpenAI-compatible backends
        have no min_p param. No persistence.
        """
        backend = getattr(self, '_backend', None)
        if backend is None:
            agent_print("[No backend available]\n")
            return
        if self._api_type != "ollama":
            agent_print("[min-p applies to the native Ollama API only (OpenAI-compatible endpoints have no min_p param)]\n")
            return
        sub = args_str.strip()
        current = getattr(backend, "min_p", None)
        if sub == "":
            shown = current if current is not None else "model default"
            agent_print(f"[min-p: {shown}]\n")
            return
        if sub.lower() == "reset":
            self._min_p = None
            backend.min_p = None
            agent_print("[min-p reset to model default]\n")
            return
        try:
            val = float(sub)
        except ValueError:
            agent_print(f"[Invalid min-p: {sub!r} — use a number between 0.0 and 1.0, or /min-p reset]\n")
            return
        if not (0.0 <= val <= 1.0):
            agent_print("[Min-p must be between 0.0 and 1.0]\n")
            return
        val = round(val, 3)
        self._min_p = val
        backend.min_p = val
        agent_print(f"[min-p set to {val}]\n")

    def do_presence_penalty(self, args_str):
        """Show or set the presence penalty for this session.

        Applies to both API types: native Ollama (options.presence_penalty)
        and OpenAI-compatible (top-level presence_penalty param).
        No persistence.
        """
        backend = getattr(self, '_backend', None)
        if backend is None:
            agent_print("[No backend available]\n")
            return
        sub = args_str.strip()
        current = getattr(backend, "presence_penalty", None)
        if sub == "":
            shown = current if current is not None else "model default"
            agent_print(f"[presence-penalty: {shown}]\n")
            return
        if sub.lower() == "reset":
            self._presence_penalty = None
            backend.presence_penalty = None
            agent_print("[presence-penalty reset to model default]\n")
            return
        try:
            val = float(sub)
        except ValueError:
            agent_print(f"[Invalid presence-penalty: {sub!r} — use a number between -2.0 and 2.0, or /presence-penalty reset]\n")
            return
        if not (-2.0 <= val <= 2.0):
            agent_print("[Presence penalty must be between -2.0 and 2.0]\n")
            return
        val = round(val, 2)
        self._presence_penalty = val
        backend.presence_penalty = val
        agent_print(f"[presence-penalty set to {val}]\n")

    def do_repeat_penalty(self, args_str):
        """Show or set the repetition penalty for this session.

        Native Ollama API only (options.repeat_penalty) — OpenAI-compatible
        backends have no repeat_penalty param (llama.cpp sampler). No
        persistence.
        """
        backend = getattr(self, '_backend', None)
        if backend is None:
            agent_print("[No backend available]\n")
            return
        if self._api_type != "ollama":
            agent_print("[repeat-penalty applies to the native Ollama API only (OpenAI-compatible endpoints have no repeat_penalty param)]\n")
            return
        sub = args_str.strip()
        current = getattr(backend, "repeat_penalty", None)
        if sub == "":
            shown = current if current is not None else "model default"
            agent_print(f"[repeat-penalty: {shown}]\n")
            return
        if sub.lower() == "reset":
            self._repeat_penalty = None
            backend.repeat_penalty = None
            agent_print("[repeat-penalty reset to model default]\n")
            return
        try:
            val = float(sub)
        except ValueError:
            agent_print(f"[Invalid repeat-penalty: {sub!r} — use a number between 0.5 and 2.0, or /repeat-penalty reset]\n")
            return
        if not (0.5 <= val <= 2.0):
            agent_print("[Repeat penalty must be between 0.5 and 2.0]\n")
            return
        val = round(val, 3)
        self._repeat_penalty = val
        backend.repeat_penalty = val
        agent_print(f"[repeat-penalty set to {val}]\n")

    def do_auto(self, args_str):
        sub = args_str.strip().lower()
        if sub == "reset":
            self.auto_all = False
            self.auto_writes.clear()
            self.auto_run_prefixes.clear()
            agent_print("[All session auto-approvals cleared]\n")
            return
        if sub == "reset always":
            self.always_writes.clear()
            self.always_runs.clear()
            self._save_coder_config()
            agent_print("[All persistent (always) approvals cleared]\n")
            return
        if sub == "reset all":
            self.auto_all = False
            self.auto_writes.clear()
            self.auto_run_prefixes.clear()
            self.always_writes.clear()
            self.always_runs.clear()
            self._save_coder_config()
            agent_print("[All session and persistent approvals cleared]\n")
            return
        if sub in ("on", "true", "1"):
            self.auto_all = True
        elif sub in ("off", "false", "0"):
            self.auto_all = False
        elif sub == "":
            self.auto_all = not self.auto_all
        else:
            agent_print(f"[Unknown /auto option: {sub} — use: /auto, /auto on, /auto off, /auto reset]\n")
            return
        status = "ON" if self.auto_all else "OFF"
        agent_print(f"[auto-all: {status}]")
        if self.auto_writes:
            agent_print(f"  Auto-writes ({len(self.auto_writes)}):")
            for p in sorted(self.auto_writes):
                tag = " (always)" if p in self.always_writes else ""
                tool_print(f"    {p}{tag}")
        if self.auto_run_prefixes:
            agent_print(f"  Auto-run commands ({len(self.auto_run_prefixes)}):")
            for p in sorted(self.auto_run_prefixes):
                tag = " (always)" if p in self.always_runs else ""
                tool_print(f"    {p}{tag}")
        if self.always_writes and not self.auto_writes:
            agent_print(f"  Always-writes ({len(self.always_writes)}):")
            for p in sorted(self.always_writes):
                tool_print(f"    {p}")
        if self.always_runs and not self.auto_run_prefixes:
            agent_print(f"  Always-run commands ({len(self.always_runs)}):")
            for p in sorted(self.always_runs):
                tool_print(f"    {p}")
        if not self.auto_writes and not self.auto_run_prefixes and not self.always_writes and not self.always_runs:
            agent_print("  (no specific auto-approvals)")
        agent_print(f"  Config: {self._coder_config_path()}")
        agent_print()

    def do_migrate(self):
        """Migrate workdir config/secrets to ~/.uhu — copy, never move.

        Copies (refusing to overwrite): .ollama_agent.json → ~/.uhu/,
        gs-cred.json → ~/.uhu/.secrets/, ollama.com_cookies.txt →
        ~/.uhu/.secrets/.cookies/. Creates a starter .env if missing.
        Scans config for inline tokens and prints env-var hints.
        """
        import shutil
        from .home import uhu_home
        from .secrets import secrets_dir, dotenv_path
        home = uhu_home()
        sec = secrets_dir()
        cookies_dir = os.path.join(sec, ".cookies")
        os.makedirs(cookies_dir, exist_ok=True)
        os.makedirs(os.path.join(home, "skills"), exist_ok=True)

        plan = [
            (os.path.join(self.workdir, ".ollama_agent.json"),
             os.path.join(home, ".ollama_agent.json"), "config"),
            (os.path.join(self.workdir, "gs-cred.json"),
             os.path.join(sec, "gs-cred.json"), "Google Calendar credentials"),
            (os.path.join(self.workdir, "ollama.com_cookies.txt"),
             os.path.join(cookies_dir, "ollama.com_cookies.txt"), "ollama.com cookies"),
        ]
        copied, skipped = [], []
        for src, dst, label in plan:
            if not os.path.isfile(src):
                continue
            if os.path.isfile(dst):
                skipped.append(f"  {label}: {dst} already exists — NOT overwritten")
                continue
            try:
                shutil.copy2(src, dst)
                copied.append(f"  {label}: {src} → {dst}")
            except OSError as e:
                agent_print(f"[Error copying {label}: {e}]")
        if not copied and not skipped:
            agent_print("[Nothing to migrate — no config/secrets found in workdir]")
        for line in copied:
            tool_print(f"[Copied]{line}")
        for line in skipped:
            tool_print(f"[Skipped]{line}")

        # Starter .env — never overwrite, never auto-copy inline tokens into it
        env_path = dotenv_path()
        if not os.path.isfile(env_path):
            try:
                with open(env_path, "w", encoding="utf-8") as f:
                    f.write(
                        "# uhu secrets environment — KEY=VALUE pairs\n"
                        "# Loaded at startup; OS environment variables take precedence.\n"
                        "# Example:\n"
                        "# GITHUB_MCP_TOKEN=ghp_xxx\n"
                    )
                agent_print(f"[Created starter .env: {env_path}]")
            except OSError as e:
                agent_print(f"[Could not create .env: {e}]")

        # Scan config for inline tokens that look like real secrets
        try:
            from .tools._config import load_config
            cfg = load_config(self.workdir)
            for name, server in (cfg.get("mcpServers") or {}).items():
                if not isinstance(server, dict):
                    continue
                auth = (server.get("headers") or {}).get("Authorization", "")
                if (isinstance(auth, str) and auth.startswith("Bearer ")
                        and len(auth) > 20 and "YOUR_" not in auth and "${" not in auth):
                    agent_print(
                        f"[⚠ mcpServers.{name}.headers.Authorization contains an inline token — "
                        f'consider "auth_token_env": "<ENV_VAR>" + entry in {env_path}]'
                    )
        except Exception:
            pass
        agent_print()

    # ── Command dispatch table ──────────────────────────────────────────
    # Replaces the if-elif chain in session.run() with a declarative table.
    # Exact matches are checked first, then prefix matches (sorted by prefix
    # length DESCENDING to prevent collisions: /attach-bin before /attach).

    _EXACT_COMMANDS = {
        "exit": "_cmd_exit", "/exit": "_cmd_exit", "/bye": "_cmd_exit", "bye": "_cmd_exit",
        "reset": "_cmd_reset", "/reset": "_cmd_reset",
        "history": "_cmd_history", "/history": "_cmd_history",
        "/v": "_cmd_version", "/ver": "_cmd_version", "/version": "_cmd_version",
        "/sober": "_cmd_sober", "/diff": "_cmd_diff", "/help": "_cmd_help",
        "/nudge": "_cmd_nudge",
        "/m": "_cmd_multiline", "/multiline": "_cmd_multiline",
        "/sessions": "_cmd_sessions", "/skills": "_cmd_skills", "/jobs": "_cmd_jobs",
        "/migrate": "_cmd_migrate",
        "/compact": "_cmd_compact",
        "/pid": "_cmd_pid",
         "/timeout": "_cmd_timeout",
        "/temperature": "_cmd_temperature",
        "/top-p": "_cmd_top_p",
        "/top-k": "_cmd_top_k",
        "/min-p": "_cmd_min_p",
        "/presence-penalty": "_cmd_presence_penalty",
        "/repeat-penalty": "_cmd_repeat_penalty",
        "/think-level": "_cmd_think_level",
        "/max-rounds": "_cmd_max_rounds",
        "/sound": "_cmd_sound",
        "/llm": "_cmd_llm",
        "workdir": "_cmd_workdir", "/workdir": "_cmd_workdir",
     }
    _PREFIX_COMMANDS = [
        ("/llm ", "_cmd_llm", 5),
        ("/timeout ", "_cmd_timeout", 8),
        ("/temperature ", "_cmd_temperature", 13),
        ("/top-p ", "_cmd_top_p", 6),
        ("/top-k ", "_cmd_top_k", 6),
        ("/min-p ", "_cmd_min_p", 6),
        ("/presence-penalty ", "_cmd_presence_penalty", 17),
        ("/repeat-penalty ", "_cmd_repeat_penalty", 16),
        ("/vision-mode", "_cmd_vision_mode", 15),
        ("/vision-native", "_cmd_vision_mode", 15),  # alias
        ("/think-level ", "_cmd_think_level", 13),
        ("/max-rounds ", "_cmd_max_rounds", 12),
        ("/attach-bin", "_cmd_attach_bin", 11),
        ("/embed-bin", "_cmd_embed_bin", 10),
        ("/revert-bin", "_cmd_revert_bin", 11),
        ("/memorize", "_cmd_memorize", 9),
        ("/compact ", "_cmd_compact", 8),
        ("/restore", "_cmd_restore", 8),
        ("/attach", "_cmd_attach", 7),
        ("/search", "_cmd_search", 7),
        ("/auto-compact", "_cmd_auto_compact", 13),
        ("/auto", "_cmd_auto", 5),
        ("/peek", "_cmd_peek", 5),
        ("/cat", "_cmd_cat", 4),
        ("/tree", "_cmd_tree", 5),
        ("/save", "_cmd_save", 5),
        ("/ls", "_cmd_ls", 3),
        ("/md", "_cmd_md", 3),
        ("/workdir ", "_cmd_workdir", 9),
    ]

    def _dispatch_command(self, user_input):
        """Try to dispatch user_input as a slash command.

        Returns:
            DISPATCH_CONTINUE if a command was handled (continue the loop).
            DISPATCH_BREAK if the session should exit.
            None if input is not a command (fall through to send to model).
        """
        lower = user_input.lower()

        # Exact match first
        method_name = self._EXACT_COMMANDS.get(lower)
        if method_name is not None:
            return getattr(self, method_name)("")

        # Prefix match (sorted by length desc to avoid collisions)
        # Slice offset derived from the prefix itself — the hardcoded numeric
        # element in the tuples has drifted before (/think-level 14 vs 13 chars
        # cut 'low' → 'ow' → [Invalid level], field 2026-11-12).
        for prefix, method_name, offset in self._PREFIX_COMMANDS:
            if lower.startswith(prefix):
                return getattr(self, method_name)(user_input[len(prefix):])

        return None

    # ── Command wrapper methods ─────────────────────────────────────────

    def _has_active_jobs(self):
        """Check if there are running or pending jobs. Returns (bool, count)."""
        if hasattr(self, '_job_manager') and self._job_manager:
            jobs = self._job_manager.list_jobs()
            active = [j for j in jobs if j.get('status') in ('pending', 'running')]
            return bool(active), len(active)
        return False, 0

    def _confirm_exit_with_jobs(self, active_count):
        """Prompt user to confirm exit when jobs are active. Returns True if should proceed."""
        sound.play("question")
        try:
            ans = read_full_input(
                f"{active_count} job(s) still running/pending. Exit anyway? (y/N): "
            ).strip().lower()
        except (KeyboardInterrupt, EOFError):
            ans = "y"
        return ans == "y"

    def _cmd_exit(self, args):
        logger.info("Session ending (user exit)")
        has_jobs, job_count = self._has_active_jobs()
        if has_jobs:
            if not self._confirm_exit_with_jobs(job_count):
                agent_print("[Cancelled]\n")
                return DISPATCH_CONTINUE
        if not self.autosave:
            msgs = [m for m in self.history if m["role"] != "system"]
            if msgs:
                sound.play("question")
                try:
                    ans = read_full_input("Exit without saving? (y/N): ").strip().lower()
                except (KeyboardInterrupt, EOFError):
                    ans = "y"
                if ans != "y":
                    agent_print("[Cancelled — use /save to save first]\n")
                    return DISPATCH_CONTINUE
        agent_print("Bye.")
        return DISPATCH_BREAK

    def _cmd_reset(self, args):
        sys_msgs = [m for m in self.history if m["role"] == "system"]
        self.history.clear()
        self.history.extend(sys_msgs)
        self.pending_content.clear()
        self._output_tokens_total = 0
        self._log("system", "[reset]")
        agent_print("[Context cleared]\n")
        return DISPATCH_CONTINUE

    def _cmd_history(self, args):
        self.show_ctx()
        return DISPATCH_CONTINUE

    def _cmd_version(self, args):
        self.do_version()
        return DISPATCH_CONTINUE

    def _cmd_sober(self, args):
        self.do_sober()
        return DISPATCH_CONTINUE

    def _cmd_nudge(self, args):
        """Inject [SYSTEM WARNING] as a user message and immediately re-call
        the model — nudges it from narration to action blocks."""
        from .constants import NUDGE_TEXT
        agent_print("[Nudge injected]\n")
        self._send(NUDGE_TEXT)
        return DISPATCH_CONTINUE

    def _cmd_diff(self, args):
        self.show_diff = not self.show_diff
        agent_print(f"[Diff display: {'ON' if self.show_diff else 'OFF'}]\n")
        return DISPATCH_CONTINUE

    def _cmd_help(self, args):
        self.do_help()
        return DISPATCH_CONTINUE

    def _cmd_multiline(self, args):
        ml_text = self.do_multiline()
        if ml_text:
            text, images, mimes = self._build_message(ml_text)
            self._send(text, images=images, image_mimes=mimes)
        return DISPATCH_CONTINUE

    def _cmd_compact(self, args):
        self.do_compact(args.strip())

    def _cmd_auto_compact(self, args):
        self.do_auto_compact(args)
        return DISPATCH_CONTINUE
        self.do_sober()
        return DISPATCH_CONTINUE

    def _cmd_sessions(self, args):
        self.do_sessions()
        return DISPATCH_CONTINUE

    def _cmd_skills(self, args):
        self.do_skills()
        return DISPATCH_CONTINUE

    def _cmd_pid(self, args):
        import os
        pid = os.getpid()
        ppid = os.getppid()
        agent_print(f"PID: {pid} | Parent PID: {ppid}\n")
        return DISPATCH_CONTINUE

    def _cmd_timeout(self, args):
        self.do_timeout(args)
        return DISPATCH_CONTINUE

    def _cmd_vision_mode(self, args):
        self.do_vision_mode(args)
        return DISPATCH_CONTINUE

    # ── vision-native mode (VISION-NATIVE.md Step 1) ────────────────────

    def do_vision_mode(self, args_str=""):
        """Set/show the vision mode: native (main model sees files directly) or
        tools (image-analysis detour).

        /vision-mode              → toggle native <-> tools
        /vision-mode native|tools → set explicitly (on|off accepted as synonyms)
        /vision-mode status       → active mode, backend, capability row,
                                    configured image fallback model
        On every state change the system prompt is rebuilt (history[0] replaced,
        fresh system message + assistant ack — do_sober pattern) so the prompt
        flips without a restart.
        """
        args = (args_str or "").strip().lower()
        if args == "status":
            self._print_vision_status()
            return
        old = self.vision_mode
        if args in ("native", "on"):
            new = "native"
        elif args in ("tools", "off"):
            new = "tools"
        elif args == "":
            new = "tools" if old == "native" else "native"
        else:
            agent_print("Usage: /vision-mode [native|tools|status]\n")
            return
        self.vision_mode = new
        if new != old:
            self._reinject_system_prompt(
                "Native multimodal input " + ("enabled" if new == "native" else "disabled") + ".")
            state = "native (embed-bin available; image-analysis is the fallback)" \
                if new == "native" else "tools (image-analysis)"
            agent_print(f"[vision mode: {state}]\n")
            self._log("system", f"[/vision-mode: {new} — {state}]")
        else:
            agent_print(f"[vision mode: unchanged — {new}]\n")
        if new == "native":
            # A fresh 'native' is an explicit re-assertion: clear the sticky
            # hard-reject degrade (Step 4) — the user says try again. Fires on
            # both a real flip to native AND a re-assert while already native
            # (heavy-audit field find 2026-12-20: the clear previously lived
            # inside the changed-mode branch, so /vision-mode on in an
            # already-native session left the sticky fallback armed — the
            # CHANGELOG documents "on resets the sticky flag").
            if self._vision_degraded:
                self._vision_degraded = False
                agent_print("[native re-asserted — sticky image-analysis fallback cleared]\n")
                self._log("system", "[/vision-mode: native re-asserted — sticky image-analysis fallback cleared]")

    def _print_vision_status(self):
        """Print mode, backend kind, capability row, and image fallback model."""
        from .constants import VISION_CAPABILITIES
        mode = getattr(self, "vision_mode", "tools")
        agent_print(f"Vision mode: {mode}")
        agent_print(f"Backend: {self._backend_kind}")
        row = VISION_CAPABILITIES.get(self._backend_kind, {})
        labels = {
            "image": "image",
            "pdf": None,      # label decided by value: native → pdf, fallback → pdf (text)
            "audio": None,
        }
        for kind in ("image", "pdf", "audio"):
            value = row.get(kind, "unsupported")
            if value == "native":
                agent_print(f"  {kind}: native")
            elif value == "fallback":
                agent_print(f"  {kind}: fallback (text extraction)")
            else:
                if kind == "pdf":
                    # On native Ollama; OpenAI gateways may also reject → same fallback
                    agent_print("  pdf: fallback (text extraction)")
                elif kind == "audio":
                    agent_print("  audio: unsupported (no fallback)")
                else:
                    agent_print(f"  {kind}: unsupported")
        try:
            from .tools._config import get_config
            model = get_config().get("tools", {}).get("image_analysis", {}).get("model", "")
            if model:
                agent_print(f"Image fallback model: {model}")
        except Exception:
            pass
        agent_print()

    def _reinject_system_prompt(self, ack_text):
        """Rebuild history[0] with a fresh build_system_prompt and re-inject it
        as a system message + assistant ack (do_sober pattern) so the model
        immediately sees the new mode's prompt section."""
        from .system_prompt import build_system_prompt
        new_prompt = build_system_prompt(
            self.workdir, agent=self.agent, tools=self.tools, skills=self.skills,
            native_tools=self._native_solicit, native_channel=self._native_channel,
            vision_native=self.vision_native
        )
        if not new_prompt:
            return
        if self.history and self.history[0].get("role") == "system":
            self.history[0]["content"] = new_prompt
        else:
            self.history.insert(0, {"role": "system", "content": new_prompt})
        self.history.append({"role": "system", "content": new_prompt})
        self.history.append({"role": "assistant", "content": ack_text})

    def _cmd_think_level(self, args):
        self.do_think_level(args)
        return DISPATCH_CONTINUE

    def _cmd_temperature(self, args):
        self.do_temperature(args)
        return DISPATCH_CONTINUE

    def _cmd_top_p(self, args):
        self.do_top_p(args)
        return DISPATCH_CONTINUE

    def _cmd_top_k(self, args):
        self.do_top_k(args)
        return DISPATCH_CONTINUE

    def _cmd_min_p(self, args):
        self.do_min_p(args)
        return DISPATCH_CONTINUE

    def _cmd_presence_penalty(self, args):
        self.do_presence_penalty(args)
        return DISPATCH_CONTINUE

    def _cmd_repeat_penalty(self, args):
        self.do_repeat_penalty(args)
        return DISPATCH_CONTINUE

    def _cmd_max_rounds(self, args):
        self.do_max_rounds(args)
        return DISPATCH_CONTINUE

    def _cmd_sound(self, args):
        from .sound import set_enabled, is_enabled
        set_enabled(not is_enabled())
        status = "ON" if is_enabled() else "OFF"
        agent_print(f"[event sounds: {status}]\n")
        return DISPATCH_CONTINUE

    def _cmd_workdir(self, args):
        """Show or switch working directory.

        /workdir          → show current working directory
        /workdir <path>   → switch to new workdir (resets context, like exit + relaunch)
        """
        args = args.strip()

        # No args — show current workdir
        if not args:
            agent_print(f"{self.workdir}\n")
            return DISPATCH_CONTINUE

        # Resolve path
        new_dir = os.path.abspath(os.path.expanduser(args))

        # Validate
        if not os.path.exists(new_dir):
            agent_print(f"[Error: path does not exist: {new_dir}]\n")
            return DISPATCH_CONTINUE
        if not os.path.isdir(new_dir):
            agent_print(f"[Error: not a directory: {new_dir}]\n")
            return DISPATCH_CONTINUE

        # Check for running/pending jobs — block switch (unlike exit, workdir switch is not optional)
        has_jobs, job_count = self._has_active_jobs()
        if has_jobs:
            agent_print(f"[Cannot switch workdir: {job_count} job(s) still running/pending. "
                        f"Wait for them or cancel with /jobs.]\n")
            return DISPATCH_CONTINUE

        # Save session (same logic as _cmd_exit)
        if not self.autosave:
            msgs = [m for m in self.history if m['role'] != 'system']
            if msgs:
                sound.play("question")
                try:
                    ans = read_full_input("Exit without saving? (y/N): ").strip().lower()
                except (KeyboardInterrupt, EOFError):
                    ans = 'y'
                if ans != 'y':
                    agent_print("[Cancelled — use /save to save first]\n")
                    return DISPATCH_CONTINUE
        else:
            self._do_autosave()

        # Confirm
        sound.play("question")
        try:
            ans = read_full_input(
                f"Switching to {new_dir}. Current session will be saved. Continue? (Y/n) "
            ).strip().lower()
        except (KeyboardInterrupt, EOFError):
            agent_print("[Cancelled]\n")
            return DISPATCH_CONTINUE
        if ans == 'n':
            agent_print("[Cancelled]\n")
            return DISPATCH_CONTINUE

        # Log the switch
        self._log('system', f"[workdir switch: {self.workdir} to {new_dir}]")

        # Create new session with preserved params (including /llm runtime changes)
        from .session import ChatSession
        new_session = ChatSession(
            host=self._host,
            model=self.model,
            ctx_size=self.ctx_size,
            stream=self.stream,
            log_path=None,  # recomputed in __init__
            sessions_dir=None,  # recomputed in __init__
            agent=self.agent,
            workdir=new_dir,
            tools=self.tools,
            skills=self.skills,
            skills_dir=self.skills_dir,
            autosave=self.autosave,
            cache_files=self.cache_files,
            thinking=self.thinking,
            quiet=self.quiet,
            mcp=self.mcp,
            api_type=self._api_type,
            api_key=self._api_key,
            tpm_limit=self._tpm_limit,
            max_context=self._max_context,
            no_llm_parsing=not self._llm_parser_enabled,
            temperature=self._temperature,
            top_p=getattr(self, "_top_p", None),
            top_k=getattr(self, "_top_k", None),
            min_p=getattr(self, "_min_p", None),
            presence_penalty=getattr(self, "_presence_penalty", None),
            repeat_penalty=getattr(self, "_repeat_penalty", None),
            think_level=getattr(self, "_think_level", None),
            max_rounds=getattr(self, "max_rounds", None),
        )

        self._workdir_switch_target = new_session
        return DISPATCH_WORKDIR_SWITCH

    def _cmd_jobs(self, args):
        self.do_jobs()
        return DISPATCH_CONTINUE

    def _cmd_auto(self, args):
        self.do_auto(args)
        return DISPATCH_CONTINUE

    def _cmd_memorize(self, args):
        self.do_memorize(args.strip())
        return DISPATCH_CONTINUE

    def _cmd_migrate(self, args):
        self.do_migrate()
        return DISPATCH_CONTINUE

    def _cmd_embed_bin(self, args):
        self.do_embed_bin(args)
        return DISPATCH_CONTINUE

    def _cmd_revert_bin(self, args):
        self.do_revert_bin(args)
        return DISPATCH_CONTINUE

    def _cmd_attach_bin(self, args):
        self.do_attach_bin(args)
        return DISPATCH_CONTINUE

    def _cmd_attach(self, args):
        self.do_attach(args)
        return DISPATCH_CONTINUE

    def _cmd_search(self, args):
        self.do_search(args)
        return DISPATCH_CONTINUE

    def _cmd_peek(self, args):
        self.do_peek(args)
        return DISPATCH_CONTINUE

    def _cmd_cat(self, args):
        self.do_cat(args)
        return DISPATCH_CONTINUE

    def _cmd_tree(self, args):
        self.do_tree(args)
        return DISPATCH_CONTINUE

    def _cmd_ls(self, args):
        self.do_ls(args)
        return DISPATCH_CONTINUE

    def _cmd_md(self, args):
        self.do_md(args)
        return DISPATCH_CONTINUE

    def _cmd_save(self, args):
        self.do_save(args)
        return DISPATCH_CONTINUE

    def _cmd_restore(self, args):
        self.do_restore(args)
        return DISPATCH_CONTINUE

    def _cmd_llm(self, args):
        """Show or switch LLM backend at runtime.

        /llm                          → show current API, model, context, host
        /llm [--api-openai|--api-ollama] [--model <name>] [--ctx <size>]
             [--host <url>] [--api-key <key>] [--extra-body <path>]

        Note: --extra-body is reset to none when the flag is absent —
        include it explicitly to keep or change the extras file.
        """
        import os as _os
        args = args.strip()
        if not args:
            api_label = "OpenAI-compatible" if self._api_type == "openai" else "Ollama"
            extra = f" | Extra body: {self._extra_body_path}" if self._extra_body_path else ""
            temp = getattr(self._backend, "temperature", None)
            temp_part = f" | Temp: {temp}" if temp is not None else ""
            topp = getattr(self._backend, "top_p", None)
            topp_part = f" | TopP: {topp}" if topp is not None else ""
            agent_print(f"[API: {api_label} | Model: {self.model} | Context: {self.ctx_size} | Host: {self._host}{extra}{temp_part}{topp_part}]\n")
            return DISPATCH_CONTINUE

        new_api = None
        new_model = None
        new_ctx = None
        new_host = None
        new_key = None
        new_extra = None

        tokens = args.split()
        i = 0
        while i < len(tokens):
            t = tokens[i].lower()
            if t == "--api-openai":
                new_api = "openai"
            elif t == "--api-ollama":
                new_api = "ollama"
            elif t == "--model" and i + 1 < len(tokens):
                new_model = tokens[i + 1]
                i += 1
            elif t == "--ctx" and i + 1 < len(tokens):
                try:
                    new_ctx = int(tokens[i + 1])
                except ValueError:
                    agent_print("[Error: --ctx must be an integer]\n")
                    return DISPATCH_CONTINUE
                i += 1
            elif t == "--host" and i + 1 < len(tokens):
                new_host = tokens[i + 1]
                i += 1
            elif t == "--api-key" and i + 1 < len(tokens):
                new_key = tokens[i + 1]
                i += 1
            elif t == "--extra-body" and i + 1 < len(tokens):
                new_extra = tokens[i + 1]
                i += 1
            i += 1

        # Validate extra body file early (fail fast with clean error)
        if new_extra:
            import json as _json
            _p = _os.path.expanduser(new_extra)
            if not _os.path.isfile(_p):
                agent_print(f"[Error: --extra-body file not found: {_p}]\n")
                return DISPATCH_CONTINUE
            try:
                with open(_p, "r", encoding="utf-8") as _f:
                    _data = _json.load(_f)
                if not isinstance(_data, dict):
                    agent_print(f"[Error: --extra-body file must contain a JSON object: {_p}]\n")
                    return DISPATCH_CONTINUE
            except ValueError as e:
                agent_print(f"[Error: --extra-body file is not valid JSON: {_p}: {e}]\n")
                return DISPATCH_CONTINUE

        # Validate ctx reduction against current history
        target_ctx = new_ctx if new_ctx is not None else self.ctx_size
        estimated_tokens = int(sum(len(m["content"]) / 4 for m in self.history))
        if target_ctx < estimated_tokens:
            agent_print(
                f"[Error: New context size {target_ctx} is too small for current "
                f"history (~{estimated_tokens} tokens). "
                f"Use /compact first or choose a larger context.]\n"
            )
            return DISPATCH_CONTINUE

        self._rebuild_backend(
            api_type=new_api, model=new_model, ctx_size=new_ctx,
            host=new_host, api_key=new_key, extra_body_path=new_extra
        )

        api_label = "OpenAI-compatible" if self._api_type == "openai" else "Ollama"
        extra = f" | Extra body: {self._extra_body_path}" if self._extra_body_path else ""
        agent_print(f"[Switched to {api_label} | Model: {self.model} | Context: {self.ctx_size} | Host: {self._host}{extra}]\n")
        return DISPATCH_CONTINUE
