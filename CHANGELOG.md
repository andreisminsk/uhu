# Changelog

All notable changes per release. Versions tracked in `uhu-ver.txt`; commits landing between version bumps accumulate under the following bump.

## [3.5.3] - 2026-12-31

- Fix non-ASCII (e.g. Cyrillic) clipboard text paste on Windows (field 2026-12-31, Win11, Python 3.15): `Win32Terminal.clipboard_get_text` ran `powershell Get-Clipboard` with `text=True` and no explicit encoding — Python decoded the pipe with the ANSI codepage while PowerShell emits the console OEM codepage (cp866 for Cyrillic), so subprocess's reader thread died with `UnicodeDecodeError` (scary traceback, paste silently did nothing). The command now sets `[Console]::OutputEncoding` to UTF-8, `subprocess.run` decodes with `encoding='utf-8', errors='replace'`, and a possible BOM is stripped. Also switched to `Get-Clipboard -Raw` to preserve exact multiline text. POSIX path (pbpaste/xclip/wl-paste) unaffected — locale is UTF-8 there.

## [3.5.2] - 2026-12-30

- Fix skills invocation depending on tool mode (field case 2026-12-30, design: dev-docs/SKILLS-MODE-INDEPENDENCE.md). With `--skills` on and native tools active, the model fabricated a text render of a native tool call to an LLM-analysis tool instead of invoking the explicitly requested architect skill — no skill ran, the turn produced nothing (the response matched the anti-echo degenerate-shape guard, which can only warn after the fact). Root cause was prompt-side, not execution-side: `process_actions` always executed skill actions when `--skills` was on, but in the composed prompt the native-tools rules said "ALL actions go through native tool calls / do NOT use text action formats" while the skills section teaches the text-block SKILL invocation format — a direct contradiction small models resolve in favor of the native rules, treating skill invocations as inert and improvising tool substitutes (a raw LLM analysis call with an architect-style system prompt bypasses the skill's lazy-loaded workflow). Three prompt-side fixes: (1) `AGENT_NATIVE_TOOLS_RULES` / `AGENT_NATIVE_TOOLS_RULES_HYBRID` gain an explicit skills exemption — skill invocations on the text channel are the ONE exception, parsed and executed regardless of mode, never routed through native tool calls; (2) `skills_system_prompt` gains a `native_tools` param emitting, ahead of the activation rules, a mode-independence overlay — the text-channel carve-out plus a "SKILLS WIN OVER TOOL SUBSTITUTES" arbitration rule (invoke the matching skill instead of improvising an equivalent tool flow; tools only after the skill has run or when no skill matches); (3) `build_system_prompt` passes `native_tools` through — all four rebuild paths (session init, `/llm` swap, native-tools rebuild, restore) flow through it, so the one-hop change covers every prompt rebuild. No-arg `skills_system_prompt()` output is byte-identical legacy shape (no overlay in text mode); tools-only/agent-only prompts unchanged. Execution path untouched. Tests: tests/test_skills_mode_independence.py (13) — constants exemptions in both variants, overlay ordering/content, empty-registry safety, composed-prompt mode matrix (native-skills hybrid/text, tools-only, skills-only, agent-only). Suite: 434 passed, 16 skipped.

- Wave 2 — skills as native tool schemas (field 2026-12-30, second report, same dev-doc). The failure changed shape after the prompt-side fix: with the skills-overlay in place the model made a REAL native tool call — to `llm_query` with an architect-style system prompt — instead of the requested architect skill, and the merge pipeline executed it. Prompt text lost to the strongest steering signal: the actual tools array on the wire. Meet-the-model-where-it-is fix: (1) `skills_schemas()` in skills/__init__.py — every enabled skill ships as a native function schema (flat-params → JSON Schema mirror of the tools builder; description prefixed "Skill: "; float→number alias mapped for the wire validator); (2) `session._native_tools_schemas()` appends skill schemas to the tools array when `--skills` is on (tool-name collision: tool wins — rare and safe); (3) `actions.py` merge step and render-recovery path route native calls whose name matches a registered skill into `{"type": "skill"}` actions via the new `_native_to_skill_or_tool()` — they flow through the standard skill approval gate, `_skill_auto_approve` workflow unlock, and lazy-load observation path; `_native_action_dicts` remains for the feedback-loop pre-parse (loop detection hashes tool/skill signatures identically, no change needed); (4) prompt overlay reworded to teach the native-first invocation. Tests: +7 (schemas wire shape, enabled_names filter, session wiring both flags, skill-first conversion, unknown-name passthrough, skill loop signature). Suite: 441 passed, 16 skipped.

- Wave 3 — hybrid-channel coherence (field 2026-12-30, owner observed the failure in `--tools-mode hybrid`). Three contradictions/cleanups: (1) `AGENT_NATIVE_TOOLS_RULES_HYBRID` — the wave-1 wording "never route skills through native tool calls" now contradicted wave-2's native skill schemas; replaced with "Skills run on EITHER channel: text block (preferred — transparent) OR a native tool call (skill schemas ship in the tools array) — both execute the same workflow; pick one per invocation, never both"; (2) `skills_system_prompt` overlay is channel-aware keyed on the actual channel vocabulary — `tools` → "SKILLS VIA NATIVE TOOL CALLS (preferred…)", `hybrid` → "SKILLS ON EITHER CHANNEL… never emit both for the same skill", text mode → unchanged legacy shape; the shared "SKILLS WIN OVER TOOL SUBSTITUTES" line rides in all native variants (wave-2's builder briefly leaked it into text mode — fixed and pinned by test); (3) cross-channel dedup — the native merge step and render-recovery path dedupe native SKILL calls against text-parsed SKILL blocks by name+params signature, so a model emitting both channels for the same skill in hybrid executes it exactly once. Tests: +1 hybrid overlay/dedup assertions; final suite 442 passed, 16 skipped.

## [3.5.1] - 2026-12-26

- Add `/revert-bin [all]` — manual binary eviction from history (design: dev-docs/REVERT-BIN.md). A non-vision model in `--vision-mode native` can end up with embedded binaries in history that the backend rejects with a 400 on every subsequent model call — and every escape hatch that needs an LLM call (`/compact`) dies with it, so the session is bricked. Two fixes ship together: (1) the vision hard-reject ladder (pop rejected message + sticky `_vision_degraded` + image-analysis re-analysis + auto re-run), previously only in `_send`, is factored into `_handle_vision_hard_reject` and wired into the feedback-loop and grace-round model calls — the actual poison path was the feedback loop, where a model-initiated `embed-bin` landed the synthetic message and the generic handler left it in history; (2) `/revert-bin` strips the binary fields (`images`, `image_mimes`, `binaries`, `bin_paths`) from the last embed-bearing message (`all`: every message), appends a tombstone naming the file/mime/disk path so the model's dangling reference to the tool ack is corrected, and clears `pending_embeds` — pure local history surgery, no LLM calls, works when the session is bricked. Does NOT touch `_vision_degraded` (backend capability state — `/vision-mode native` re-assert clears it). Naming: session method is `ChatSession.revert_bin(all=)`, the CommandMixin arg parser is `do_revert_bin(args_str)` — distinct names so the parser is not shadowed in the MRO. Error notices on hard reject now mention `/revert-bin`. Field fix (2026-12-26, same day): the ladder's re-run nested a feedback loop when called FROM the feedback loop, double-processing the same assistant message and printing "Done — no more actions" twice. `_handle_vision_hard_reject` gains a `rerun` flag — the feedback-loop call site passes `rerun=False` (model call only; the outer loop continues and processes the response itself), `_send` and the grace round keep the full re-run; the grace-round site now `return`s on handling (no spurious "Noted." + "Max feedback rounds" wrap-up after a completed turn). Tests: tests/test_revert_bin.py (22) — adds test_feedback_loop_ladder_no_double_done (exactly one "Done"). Suite: 424 passed, 13 skipped.

## [3.4.1] - 2026-12-22

- Make auto-compaction opt-in: new `--auto-compact off|on` CLI flag and `/auto-compact [on|off]` slash command (default `off`). Previously the 95% branch of `_check_context_pressure` unconditionally ran `do_compact()`; now it compacts only when the session setting is `on`, otherwise it prints a stronger warning suggesting `/compact` or enabling `/auto-compact on`. The 85% warning is unchanged. The setting is per-session (no persistence, like `/sound`), stored as `session.auto_compact`, wired via `ChatSession(auto_compact=...)`, and shown in the startup banner (`Auto-compact: on|off`). Dispatch: the `/auto-compact` prefix is registered before `/auto` in `_PREFIX_COMMANDS` so it is not swallowed by the shorter `/auto` prefix match; `/auto-compact` with no args shows the current state, invalid values print an error. Tests: tests/test_auto_compact.py (12) — CLI defaults/choices/rejection, session default + constructor wiring, pressure behavior (off → warn only, on → compacts, 85% → warn only), slash dispatch (show, set on/off, invalid arg, not-routed-to-/auto, plain /auto still routes).

## [3.3.4] - 2026-12-21
- Add generation-speed (tok/s) to the per-turn out/ctx indicator (owner request 2026-12-21): `[out: 243 tokens | session: 17724 | 61.2 tok/s]`. New per-call backend stat `last_tokens_per_second`, following the existing `last_*` contract (reset each call in `LLMBackend.call()`, stashed by the backend, read by `show_ctx()`). Native Ollama is exact server-side: `eval_count / (eval_duration / 1e9)` from the final `done` chunk (streaming) or the blocking response — measures pure generation, prompt processing excluded. OpenAI-compatible endpoints (no server duration field) fall back to wall-clock around `LLMBackend.call()` (includes TPM wait, trimming, queue and reasoning time), shown with a tilde prefix (`~61.2 tok/s`) — same honesty convention as the `~` token estimate. Fallback skipped for sub-100ms calls to avoid absurd numbers. Placement per owner follow-up (2026-12-21): tok/s renders after the session total, and composes with the reasoning breakdown — `[out: N tokens (c|r) | session: T | X tok/s]`. Omitted entirely when unmeasurable (no `eval_duration` / no output count). Full default suite green (tests/, 2026-12-21).

## [3.3.3] - 2026-12-21

- Fix Alt+V image paste in `--vision-mode native` (field 2026-12-21, Win11): the paste itself worked end-to-end (verified in a real Windows Terminal console — key binding fires, Pillow detects and saves the clipboard image, `_on_image_paste` queues the embed), but pressing Enter afterwards never sent it. The main loop's empty-input branch sent only `pending_content`; for `pending_embeds` it printed `[Image(s) embedded — type your question and press Enter to send]` and continued — so the documented "press Enter to send as-is" flow looped forever printing the hint and the image never reached the model. The branch now sends when either list is pending: `_build_message("")` drains both, and its existing empty-input rule appends "Describe this image." when only embeds are queued, so the turn is never lost. Tools-mode Alt+V (text `[Pasted image: <path>]` reference) is unaffected. Tests: tests/test_altv_empty_enter.py (4) — embeds-only sends, content-only sends, both drain together, neither pending doesn't call _send. Suite: 389 passed, 13 skipped.
- Fix Alt+V image paste in tools mode (default) on Win11 (field 2026-12-21): two root causes. (1) The `uhu` console script ran under a Python without Pillow — `clipboard_has_image` hit `ImportError → False` and Alt+V silently did nothing (no image, no text, no error). Pillow is now a **core dependency** in `pyproject.toml` (installed with `pip install -e .`), not just the `clipboard` extra; README updated accordingly. (2) `Win32Terminal.clipboard_has_image`/`clipboard_save_image` only recognized a PIL Image object — when the clipboard holds a copied image *file* (CF_HDROP file list, e.g. Explorer copy), PIL's `grabclipboard()` returns a list of paths, the `.size` check failed, and Alt+V again did nothing. Both methods now fall back to `_clipboard_image_from_filelist`: first path with an image extension is opened and used. Verified end-to-end under the real uhu interpreter with a real Snipping Tool snip (PNG/CF_DIB/CF_DIBV5 formats) and a synthetic CF_HDROP placement probe.

## [3.3.2] - 2026-12-20

- Close the vision-native task's heavy-test quarantine audit (CURRENT-TASK.md records the verdict): code review of the `_send`/`_feedback_loop`/`do_compact` interplay found no recursion source — round caps, sticky flags, and sanity-checked summaries bound every path, and the two previously committed hazard fixes (builtins.__import__ recursion stub, JobManager `_watch` thread leaks) cover the field stall. All three quarantined classes then ran for real, one at a time via `job_submit` with hard timeouts on an idle machine: TestSyntheticMessage 5 passed (0.28s), TestSaveStripping 4 passed (0.29s), TestSendHardReject 3 passed + 1 failed → fixed → 4 passed (0.22s); machine stayed flat throughout. The `UHU_VISION_HEAVY=1` quarantine stays as a machine-safety guard (skipped by default), but the recorded verdict changes from "recursion not yet identified" to "audited-safe — run individually under job_submit when needed". Audit bonus fix: `/vision-mode native` (and the `on` synonym) re-asserted in an already-native session never cleared the sticky hard-reject degrade — the clear lived inside the changed-mode branch of `do_vision_mode`, contradicting the documented "on resets the sticky flag" semantics; the clear now fires on every fresh `native` (flip or re-assert) with a visible notice, and `test_vision_on_clears_sticky` passes unmodified.
- Fix the native-mode vision steering (field 2026-12-20): in `--vision-mode native` a mid-session `/vision-mode native` flip rebuilt only the system prompt while the backend kept its tools-schema snapshot — the model was told to call `embed-bin` but its schema never shipped, so glm-5.3-flash:cloud fell through to the always-schematized `image-analysis`. Owner decision (2026-12-20): `embed-bin` becomes an ordinary tool — `tools_schemas()` ships its schema unconditionally (`vision_native` still accepted, now a no-op), and `tools_native_prompt` re-ranks in native mode: embed-bin leads ("load it into your own context … you see it directly on your next turn"), `image-analysis` demoted in text to the fallback ("file not yet embedded, or a second opinion"). The tools-mode ladder stays image-analysis-first: a plain-branch embed-bin mention made glm embed instead of calling image-analysis, so embed-bin remains available-but-unadvertised there (only occurrence is the new negative-case sentence). Also add a negative-case teaching line to the native tools prompt (second field case, same model/session cluster): an invocation written as bold TOOL-style marker text with an unbackticked name plus a fenced JSON block is inert — the parser cannot honor it ("Done — no more actions"); named explicitly per owner decision (teach the wrong shape, don't widen parser tolerance). Tests: test_schema_always_present (both modes), test_native_prompt_uses_embed_bin (native ordering + tools-mode non-advertisement), test_native_prompt_negative_tool_text_example (both channels). Suite: 385 passed, 13 skipped.
- Rename the vision surface pre-release (owner decision 2026-12-20): `--vision-native` (boolean flag) becomes `--vision-mode native|tools` (a `choices` option, default `tools`) so it reads as a mode alongside `--tools-mode`; `/vision-native on|off` becomes `/vision-mode native|tools|status` (`on|off` still accepted as synonyms; `/vision-native` kept as a dispatch alias). Internals follow the same vocabulary: `session.vision_mode` is the string, `session.vision_native` a read-only property (`mode == "native"`), the `.ollama_agent.json` section is `vision_mode` (`token_estimate`/`strip_on_save`/`max_side`), and the prompt/schema builders (`build_system_prompt`, `tools_system_prompt`, `tools_native_prompt`, `tools_schemas`) take a `vision_native` bool. Startup banner shows `Vision: native|tools`; `/vision-mode` changes log as `[/vision-mode: native|tools — <state>]`. No compatibility shim beyond the bool-tolerant constructor and the `/vision-native` alias — the feature was never released. Tests updated (argparse choices, native|tools args, alias dispatch, log format). Suite: 385 passed, 13 skipped.
- Add Step 7 of the vision-native plan — Alt+V paste routing + optional downscaling: in native multimodal mode a pasted clipboard image is queued as a real embed (`session._on_image_paste` → the same `pending_embeds` entry `/embed-bin` builds, with `path` recorded for the Step 4 fallback) instead of the text-only `[Pasted image: <path>]` reference; the prompt stays empty so the user types a question or presses Enter to send as-is. Non-native mode is unchanged. The paste handler gains an opt-in `on_image_paste` callback threaded through `read_full_input` → `PromptToolkitInput.read` → `_try_prompt_toolkit_input` (default `None` — every other caller is untouched). Downscaling: new `tools/embed_utils.py` (`read_for_embed`, `downscale_image`) shared by `do_embed_bin` and the `embed-bin` tool so both paths embed identical bytes — when `vision_native.max_side > 0` and Pillow is importable, PNG/JPEG images are resized to that max side (aspect preserved, PNG stays PNG, JPEG stays JPEG, quality 85) before base64; off by default, other formats pass through, a missing Pillow or a decode error embeds the original. The embedded `size` reflects the post-downscale bytes. Field-found by the tests: `read_for_embed` now checks `isfile` before `getsize` (a missing file raised `FileNotFoundError` instead of returning an error). Tests: tests/test_vision_native.py TestClipboardPasteNative + TestDownscale (10) — suite 381 passed, 13 skipped.
- Change the vision-mode indicator placement (owner request 2026-12-20): the per-context `[vision: native|tool]` line printed after every `[ctx: ...]` indicator is removed. The active mode now shows once at startup — appended to the `Connected | ...` banner line after `Autosave: True` as `| Vision: native|tool` — and every `/vision-native` state change is written to the conversation log (`[/vision-native: on|off — <state>]`). Tests: tests/test_vision_native.py TestVisionStatusLine (no per-ctx line; mode change logged).
- Add the vision-native hard-reject fallback ladder (Step 4 of the plan): the `_send` 400-handler now triggers on messages carrying `images`/`image_mimes` **or** the new `binaries` key. In a vision-native session the first rejection sets a sticky `_vision_degraded` flag (like `_tools_dropped`), prints a one-time `[⚠ native multimodal input rejected by server — switched to image-analysis fallback]` notice, rebuilds the prompt with fallback guidance, and **auto re-runs the turn**: `_vision_fallback_reanalyze` routes every recorded `bin_paths` image through the real `image-analysis` tool, appends the results as a user message, and calls the model on it — the user's turn is not lost. Subsequent rejections print a short notice and drop the message (no double reinject). `/vision-native on` and `/llm` swaps reset the sticky flag. Non-vision sessions keep the legacy plain notice. Tests: tests/test_vision_native.py TestSendHardReject (quarantined — see below).
- Add PDF + audio native wire parts and the PDF text-extraction fallback (Step 6 of the plan): `embed-bin` on an OpenAI-compatible backend now embeds PDF/audio too — the synthetic message carries `msg["binaries"]` entries (`kind`/`mime`/`data`/`format`/`filename`), and `OpenAIBackend._sanitize_messages` emits them as `file` (PDF, `data:application/pdf;base64,...`) and `input_audio` (audio, wav/mp3) content parts at the wire boundary; `OllamaNativeBackend` strips `binaries`/`bin_paths`/`_synthetic` (never forwarded — same rule as `image_mimes`). On native Ollama, PDF routes to the new text-extraction fallback (`_extract_pdf_text`: markitdown → pypdf → clear error naming `pip install pypdf`; a markitdown convert error falls through to pypdf instead of masking it — field-found by the tests), audio errors with no fallback. Mixed image+PDF embeds keep `images`/`image_mimes` aligned (built from image entries only). `/attach-bin` reference text is mode-dependent (native: call `embed-bin`; off: image-analysis). Tests: wire shapes per part type, native strip, pdf fallback paths, mixed-embed alignment.
- Fix a machine-stalling test hazard in tests/test_vision_native.py (field 2026-12-20): a `builtins.__import__` replacement lambda referenced `__import__` by its old binding — infinite recursion inside importlib, StackOverflow (0xC00000FD), memory climbing to 100% in seconds, machine unresponsive. Rewritten with `sys.modules` stubs only (never stub `__import__`; `_NoModule` raising ImportError on getattr is portable — Python 3.15 no longer raises ImportError for `sys.modules[name] = None`). The fixture also hard-stubs `backend.call` (no real model call can leave the process even if a per-test patch is forgotten) and replaces `JobManager` (real ones leaked `_watch` threads — dozens of live threads per run). Session-interop-heavy test classes (`TestSyntheticMessage`, `TestSaveStripping`, `TestSendHardReject`) are quarantined behind `UHU_VISION_HEAVY=1` (skipped by default) pending a recursion audit of the `_send`/`_feedback_loop` paths. Suite: 371 passed, 13 skipped.
- Add the `embed-bin` model-callable tool + synthetic embed message (Step 3 of the vision-native plan): a new `EmbedBinTool` in `tools/embed_bin.py` — `path` (required) + `reason` (optional); validation mirrors `/embed-bin` (exists, MIME from extension, kind classification image/pdf/audio, ≤ 20 MB) then routes through the Step 0 capability matrix (`VISION_CAPABILITIES[backend_kind][kind]`): `unsupported` → error naming the limitation (audio on ollama: no fallback; pdf on ollama: text-extraction fallback pending Step 6); `native` → base64-reads the file and appends to `session.pending_embeds` and returns a short text ack (`[embedded: f.png (image/png, 12.3 KB) — visible in your next message]`). The tool result cannot carry an image (OpenAI `tool` role is text-only), so the harness appends a **synthetic user message** right after the round's tool-result observation and before the next model call — `session._drain_tool_embeds()` (drain factored into `_drain_embeds()`) builds `{role: user, images, image_mimes, _synthetic: true, bin_paths}` (bin_paths feeds the Step 4 image-analysis fallback; one message per round for multiple embeds; also drained on the loop's early-return 'Done' path so an ack followed by 'Done' still lands the pixels). The tool receives `session.pending_embeds` + `_backend_kind` via a new opt-in `context=` kwarg — tools declaring `wants_context` get it, the `(params, workdir)` signature is unchanged for all others (actions.py `_tool_context`). Schema gating: embed-bin is registered always (schema audit covers it) but excluded from `tools_schemas()` unless `vision_native` is on. `/compact` excludes synthetic messages from summarization input and re-appends them verbatim (no-eviction decision); display treats `_synthetic` as telemetry. Tests: tests/test_vision_native.py embed-bin validation branches, schema gate, synthetic-message shape/placement/multi-embed-drain — suite 371 passed.
- Add vision-native save-stripping + token estimate (Step 5 of the plan): `persistence.py` `_strip_binaries_for_save()` — `do_save` and `_do_autosave` serialize a copy of history where each message carrying `images`/`binaries` is stripped to `bin_placeholder: [<bin_paths or generated names>]` (config `vision_native.strip_on_save`, default true; session files stay small, base64 never hits disk under autosave); `do_restore` renders placeholders into the message content as `[names — no longer in context; re-embed with the embed-bin tool if needed]`. `backends.py` `TokenCounter.count` adds a flat per-binary token estimate (`vision_native.token_estimate`, default 1000) per `images`/`binaries` entry so the 85%/95% context-pressure warnings stay honest (encoder and chars/4 fallback paths both count the addon). Tests: strip-on-save on/off round-trip, saved JSON has no base64, restore placeholder text, token estimate default/override/fallback — suite 371 passed.
- Add the foundation for `--vision-native` (native multimodal mode, design in dev-docs/VISION-NATIVE.md) — Step 0 of the implementation plan, no behavior change: a `VISION_CAPABILITIES` matrix in `constants.py` (per backend × binary kind: ollama = images only; OpenAI-compatible = images/PDF/audio) backed by binary-kind classification sets (`BIN_IMAGE_EXTENSIONS` derived from `IMAGE_MIME_TYPES` with svg dropped, `BIN_PDF_EXTENSIONS`, `BIN_AUDIO_EXTENSIONS`, `BIN_MIME_TYPES` audio MIMEs) so tool validation, prompt text, and fallback logic read one source. New top-level `vision_native` config section (`token_estimate` 1000, `strip_on_save` true, `max_side` 0) with a `get_vision_config()` deep-merging accessor in `tools/_config.py` — user configs inherit vision defaults even when setting only unrelated keys. Tests: tests/test_vision_native.py (14 — matrix shape/vocabulary, kind-set derivation, disjointness, svg exclusion, config defaults, deep-merge override, garbage-config tolerance). Suite: 320 passed.
- Add the `--vision-native` UX surface (Step 1 of the plan): CLI flag (argparse extracted into `build_parser()` so tests can inspect semantics — same pattern as the 3.1.8 probe work), `session.vision_native` state + `_backend_kind` (recomputed on `/llm` swaps, drives the Step 0 capability matrix), and the `/vision-native [on|off|status]` slash command — toggle/set prints mode state and rebuilds the system prompt via a do_sober-style reinject (history[0] replaced, fresh system + assistant ack) so the prompt flips without a restart; `status` prints mode, backend kind, that backend's capability row (native / fallback wording), and the configured `tools.image_analysis.model`. Prompt plumbing: `build_system_prompt(..., vision_native=)` appends the new lean `VISION_NATIVE_PROMPT` section when on; the "NEVER ask the user to attach" guidance in `tools_native_prompt`/`tools_system_prompt` becomes mode-dependent (native: use `embed-bin` yourself, `image-analysis` is the fallback). Status line: `show_ctx` appends `[vision: native|tool]` (telemetry-colored, logged). Tests: tests/test_vision_native.py (+21 — argparse semantics, toggle/on/off/usage, status rows per backend, prompt rebuild flips, `_backend_kind` swap, status line). Suite: 341 passed.
- Fix `/embed-bin` images mislabeled as JPEG on the OpenAI-compatible wire (field-found 2026-12-20): `_build_message` kept only `e["base64"]` from each pending embed, so the per-image MIME was lost before reaching history and `OpenAIBackend._sanitize_messages` had to hardcode `image/jpeg` for every embedded image — a PNG went out labeled as JPEG. The MIME now travels in a parallel `msg["image_mimes"]` list from `pending_embeds` through `_build_message` into history, consumed at the OpenAI wire boundary for the data-URI type. Native Ollama strips the key in its sanitizer (`/api/chat` has no such field and may reject unknown keys). Sessions restored from before `image_mimes` existed fall back to jpeg per image. `IMAGE_MIME_TYPES` moved to `constants.py` (shared by `/embed-bin` and the `image-analysis` tool). Tests: tests/test_embed_bin_mimes.py (5 tests), tests/test_openai_images.py (12 tests — per-image MIME, mixed types, missing/short/empty-entry fallback, no wire leak, no history mutation, native strip).
- Fix `image-analysis` `max_tokens` routed through `coerce_timeout` (field-found 2026-12-20): a token count was being coerced as a timeout — returned a float, and `0` was treated as "unset" via `or`. Now coerced to a positive int directly: numeric strings accepted, bool/None/unparsable/non-positive fall back to the config default (4096 when unset). Tests: tests/test_image_analysis.py (coercion edge cases, parametrized invalid values).
- Fix `/embed-bin` and `/attach-bin` quote stripping (field-found 2026-12-20): both commands removed any leading+trailing quote pair regardless of whether they matched, so `"a.png'` lost both characters. New shared `_unquote_path()` in `commands.py` strips only a *matching* pair — a lone quote is kept, since it may be a legitimate filename character. Tests: tests/test_embed_bin_command.py (6 `_unquote_path` cases).
- Add `/embed-bin` command-handler test coverage (previously only `_build_message` and the wire conversion were tested): tests/test_embed_bin_command.py (16 tests — usage, file not found, unknown extension, non-image type, oversize, read error, happy path with base64/mime/size, relative-path resolution against workdir, quoted path, multi-image accumulation).
- Fix 5 shadowed duplicate tests in tests/test_openai_images.py (field-found 2026-12-20): `test_image_mimes_used_for_data_uri` was defined 3× and `test_image_mimes_short_list_falls_back_to_jpeg` / `test_image_mimes_missing_falls_back_to_jpeg` 2× each — Python keeps only the last definition, so those cases silently never ran. Deduplicated, keeping the strongest variant of each; dropped a degenerate case that passed a bare string as `image_mimes` (impossible via `/embed-bin`, which always builds a list). Suite: 306 passed.
- Harden the image-400 handler in `_send` (field-found 2026-12-20): the "model does not support images" detection now checks for `images` **or** `image_mimes` in the failed message; the whole message is rolled back by the existing history-trim loop, so no partial cleanup is required.

## [3.3.1] - 2026-12-20

- Fix spurious `[Interrupted]` during tool-run commands (field-found 2026-12-20, `run_command` running `python -m pytest` with `timeout: 900`): the interrupt fired seconds into the run, long before any timeout — a `KeyboardInterrupt` reached uhu's main loop from the child tree. On Windows, tool-spawned subprocesses inherited uhu's console (`subprocess_flags()` set only `CREATE_NEW_PROCESS_GROUP`), so a console control event raised INSIDE the child (here: a test calling `GenerateConsoleCtrlEvent`; same for a crashed installer) was broadcast to every process attached to that console — including uhu — surfacing as `[Interrupted]` plus a full turn rollback in `_send`. `WindowsTerminal.subprocess_flags()` now adds `CREATE_NO_WINDOW`: the child gets no console at all, output still flows through the pipes. Covers all three spawn sites — `run_with_timeout` (run_command/pytest tools), `CommandRunner` (RUN: blocks), background jobs. Tests: tests/test_console_isolation.py (3 tests — flag pinned, child firing CTRL_C at its console group leaves the parent's `run_with_timeout` untouched, end-to-end tool run reports `GetConsoleWindow() == 0`).
- Fix `run_command` PowerShell fallback rejecting quoted-path commands (field-found 2026-12-20, non-Latin codepage): `_needs_powershell_fallback()` routes `cmd` commands through `powershell -Command`, but a command starting with a quoted path (`"C:\...\python.exe" "script.py"`) is parsed by PowerShell as an EXPRESSION, not a command — `ParserError: UnexpectedToken`. The fallback now prefixes the `&` call operator when the command starts with a quote.
- Fix live one-shot script poisoning the regression suite (field-found 2026-12-20): `tests/test_img_analysis_live.py` replaced `ollama_agent.tools._config.load_config` with a bare module-level assignment (no monkeypatch, no teardown) — its fake config has no `mcpServers`, so every later `MCPManager` test saw zero servers and the three `tests/test_mcp_filter.py` connection tests failed in the full run (passed in isolation). Moved to `process-tests/img_analysis_live.py` (live scripts are excluded from the default suite by policy — see pyproject.toml) with the patch scoped save/restore around the run.

## [3.2.1] - 2026-12-19

- Add `--mcp` server filtering: bare `--mcp` still connects all servers configured under `mcpServers` in `.ollama_agent.json`; `--mcp name1,name2` (or `--mcp=name`) connects only the named servers — useful to skip slow or irrelevant servers. Unknown names warn (`[MCP] Warning: unknown server 'x' in --mcp filter (configured: ...)`) and are skipped, never a hard error — matching the existing per-server connection-failure handling. `MCPManager` gains a `server_filter` parameter; `enabled: false` servers remain skipped even when named. Tests: tests/test_mcp_filter.py (6 tests — bare flag connects all, filter connects only named, unknown warns+skips, all-unknown returns empty, enabled:false respected, argparse semantics).
- Add AGENTS.md support (cross-tool agent instructions convention): a workdir `AGENTS.md` is now loaded into the system prompt like PROJ-MEMORY.md — project-scope, same priority as Project Memory (overrides agent memory on conflicts), injected verbatim under an `[AGENTS.md — project-scope agent instructions]` label (the file is free-form markdown owned by the project, so its own headings carry the structure — no section re-formatting). Read-only by design: `/memorize` and `/compact memory` never touch it. Size-guarded with the existing memory thresholds (`memory.max_lines` / `warn_threshold` in `.ollama_agent.json`): startup warnings "AGENTS.md is getting large" / "AGENTS.md is at capacity". New `load_agents_md()` in `ollama_agent/memory.py`; `build_memory_prompt()` appends it after Project/Agent Memory. Tests: tests/test_agents_md.py (9 tests — absent file, load, injection, verbatim passthrough, size warn/critical, presence in full system prompt, absence when no file, coexistence with PROJ-MEMORY).

## [3.1.8] - 2026-12-19

- Fix pre-flight native-tools probe looking like a hang with slow local models (field-found 2026-12-19, local llama.cpp server via `--api-openai`): the probe added in 3.1.7 fires one minimal completion at session start (and after `/llm` rebuilds) before the first user prompt — on a local server loading weights into memory this can take tens of seconds with zero console output, looking like a frozen startup. `_probe_native_tools` now announces itself: `[Probing native tools support — one tiny model call, please wait...]` before the call, `[Probe complete]` after success, `[Probe failed — post-call backstop remains active]` on exception. All three lines are suppressed in quiet mode (one-shot). No behavior change — probe logic, degrade path, and backstop contract untouched.

## [3.1.7] - 2026-12-18

- Fix OpenAI fallback chain letting multi-param rejections escape as uncaught 400s (field-found 2026-12-18, gpt-6.3-astra via ouhu.bat): the chain in `OpenAIBackend._call_create` was single-shot per handler — a request tripping two handlers in sequence (gpt-6.3-astra rejects `reasoning_effort: "none"` AND function tools in `/v1/chat/completions`; the server's own "set reasoning_effort to 'none'" suggestion is a dead end since 'none' is itself rejected with supported values low/medium/high/xhigh) let the second error escape: the reasoning_effort handler popped the param and retried, the retry hit the tools rejection, and no handler caught it — the session died with a raw 400 traceback. `_call_create` is now an iterative loop over kwargs-guarded handlers (`_fallback_strip`): each handler fires at most once per call (presence-checked against kwargs, so an error naming an already-stripped param can't re-fire it and spin the loop), and any number of params can be stripped in sequence. Sticky drop flags `_tools_dropped`/`_reasoning_dropped` make the fallback permanent for the backend's lifetime — `_build_create_kwargs` stops sending the rejected param instead of burning a 400+retry on every call (a fresh backend via `/llm` or `/think-level` resets them); the session prints a one-time `[⚠ native tools rejected by server — switched to text protocol]` notice when the tools drop fires. Also added the previously unreachable standalone `max_tokens`-rejected handler (it was only reachable through nested try/except after a max_completion_tokens switch). Tests: tests/test_openai_fallback_chain.py (12 regression tests — the field case with both params stripped iteratively, tools/reasoning stickiness across calls, flag reset on fresh backend, classic single-param rejections (temperature, temperature+top_p, stream_options, extra_body top_k, presence_penalty), cap chain max_completion_tokens→max_tokens→none, unknown-error passthrough with no blind retries, kwargs-guard no-spin).
- Fix tools-drop fallback leaving the model blind to tools (field-found 2026-12-18, second report, gpt-6.3-astra): the fallback-chain fix stopped the 400 crash, but the model then reported "I don't see tools" — the hybrid/native system prompt strips the text TOOL: protocol docs and the per-tool name/description listing (they were replaced by native schemas, which the server had just refused to deliver), so after the drop the model had no way to learn the text protocol or even know which tools exist. The drop now degrades the session fully: `_call_model` flips `_native_solicit` off, sets `_native_downgrade`, rebuilds the system prompt in text mode (`_degrade_system_prompt_to_text` — history[0] replaced with the text-protocol prompt including the `**TOOL:`name`**` invocation format and the full tool listing, then re-injected as a fresh system message + assistant ack, mirroring /sober), and prints a one-time notice. `/llm` backend rebuilds reset the degrade state so a new model gets a fresh solicitation chance. Tests: tests/test_tools_drop_degrade.py (5 regression tests — hybrid-vs-text prompt discriminator sanity, degrade flips solicit/downgrade and rebuilds history[0] with TOOL: docs + tool listing, one-time degrade (no duplicate system messages on subsequent calls), /llm reset, healthy-backend no-op).
- Fix three tool-usage gaps surfaced by the degraded text-protocol session (field-found 2026-12-18, third report, gpt-6.3-astra): (1) job_submit's system-prompt example used the wrong tool name — `"tool": "image_analysis"` (underscore) while the registry name is `image-analysis` (hyphen); the model copied the example verbatim and the job failed with "Unknown tool". Example corrected. (2) `_tool_wrap_worker` did exact-only registry lookup — direct TOOL calls get hyphen/underscore normalization via `resolve_tool_name`, but tool-wrap mode didn't; it now falls back to `resolve_tool_name` on a miss (genuinely unknown names still fail). `execute_tool` additionally normalizes the wrapped name in params BEFORE the safety gate, so `_effective_shell_command`'s exact `params.get("tool") == "run_command"` check stays exact and the gate can't be bypassed via name variants. (3) The `/attach-bin` image reference told the model nothing actionable — it asked the user to re-attach an already-attached file; image attachments now state explicitly that the model cannot see the image directly and must call image-analysis with the path. Tests: tests/test_tool_wrap_resolution.py (6 regression tests — example uses registry name, tool-wrap resolves underscore variant, exact name still works, unknown names still fail, execute_tool normalizes wrapped name before the gate, gate exact-match contract documented, attachment reference actionable).
- Fix /embed-bin in-context images never reaching OpenAI-compatible backends (field-found 2026-12-18, fourth report): `_send` stores images as a base64 list under `msg["images"]` (native Ollama shape), but `OpenAIBackend._sanitize_messages` built only `{role, content}` — the images key was silently dropped, so in-context vision only worked on the native Ollama backend. The sanitizer now converts `images` into multimodal content parts (`text` + `image_url` data URIs) at the wire boundary, without mutating stored history (AS-IS-HISTORY-ARCH preserved); already-multimodal content passes through; TokenCounter/HistoryTrimmer confirmed safe on image messages. Tests: tests/test_openai_images.py (9 regression tests — single/multiple image conversion, no-images passthrough, empty list, stored history not mutated, multimodal passthrough, native_tool_calls regression, token counter and trimmer safety).
- Fix image-analysis OpenAI path sending `max_tokens` — rejected by newer models (field-found 2026-12-18, gpt-6.3-astra: "Unsupported parameter: 'max_tokens' ... Use 'max_completion_tokens' instead"). The tool now sends `max_completion_tokens` first and falls back to `max_tokens` on rejection (older gateways) — same contract as the main chat backend. Existing max_tokens tests updated to the new param.
- Fix models demanding the /attach-bin workflow before image analysis (field-found 2026-12-18, fourth report): the tool prompts themselves taught it — `tools_system_prompt` and `tools_native_prompt` both said "use /attach-bin ... before using image-analysis", and the tool's parameter description said "use /attach-bin first to make the model aware of it". But /attach-bin only adds a chat-context reference; the tool reads files from disk itself, so any valid path works directly. All three docs now state the opposite: pass any valid image path directly, /attach-bin is NOT required, NEVER ask the user to attach a file before analyzing it. Tests: tests/test_image_workflow_guidance.py (4 regression tests — text/native prompts don't demand attach, tool docs don't demand attach, /attach-bin reference still actionable).
- Fix pre-flight native-tools probe so the text-protocol degrade lands BEFORE the first response (field-found 2026-12-18, fifth report, gpt-6.3-astra): the post-call degrade in `_call_model` fired only after the first response was generated — prompted with the hybrid system prompt (text TOOL: docs stripped) and rejected native schemas, the model correctly concluded "the image-analysis tool isn't available in this session" and fell back to PowerShell workarounds. New `_probe_native_tools` at session start (and after `/llm` rebuilds): one minimal completion on OpenAI-compatible backends with tools solicitation active; if the server rejects the tools param, the full degrade (solicitation off, text prompt in history[0], one-time notice) applies before any user message — no re-injection needed since no conversation exists yet. Skipped on native Ollama (the /api/tags capability probe covers it) and when tools are off; probe failure (network) leaves the post-call backstop active. `_degrade_system_prompt_to_text` gained a `reinject` flag (mid-conversation keeps the sober-style re-injection; session start doesn't). Tests: tests/test_native_tools_probe.py (6 regression tests — probe degrades before first message, accepting server keeps native, probe skipped on Ollama and with tools off, post-call backstop still works after probe failure, /llm rebuild re-probes).
- Fix OpenAI /v1 rejecting stored native tool_calls with "Missing required parameter: 'messages[N].tool_calls[0].type'" (field-found 2026-12-18, gpt-6.3-astra): `OpenAIBackend._sanitize_messages` emitted the wire shape without the required `"type": "function"` field on each tool_call entry — Ollama's /v1 tolerates the omission, OpenAI's API rejects it. The sanitizer now emits the full spec shape. Tests: tests/test_openai_images.py (new `test_native_tool_calls_have_type_field` + existing sanitizer regression).

## [3.1.6] - 2026-12-17

- Fix Ctrl+C upon MCP invocation corrupting the next call, and stdio reads ignoring the configured timeout (code review 2026-12-17): neither the SSE nor the stdio transport matched JSON-RPC response ids to request ids — SSE did a blind `_response_queue.get()`, stdio consumed the next `stdout.readline()` — so the response to an interrupted (Ctrl+C) or timed-out call stayed in the queue/pipe and was consumed by the NEXT call as its own result: wrong output silently attributed to the wrong tool. Both transports now drain non-matching ids and wait for theirs (id-less responses keep the old accept-first behavior for servers that don't echo ids). stdio additionally enforced NO read timeout at all — `timeout` was stored but never used, `readline()` blocked forever on a hung server and Ctrl+C couldn't break the wait; a daemon reader thread now moves blocking reads off the main thread and `_send_and_receive` waits on a timed, interruptible queue (timeout enforced, Ctrl+C propagates cleanly, late responses drained by id matching; invalid-JSON and EOF errors surface to the caller via the queue). `close()` reaps the reader so reconnects start with a fresh queue; startup MCP connect threads are now daemon. KeyboardInterrupt propagates out of `MCPTool.execute` to the feedback loop — consistent with image_analysis and `execute_tool` (which catch Exception/SystemExit only), so Ctrl+C keeps its global meaning: stop the agent, roll history back. Tests: tests/test_mcp_interrupt.py (11 regression tests — SSE stale-drain, stale-only timeout, id-less parity; stdio stale-drain, timeout enforcement, reader-exception surfacing, JSON-RPC error passthrough; real-subprocess roundtrip and hanging-server timeout with process reap; KI propagation through MCPTool.execute; connection-loss retry).

## [3.1.5] - 2026-12-15

- Fix job_submit bypassing the command safety gate (found in code review 2026-12-15): the gate lives in `ActionMixin.execute_tool` (actions.py) and fired only for `tool_name == "run_command"`, but job_submit executes shell commands through two other paths that never touched it — subprocess mode (`command` param → `Popen(shell=True)` in the worker thread, tools/jobs.py) and tool-wrap mode (`tool: "run_command"` → `tool.execute()` called directly in the worker thread, skipping the actions.py dispatch entirely). Consequences: blocked commands (`rm -rf /`, `mkfs`, `shutdown`) were never blocked — they ran with only job_submit's generic confirmation, so `auto`/`all`/`always` approvals executed them; warning commands (`git push`, `pip uninstall`, `rm` on UNIX) lost the `[CONFIRM DESTRUCTIVE]` force-confirm that run_command gets (force_confirm=True survives auto-approve-all). RUN: text blocks and the run_command tool were confirmed covered (CommandRunner.run applies the full gate: blocked/warning/chain/safe). Fix: new `ActionMixin._effective_shell_command(tool_name, params)` extracts the shell command from run_command, job_submit subprocess mode, and job_submit tool-wrapping run_command (returns None for non-shell tools — no gate; malformed inner params handled gracefully); `execute_tool`'s safety block now gates on the effective command for any shell-executing tool — blocked → refused outright, warning → `[CONFIRM DESTRUCTIVE]` with force_confirm=True, chain → confirmation. Tests: tests/test_job_submit_safety.py (9 regression tests — blocked commands never reach confirmation in both modes, warning commands force-confirm in both modes, chained commands confirm, safe commands keep the generic prompt, non-shell tool-wraps not gated, helper extraction unit tests; platform-independent warning command `git push` since `rm` is only in the UNIX warning set).

## [3.1.4] - 2026-12-13

- Fix tool timeouts never being respected on Windows (field-found 2026-12-13): `subprocess.run(timeout=...)` kills only the direct child (e.g. `cmd.exe`, pytest's python); grandchildren (the actual command, test-spawned processes) inherit the stdout/stderr pipe handles, so the internal `communicate()` blocks forever waiting for pipe EOF — run_command and the pytest tool hung far past their timeouts whenever the command spawned children that outlived it. New shared `run_with_timeout(cmd, timeout, ...)` in `ollama_agent/process.py`: spawns with platform process-group flags (`CREATE_NEW_PROCESS_GROUP` on Windows / `start_new_session` on POSIX), on timeout kills the entire tree via the existing `kill_proc_tree` (`taskkill /F /T` / `killpg`) before a bounded 5s final drain — the call always returns, on every platform. Converted run_command, pytest, npm_build, android_build (npm/gradle spawn children holding the pipes — same latent hang). Tests: tests/test_run_with_timeout.py (7 regression tests — fast path, tree-kill timeout with pipe-holding grandchildren, timeout=None, returncode, shell mode, end-to-end run_command and pytest tool timeout).
- Fix pytest collection crashing the whole suite (field-found 2026-12-13): `tests/sigint_test*.py` are interactive SIGINT diagnostics meant to run standalone, but they match pytest's `*_test.py` collection pattern and build a prompt_toolkit `PromptSession` at module level — under capture they raise `NoConsoleScreenBufferError` and abort collection of all 246 tests. `tests/conftest.py` now excludes them via `collect_ignore_glob = ["sigint_*.py"]`. Also adds the established console-availability skip guard (`real_console_available()`, same as test_win32_paste_shim.py) to `tests/test_input_cpr.py`, which previously failed (instead of skipping) under capture.
- image-analysis hardening (field-found 2026-12-13): (1) OpenAI-compatible path — `max_tokens` is now configurable (config `tools.image_analysis.max_tokens`, default 4096, per-call `max_tokens` param override, string values coerced) instead of hardcoded: thinking models can burn the cap on hidden reasoning and return empty content; (2) empty completions (empty string or None content, no exception — some gateways do) now surface an explicit error with a "raise max_tokens" hint instead of a silent empty success; (3) `/v1` suffix no longer duplicated when `base_url` already ends with `/v1/`; (4) `api_key` resolution: config → `OLLAMA_API_KEY` env → literal `"ollama"` (previously config-only with a silent placeholder); (5) native Ollama path — timeout is passed to the `Client` so the HTTP request self-terminates and the worker thread exits instead of leaking one thread per timed-out call; (6) single config load per execute (previously two). Config defaults (`_config.py`), `.ollama_agent.example.json`, and README updated. Tests: tests/test_image_analysis.py (17 regression tests — OpenAI end-to-end with stubbed SDK, /v1 suffix handling, max_tokens config/override/default, api_key env fallback, empty-completion errors, timeout + no-thread-leak, success-path promptness, behavior guards). Field-validated live 2026-12-13 against a llama.cpp OpenAI-compatible server (qwen4-35b-a3b-ud-q4_k_xl @ 127.0.0.1:8080, 131072 ctx, thinking model): 13.8s round-trip, accurate floor-plan reading, max_tokens=16384, no empty completions — confirmed the OpenAI path requires the `openai` extra (core install lacks it; error message already says so), noted in README.

## [3.1.3] - 2026-12-06

- Fix `--tools-mode native/hybrid` being silently downgraded to the text protocol on OpenAI-compatible backends (field-found 2026-12-06, suhu128.bat + llama-server on :8080): `_model_supports_tools()` unconditionally probed Ollama-only `GET /api/tags` for the model's `tools` capability; a llama.cpp/vLLM/LM Studio server can't answer it, every attempt raised, and the hardcoded degrade returned False — so the session started with `Native tools: off (text protocol)` even though the user explicitly requested native. Fixes: (1) `_model_supports_tools(host, model, api_type_is_openai=False)` skips the probe entirely on OpenAI-compatible backends (returns None; no wasted 10s timeout per host) and instead assumes native tools ARE supported — a server that can't honor the `tools` param simply ignores it; (2) session construction (`__init__` and `/llm`'s `_rebuild_backend`) now treats probe verdict None (OpenAI path) as supported — the previous one-liner `(mode != "text") and probe` collapsed `True and None` to falsy None (field regression caught by the user's live startup banner after the first patch); (3) visible downgrade notice: when `_native_solicit` is False while the requested mode was native/hybrid, the startup banner prints `[⚠ --tools-mode native downgraded to text protocol: <reason>]` (reason: probe says model lacks capability, or probe not applicable for the backend) instead of silently showing "off (text protocol)". Tests: tests/test_tool_calls.py — no-network-call guard for the OpenAI probe path (monkeypatched urlopen), Ollama probe still fires for native hosts, helper-level None-is-supported rule, and an end-to-end ChatSession(api_type="openai", tools_mode="native") construction test with a stubbed create_backend asserting _native_solicit True / _native_downgrade False / _native_probe None (88 passed, 6 skipped).

## [3.1.2] - 2026-12-06

- Fix kit-style directory skills misleading the agent about script locations (field-found 2026-12-06, uhu-BUG-REPORT.md): the SKILL.md playbook says kit-relative `scripts/foo.py` while the invocation observation lists workdir-relative resolved paths — two different strings for the same file, and models didn't reconcile them, hunting the filesystem (`~/.claude/skills`, whole Projects tree, `~/.uhu`) instead of running the handed path. Three fixes: (1) `MarkdownSkill.execute()` now frames the "Available scripts" list as pre-resolved ("run them EXACTLY as listed; the playbook's kit-relative refs refer to these same files"); (2) the native `run_command` tool now rewrites skill script refs (`scripts/foo.py`, bare `foo.py`) to resolved paths — previously only RUN: blocks did, via `CommandRunner.preprocess()`, so native tool calls with playbook-style paths failed outright; (3) rewrites are announced, not silent: `preprocess()` returns rewrite notes surfaced in the observation, and `_rewrite_paths` base-path substitutions get a one-line note. Also fixes `validate_scripts` checking existence against the process cwd instead of workdir (false `[MISSING]` when workdir != cwd). Follow-up field-found the same day: the model still hunted for kit *assets* (`find_file` for `paperkit-3d.js` in `~/.uhu` and the whole uhu repo) — the scripts anchor didn't cover assets/lib/templates, and the model skipped the playbook's kit_root.py step. The observation now leads with `Kit location (skill directory): <abs path>` + "All kit-relative paths resolve against this directory. Do NOT search the filesystem for kit files." Tests: tests/test_skill_script_resolution.py (9 regression tests — observation framing, kit-location anchor, base-path announcement, native run_command rewrite + no-rewrite-when-resolved, preprocess notes, RUN: observation announcement, validate_scripts workdir check).

## [3.1.1] - 2026-12-06

- Fix run_command failing on every command with `TypeError: unsupported operand type(s) for +: 'float' and 'str'` (field-found 2026-12-06, SANDBOX uhu-BUG-REPORT.md): the model sent `"timeout": "10"` as a JSON string; on Python 3.14 `subprocess.run(timeout=str)` raises exactly this TypeError internally (`time.monotonic() + timeout`), swallowed by the generic except into a bare `Error: ...` with no stdout/stderr — command-independent, other tools unaffected. New shared `coerce_timeout(value, default=None)` in `ollama_agent/utils.py` (promoted from `jobs.py`, re-exported there for `tools/jobs.py`): accepts int/float/numeric strings; None/bool/junk/non-positive falls back to default. run_command now coerces its timeout (default 30s). Same latent bug hardened in http_request, browser (navigate/click/wait_for/reload), android_build, image_analysis, model_test. Tests: tests/test_coerce_timeout.py (10 regression tests — unit coercion, end-to-end run_command with string/junk timeout, upstream subprocess canary).

## [3.1.0] - 2026-12-05

- Extended sampling params: new CLI flags `--top-k`, `--min-p`, `--presence-penalty`, `--repeat-penalty` with matching session slash commands `/top-k`, `/min-p`, `/presence-penalty`, `/repeat-penalty` (show/set/reset, no persistence). Native Ollama sends them in `options` (`top_k`, `min_p`, `presence_penalty`, `repeat_penalty`); OpenAI-compatible sends `presence_penalty` top-level, top-k/min-p/repeat-penalty via `extra_body` (vLLM/SGLang-style servers), with progressive auto-fallback that strips rejected params. `min_p`/`repeat_penalty` have no OpenAI-compatible counterpart (no-ops there). Validation bounds: top_k 0–200, min_p 0.0–1.0, presence_penalty -2.0–2.0, repeat_penalty 0.5–2.0. Plumbs through session → create_backend → both backends, and through `/llm` and `/workdir` runtime switches. Motivation: per-model sampler tuning (e.g. Qwen4 sampling recommendations: thinking mode temperature=1.0/top_p=0.95/top_k=20, non-thinking temperature=0.7/top_p=0.80/presence_penalty=1.5).

## [3.0.2] - 2026-11-30

- Fix multi-line paste on Windows classic conhost (Win10): prompt_toolkit's Vt100ConsoleInputReader has no paste recognition and conhost synthesizes no bracketed-paste markers, so a multi-line paste delivered real Enter key presses and the buffer submitted at the first pasted line (upstream prompt-toolkit#1519). uhu now forces the legacy ConsoleInputReader (recognize_paste heuristic — the whole paste becomes one BracketedPaste event, no submit) and clears ENABLE_VIRTUAL_TERMINAL_INPUT for the prompt duration, restoring it after. Skipped on hosts that already implement bracketed paste (Windows Terminal, VS Code, ConEmu, Git-Bash).
- Bind Ctrl+V and Shift+Insert at the prompt to clipboard paste (same handler as Alt+V: image check first, then text insert). prompt_toolkit's default bindings swallow these keys as no-ops, so they previously did nothing.
- Tests: tests/test_win32_paste_shim.py (5 regression tests for the conhost paste shim; need a real console handle — run with `-s`, skip cleanly under pytest capture) + tests/conftest.py helper.
- sys_info: include script stdout in the tool's error message (previously "unknown error" when the script printed its failure to stdout, e.g. missing psutil).
- sys_info: format `mem_pct` as a percentage string and round `mem_mb` in JSON output for consistency with the other fields.
- README: note that `sys_info` requires the `sysinfo` extra (`pip install -e ".[sysinfo]"`) when optional extras are installed.

## [3.0.0] - 2026-11-27

- License change: CC BY-NC-SA 4.0 → PolyForm two-tier stack (PolyForm Noncommercial 1.0.0 + PolyForm Small Business 1.0.0). Free use for individuals, non-commercial purposes, and small businesses (fewer than 100 workers and less than $1M prior-year revenue); use by larger organizations requires a separate license from the copyright holder. Major version bump: the governing license terms change.

## [2.2.3] - 2026-11-15

- Remove duplicate "AGENT:" prefix from shell-chaining safety message (lane marker `[AGENT]` already added by agent_print).

## [2.2.2] - 2026-11-15

- Fix think-level value parsing.

## [2.2.1] - 2026-11-12

- Fix TypeError in jobs.
- Docker: install libatomic1 — Playwright driver node needs it before --with-deps can run.
- --max-tokens arg for OpenAI API implemented.

## [2.1.5] - 2026-11-10

- Fix TypeError in jobs.

## [2.1.4] - 2026-11-09

- Fix [AGENT] prefix.

## [2.1.3] - 2026-11-09

- Fix mixing text blocks into tool_call blocks.

## [2.1.2] - 2026-11-08

- Fix deprecated CLI option.

## [2.1.1] - 2026-11-08

- Native tools calling fixes.
- Native tools calling fixes.
- Native tools calling fixes.
- Cross-send loop radar + wrap-up grace gating (beam:cloud field fixes).
- Native tools calling fixes.
- Mcp fix.

## [2.1.0] - 2026-11-08

- Major refactor: migratinf to native tools.

## [2.0.1] - 2026-11-08

- Test the model with parameters temperature and top_p.
- Implement native tool_calls handling, beam and mistral4 llm support.

## [1.26.1] - 2026-11-07

- Nidge command implemented.

## [1.25.3] - 2026-11-03

- Fix sleep output and link to job.

## [1.25.2] - 2026-11-03

- Fix terminal hanging after CPR.

## [1.25.1] - 2026-11-03

- Sleep tool extended with job and process id.

## [1.24.2] - 2026-11-03

- README update.
- README updated.
- Fix truncation in (d) confirmation option input.

## [1.24.1] - 2026-11-03

- Fix spinner interrupt.
- Fix duplicate observations.
- Add self-awareness via README.md hint.
- File Cache/Rollback fixes.

## [1.23.1] - 2026-11-02

- --think-level CLI argument and inline command implemented.

## [1.22.1] - 2026-11-02

- Max-rounds support, audio alert, one-shot long prompt file.

## [1.21.1] - 2026-11-01

- README.md updated with info about Python certs failing.
- External skills documnted.
- Fix skill load truncation.
- Add temperature and sound.

## [1.20.2] - 2026-10-23

- Fix prompt_toolkit race condiion crash.

## [1.20.1] - 2026-10-22

- Guardrail for sys.exit(1) in generated script.

## [1.19.2] - 2026-10-20

- Add /llm command logging.

## [1.19.1] - 2026-10-19

- Added info about reasoning efforts settings into README.md.
- Token stats added.

## [1.18.1] - 2026-10-16

- Fix MCP support.

## [1.17.3] - 2026-10-15

- Ui_automation - key modifiers.

## [1.17.2] - 2026-10-15

- Fix /compact memory.

## [1.17.1] - 2026-10-15

- Fix coordinates in ui_automation tool.

## [1.16.1] - 2026-10-12

- Docker updated -  resilience mimics music-gen.
- /compact force command implemented.

## [1.15.2] - 2026-10-11

- Docker updated with README served at SANDBOX.

## [1.15.1] - 2026-10-11

- Uhu home, secrets and skills config refactored.

## [1.14.2] - 2026-10-11

- Llama and huggingface examples added.

## [1.14.1] - 2026-10-09

- Replace_in_file tool tuned.

## [1.13.1] - 2026-10-09

- Tools implemented py_test and npm_build.

## [1.12.1] - 2026-10-09

- README update.
- Cache stats implemented.

## [1.11.1] - 2026-10-05

- OpenAI cache stats added.
- Logo and app-icon added.
- Logo and app-icon added.
- Ughu logo.

## [1.11.0] - 2026-09-28

- Privacy modes implemented.

## [1.10.0] - 2026-09-28

- Implement ui-automation tool.

## [1.9.0] - 2026-09-27

- --openai-extra-body parameter implemented to enable openrouter provider selection.
- Web_fetch system prompt tuning.

## [1.8.0] - 2026-09-27

- README-ANDROID.md added.
- --openai-extra-body parameter implemented to enable openrouter provider selection.

## [1.7.2] - 2026-09-24

- Openai install optional.

## [1.7.1] - 2026-09-24

- Playwright install optional.

## [1.7.0] - 2026-09-24

- Fix Docker build.
- Thinking output to support narrow terminal, openai and playwrite to install.

## [1.6.0] - 2026-09-22

- Fix browser tool, fix py_compile context pollution.

## [1.5.1] - 2026-09-21

- Sys_info fix - GPU load stats.

## [1.5.0] - 2026-09-21

- Fix app naming.
- Sys-info tool updated with multi-core runpod case.

## [1.4.1] - 2026-09-21

- Updates check improved.

## [1.4.0] - 2026-09-21

- Updates check improved.

## [1.3.1] - 2026-09-21

- Changed default models from deprecated to glm-5.3-flash:cloud.
- AI output coloring.
- Color scheme set explicit for AI.
- Color scheme set explicit for AI.
- Updates check improved.

## [1.3.0] - 2026-09-21

- Custom .skills web-search to overcome IP blacklisting.
- Docker image build added.
- Docker image build added.
- Docker image build added.
- Docker image build added.
- Docker image build added.
- Docker image build added.
- Docker image build added.
- Docker image build added.
- Changed default models from deprecated to glm-5.3-flash:cloud.

## [1.2.1] - 2026-09-05

- Merge branch 'main' of https://github.com/andreisminsk/uhu.
- /workdir inline command implemented.

## [1.1.1] - 2026-09-05

- Fix name in .toml.
- Add disk space measurements.

## [1.0.2] - 2026-09-04

- Feedback info added.
- Fix top ram measurements.

## [1.0.1] - 2026-09-02

- Packaging as python app implemented.

## [0.83.1] - 2026-09-02

- Missing dependency added.
- Llm_chat tool implemented.

## [0.82.1] - 2026-09-02

- System info tools implemented.

## [0.81.1] - 2026-08-30

- /llm command implemented.

## [0.80.1] - 2026-08-25

- Sleep tool implemented.

## [0.77.2] - 2026-08-25

- Fix async check for updates.

## [0.77.1] - 2026-08-25

- Fix action signature ignoring param values.

## [0.76.1] - 2026-08-24

- Implemented check for updates.

## [0.75.1] - 2026-08-24

- Ollama timeout guide added.
- Merge branch 'main' of https://github.com/andreisminsk/uhu.
- Fix job output leak into main console.

## [0.74.1] - 2026-08-22

- Implemented /timeout command.

## [0.73.1] - 2026-08-18

- Fix jobs.
- Fix /compact failing after /restore.

## [0.72.1] - 2026-08-13

- Fix jobs.

## [0.71.1] - 2026-08-12

- Nudge logic refinement.

## [0.70.1] - 2026-08-12

- Implement LLM parsing as fallback.

## [0.68.2] - 2026-08-11

- Fix parser risky constants handling.

## [0.68.1] - 2026-08-11

- Fix parser backticks without language.

## [0.67.2] - 2026-08-09

- Added support for timeout parameter to image-analysis tool.

## [0.67.1] - 2026-08-09

- Add ollama stats.
- Added support for model parameter to image-analysis tool.

## [0.66.1] - 2026-08-01

- Image paste via Alt+V implemented.

## [0.65.1] - 2026-07-31

- Readme updated.
- Figma MCP added.
- Browser tool fixes.

## [0.64.1] - 2026-07-29

- Fix image analysis settings pick up.

## [0.63.1] - 2026-07-29

- OpenAI support added.
- OpenAI support added.
- OpenAI API support added - with TPL limits.
- OpenAI API support added - with TPL limits.

## [0.61.1] - 2026-07-29

- OpenAi support added.

## [0.60.3] - 2026-07-29

- Fix browser calls.

## [0.60.2] - 2026-07-26

- Fix runtime error after browser tool.

## [0.60.1] - 2026-07-25

- Fix browser tool invocation.

## [0.59.1] - 2026-07-25

- Added running jobs indicator.

## [0.58.1] - 2026-07-24

- /pid command + parent PID.

## [0.57.3] - 2026-07-23

- Fix failure on unicode symbols.

## [0.57.2] - 2026-07-18

- Fix corrupt job json.

## [0.57.1] - 2026-07-17

- Add zsh MacOS shell command handling.

## [0.56.1] - 2026-07-16

- Input fixes.

## [0.55.1] - 2026-07-16

- MacOS terminal fixes.

## [0.41.1] - 2026-07-11

- Graph-ai skill: mindmap style support.

## [0.40.1] - 2026-07-11

- Refactoring major.

## [0.37.1] - 2026-07-11

- Learn-pythion skill added.
- Learn-pythion skill added.
- Sessions naming and restore refined.

## [0.36.2] - 2026-07-10

- Parser vulnerability fixes.

## [0.36.1] - 2026-07-10

- Parser fixes - powershell support.

## [0.35.2] - 2026-07-10

- Parser fixes.

## [0.35.1] - 2026-07-10

- Enforced markup rule.
- Lazy loading of skills implemented.

## [0.34.2] - 2026-07-10

- Typing practice custom skill added.
- Enforced markup rule.

## [0.34.1] - 2026-07-08

- Jobs system implemented.

## [0.32.1] - 2026-07-07

- Persona names introduced.

## [0.31.3] - 2026-07-07

- Fix py_compile, git-uncommitted.

## [0.31.2] - 2026-07-07

- File_link tool fix.

## [0.31.1] - 2026-07-07

- Git-uncommitted skill added.

## [0.30.1] - 2026-07-06

- Fix duplicate confirmations.

## [0.29.2] - 2026-07-05

- Make py_compile safe tool.

## [0.29.1] - 2026-07-05

- Auto-safe tools list updated.

## [0.28.1] - 2026-07-04

- Mermaid mcp added.
- New skill implemented: svg2png.

## [0.27.1] - 2026-07-04

- Mermaid mcp added.

## [0.26.1] - 2026-07-04

- Added new skill: graph-ai.

## [0.25.1] - 2026-07-04

- Added support for MCP server enabled flag.

## [0.24.2] - 2026-07-02

- Date-awareness added.

## [0.24.1] - 2026-06-30

- Added disclaimer in pro-bidder.

## [0.23.1] - 2026-06-29

- Custom skill added: video-timestamp.
- Custom skill added: video-timestamp.

## [0.22.1] - 2026-06-28

- Fix image-analysis output truncated.

## [0.21.1] - 2026-06-28

- Web_search refactored.

## [0.20.1] - 2026-06-27

- Added calculator tool.

## [0.19.1] - 2026-06-27

- /embed-bin command added to allow image processing by main model.

## [0.18.1] - 2026-06-27

- Revise copyright and author details in LICENSE.
- GitHub mcp configured.
- Text-writer skill added.

## [0.17.1] - 2026-06-27

- Added docx2md skill.

## [0.16.1] - 2026-06-27

- Improved invocation of built-in skills.
- Added token-count tool.

## [0.15.1] - 2026-06-26

- Set of built-in skills extended with what-if, root-cause, problem-solving, architect, medicine, business-coach.
- Set of built-in skills extended with pro-bidder.

## [0.14.1] - 2026-06-26

- Weather and geo-loc tools implemented.

## [0.13.2] - 2026-06-25

- Agent color applied to /restore output.

## [0.13.1] - 2026-06-24

- MCP mode implemented.
- Copyright notice to README.md.
- Added color distinction for agent and tool output.

## [0.12.1] - 2026-06-22

- MCP mode implemented.
- MCP mode implemented.

## [0.11.2] - 2026-06-21

- README.md updated with new step in Ollama installation.
- README.md updated with new step in Ollama installation.
- Fix parse_actions error.

## [0.11.1] - 2026-06-21

- One-shot mode implemented.

## [0.10.1] - 2026-06-18

- Giving model a hint to produce max 3 files at once.
- Malformed Json instruction check.
- Model test added Ollama glm-5.2:cloud.
- Md2pdf moved to permanent skills.

## [0.9.1] - 2026-06-14

- README.md updated.
- Readme updated.
- Readme updated.
- Readme and LICENSE updated.
- Fixed parser skipping files exceeding threshold.

## [0.9.0] - 2026-06-13

- First commit.
