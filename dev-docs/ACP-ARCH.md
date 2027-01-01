# ACP-ARCH: `uhu --acp` — Agent Client Protocol mode (uhu as a local coding agent)

> Date: 2027-01-02
> Goal: uhu speaks ACP v1 over stdio so any conforming host drives it: `vscode-acp`, Zed, inspectors, future IDE integrations.
> Companion docs: `UHU-VSCODE-PLAN.md` in the uhu-vscode repo (companion extension + own-pane plan, Qwen-Code-shaped); prior art `QwenLM/qwen-code` (ACP is its first-class host interface).

## 1. Decision record

**No dedicated `uhu-acp` clone — in-package `ollama_agent/acp/` adapter.**

- A clone that *imports* the core is just the adapter with a second entry point (no benefit).
- A clone that *forks* the core to escape terminal coupling duplicates ~3–5k LOC and pays permanent drift tax (tools/skills/approvals evolve in mainline) — loses the whole value (approvals, rollback, skills, memory).
- Escalation triggers (revisit only if): sink hook proves too invasive, or one process must serve many concurrent ACP sessions (ChatSession is single-conversation).

Size estimate (M1): **~800–1,500 LOC new + ~150 LOC hooks**, plus the M0 spike (~200–300 LOC, 1 day).

## 2. Verified anchors (2027-01-02, this repo)

| Anchor | Location | Notes for ACP |
|---|---|---|
| `agent_print` / `tool_print` / `show_diff_colored` | `display.py:16/53/66` | Module-level `print()` wrappers, **already branch on `sys.stdout.isatty()`** — under stdio they emit plain text; a sink intercept here gives all agent/tool traffic as events |
| `ApprovalGate` | `approval.py:46` | `confirm(prompt, path=None, cmd=None, diff_text=None, force_confirm=False)` at :121; auto paths (`auto_all`, skill auto-approve, `auto_writes`/`always_writes`, `auto_run_prefixes`/`always_runs`) short-circuit before `input()`; persistence in `.uhu/coderconfig.json` (:77/:105) |
| EOFError → deny | `approval.py:146` | Already matches ACP timeout-default-deny semantics |
| KeyboardInterrupt | propagates to `_feedback_loop` | Graceful `[Feedback interrupted]` — the natural `session/cancel` path |
| `run_once(prompt)` | `session.py:1820` | Sets `auto_all=True` + `_send(...)` — **WRONG anchor**: bypasses approvals |
| `_send(message, images, max_rounds, image_mimes)` | `session.py:1650` | Turn entry; autosave per round (:1722, :1803, `_do_autosave`) |
| `_feedback_loop(max_rounds=3)` | `session.py:1257` | Action→observation→model loop; observation append point is where `tool_call_update` events fire |
| `parse_actions` / `parse_edit_content` | `parser.py:503/:134` | WRITE/EDIT/RUN blocks → structured actions for update mapping |
| `file_executor.save(path, content)` | `file_executor.py:126` | Rollback-aware write; diff content source for `tool_call(kind=edit)` |
| Session logs | `.uhu/` autosave + JSONL logging | Session list/resume data for hosts |

## 3. Architecture

```
ACP host (Zed, vscode-acp, inspector)          uhu --acp process
┌────────────────────────────┐    stdio     ┌──────────────────────────────────┐
│ initialize / session/new   │ ───────────► │ JSON-RPC 2.0 NDJSON loop         │
│ session/prompt             │              │   (official `agent-client-`      │
│ session/cancel             │              │    `protocol` PyPI SDK)          │
│ session/request_permission │ ◄──────────► │        │                         │
│ session/update (stream)    │  NDJSON      │  SessionAdapter ─► ChatSession   │
│ fs/read_text_file (opt-in) │              │    _send() → _feedback_loop()    │
└────────────────────────────┘              │    AcpApprovalGate.confirm()     │
                                            │    display sinks (agent/tool)    │
                                            └──────────────────────────────────┘
                                            Same engine as terminal `uhu`;
                                            tools/skills/memory/persistence unchanged
```

### Output-sink hook (`display.py`)
`agent_print`/`tool_print`/`show_diff_colored` gain a process-global sink: when `acp.mode` is active, each call also emits a typed event (`text`, `tool`, `diff`) to the ACP connection instead of assuming stdout echoes. ANSI/`[AGENT]` prefix logic stays untouched for terminal use. `isatty()` is already False under a spawned stdio pipe, so **zero ANSI risk** in protocol output.

### Session adapter (`acp/session.py`)
- `session/prompt` → drive `ChatSession._send()` to a terminal state — **not `run_once()`** (it force-`auto_all`s, killing approvals).
- `session/cancel` → raise KeyboardInterrupt into the loop (existing graceful path).
- One ChatSession per ACP session; `initialize` negotiates protocol version + capabilities; fs callbacks (`fs/read_text_file`, `fs/write_text_file`) map onto uhu's own fs tools, opt-in.

### Approval bridge (`acp/permissions.py`)
`AcpApprovalGate(ApprovalGate)` overrides `confirm()`: existing auto-mode logic runs unmodified (local short-circuit); otherwise a pending-future map keyed by call id round-trips `session/request_permission` to the host. Outcome mapping: y→allow_once, always→allow_always (+ existing `save_config()`), N/deny→deny_once, `d`(diff)→ diff carried in the request content. Timeout → deny (EOF parity).

### Update mapper (`acp/updateMapper.py`)
| uhu event | ACP update |
|---|---|
| text delta (model stream) | agent message chunk |
| WRITE/EDIT block parsed | `tool_call(kind=edit)` + proposed file content (diff payload) |
| RUN block | `tool_call(kind=execute)` + command |
| observation appended | `tool_call_update(completed)` + output |
| nudges/status/telemetry | informational text or suppressed |
| plan/skills goals | `plan` update when cheap, else map later |

## 4. Plan

### M0 — Spike: stub `uhu --acp` driven by a real host (1 day)
SDK pip-install; `initialize` + one echo `session/prompt` end-to-end from `vscode-acp` (or inspector). Validates SDK API shape and stdio framing before committing to mapping details.
**Exit:** round-trip visible in host traffic.

### M1 — Full agent mode (~1 week)
1. `acp/schema.py` + SDK wiring (envelopes, capabilities).
2. JSON-RPC loop (`acp/agent.py`): dispatch, malformed-line tolerance, unknown-method errors, cancel.
3. `SessionAdapter` over `_send()`/`_feedback_loop()`.
4. Display sinks (§3).
5. `AcpApprovalGate` (§3).
6. `updateMapper` (§3) — coarse fidelity first (text + tool calls), refine after.
7. Windows: `python -u`, flush-per-event; 3-OS smoke.
**Exit:** real editing task driven from a real host: streaming, diff-based permission round-trip, accept applies in workdir, cancel mid-loop clean, crash-mid-edit recovered by uhu autosave/rollback.

Later (owned by the uhu-vscode repo): companion extension, native diffing UI, own-pane shell, context server, packaging — see `UHU-VSCODE-PLAN.md` M2–M5 there.

## 5. Risks & mitigations

| Risk | Mitigation |
|---|---|
| SDK/ACP schema drift | version-negotiate on `initialize`; tolerate unknown update subtypes; pin SDK |
| Sink hook touches hot paths | sinks fire only in acp mode; terminal path byte-identical (tests assert) |
| Approval deadlock | timeout-deny (EOF parity); auto-modes as escape hatch |
| Small-model update fidelity | coarse mapping first; text-only fallback |
| Concurrent sessions per process | out of scope v1 (ChatSession single-conversation); host spawns one process per session |
| Scope creep (daemon/HTTP transport) | stdio-only; any future daemon requires token-by-default (Qwen `qwen serve` loopback-no-auth footgun) |

## 6. Acceptance criteria

1. `uhu --acp` passes initialize/new/prompt/cancel with any conforming host.
2. Approvals round-trip; auto modes (`always_*`, skills) still work locally without round-trips.
3. Terminal `uhu` behavior unchanged (sinks dormant).
4. No ports opened; stdio only; no ANSI in protocol events.
5. Engine untouched: tools/skills/memory/persistence/backends reused as-is.
