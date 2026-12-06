# Bug report: skills referencing `scripts/…` mislead the agent about script locations

**Project:** uhu 3.1.1 (commit 5749d12) · **Repo:** `C:\Users\andreis\Projects\GitHub\uhu`
**Reporter:** user session 2026-12-06 · **Area:** skills payload construction

## Summary

When a directory skill's playbook tells the agent to run one of its bundled
scripts, the playbook text says `scripts/foo.py` (the only portable way to
write it), but the invocation observation resolves scripts to *workdir-relative*
paths. The playbook's path and the observation's path are different strings
pointing at the same file. Models notice neither reliably: across four real
invocations of a large kit-style skill (papercraft, 66 files: assets/, references/,
scripts/), the agent searched `~/.claude/skills`, the whole Projects tree, and
`~/.uhu` for the kit instead of using the resolved path it was handed.

## Environment

- Windows 10, uhu 3.1.1 at 5749d12
- Skill loaded from `extra_skills_dirs` (`C:\Users\andreis\Projects\GitHub\uhu-agentic-skills`)
- Skill: `creativity/papercraft` — SKILL.md 15K chars, `references/` 18 files (~513K chars),
  `scripts/` 6 py files, `assets/` 30 files
- Model: local Ollama (glm-5.3-flash:cloud)

## The mechanism (from ollama_agent/skills/)

`MarkdownSkill.execute()` (base.py:239–269) assembles the invocation payload:

1. `resolve_script_path()` (base.py:189–220) converts the skill's absolute
   script path to a **workdir-relative** path (e.g. `../../Projects/GitHub/uhu-agentic-skills/creativity/papercraft/scripts/kit_root.py`);
   on cross-drive ValueError it falls back to absolute.
2. The payload lists: `Available scripts (use **RUN:** to execute):` —
   `  kit_root: ../../Projects/GitHub/...` — **workdir-relative, not kit-relative.**
3. The playbook text meanwhile says `scripts/kit_root.py` — kit-relative.

So the observation gives one path, the playbook another; the model must notice
the mismatch by itself. `_detect_base_paths` (skills/__init__.py:190+)
compounds the trap: any absolute path hardcoded in SKILL.md is rewritten to
the *current workdir* at execution — portability feature, but the rewrite is
silent and the model is never told.

## Evidence — four failed invocations, same skill

| # | Agent action | Why it happened |
|---|---|---|
| 1 | `list_files` in `~/.claude/skills`, then the whole `Projects/` tree for `popup-3d` | no anchor for kit location; guessed plausible dirs |
| 2 | same search pattern | SKILL.md's "relative to this file's directory" is unverifiable to the model without running something |
|" 3 | `llm_query` outsourcing «printable templates or digital scene?» | no hard scope statement; description lacked the negative-scope sentence; wrong tool for an in-context question |
| 4 | `find_file` under `~/.uhu` | same missing anchor, new guess |

After each fix (locator script + explicit step 1 "run the path under Available
scripts", dated provenance, scope section, description fix), the failure mode
changed but the underlying mismatch playbook-path vs observation-path stayed.

## What I changed in the skill as workaround (works, but is a workaround)

- Bundled `scripts/kit_root.py` — stdlib-only; prints `KIT_ROOT=<abs>`, verifies
  11 required kit files, exit 2 → STOP-and-ASK (never hunt, dated 2026-12-06)
- Playbook step 1: "run the path listed under **Available scripts** in this
  observation" — leans on the one resolved path uhu already provides
- Scope line (`OUTPUT = a papercraft-STYLED DIGITAL scene …`) + "never delegate
  scope questions to llm_query" after a failed `llm_query` delegation
- Description now states negative scope (no printable templates/instructions)

## Suggested fixes (uhu side)

1. **State the resolution rule in the payload.** Replace the plain list with an
   explicitly framed one, e.g.:
   `Available scripts (paths are pre-resolved — RUN them EXACTLY as listed; the playbook's "scripts/foo.py" refers to these same files):`
2. **Teach `_rewrite_paths` to announce itself.** When `base_paths` are
   substituted, prepend one line to the observation:
   `note: absolute paths originally written as <base> were re-pointed to the current workdir.`
   A one-line cost; removes a silent rewrite the model can't see.
3. **Make the playbook path resolvable.** Either (a) resolve relative
   `scripts/foo.py` refs in the system_prompt against `skill_dir` at execute()
   time (rewrite them the way `_detect_base_paths` does for absolute paths —
   the rewrite must be reported, per fix 2), or (b) document that playbook
   refs need the observation's path and update the repo README's "Script
   location" convention accordingly (papercraft's and the transcribe skills'
   "the harness rewrites those to absolute paths" claim doesn't hold for uhu).
4. **Optional**: cap `references/` inlining (currently 18 files × 8000 chars
   ≈ 144K chars max) or make it triggerable; the payload for kit-style skills
   can be enormous. (papercraft's actual observed context: 13K tokens, fine —
   the risk is per-skill size, not this case.)

## Repro sketch

1. Load a directory skill whose SKILL.md references `scripts/foo.py` and which
   lives in `extra_skills_dirs` (workdir elsewhere).
2. Invoke the skill; observe "Available scripts" lists a workdir-relative path
   while the playbook says `scripts/foo.py`.
3. Ask the agent to "run the skill's fetch script" — watch it try `scripts/foo.py`
   as written, fail, and start searching the filesystem.
