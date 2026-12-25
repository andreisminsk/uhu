# `/revert-bin` — Manual binary eviction from history (design phase)

Status: implemented (2026-12-26) — all four steps done; deviations recorded below.

## Implementation notes (2026-12-26)

- **Method naming**: the session-side surgery is `ChatSession.revert_bin(all=...)`, NOT `do_revert_bin` — the CommandMixin arg parser is `do_revert_bin(args_str)`, and a shared name would shadow the parser in the MRO (the tests caught this: `/revert-bin bogus` would have stripped-all instead of printing usage).
- **Ladder re-run rounds**: `_handle_vision_hard_reject`'s auto re-run uses `self.max_rounds or 3` (the factored `_send` body previously took `max_rounds` from the caller's scope; the helper has no access to it).
- **Grace-round handling**: the grace round is OUTSIDE the feedback loop, so `break` was a syntax error there — handled means fall through to the max-rounds wrap-up without appending "Noted.".
- **`_send` plain-error rollback**: `history_len_before` is captured AFTER the user message is appended, so a non-400 error leaves the bins-carrying message in history (pre-existing behavior, not introduced here) — which is exactly the poison `/revert-bin` cures; the test asserts this and then cures it.
- **Tests**: `tests/test_revert_bin.py` (22) — strip helpers (4 keys, tombstone, text preserved, binaries list), `revert_bin` (last-only, all, pending_embeds cleared, no-op notice, degraded flag untouched, mode-agnostic), command (dispatch, all arg, case-insensitive, invalid arg usage, help row), ladder (`_send` pops+degrades, feedback-loop poison path caught, no-double-Done, non-400 generic path, bricked-session end-to-end recovery). Suite: 424 passed, 13 skipped.
- **Field fix (2026-12-26, same day)**: first live run of the ladder (non-vision model, native mode, model-initiated embed) showed a double "Done — no more actions" — the ladder's re-run nested a feedback loop when called FROM the feedback loop, so the outer loop re-processed the same assistant message. `_handle_vision_hard_reject` gains a `rerun` flag: the feedback-loop call site passes `rerun=False` (model call only; the outer loop continues), `_send` and the grace round keep the full re-run; the grace-round site `return`s on handling (no spurious "Noted." + "Max feedback rounds" wrap-up).
Scope (planned): `ollama_agent/commands.py` (new `/revert-bin`), `ollama_agent/session.py` (strip helper + hard-reject ladder extension), `ollama_agent/commands.py` help text, README, CHANGELOG.
Related: `dev-docs/VISION-NATIVE.md` (native multimodal mode, hard-reject ladder Step 4), `dev-docs/AS-IS-HISTORY-ARCH.md` (in-context images, `msg["images"]`/`image_mimes`/`binaries` shapes)

## Problem

A model without vision input, used in `--vision-mode native`, can end up with embedded binaries in history that the backend rejects with `400 Bad Request` on every subsequent model call. Once that happens, **every escape hatch that needs an LLM call also dies**: `/compact` must send the poisoned history to summarize it → same 400. The only exits today are `/restore` (if a save exists) or a new session.

Two distinct failure paths exist:

1. **`_send` path — handled.** The hard-reject ladder (VISION-NATIVE.md Step 4, `session.py` `_send` except block) detects `"400" in err_msg` on a message carrying `images`/`image_mimes`/`binaries`, pops the rejected message, sets the sticky `_vision_degraded` flag, reinjects a system-prompt correction, appends a text-only image-analysis observation via `_vision_fallback_reanalyze` (using `bin_paths` recorded at embed time), and re-runs the turn. No poison survives.

2. **`_feedback_loop` path — the actual poison path.** The model calls `embed-bin` mid-loop → tool ack → `_drain_tool_embeds()` appends the synthetic message **with base64 images** → `_call_model()` → 400 → the generic handler (`session.py` ~1453) prints `[Feedback error: …]`, appends `"Noted."`, and returns. **The synthetic message stays in history.** The ladder never runs, `_vision_degraded` is never set, and on the next user turn `_send`'s `carries_bins` check inspects `history[-1]` — the *new* user message, which carries no bins — so the plain-error path fires and the poison is untouched. The grace-round model call (~1517) has the same generic handler. Result: permanent brick.

## Non-goals / constraints

- **No LLM calls.** The command must work when the session is bricked — pure local history surgery.
- **No silent magic.** uhu's ethos: visible, reviewable actions. The strip prints what it removed; no auto-retry.
- **No new wire formats.** Only history-shape manipulation; backends unchanged.
- **Single-purpose.** `/revert-bin` does history surgery only. It does not touch the sticky degrade flag, vision mode, or pending queues beyond what the strip itself implies.

## Design decisions (2026-12-26)

- **Message-level strip, not binary-level.** `_drain_tool_embeds` batches several embeds into one synthetic message, and `images`/`image_mimes`/`bin_paths` are parallel lists — stripping "the last binary" is fiddly and error-prone. MVP: strip all binaries from the **last embed-bearing message**. `/revert-bin all` strips every embed-bearing message in history (full un-poisoning).
- **Strip, don't delete.** Keep the message's text content, remove the binary fields (`images`, `image_mimes`, `binaries`, `bin_paths`), and append a tombstone to the message text: `[binaries removed by /revert-bin: foo.png (image/png) — use image-analysis with this path if still needed]`. Without the tombstone the model keeps believing the tool ack `[embedded: foo.png …]` it saw in tool results — a dangling reference is its own kind of poison.
- **Target selection: find, don't index.** In the bricked state, history ends with `[synthetic-with-images, "Noted."]` — the strip must locate the last message carrying binary fields (scan backwards), not blindly operate on `history[-2]`. Covers user-side `/embed-bin` messages (which carry the same fields) and synthetic ones alike.
- **Cover all three shapes.** `images`+`image_mimes` (images), `binaries` (PDF/audio on the OpenAI wire), and `bin_paths` (fallback disk paths — removed with the rest; the tombstone re-states the path so nothing is lost).
- **Also clear `pending_embeds`.** Unsent embeds queued for the next turn are part of the same poison class; a `/revert-bin` that leaves a queued embed just re-bricks on the next send. Cleared with a notice.
- **Mode-agnostic.** Harmless in tools mode; no gating on `vision_mode`. The command is about history state, not mode.
- **Do NOT clear `_vision_degraded`.** The flag describes *backend capability state* (this model can't take images), not history state — keeping it is semantically correct after a strip. `/vision-mode native` re-assert already deliberately clears it (commands.py ~1670) when the user says "try again" (e.g. after switching models). Single-purpose commands.
- **Root fix is separate: extend the hard-reject ladder.** The ladder machinery (pop + degrade + `_vision_fallback_reanalyze` + re-run) already exists in `_send`; it is simply not wired to the `_feedback_loop` and grace-round call sites. Prevent beats cure — the ladder extension stops the poison at the source; `/revert-bin` remains the manual scalpel. Both ship.
- **Error-path discoverability.** When a 400 hard reject is detected (both `_send` and the extended feedback-loop handler), the error notice should mention `/revert-bin` — the bricked user needs to learn the command exactly then.
- **Naming.** `/revert-bin` fits the `-bin` family (`/embed-bin`, `/attach-bin`). "Revert" collides conceptually with file rollback, but the family resemblance wins; alternatives (`/unembed`, `/drop-bin`) rejected.

## UX surface

| Surface | Behavior |
|---|---|
| `/revert-bin` | Strips binaries from the last embed-bearing message in history; prints what was removed (filename, mime, size) and the tombstone text. No-op with a notice when no embed-bearing message exists. |
| `/revert-bin all` | Strips every embed-bearing message in history. |
| Help text | `/revert-bin [all]` row in the slash-command help. |
| Error notices | 400 hard-reject notices (both call sites) gain a "try `/revert-bin`" hint. |
| Token indicator | The `~` token estimate and ctx indicator recover visibly after the strip — natural confirmation the surgery worked. |

## Implementation plan

### Step 1 — Session strip helper (`session.py`)

- `def _strip_binaries_from_message(self, msg) -> str | None`: removes `images`, `image_mimes`, `binaries`, `bin_paths` keys from `msg`; builds and appends the tombstone to `msg["content"]`; returns a one-line human summary (filenames + mimes + sizes) or `None` when the message carried no binaries.
- `def do_revert_bin(self, all=False)`: scans history backwards (all: forwards over every message); calls the strip helper; collects summaries; clears `self.pending_embeds` if non-empty (with a notice); prints the combined result or a no-op notice; logs `[system] [/revert-bin: …]`.
- Tombstone format: `[binaries removed by /revert-bin: <name> (<mime>) — use image-analysis with this path if still needed: <path>]` — one line per removed binary, appended to the message text.
- Tests (`tests/test_revert_bin.py`): strip removes all four keys and appends tombstone; text content preserved; targets last embed-bearing message, not `history[-2]`; `all` mode covers multiple messages; `pending_embeds` cleared; no-op notice when nothing to strip; mode-agnostic (works with `vision_mode="tools"`); `_vision_degraded` untouched.

### Step 2 — Command wiring (`commands.py`)

- Register `("/revert-bin", "_cmd_revert_bin", 11)` in the prefix table (length 11 — longer than `/revert` if such a prefix ever exists; verify no collision with existing prefixes).
- `_cmd_revert_bin` parses `all` (any other arg → usage error); delegates to `session.do_revert_bin(all=...)`.
- Help text row: `/revert-bin [all]   Remove embedded binaries from history (last message / all)`.
- Tests: dispatch reaches the handler; `all` arg parsed; invalid arg prints usage; help row present.

### Step 3 — Hard-reject ladder extension (`session.py`)

- Factor the `_send` except-block ladder body (the `carries_bins` + 400 branch) into a helper, e.g. `def _handle_vision_hard_reject(self, e, max_rounds) -> bool` returning True when it handled the error (message popped, degrade set, fallback observation appended, turn re-run). `_send` calls it; on False falls through to the plain-error path.
- Wire the same helper into `_feedback_loop`'s model-call except block (~1453) and the grace-round call (~1517): on a handled hard reject, the loop continues (the fallback observation is the new last user message — the next loop iteration's model call proceeds on it) instead of appending "Noted." and returning.
- Both call sites' error notices gain the `/revert-bin` hint line.
- Tests: feedback-loop 400 with bins → message popped, `_vision_degraded` set, fallback observation appended, loop continues (no "Noted."); grace-round same; non-400 errors keep the generic path; `_send` behavior unchanged (existing `TestSendHardReject` stays green).

### Step 4 — Docs

- README: `/revert-bin` row in the slash-command table + one sentence in the Native multimodal mode section (recovery lever for a rejected-embed brick).
- CHANGELOG: entry under the release that ships it (per project memory: version bump in `uhu-ver.txt` opens the section).
- This doc: Status → `implemented (date)` once done.

### Definition of done

- `tests/test_revert_bin.py` green; existing vision/hard-reject suites green; full default suite green.
- Manual field check: non-vision model + `/vision-mode native` + model-initiated `embed-bin` → 400 → ladder catches it in the feedback loop; `/revert-bin` recovers a manually-bricked session (strip + next send succeeds).
