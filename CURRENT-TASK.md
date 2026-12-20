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

- `embed-bin` in `--tools-mode text`: it is an ordinary tool — listed in the text-protocol prompt whenever enabled. **Super session 2026-12-20 evening:** the same now holds for the native schema — `tools_schemas()` ships it unconditionally (mid-session flip left a stale snapshot and steered to image-analysis; owner decision).
- `vision_mode.token_estimate`: default **1000** accepted (it feeds the context-pressure warnings only).
- Hard-reject fallback on non-400 errors: **not changed** — owner will decide after real use.
- `vision_mode.max_side`: default **0 (off)** accepted. Downscaling is lossy; a 2-monitor screenshot at 1568 px is unreadable. Users set it per project (e.g. 2048, or 3840 to keep a 2×1080p span 1:1).

**TASK CLOSED 2026-12-20 (evening) — heavy-test audit done, steering audited, no remaining work.**

1. **Heavy-test audit (machine-safety) — DONE, verdict: audited-safe, quarantine retained as env-var guard.** All three quarantined classes ran one at a time via `job_submit` with hard timeouts on an idle machine (RAM flat ~22%, no memory climb):
   - `TestSyntheticMessage`: 5 passed (0.28s)
   - `TestSaveStripping`: 4 passed (0.29s)
   - `TestSendHardReject`: 3 passed + 1 failed → bug fixed → 4 passed (0.22s)
   Code review of `_send`/`_feedback_loop`/`do_compact` found no recursion source: round caps (`max_rounds`, `max_consecutive_read_only`), sticky flags (`_vision_degraded`, `_tools_drop_notified`), and sanity-checked summaries bound every path; the two previously fixed hazards (builtins.__import__ recursion stub, JobManager `_watch` thread leaks) covered the field stall. The env-var quarantine stays as a machine-safety guard (tests still skipped by default), but the verdict "audited-safe, run individually under job_submit when needed" replaces "not yet identified".
2. **Audit bonus fix:** `test_vision_on_clears_sticky` exposed that the sticky hard-reject degrade was only cleared when the vision mode CHANGED — re-asserting `/vision-mode native` (or `on`) in an already-native session left the fallback armed, contradicting the documented reset. Fixed in `commands.do_vision_mode`: the clear fires on every fresh `native` (flip or re-assert) with a visible notice.
3. **Field round recorded above** (Post-rename field round): embed-bin schema ungated (owner decision), native prompt re-ranked, tools-mode ladder kept image-analysis-first, negative-case tool-call teaching line added.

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
