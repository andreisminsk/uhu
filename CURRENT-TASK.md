# CURRENT TASK — Implement `--vision-native` (native multimodal mode)

Read `dev-docs/VISION-NATIVE.md` first — it holds the design, the capability matrix, the settled decisions, and the step-by-step **Implementation plan**. This file is the hand-off: what to do, in what order, and the rules to follow while doing it.

## Goal

Let a vision-capable main model use its own multimodal input by default instead of detouring through the `image-analysis` tool. Surface: `--vision-native` CLI flag, `/vision-native [on|off|status]` slash command, and a model-callable `embed-bin` tool. `image-analysis` is demoted to a fallback, never removed. Scope extends to PDF and audio where the backend supports them natively.

## Progress (2026-12-20, branch `vision-native`)

Steps 0–6 of the plan are **implemented and committed** (commits `25dc64e`, `d1be49d`, `7ccc402`, `635a337` + the status-line change). Suite: 371 passed, 13 skipped (quarantined — see below). CHANGELOG entries live under `## Unreleased`.

Owner adjustments made during the work (2026-12-20):
- The per-ctx `[AGENT] [vision: tool]` status line was **removed**. The vision mode now shows once at startup, appended to the `Connected | ...` line after `Autosave: True` as `| Vision: native|tool`, and every `/vision-native` state change is written to the conversation log (`[/vision-native: on|off — <state>]`).
- Live testing is allowed only with cloud models: OpenAI `gpt-5.5` (`--host https://api.openai.com/v1 --api-openai --api-key %OPENAI_API_KEY%`, see `C:\Users\andreis\.local\bin\ouhu.bat`) or Ollama cloud `glm-5.3-flash:cloud` via `http://localhost:11434`. **Never test with local models.**

## Remaining work

1. **Step 7 — Alt+V paste + downscaling (polish).** `input_utils.py` `_handle_clipboard_paste`: in native mode route the pasted image into `session.pending_embeds` (same as `/embed-bin`) instead of the text-only `[Pasted image: <path>]` reference; non-native mode unchanged. Downscaling: when `vision_native.max_side > 0` and Pillow is importable, resize before base64 in both `do_embed_bin` and `embed_bin.py` (preserve aspect, PNG/JPEG only); off by default. Tests in `tests/test_vision_native.py`.

2. **Heavy-test audit (machine-safety).** 13 tests are quarantined behind `UHU_VISION_HEAVY=1` (classes `TestSyntheticMessage`, `TestSaveStripping`, `TestSendHardReject` in `tests/test_vision_native.py`). Earlier runs with session-interop tests stalled the machine (memory → 100% in seconds; one run exited with StackOverflow `0xC00000FD`). Two causes were already fixed and committed: a `builtins.__import__` stub that recursed infinitely, and real `JobManager` instances leaking `_watch` threads (fixture now stubs both, and hard-stubs `backend.call`). The remaining recursion source in the `_send`/`_feedback_loop`/`do_compact` interplay is **not yet identified** — audit by code review first; then run the quarantined classes ONE AT A TIME via `job_submit` with a hard timeout (never in-process, never the whole file at once). Do not run the quarantined tests on a machine with other work in flight.

3. **Docs.**
   - README: `--vision-native` row in Command-line Options + a short "Native multimodal mode" section (what it does, the capability matrix, the fallback ladder, no eviction and why, `vision_native` config keys).
   - `dev-docs/VISION-NATIVE.md`: Status → `implemented (2026-12-20)`; add a "Field notes" heading recording the deviations: the status-line decision above; the markitdown-failure-falls-through-to-pypdf fix; the test-hazard fixes (import-stub recursion, JobManager thread leak, heavy-test quarantine, Python 3.15 `sys.modules[name] = None` no longer raising ImportError — use a `_NoModule` stub raising on getattr); `bin_paths` recorded at embed time for the Step 4 fallback.
   - CHANGELOG: one `## Unreleased` entry for Step 7 and one for the status-line change (the per-ctx line removal + startup `Vision:` field + `/vision-native` logging) when committed.

4. **Open items to confirm with the user (do not decide alone).**
   - Whether `embed-bin` should also be listed in text-protocol mode (`--tools-mode text`) or only when native tool calls are active. Current state: schema-gated on `vision_native` AND native solicitation (text mode has no native schemas, so the tool is unreachable there; the prompt section still references it — decide whether to adjust the text-mode prompt wording).
   - Default `vision_native.token_estimate` (plan says 1000 per binary) — confirm against the models actually used.
   - Whether the hard-reject fallback should also fire on non-400 errors that mention images (current: 400 only, matching the existing handler).

## Rules for this task (unchanged)

- **No capability probing.** The user picks the mode explicitly.
- **No eviction of embedded binaries.** Context pressure is handled by the token estimate, `/compact`, and the user.
- **Synthetic embed message is `user` role** on both backends — one code path.
- **Wire boundary only.** `images`, `image_mimes`, `binaries`, `_synthetic`, `bin_paths` are uhu-internal; convert/strip in the backend sanitizers; never mutate stored history.
- **Context conservation.** Keep prompt sections short; save-stripping on by default.
- **Tool signature compatibility.** `(params, workdir)` unchanged; the `context` kwarg is opt-in via `wants_context`.
- **Tests with every step**, in `tests/test_vision_native.py`. Follow the existing style: stub config via `monkeypatch.setattr(ollama_agent.tools._config, "load_config", ...)`, stub the OpenAI SDK via `sys.modules`, no network, no local models. **Never stub `builtins.__import__`.** Run the suite via `job_submit` with a hard timeout.
- **Changelog discipline** (project rule in `PROJ-MEMORY.md`): commits that don't bump `uhu-ver.txt` accumulate under `## Unreleased` in `CHANGELOG.md`.
- **Windows environment.** Python scripts that print non-ASCII need `sys.stdout.reconfigure(encoding='utf-8')` or `PYTHONUTF8=1`.
- **Model compatibility tests** (if any are run): append results to `MODELS-TEST.md`, never overwrite — see `AGENT-MEMORY.md`.

## Definition of done

- Steps 0–7 implemented; `tests/test_vision_native.py` covers every bullet in the plan; full suite green (quarantined tests either audited-safe or explicitly accepted as skipped with the reason recorded here).
- README: `--vision-native` row + "Native multimodal mode" section.
- `dev-docs/VISION-NATIVE.md` Status flipped to `implemented (<date>)`; deviations recorded under "Field notes".
- CHANGELOG entries for every step.
