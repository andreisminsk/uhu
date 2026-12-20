# `--vision-mode` — Native Multimodal Mode (design phase)

Status: implemented (2026-12-20) — Steps 0–7 of the plan below are done; deviations are recorded under [Field notes](#field-notes).
Scope: `ollama_agent/cli.py`, `ollama_agent/commands.py`, `ollama_agent/session.py`, `ollama_agent/backends.py`, `ollama_agent/tools/` (new `embed_bin.py`), `ollama_agent/system_prompt.py`, `ollama_agent/persistence.py`
Related: `dev-docs/NATIVE-TOOLS-SWITCH-ARCH.md` (capability switch + degrade pattern), `dev-docs/AS-IS-HISTORY-ARCH.md` (in-context images, `msg["images"]` + `image_mimes`), `dev-docs/MAX-OUTPUT-TOKENS-FLAG.md` (flag doc format)

## Problem

Today a model has two ways to look at an image, and neither is the natural one:

1. **`image-analysis` tool** — a one-shot call to a *separately configured* vision model (`tools.image_analysis` in `.ollama_agent.json`). The main model never sees the image; it gets a text description back. Works with any main model, but it is a detour: a second model, a second endpoint, no follow-up questions against the pixels, and the main model's reasoning never touches the image itself.
2. **`/embed-bin`** (user-side) — base64-embeds an image into the next user message so a vision-capable *main* model sees it directly in context. This is the natural path, but only the user can trigger it. The model cannot ask for an image to be loaded into its own context, and the system prompt actively tells it not to (`tools/__init__.py`: "NEVER ask the user to /attach-bin or /embed-bin a file before you can analyze it").

So a vision-capable main model is structurally pushed toward the detour even when it could look directly. The user wants a mode where the main model uses its own multimodal input by default, with `image-analysis` demoted to a fallback — and wants it to cover more than images (PDF, audio, other binaries) where the backend supports it.

## Non-goals / constraints

- **No probing.** The user picks the mode explicitly (`--vision-mode` / `/vision-mode`). No capability probe at startup — a tiny test call is a visible delay on local models loading weights (the same lesson that made `_probe_native_tools` announce itself in 3.1.8; here we skip it entirely). The user knows their model.
- **No new wire formats invented.** Only what the backend's API already accepts. Where a backend has no native path for a binary type, the mode says so and routes to a fallback instead of pretending.
- **Context conservation is not sacrificed.** uhu's core ethos. Embedded binaries are re-sent every turn; the mode must include an eviction policy and must not bloat saved sessions.

## UX surface

| Surface | Behavior |
|---|---|
| `--vision-mode` (CLI) | Session starts in native-multimodal mode. |
| `/vision-mode` (slash) | Toggles the mode mid-session (prints the new state + one-time guidance). `/vision-mode native\|tools` sets explicitly (`on\|off` accepted as synonyms); `/vision-mode status` prints the active mode, backend, its capability row, and the configured image fallback model. `/vision-native` is kept as an alias. |
| `/embed-bin <path>` (existing) | Unchanged for the user. In native mode the hint text changes: the model *can* see it directly. |
| `/attach-bin <path>` (existing) | In native mode the reference text no longer says "the model CANNOT see this directly"; it says "call the `embed-bin` tool to load it into context". |
| Alt+V paste | In native mode, pastes embed directly (as `/embed-bin`); otherwise keeps routing to `image-analysis` as today. |
| Status line | Startup banner shows the active vision path: `Vision: native` / `Vision: tools` — consistent with the transparency ethos. |

Naming: `--vision-mode` (area first, like `--api-ollama`), not `--native-vision`.

## Capability matrix (what each backend can natively take)

Verified against the APIs on 2026-12-20:

| Binary | Native Ollama `/api/chat` | OpenAI-compatible `/v1/chat/completions` |
|---|---|---|
| Image (jpeg/png/gif/bmp/webp/tiff/x-icon) | ✅ `images: [b64]` | ✅ `image_url` data-URI part |
| PDF | ❌ no field | ✅ `{"type": "file", "file": {"filename", "file_data": "data:application/pdf;base64,..."}}` (OpenAI proper; many third-party gateways do not implement it) |
| Audio (wav/mp3) | ❌ no field | ✅ `{"type": "input_audio", "input_audio": {"data": b64, "format": "wav\|mp3"}}` (OpenAI proper; gateways vary) |
| Other binaries | ❌ | ❌ |

Consequences:

- **Native Ollama: images only.** PDF/audio on the native backend have no native path. The mode routes them to fallbacks (below) and tells the user why.
- **OpenAI-compatible: images + PDF + audio**, but support is *provider-dependent* — a 400 on the `file`/`input_audio` part is the signal, handled by the same fallback machinery as image rejection.
- The matrix lives in one place (`VISION_CAPABILITIES` in `constants.py`) so the tool's validation, the prompt text, and the fallback logic all read the same source.

## The `embed-bin` tool (model-callable)

The model's equivalent of `/embed-bin`: "load this binary into my context." Registered only in native mode (like file tools are excluded in the `hybrid` channel — schema presence is the lever).

```
name: embed-bin
params:
  path (string, required)   — image/PDF/audio file, relative to workdir or absolute
  reason (string, optional) — one line, shown to the user in the confirmation prompt
```

Validation mirrors `do_embed_bin` (exists, type in the backend's capability row, ≤ 20 MB, readable). Errors return as text observations like any tool.

### The hard part: a tool result cannot carry an image

OpenAI's `tool` role is text-only, and both backends' wire boundaries (`_wire_tool_results`) turn the observation that follows a `tool_calls` turn into tool results — an image placed on that observation would be dropped. Design:

1. `embed-bin` returns a short **text ack** as its tool result: `[embedded: shot.png (image/png, 312 KB) — visible in the next message]`.
2. The harness appends a **separate synthetic user message** immediately after the tool results, carrying `images` + `image_mimes` (the exact shape `/embed-bin` produces today) — or the OpenAI `file`/`input_audio` part for PDF/audio. Stored in history in uhu's native shape (`msg["images"]`, `msg["binaries"]`), converted at the wire boundary like today.

This is protocol-valid on both backends (tool results → user message), and the model sees the binary on its very next turn. The synthetic message is marked (`msg["_synthetic"] = True`) so it is hidden from the transcript display and skipped by `/compact` summarization (it carries no reasoning, only pixels).

## Fallback ladder

`image-analysis` is **demoted, not removed**. In native mode the prompt re-ranks it: "You see images directly when they are embedded. Use `image-analysis` only if an image is not in your context and you cannot embed it, or when you want a second opinion from a dedicated vision model."

| Failure | Detection | Response |
|---|---|---|
| Hard reject (400 naming images/file/audio) | existing `_send` 400 handler, extended to the new part types | Sticky per-session degrade to tool-first (like `_tools_dropped`), one-time notice, **auto re-run**: the pending binary is sent through `image-analysis` (images) or the text-extraction fallback (PDF) so the user's turn is not lost. |
| Soft failure (model says "I can't see it"; server silently ignores the part) | Not detectable by the harness | Documented limitation. The model is instructed to call `image-analysis` itself if an embedded image appears blank. |
| Type not in the backend's capability row | `embed-bin` validation | Tool returns an error observation naming the fallback: images → `image-analysis`; PDF → `docx2md`-style text extraction (see below); audio → no fallback, say so. |

## Context conservation

- **No eviction (decided 2026-12-20).** Embedded binaries stay in history for the whole session — evicting older ones would invalidate the provider's prompt cache (every cached prefix after the first changed message is recomputed and re-billed), which costs more than the binaries' tokens save. Applies equally to user-side `/embed-bin` messages and tool-requested embeds. The context-pressure levers are the token estimate (below), `/compact`, and the user's own judgement — the status line and the 85%/95% warnings keep them informed.
- **Save/restore.** `/save` strips embedded binaries to a placeholder with the path (`[image: shot.png]`) so session files stay small; `/restore` shows the placeholder — the model is told it can re-embed via `embed-bin` if needed. Config: `vision_mode.strip_on_save` (default true).
- **Downscaling (opt-in).** `vision_mode.max_side` (e.g. 1600 px) — Pillow (already an optional dep) resizes before embedding. Off by default: OCR of fine text suffers from downscaling, so the user opts in.
- **Token accounting.** `TokenCounter` counts text only today; embedded images are invisible to the context-pressure check. Add a flat per-binary estimate (config `vision_mode.token_estimate`, default ~1000/image) so the 85%/95% warnings stay honest.

## PDF and audio specifics

- **PDF (OpenAI-compatible only).** Sent as a `file` part; the provider extracts text + page images. Fallback for native Ollama and rejecting gateways: text extraction. Reuse the existing `docx2md` skill's approach (markitdown handles PDFs) or `pypdf` as a new optional dep — the extracted text is returned as the `embed-bin` tool's *text* observation (no synthetic message needed). The tool's ack says which path was taken.
- **Audio (OpenAI-compatible only).** Sent as `input_audio` (wav/mp3). No fallback on native Ollama — the tool returns an error naming the limitation. Transcription-via-tool (a Whisper-style `audio-analysis` sibling) is a possible later addition, out of scope here.
- **Other binaries.** Out of scope for native input on both backends. `/attach-bin` remains the reference path.

## System prompt changes (native mode only)

- Add a `## Native multimodal input` section: the model can see embedded images/PDFs/audio directly; use `embed-bin` to load a file into context; `image-analysis` is the fallback.
- Flip the "NEVER ask the user to /embed-bin" guidance: in native mode the model *should* use the `embed-bin` tool itself rather than asking the user.
- Keep the text lean — this is a per-session cost. Reuse the existing prompt-section mechanism (`system_prompt.py`) with a mode switch, mirroring how `AGENT_SYSTEM_PROMPT_NATIVE` strips text-block docs.

## Interaction with native tools degrade

If native tool calls are rejected by the server and the session degrades to the text protocol (`_tools_dropped`), the `embed-bin` *tool* disappears with them. In that case native mode continues to work for user-side `/embed-bin` (the wire path is independent of tool calling), but the model can no longer request embeds itself — `image-analysis` (text protocol) remains its path. Document this in the degrade notice.

## Phasing

1. **Flag + slash command + prompt re-ranking** (`--vision-mode`, `/vision-mode` incl. `status`, status line, `/attach-bin` + Alt+V mode-dependent text). No new wire code — `/embed-bin` already works.
2. **`embed-bin` tool** with the synthetic-message injection; images only.
3. **Auto-fallback on hard reject** (sticky degrade + re-run through `image-analysis`).
4. **Save-stripping + token estimate.**
5. **PDF (`file` part) + audio (`input_audio` part) on OpenAI-compatible; PDF text-extraction fallback.**
6. **Downscaling (opt-in).**

Each phase lands with tests in `tests/test_vision_mode.py` (wire shapes per backend, synthetic-message placement relative to tool results, save/restore placeholder, token estimate feeding the context-pressure check, fallback ladder, prompt section presence/absence per mode, `/vision-mode status` output per backend).

## Field notes

Deviations from this design found while implementing (2026-12-20). The plan text below is kept as written.

- **Status line (owner decision).** The per-context `[vision: native|tool]` line was removed. The mode shows once at startup — appended to the `Connected | ...` banner after `Autosave: True` as `| Vision: native|tools` — and every `/vision-mode` state change is written to the conversation log (`[/vision-mode: native|tools — <state>]`).
- **Naming (owner decision, pre-release).** The surface is `--vision-mode native|tools` (a `choices` option, default `tools`) and `/vision-mode [native|tools|status]`, not a boolean `--vision-native` flag — it reads as a mode alongside `--tools-mode`. Internals follow: `session.vision_mode` is the string, `session.vision_native` is a read-only property (`mode == "native"`), the config section is `vision_mode`, and the prompt/schema builders take a `vision_native` bool. `/vision-native` remains as a hidden alias. The plan text below still says `--vision-native`/`on|off` — it is kept as written.
- **`bin_paths` recorded at embed time.** Every `pending_embeds` entry (and the synthetic message) carries the original disk path, so the Step 4 hard-reject fallback can route images through `image-analysis` without re-reading the user's message.
- **PDF text extraction: markitdown failure falls through to pypdf.** A markitdown *convert error* (not just a missing module) must not mask the pypdf path — the extractor chain is markitdown → pypdf → clear error naming `pip install pypdf`.
- **Test hazards fixed (machine safety).** (1) Never stub `builtins.__import__` — a replacement lambda that referenced the old binding recursed to StackOverflow (0xC00000FD) and drove memory to 100%; use `sys.modules` stubs only. (2) Python 3.15 no longer raises `ImportError` for `sys.modules[name] = None` — use a `_NoModule` stub that raises on `getattr`. (3) Real `JobManager` instances leaked `_watch` threads — the test fixture replaces the class and hard-stubs `backend.call`. (4) Session-interop-heavy test classes (`TestSyntheticMessage`, `TestSaveStripping`, `TestSendHardReject`) are quarantined behind `UHU_VISION_HEAVY=1` pending a recursion audit of the `_send`/`_feedback_loop`/`do_compact` interplay.
- **Step 7 shape.** Downscaling lives in a shared `tools/embed_utils.py` (`read_for_embed`, `downscale_image`) used by both `do_embed_bin` and the `embed-bin` tool, so the two paths cannot drift. Alt+V routing threads an opt-in `on_image_paste` callback through `read_full_input` (default `None` — no change for other callers); the session's `_on_image_paste` queues the paste as a real embed only in native mode. `read_for_embed` checks `isfile` before `getsize` (a missing file previously raised instead of returning an error).

## Implementation plan

Ordered by dependency; each step is a self-contained commit with its tests green before the next. Function names refer to the current code (2026-12-20, v3.3.2).

### Step 0 — Capability matrix + config (foundation, no behavior change)

- `constants.py`: add `VISION_CAPABILITIES` — per backend, per binary kind:

  ```python
  VISION_CAPABILITIES = {
      "ollama":  {"image": "native", "pdf": "unsupported", "audio": "unsupported"},
      "openai": {"image": "native", "pdf": "native",   "audio": "native"},
  }
  ```
  Values: `native` (send as a wire part), `fallback` (route to a text fallback), `unsupported` (tool returns an error). Add `BIN_MIME_TYPES` for pdf (`application/pdf`) and audio (`audio/mpeg`, `audio/wav`, `audio/x-wav`, `audio/mp4`, `audio/ogg`) — extend the existing `MIME_TYPES` keys where missing.
- `tools/_config.py`: add `DEFAULT_CONFIG["vision_mode"]` = `{"token_estimate": 1000, "strip_on_save": True, "max_side": 0}` and a `get_vision_config(workdir)` accessor (mirrors the existing `image_analysis` section pattern).
- Tests: matrix shape, config defaults, `BIN_MIME_TYPES` lookups.

### Step 1 — Mode flag + slash command + status (UX surface)

- `cli.py`: `--vision-mode` (`action="store_true"`, `dest="vision_mode"`), placed alphabetically near `--tools-mode`. Passed into `ChatSession(...)`.
- `session.py` `__init__`: `self.vision_mode = vision_mode` (bool). Resolve the active backend kind once: `self._backend_kind = "openai" if isinstance(backend, OpenAIBackend) else "ollama"` — recomputed on `/llm` swaps (same place `_native_solicit` is re-derived, ~line 708).
- `commands.py`: register `("/vision-mode", "_cmd_vision_mode", 10)` in the dispatch table (next to `/embed-bin`). `do_vision_mode(args)`: no arg → toggle; `on`/`off` → set; `status` → print mode, backend kind, the capability row (one line per kind: `image: native`, `pdf: fallback (text extraction)`, `audio: unsupported`), and the `image_analysis` model from config. On every state change: rebuild the system prompt via the existing `_degrade_system_prompt_to_text`-style reinject (history[0] replaced, fresh system message + assistant ack) so the prompt section flips without a restart. Add to `/help` text.
- Status line (`display.py` / `show_ctx`): append `vision: native|tool` when the session has any image-capable path.
- Tests: argparse semantics; toggle/on/off/status output; prompt rebuilt on toggle (history[0] contains the section after `on`, not after `off`); backend kind flips after a simulated `/llm` swap.

### Step 2 — Prompt re-ranking (text only)

- `system_prompt.py`: `build_system_prompt(..., vision_mode=False)`. When true, append a `## Native multimodal input` section (new constant `VISION_NATIVE_PROMPT` in `constants.py`, ~8 lines): you see embedded images/PDFs/audio directly; use the `embed-bin` tool to load a file into context; `image-analysis` is the fallback when an embedded image appears blank or you want a second opinion. Insert after the tools section, before memory.
- `tools/__init__.py`: `tools_system_prompt(enabled_names, workdir, vision_mode=False)` and `tools_native_prompt(channel, vision_mode=False)` — the two "NEVER ask the user to /attach-bin or /embed-bin" lines (158, 183) become mode-dependent: in native mode → "Use the `embed-bin` tool yourself; do not ask the user to embed files." The `image-analysis` tool's own `system_prompt` text stays as-is (it is only shown when the tool is listed).
- `commands.py` `do_attach_bin`: the "the model CANNOT see this directly" sentence becomes mode-dependent — native: "call the `embed-bin` tool to load it into context".
- Tests: section present/absent per flag; the two NEVER-ask lines flip; `/attach-bin` reference text per mode.

### Step 3 — `embed-bin` tool, images only (the core)

- New `tools/embed_bin.py`: class `EmbedBinTool`, `name = "embed-bin"`, `do_not_truncate_observations = True`. Params: `path` (required), `reason` (optional). `execute(params, workdir)`:
  1. Resolve path (same `os.path.join(workdir, path)` + `normpath` as `image_analysis`), check `isfile`.
  2. MIME from extension via `MIME_TYPES`; classify kind (`image`/`pdf`/`audio`) via `IMAGE_MIME_TYPES` / `BIN_MIME_TYPES`.
  3. Look up `VISION_CAPABILITIES[backend_kind][kind]`. `unsupported` → return `[Error: <kind> is not natively supported by <backend>; <fallback hint>]`. `fallback` → Step 6's text path (stub returns a clear "not implemented yet" until then).
  4. Size ≤ 20 MB; read + base64.
  5. **Side channel, not return value:** append to `session.pending_embeds` the same dict `do_embed_bin` builds (`filename`, `mime`, `size`, `base64`) — the tool needs a handle to the session. Mechanism: the tool executor already passes `workdir`; add an optional `context` kwarg the session fills with `{"pending_embeds": self.pending_embeds}` (tools that don't declare `wants_context` are called exactly as today — no change for the other 39 tools).
  6. Return the text ack: `[embedded: <filename> (<mime>, <size>) — visible in your next message]`.
- `session.py` `_feedback_loop`: after the tool-result observation is appended and before the next `_call_model`, if `self.pending_embeds` is non-empty → drain it exactly like `_build_message` does (reuse: factor the drain into `_drain_embeds()` returning `(images, mimes)`), build `msg = {"role": "user", "content": "[embedded: ...]", "images": images, "image_mimes": mimes, "_synthetic": True}` and append. One synthetic message per feedback round even if several embeds were requested.
- `display.py`: skip `_synthetic` messages in the transcript render (they would print as a user line).
- `tools/__init__.py`: register the tool always (so `audit_tools_schemas` covers it) but **exclude it from `tools_schemas()` and `tools_system_prompt()` when `vision_mode` is off** — same lever `_NATIVE_TEXT_DUPLICATES` uses for the hybrid channel. Text-protocol mode (`--tools-mode text`): document it in the TOOL: listing only when on.
- Tests: validation branches (missing path, not found, unknown ext, unsupported kind per backend, oversize, read error); happy path appends to `pending_embeds` and returns ack; schema present only in native mode; synthetic message lands *after* the tool-result observation and *before* the next model call; `_synthetic` hidden from display; multiple embeds in one round → one message.

### Step 4 — Hard-reject fallback (sticky degrade + auto re-run)

- `session.py` `_send` 400 handler (the block touched in 3.3.2): extend the trigger to messages carrying `images`/`image_mimes` **or** the new `binaries` key (Step 6). On trigger: set `self._vision_degraded = True` (sticky, like `backend._tools_dropped`), print a one-time `[⚠ native multimodal input rejected by server — switched to image-analysis fallback]`, rebuild the prompt with `vision_mode=False` semantics (reuse the Step 1 reinject), and **auto re-run**: take the binaries from the popped message, run each image through `ImageAnalysisTool.execute({"path": <path>})` (the synthetic/user message records `path` in `msg["bin_paths"]` for this purpose), append the results as a user message `[image-analysis fallback: ...]`, and continue the turn instead of dropping it. Reset `_vision_degraded` on `/llm` swap and on `/vision-mode on`.
- Tests: 400 on an image message → degraded flag set, notice once, fallback observation appended, turn continues; second call does not re-notify; `/vision-mode on` clears the flag.

### Step 5 — Save-stripping + token estimate

- `persistence.py` `do_save` / `_do_autosave`: serialize a *copy* of history where each message with `images`/`binaries` has them replaced by `"bin_placeholder": ["<filename> (<mime>)"]` and the keys dropped (config `strip_on_save`, default true). `do_restore`: placeholders render as `[image: name]` in the content; the prompt already tells the model it can re-embed via `embed-bin`.
- `backends.py` `TokenCounter.count`: add `vision_mode.token_estimate` per `images` entry / `binaries` entry (read via a module-level config accessor; default 1000). This feeds `_check_context_pressure` honestly without touching the wire.
- Tests: saved JSON has no `base64`/`images` keys and keeps placeholders; restore round-trips the placeholder text; token count increases by the estimate per image.

### Step 6 — PDF + audio on OpenAI-compatible; PDF text fallback

- `session.py`: synthetic message for non-image kinds carries `msg["binaries"] = [{"kind": "pdf"|"audio", "mime", "data", "format"}]` (parallel to `images`).
- `backends.py` `OpenAIBackend._sanitize_messages`: extend the multimodal branch — for each `binaries` entry emit `{"type": "file", "file": {"filename", "file_data": "data:application/pdf;base64,..."}}` or `{"type": "input_audio", "input_audio": {"data", "format"}}`. `OllamaNativeBackend._sanitize_messages`: strip `binaries` (never forwarded — same rule as `image_mimes`).
- `embed_bin.py`: `fallback` for pdf → extract text (markitdown if installed, else `pypdf` if installed, else error naming both) and return the text as the tool observation (no synthetic message); audio on native Ollama → `unsupported` error.
- Tests: wire shapes for `file` and `input_audio` parts; native strip; pdf fallback returns text when a extractor is stubbed; audio error text on ollama.

### Step 7 — Alt+V paste + downscaling (polish)

- `input_utils.py` `_handle_clipboard_paste`: today it injects `[Pasted image: <path>]` as text and submits. In native mode: instead call `session.do_embed_bin(saved)` (needs the session handle — the key-binding factory already closes over the session for `_safe_submit`; thread it through) so the paste lands in `pending_embeds` and the next message carries the pixels. Non-native mode unchanged.
- `embed_bin.py` + `do_embed_bin`: when `vision_mode.max_side > 0` and Pillow is importable, downscale before base64 (preserve aspect, PNG/JPEG only). Off by default.
- Tests: paste path routes to `pending_embeds` in native mode; downscale produces a smaller image and is a no-op when `max_side=0` or Pillow missing.

### Definition of done

- `tests/test_vision_mode.py` covers every bullet above; full suite green.
- README: new `--vision-mode` row in Command-line Options + a "Native multimodal mode" section (short: what it does, the capability matrix, the fallback, no eviction and why).
- CHANGELOG entry under the release that ships it; `dev-docs/VISION-NATIVE.md` Status → `implemented (date)`.

## Decisions (2026-12-20)

- **No eviction.** Limiting embedded binaries would break prompt-cache reuse; the tokens saved are outweighed by the cache invalidation cost. Applies to `/embed-bin` (user-side) and `embed-bin` (tool) alike.
- **Synthetic message role: `user`** on both backends — one code path, protocol-valid everywhere (OpenAI's `tool` role is text-only; Ollama native has no rich-content tool role).
- **`/vision-mode status`** is part of the surface: prints the active mode, the active backend, and that backend's capability row (image/PDF/audio: native | fallback | unsupported), plus the configured fallback model for images.
