# CURRENT TASK — Implement `--vision-native` (native multimodal mode)

Read `dev-docs/VISION-NATIVE.md` first — it holds the design, the capability matrix, the settled decisions, and the step-by-step **Implementation plan**. This file is the hand-off: what to do, in what order, and the rules to follow while doing it.

## Goal

Let a vision-capable main model use its own multimodal input by default instead of detouring through the `image-analysis` tool. Surface: `--vision-native` CLI flag, `/vision-native [on|off|status]` slash command, and a model-callable `embed-bin` tool. `image-analysis` is demoted to a fallback, never removed. Scope extends to PDF and audio where the backend supports them natively.

## Where to start

Work the Implementation plan in `dev-docs/VISION-NATIVE.md` **step by step, in order** (Step 0 → Step 7). Each step is one commit with its tests green before the next. Do not jump ahead — later steps depend on earlier ones (the tool needs the matrix; the fallback needs the tool; PDF/audio needs the synthetic-message path).

Current state of the repo (2026-12-20, v3.3.2, branch `vision-native`): the image-handling fixes and the 3.3.2 changelog are done but **not yet committed** — `uhu-ver.txt`, `CHANGELOG.md`, `commands.py`, `session.py`, `tests/test_openai_images.py` are modified and `tests/test_embed_bin_command.py` is new. Commit that bump first (`v3.3.2: image handling fixes`) so the vision-native work starts from a clean tree.

## Rules for this task

- **No capability probing.** The user picks the mode explicitly. Do not add a startup probe or a test model call — a visible delay on local models is the reason this was rejected.
- **No eviction of embedded binaries.** Decided: evicting breaks prompt-cache reuse. Do not add an eviction policy; context pressure is handled by the token estimate (Step 5), `/compact`, and the user.
- **Synthetic embed message is `user` role** on both backends — one code path.
- **Wire boundary only.** New message keys (`images`, `image_mimes`, `binaries`, `_synthetic`, `bin_paths`) are uhu-internal. Convert at the wire boundary in the backend sanitizers; never mutate stored history; strip internal keys the server doesn't know (same rule the native sanitizer already applies to `image_mimes`).
- **Context conservation.** Keep the new prompt section short; it is a per-session cost. Save-stripping is on by default.
- **Tool signature compatibility.** Existing tools are called as `(params, workdir)`. The `context` kwarg for `embed-bin` must be opt-in — no change for the other tools.
- **Tests with every step**, in `tests/test_vision_native.py` (one file, sections per step). Follow the existing test style: stub config via `monkeypatch.setattr(ollama_agent.tools._config, "load_config", ...)`, stub the OpenAI SDK via `sys.modules`, no network. Run the full suite (`pytest tests`) before each commit — it must stay green (306 passed at hand-off).
- **Changelog discipline** (project rule in `PROJ-MEMORY.md`): commits that don't bump `uhu-ver.txt` accumulate under `## Unreleased` in `CHANGELOG.md`. Add one entry per step under `## Unreleased` (open that section if it doesn't exist yet — it sits above `## [3.3.2]`). When the version is bumped, the entries roll into the new version section in the same commit.
- **Windows environment.** Python scripts that print non-ASCII need `sys.stdout.reconfigure(encoding='utf-8')` or `PYTHONUTF8=1`. Use the `android_build`-style tooling rules from `AGENT-MEMORY.md` if a build step ever appears (it shouldn't here).
- **Model compatibility tests** (if any are run): append results to `MODELS-TEST.md`, never overwrite — see `AGENT-MEMORY.md`.

## Definition of done

- Steps 0–7 implemented; `tests/test_vision_native.py` covers every bullet in the plan; full suite green.
- README: `--vision-native` row in Command-line Options + a short "Native multimodal mode" section (what it does, the capability matrix, the fallback, no eviction and why).
- `dev-docs/VISION-NATIVE.md` Status flipped to `implemented (<date>)`; any deviations from the design recorded there under a "Field notes" heading rather than silently diverging.
- CHANGELOG entries for every step.

## Open items to confirm with the user (do not decide alone)

- Whether `embed-bin` should also be listed in text-protocol mode (`--tools-mode text`) or only when native tool calls are active. The plan documents it in the TOOL: listing when on; confirm.
- Default `vision_native.token_estimate` (plan says 1000 per binary) — confirm against the models the user actually runs.
- Whether the hard-reject fallback should also fire on non-400 errors that mention images (plan: 400 only, matching the existing handler).
