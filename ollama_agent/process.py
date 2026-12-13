"""Subprocess management helpers."""

import subprocess

from .platform import terminal


def kill_proc_tree(proc):
    """Kill a process and its entire process group."""
    terminal.kill_process_tree(proc)


class CommandResult:
    """Result of run_with_timeout: returncode, captured output, timed_out flag."""

    def __init__(self, returncode, stdout, stderr, timed_out=False):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.timed_out = timed_out


def run_with_timeout(cmd, timeout=None, cwd=None, env=None, text=True,
                     encoding="utf-8", errors="replace", shell=False):
    """subprocess.run with a timeout that actually terminates the whole tree.

    Why not subprocess.run(timeout=...): on timeout it kills only the direct
    child (e.g. cmd.exe, or pytest's python), while grandchildren inherit the
    stdout/stderr pipe handles — the internal communicate() then blocks
    forever waiting for pipe EOF, so the timeout is never respected
    (field-found 2026-12-13: run_command and the pytest tool hung far past
    their timeouts whenever the command spawned children that outlived it).
    This variant spawns with platform process-group flags
    (CREATE_NEW_PROCESS_GROUP on Windows / start_new_session on POSIX) and
    on timeout kills the entire tree via kill_proc_tree (taskkill /F /T /
    killpg) before a bounded final drain — the call always returns.

    Returns CommandResult. On timeout: timed_out=True, returncode may be
    None, output is partial (or None if the drain was abandoned).
    """
    popen_kwargs = dict(
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=env,
    )
    if shell:
        popen_kwargs["shell"] = True
    if text:
        popen_kwargs.update(text=True, encoding=encoding, errors=errors)
    popen_kwargs.update(terminal.subprocess_flags())

    proc = subprocess.Popen(cmd, **popen_kwargs)
    timed_out = False
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        kill_proc_tree(proc)
        # Bounded final drain: pipes close once the tree is dead. A surviving
        # handle-holder (e.g. an access-denied process) must not hang us again.
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except Exception:
            stdout = stderr = None
            for pipe in (proc.stdout, proc.stderr):
                try:
                    if pipe:
                        pipe.close()
                except Exception:
                    pass
    except KeyboardInterrupt:
        kill_proc_tree(proc)
        raise
    return CommandResult(proc.returncode, stdout, stderr, timed_out)
