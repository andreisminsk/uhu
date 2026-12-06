"""Command runner — extracted from actions.py for testability.

Handles subprocess execution with streaming output, timeout, encoding
fallback, and process tree killing.
"""

import queue as _queue
import re
import subprocess
import sys
import threading
import time

from .display import agent_print, neutralize_screen_controls, tool_print
from .process import kill_proc_tree
from .platform import terminal
from .safety import CommandSafetyGate, get_base_command

# Terminal flood guard (dev-docs/TERMINAL-FLOOD-GUARD.md). Field-found
# 2026-11-08 (SANDBOX): model-run TUI/animation programs streamed thousands
# of raw lines into the console — a curses snake at ~8 fps cycled macOS
# Terminal's fixed scrollback and evicted the whole conversation, and
# screen-wipe escapes (\033[2J, \033[H, \033[?1049h) blanked the visible
# screen / stranded the session on the alternate screen (no scrollback
# there). The console stream is now sanitized + capped; the captured
# observation keeps raw bytes (faithful record for the model and the log).
MAX_STREAMED_LINES = 300


def _fix_win_backslash_quote(m):
    """Fix odd number of backslashes before a closing quote on Windows.

    In cmd.exe, \\" is an escaped quote, so "C:\\path\\" is parsed as C:\\path"
    (invalid path). Remove one backslash from odd-length runs so the quote
    properly terminates the argument.
    """
    backslashes = m.group(1)
    if len(backslashes) % 2 == 1:
        return backslashes[:-1] + '"'
    return m.group(0)


class CommandRunner:
    """Preprocess and execute shell commands.

    Handles:
    - PowerShell routing (platform check + command wrapping)
    - Skill script path rewriting
    - Windows backslash-quote fixing
    - Safety checks (blocked/warning/chain/safe)
    - Confirmation flow (via callback)
    - Subprocess execution with streaming, timeout, encoding fallback
    """

    def __init__(self, workdir, safety=None):
        self.workdir = workdir
        self._safety = safety or CommandSafetyGate()

    def preprocess(self, cmd, run_lang, workdir):
        """Preprocess a command: PowerShell routing, script rewriting, Windows quoting.

        Returns (processed_cmd, skip_reason, rewrite_notes).
        - If skip_reason is not None, the command should be skipped (e.g. PS on Unix).
        - rewrite_notes: "matched → resolved" strings for skill script path
          rewrites, so the substitution can be announced to the model instead
          of happening silently (uhu-BUG-REPORT.md).
        """
        notes = []
        # Route PowerShell fence blocks through powershell.exe
        if run_lang in ("powershell", "ps1", "pwsh"):
            if sys.platform == "win32":
                cmd = f'powershell -NoProfile -Command "{cmd}"'
            else:
                return (cmd, "PowerShell fence block used on non-Windows platform", notes)

        # Rewrite short script paths to full workdir-relative paths
        from .skills import find_script_in_cmd
        script_replacements = find_script_in_cmd(cmd, workdir=workdir)
        for matched_text, resolved_path in script_replacements:
            if matched_text != resolved_path:
                cmd = cmd.replace(matched_text, resolved_path)
                notes.append(f"{matched_text} → {resolved_path}")

        # Fix Windows backslash-quote escaping
        if sys.platform == "win32":
            cmd = re.sub(r'(\\+)"', _fix_win_backslash_quote, cmd)

        return (cmd, None, notes)

    def check_safety(self, cmd):
        """Return (safety_level, safety_msg) for a command."""
        return self._safety.check(cmd)

    def is_safe(self, cmd):
        """Return True if command is auto-safe (read-only)."""
        return self._safety.is_safe(cmd)

    def run(self, cmd, run_lang="", workdir=None, confirm_fn=None):
        """Execute a shell command with safety checks and confirmation.

        Args:
            cmd: The command string.
            run_lang: The fence language (bash, cmd, powershell, etc.).
            workdir: Working directory (defaults to self.workdir).
            confirm_fn: Callback for confirmation prompts.
                Signature: confirm_fn(prompt, cmd=, diff_text=, force_confirm=) -> bool

        Returns:
            Observation string, or None if skipped/blocked.
        """
        workdir = workdir or self.workdir
        cmd, skip_reason, rewrite_notes = self.preprocess(cmd, run_lang, workdir)
        if skip_reason:
            agent_print(f"⚠ {skip_reason} — skipping.\n")
            return None

        cmd_details = f"[Command details]\n  cwd: {workdir}\n  cmd: {cmd}"
        ell = '…' if len(cmd) > 80 else ''

        # Safety checks
        safety_level, safety_msg = self._safety.check(cmd)
        if safety_level == 'blocked':
            agent_print(f"⛔ {safety_msg}\n")
            return None
        if safety_level == 'warning':
            agent_print(f"{safety_msg}")
            if confirm_fn and not confirm_fn(
                f"[CONFIRM DESTRUCTIVE] {cmd[:80]}{ell}",
                cmd=cmd, diff_text=cmd_details, force_confirm=True
            ):
                agent_print("[Skipped]\n")
                return None
        elif safety_level == 'chain':
            agent_print(f"{safety_msg}")
            if confirm_fn and not confirm_fn(
                f"[RUN] {cmd[:80]}{ell}", cmd=cmd, diff_text=cmd_details
            ):
                agent_print("[Skipped]\n")
                return None
        elif self._safety.is_safe(cmd):
            base = get_base_command(cmd)
            agent_print(f"[auto-safe: {base}] [RUN] {cmd[:80]}{ell}")
        elif confirm_fn and not confirm_fn(
            f"[RUN] {cmd[:80]}{ell}", cmd=cmd, diff_text=cmd_details
        ):
            agent_print("[Skipped]\n")
            return None

        obs = self._execute_subprocess(cmd, workdir)
        if rewrite_notes:
            obs = "note: skill script path(s) rewritten — " + "; ".join(rewrite_notes) + "\n" + obs
        return obs

    def _execute_subprocess(self, cmd, workdir):
        """Execute the subprocess with streaming, timeout, and encoding fallback."""
        proc = None
        killed = False

        _fallback_encoding = terminal.fallback_encoding()

        def _decode_line(raw_line):
            try:
                return raw_line.decode('utf-8')
            except UnicodeDecodeError:
                pass
            if _fallback_encoding:
                try:
                    return raw_line.decode(_fallback_encoding, errors='replace')
                except Exception:
                    pass
            return raw_line.decode('utf-8', errors='replace')

        try:
            kwargs = dict(shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          cwd=workdir)
            kwargs.update(terminal.subprocess_flags())
            agent_print("[Running — Ctrl+C to kill]\n")
            proc = subprocess.Popen(cmd, **kwargs)

            line_queue = _queue.Queue()

            def _reader():
                for raw_line in proc.stdout:
                    line = _decode_line(raw_line)
                    line_queue.put(line)
                line_queue.put(None)

            t = threading.Thread(target=_reader, daemon=True)
            t.start()

            output_lines = []
            last_output = time.time()
            interrupted = False
            streamed = 0
            try:
                while True:
                    try:
                        line = line_queue.get_nowait()
                    except _queue.Empty:
                        if proc.poll() is not None:
                            break
                        if time.time() - last_output > 30:
                            killed = True
                            agent_print("\n[Run timed out (30s idle) — killing]\n")
                            kill_proc_tree(proc)
                            proc.wait(timeout=5)
                            break
                        time.sleep(0.05)
                        continue
                    if line is None:
                        break
                    output_lines.append(line)
                    streamed += 1
                    if streamed <= MAX_STREAMED_LINES:
                        # Console copy: sanitized (no screen wipes/alt-screen)
                        # and capped — animations must not flood scrollback.
                        # tool_print, not agent_print: streamed output belongs
                        # to the command (tool lane), not agent voice — no
                        # [AGENT] prefix / no agent color on command output.
                        tool_print(neutralize_screen_controls(line), end='')
                        sys.stdout.flush()
                    elif streamed == MAX_STREAMED_LINES + 1:
                        agent_print(f"\n[... console streaming suppressed after {MAX_STREAMED_LINES} lines — output still being captured]\n")
                    last_output = time.time()
            except KeyboardInterrupt:
                interrupted = True
                killed = True
                agent_print("\n[Killing process...]\n")
                kill_proc_tree(proc)
                proc.wait(timeout=5)

            t.join(timeout=2)
            while True:
                try:
                    line = line_queue.get_nowait()
                except _queue.Empty:
                    break
                if line is not None:
                    output_lines.append(line)

            if interrupted:
                raise KeyboardInterrupt

            combined = "".join(output_lines).strip()
            # Privacy egress net — redact secret-shaped content from command output
            # (e.g. `type .env`, `cat ~/.ssh/id_rsa`, `set` dumping env vars)
            try:
                from .privacy import PrivacyGate
                from .tools._config import load_config
                _gate = PrivacyGate(load_config(workdir))
                if _gate.enabled:
                    combined, _n = _gate.redact(combined)
                    if _n:
                        agent_print(f"\n[Privacy: redacted {_n} secret-shaped value(s) from command output]\n")
            except Exception:
                pass
            lines = combined.splitlines()
            if len(lines) > 60:
                combined = "\n".join(lines[-60:]) + f"\n[... trimmed, showing last 60 of {len(lines)} lines]"
            if killed:
                obs = f"[Run killed]\n{combined}" if combined else "[Run killed, no output]"
                agent_print("[Run killed]\n")
            else:
                # poll() reaps the process — returncode alone stays None when
                # stdout EOF arrives before any queue-empty poll() call (fast,
                # quiet commands raced to "[Run rc=None]"). Found by the
                # flood-guard regression tests.
                rc = proc.poll()
                obs = f"[Run rc={rc}]\n{combined}" if combined else f"[Run rc={rc}, no output]"
                agent_print(f"[Run rc={rc}]\n")
            return obs
        except Exception as e:
            if proc and proc.poll() is None:
                kill_proc_tree(proc)
            msg = f"[Run failed: {e}]"
            agent_print(msg + "\n")
            return msg
