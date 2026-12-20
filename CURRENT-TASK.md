# CURRENT TASK — `--vision-mode native|tools` (native multimodal mode)

Read `dev-docs/VISION-NATIVE.md` first — it holds the design, the capability matrix, the settled decisions, the step-by-step **Implementation plan**, and **Field notes** (deviations found while implementing). This file is the hand-off: what to do, in what order, and the rules to follow while doing it.

## Goal

Let a vision-capable main model use its own multimodal input by default instead of detouring through the `image-analysis` tool. Surface: `--vision-mode native|tools` CLI option (default `tools`), `/vision-mode [native|tools|status]` slash command (`/vision-native` alias kept), and a model-callable `embed-bin` tool. `image-analysis` is demoted to a fallback, never removed. Scope extends to PDF and audio where the backend supports them natively.

## Progress (2026-12-20, branch `vision-native`)

Steps 0–7 of the plan are **implemented and committed**: `25dc64e`, `d1be49d`, `7ccc402`, `635a337`, `33fd7bb` (status line), `f27f08b` (Step 7: Alt+V paste routing + downscaling), `4c53102` (rename to `--vision-mode native|tools`). Suite: **385 passed, 13 skipped** (quarantined — see below). CHANGELOG entries live under `## Unreleased` (no version bump yet).

Owner adjustments made during the work (2026-12-20):
- The per-ctx `[AGENT] [vision: tool]` status line was **removed**. The vision mode now shows once at startup, appended to the `Connected | ...` line after `Autosave: True` as `| Vision: native|tools`, and every `/vision-mode` state change is written to the conversation log (`[/vision-mode: native|tools — <state>]`).
- **Renamed pre-release (2026-12-20):** `--vision-native` (bool flag) → `--vision-mode native|tools`; `/vision-native on|off` → `/vision-mode native|tools` (alias kept); internals: `session.vision_mode` string + `vision_native` property, config section `vision_mode`, prompt/schema builders take `vision_native` bool. Suite after rename: 385 passed, 13 skipped.
- Live testing is allowed only with cloud models: OpenAI `gpt-5.5` (`--host https://api.openai.com/v1 --api-openai --api-key %OPENAI_API_KEY%`, see `C:\Users\andreis\.local\bin\ouhu.bat`) or Ollama cloud `glm-5.3-flash:cloud` via `http://localhost:11434`. **Never test with local models.**

## Decisions (owner, 2026-12-20) — closed, no action needed

- `embed-bin` in `--tools-mode text`: it is an ordinary tool — listed in the text-protocol prompt whenever enabled (already the behavior of `tools_system_prompt`); only its *native schema* is gated on the mode (a schema for a tool the model has no reason to call is dead weight). No change.
- `vision_mode.token_estimate`: default **1000** accepted (it feeds the context-pressure warnings only).
- Hard-reject fallback on non-400 errors: **not changed** — owner will decide after real use.
- `vision_mode.max_side`: default **0 (off)** accepted. Downscaling is lossy; a 2-monitor screenshot at 1568 px is unreadable. Users set it per project (e.g. 2048, or 3840 to keep a 2×1080p span 1:1).

## Remaining work

1. **Heavy-test audit (machine-safety).** 13 tests are quarantined behind `UHU_VISION_HEAVY=1` (classes `TestSyntheticMessage`, `TestSaveStripping`, `TestSendHardReject` in `tests/test_vision_native.py`). Earlier runs with session-interop tests stalled the machine (memory → 100% in seconds; one run exited with StackOverflow `0xC00000FD`). Two causes were already fixed and committed: a `builtins.__import__` stub that recursed infinitely, and real `JobManager` instances leaking `_watch` threads (fixture now stubs both, and hard-stubs `backend.call`). The remaining recursion source in the `_send`/`_feedback_loop`/`do_compact` interplay is **not yet identified** — audit by code review first; then run the quarantined classes ONE AT A TIME via `job_submit` with a hard timeout (never in-process, never the whole file at once). Do not run the quarantined tests on a machine with other work in flight.


## Rules for this task (unchanged)

- **No capability probing.** The user picks the mode explicitly.
- **No eviction of embedded binaries.** Context pressure is handled by the token estimate, `/compact`, and the user.
- **Synthetic embed message is `user` role** on both backends — one code path.
- **Wire boundary only.** `images`, `image_mimes`, `binaries`, `_synthetic`, `bin_paths` are uhu-internal; convert/strip in the backend sanitizers; never mutate stored history.
- **Context conservation.** Keep prompt sections short; save-stripping on by default.
- **Tool signature compatibility.** `(params, workdir)` unchanged; the `context` kwarg is opt-in via `wants_context`.
- **Tests with every step**, in `tests/test_vision_mode.py`. Follow the existing style: stub config via `monkeypatch.setattr(ollama_agent.tools._config, "load_config", ...)`, stub the OpenAI SDK via `sys.modules`, no network, no local models. **Never stub `builtins.__import__`.** Run the suite via `job_submit` with a hard timeout.
- **Changelog discipline** (project rule in `PROJ-MEMORY.md`): commits that don't bump `uhu-ver.txt` accumulate under `## Unreleased` in `CHANGELOG.md`.
- **Windows environment.** Python scripts that print non-ASCII need `sys.stdout.reconfigure(encoding='utf-8')` or `PYTHONUTF8=1`. Shell is cmd — no `tail`/`grep` in job commands.
- **Model compatibility tests** (if any are run): append results to `MODELS-TEST.md`, never overwrite — see `AGENT-MEMORY.md`.

## Definition of done

- Steps 0–7 implemented; `tests/test_vision_mode.py` covers every bullet in the plan; full suite green (quarantined tests either audited-safe or explicitly accepted as skipped with the reason recorded here).
- README: `--vision-mode` row + "Native multimodal mode" section. ✅
- `dev-docs/VISION-NATIVE.md` Status flipped to `implemented (2026-12-20)`; deviations recorded under "Field notes". ✅
- CHANGELOG entries for every step. ✅ (Step 7 + status-line change under `## Unreleased`)
