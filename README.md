Project demo video: https://youtu.be/heG0QWUt4Lw

![uhu logo](uhu-logo-small.png)

# ollama-chat-agentic

**uhu** (nickname) is a minimalistic agentic coder that lets you closely interact with the model and see how the agentic flow works under the hood. No magic — just a transparent feedback loop of actions, observations, and model calls you can watch unfold step by step. Unlike common agentic coders, uhu focuses on conservative context consumption, helping you achieve the most productive use of tokens. Switch between models with `--model` to compare how different LLMs — small or large, local or cloud — behave in their natural agentic habitat. You can also connect to remote Ollama instances with `--host` (e.g. a Mac Mini M4 Pro running `gemma4:31b` on your local network at `--host http://192.168.1.42:11434`), so you are able to explore and make your own assessment of conversation capabilities of local models. uhu also supports custom skills — reusable, composable workflows you define in JSON that extend the model's capabilities for specific tasks.

## Quickstart

Python 3.10+ and [Ollama](https://ollama.ai) running — that's all you need:

```bash
git clone https://github.com/andreisminsk/uhu.git && cd uhu
pip install -e .                  # core
# pip install -e ".[all]"         # everything: browser, search, pdf, calendar, ...
ollama pull glm-5.3-flash:cloud
ollama run glm-5.3-flash:cloud   # verify the model answers, then /bye
```

Then start the agent — plain `uhu` runs the default model, or point it at your own:

```bash
uhu
# or
uhu --model yourmodel
```

`glm-5.3-flash:cloud` runs on your ollama.com account; for fully local use, `ollama pull` any model and pass it to `--model`. Full setup (venv, Windows PATH, optional extras like browser automation and Google Calendar, OpenAI-compatible providers) is detailed below.

## Features

- **Agent mode** (`--agent`): Parse and execute WRITE/EDIT/RUN/FILE blocks from model output
- **Tools mode** (on by default, `--no-tools` to disable): 40 structured tool calls for filesystem, git, HTTP, browser automation, web search, calendar, desktop UI automation, jobs, and more
- **Skills mode** (`--skills` - off by default): Invoke development skills (code-review, test-gen, doc-gen, plan, md2pdf, docx2md, what-if, root-cause, problem-solving, architect, medicine, business-coach, pro-bidder, text-writer, graph-ai, svg2png, git-uncommitted) and custom skills
- **Streaming support** (`--stream`): Token-by-token output
- **Session persistence**: Save/restore conversations with `/save` and `/restore`
- **Auto-compaction** (`--auto-compact on`, default off): `/compact` summarizes history to free context (`/compact force` for huge-context models; warns at 85%; with auto-compact on, compacts automatically at 95% usage — toggle with `/auto-compact on|off`)
- **Permanent memory**: `/memorize` saves instructions/facts across sessions via PROJ-MEMORY.md and AGENT-MEMORY.md
- **File caching**: Previous versions saved to `.uhu/.cache/` for diff review
- **In-memory rollback**: Auto-restore files on WRITE/EDIT failures
- **Batch write limit**: Pauses after 3 file changes per round for review
- **Thinking mode** (`--thinking`): Handle thinking tokens from reasoning models (qwen3, deepseek-r1)
- **Browser automation** (on by default with tools): Playwright-based browser with stealth support for scraping and interaction
- **OpenAI-compatible API** (`--api-openai`): Use OpenAI-compatible endpoints (e.g., Ollama's `/v1` or cloud providers)
- **Context management** (OpenAI-compatible): Client-side history trimming with summarization and tool-call pair preservation — the OpenAI protocol doesn't guarantee server-side context eviction
- **TPM rate limiting** (`--tpm`): Proactive tokens-per-minute tracking with rolling 60s window, aggressive 429 retry with jittered backoff and Retry-After parsing
- **Output cap control** (`--max-out`): Max output tokens per model call (OpenAI-compatible: `max_completion_tokens`) — thinking models can burn the old hardcoded 8192 cap on hidden reasoning before a single visible token, so the default is now 16384; `--max-out 0` omits the cap (provider default applies). Clamped by `--ctx`; ignored by the native Ollama API (it sends no `num_predict` by default)
- **Clipboard image paste** (`Alt+V`): Paste screenshots from clipboard — saves to `.uhu/.cache/` and references in context for analysis with the `image-analysis` tool (Pillow is a core dependency; `xclip`/`wl-paste` on Linux). In `--vision-mode native` the screenshot is embedded directly into the next message instead
- **Vision mode** (`--vision-mode native|tools`): `native` lets the main model uses its own vision input — images (and PDF/audio on OpenAI-compatible backends) are embedded directly into context, the model can load files itself with the `embed-bin` tool, and `image-analysis` becomes the fallback. See [Native multimodal mode](#native-multimodal-mode)
- **Ollama balance indicator** (native API only): Shows session/weekly usage and remaining balance from ollama.com alongside the context indicator (requires `beautifulsoup4` + exported cookies in `ollama.com_cookies.txt`)
- **LLM fallback parser** (off by default, `--no-llm-parsing` to disable): When the regex parser detects suspicious results (risky markers in fenced content, empty tool params, unclosed blocks), a configurable "Parser LLM" verifies and corrects the parse. Configured via the `llm_parser` section in `.ollama_agent.json` (`model`, `base_url`, `api_type`, `api_key`, `timeout`). Uses the main model by default.

The same section can also power the **`d` confirmation option**: adding `"explain": true` makes `d` (in confirmation prompts) send the action's command/details to the Parser LLM for an independent safety analysis — what the script does, its side effects, and a SAFE/CAUTION/DANGEROUS verdict — with no project context, instead of showing the raw diff. On LLM failure it falls back to raw details.
- **Sampling temperature** (`--temperature`, `/temperature`): Control model sampling temperature 0.0–2.0 — applies to both native Ollama (`options.temperature`, default 0.0/greedy) and OpenAI-compatible APIs (sent only when set, with auto-fallback if the model rejects it, e.g. o-series). Changeable mid-session with `/temperature`, resets per-API default with `/temperature reset`
- **Extended sampling params** (`--top-k`, `--min-p`, `--presence-penalty`, `--repeat-penalty` + matching `/top-k`, `/min-p`, `/presence-penalty`, `/repeat-penalty` slash commands): llama.cpp-style samplers for per-model tuning (e.g. Qwen4's recommended `top_k=20`, `min_p=0.0`, `presence_penalty=1.5`). Native Ollama sends them in `options` (`top_k`, `min_p`, `presence_penalty`, `repeat_penalty`); OpenAI-compatible sends `presence_penalty` top-level and `top_k`/`min_p`/`repeat_penalty` via `extra_body` (vLLM/SGLang-style servers honor them; strict OpenAI endpoints — auto-fallback strips them on rejection). `min_p`/`repeat_penalty` have no OpenAI-compatible counterpart (no-ops there)
- **Thinking levels** (`--think-level`, `/think`): Control reasoning effort for thinking models (e.g. `glm-5.3-flash:cloud` levels low/high/max) — native Ollama sends the top-level `think` param, OpenAI-compatible sends `reasoning_effort`; `off` fully disables thinking (saves output-token spend on billed cloud models). Default: omitted → model default
- **Event sounds** (`--no-sound`, `/sound`): Audio notifications — "done" when the agent finishes and needs your feedback, "question" on confirmation prompts. macOS: `afplay` + system sounds; Windows: `winsound` system scheme; Linux: `paplay`/`pw-play` + freedesktop sound theme; universal fallback: terminal bell. Fully guarded — headless systems degrade silently, never crash

## Installation

1. **Install Python 3.10 or later**
   
   - Download from [python.org](https://www.python.org/downloads/)
   - On Windows, check "Add Python to PATH" during installation
   - Verify: `python --version`

2. **Install Ollama**
   
   - Download from [ollama.ai](https://ollama.ai) and follow the installer
   - After installation, Ollama runs as a background service
   - Verify: `ollama list` (should show installed models, or an empty list)
   - Pull a model: `ollama pull glm-5.3-flash:cloud` (or any model you prefer)
   - Verify Ollama is running: `curl http://localhost:11434/api/tags` 
   - Verify that model was deployed successfully: `ollama run glm-5.3-flash:cloud` 
   - Check your model's context window size for the `--ctx` parameter (e.g. [glm-5.3-flash](https://ollama.com/library/glm-5.3-flash) specifies 1000K → `--ctx 1024000` since 1000 × 1024 = 1024000)

3. **Optional — OpenAI-compatible API support**

   If you want to use OpenAI-compatible endpoints (e.g., Ollama's `/v1` or cloud providers):
   
   ```
   pip install openai
   ```

4. **Clone this repository**
   Assume that you are planning to put the tool into e.g. `~/Projects/` foder, then:
   
   ```
   cd ~/Projects
   git clone https://github.com/andreisminsk/uhu.git
   cd uhu
   ```

5. **Create a virtual environment** (macOS/Linux)
   Open a terminal in the `uhu` folder (e.g. `~/Projects/uhu`), then:
   
   ```
   python3 -m venv venv
   source venv/bin/activate
   ```
   
   On subsequent sessions, just run `source venv/bin/activate` before starting uhu.

6. **Install Python dependencies**
   
   **Option A — pip install (recommended):**
   
   ```
   pip install -e .
   ```
   
   This installs the `uhu` package with a `uhu` console entry point. Optional extras are available:
   
   ```
   pip install -e ".[search,pdf,browser,calendar,docx,clipboard,sysinfo,balance]"
   pip install -e ".[all]"  # everything
   ```

   Note: sys_info (system resources) requires the `sysinfo` extra; `pip install -e ".[sysinfo]"`. Pillow (clipboard image paste, Alt+V) is a core dependency — installed with `pip install -e .`.
   
   **Option B — requirements.txt (legacy):**
   
   ```
   pip install -r requirements.txt
   ```

7. **Optional — Browser automation**
   
   ```
   pip install -e ".[browser]"
   playwright install chromium
   ```
   
   The browser tool also auto-installs the Chromium binary on first use if it's missing.

8. **Optional — Google Calendar integration**
   
   ```
   pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib
   ```

9. **Optional — Google Search integration** (⚠️ Deprecated)

   > **Note:** Google has closed the Custom Search JSON API to new customers. If your GCP project was created recently, this API will return 403 errors regardless of configuration. For web search, use `web_search` with the `ddgs` package instead (see step 7).

   If you have an older GCP project with access to the Custom Search JSON API, you can configure `google_search`:

   ```
   pip install google-api-python-client google-auth
   ```

   **Configuration:**

   1. Enable the **Custom Search API** in your GCP project.

   2. Create an **API key** in [GCP Console → Credentials](https://console.cloud.google.com/apis/credentials) and restrict it to Custom Search API.

   3. Create a [Programmable Search Engine](https://programmablesearchengine.google.com/) and add sites to search. Copy the **Search engine ID** (`cx`).

   4. Add to `.ollama_agent.json` under `tools`:
      ```json
      "google_search": {
          "enabled": true,
          "api_key": "AIzaSy...your-api-key...",
          "cx": "a1b2c3...your-search-engine-id..."
      }
      ```

   **Free tier:** 100 queries/day. Paid: $5 per 1,000 queries.

10. **Optional — Markdown to PDF conversion (md2pdf skill)**
   
   ```
   pip install markdown pymdown-extensions xhtml2pdf
   ```

11. **Optional — DOCX to Markdown conversion (docx2md skill)**

   ```
   pip install markitdown
   ```

12. **Clipboard image paste (Alt+V)**

    Pillow is a core dependency — installed with `pip install -e .`. On Linux, also install `xclip` (X11) or `wl-clipboard` (Wayland) via your package manager.

13. **Optional — Ollama balance indicator (native API)**

    ```
    pip install beautifulsoup4
    ```

    Export your ollama.com cookies in Netscape format to `ollama.com_cookies.txt` (in your workdir or agent directory), or set `tools.ollama_balance.cookie_path` in `.ollama_agent.json`.

## Quick Launch

### Windows

Create a batch file on your PATH (e.g. `C:\Users\<you>\.uhu\uhu.bat`):

```
@python "C:\Users\\<you>\Projects\uhu\ollama_agent.py" %*
```

Add its directory to your PATH, then from any working directory:

```
uhu
uhu --model qwen2.5:14b --ctx 32768
uhu --no-agent --no-tools
uhu --api-openai --model kimi-k2.7-code:cloud  # Use OpenAI-compatible endpoint
uhu --api-openai --api-key %UHU_PROJECTS_KEY% --host https://api.openai.com/v1 --model gpt-5.5 --ctx 1050000 --max-context 100000 --tpm 100000  # OpenAI with TPM rate limiting

```

### macOS / Linux

**Option A — pip entry point (recommended):**

If you installed via `pip install -e .`, the `uhu` command is already in your venv. Create a wrapper on your PATH (e.g. `~/.local/bin/uhu`):

```
#!/bin/sh
exec ~/Projects/uhu/venv/bin/uhu "$@"
```

Make it executable:

```
chmod +x ~/.local/bin/uhu
```

The process will appear as `uhu` in your task list (via `setproctitle`).

**Option B — direct script (legacy):**

Create a shell script on your PATH (e.g. `~/.local/bin/uhu`):

```
#!/bin/sh
~/Projects/uhu/venv/bin/python ~/Projects/uhu/ollama_agent.py "$@"
```

Make it executable:

```
chmod +x ~/.local/bin/uhu
```

Ensure `~/.local/bin` is on your PATH (add to `~/.bashrc` or `~/.zshrc` if needed):

```
export PATH="$HOME/.local/bin:$PATH"
```

Then from any working directory:

```
uhu
uhu --model qwen2.5:14b --ctx 32768
uhu --no-agent --no-tools
```

## Quick Start

1. **Create a working folder** for your new project:
   
   ```
   mkdir my-project && cd my-project
   ```

2. **Open a terminal in that folder and run ``uhu``**:
   
   ```
   uhu
   ```

The tool launches and connects to Ollama.

3. **Type your prompt** — start a discussion about your project idea or start building at once:

> *I want to build a Python Telegram bot that reads some Telegram groups for me and gives me a summary so I don't need to waste time on it. How to approach this?*

> *Let's build a simple Arduino project — a HelloWorld app that blinks 3 LEDs in sequence and writes output to Serial.*

> *I have an idea for an Android app — it should get my heart rate and stress level data over time from an Android SmartWatch. Let's ideate how to approach this.*

uhu will respond, execute actions, and loop through up to 3 feedback rounds automatically. When it pauses, give it feedback or a new direction.

## Usage

### Basic chat

Agent, tools, streaming, thinking enabled by default:

```
uhu
```

or: 

```
python ollama_agent.py
```

### One-shot mode (non-interactive)

Execute a single prompt with full feedback loop (3 rounds) and exit. No banner, no interactive input. All actions are auto-approved.

```
uhu "What does this project do?"
uhu --model qwen2.5:14b "Summarize README.md"
uhu --skills "Review src/app.py"
```

or:

```
python ollama_agent.py "What does this project do?"
```

### Disable agent mode

```
uhu --no-agent
```

or: 

```
python ollama_agent.py --no-agent
```

### Enable skills (disabled by default)

```
uhu --skills
```

### Custom model and context size

Refer to model specifications at Ollama web site to set max context size. Example: [glm-5.3-flash:cloud](https://ollama.com/library/glm-5.3-flash) specifies 1000K → `--ctx 1024000` since 1000 × 1024 = 1024000

```
uhu --model glm-5.3-flash:cloud --ctx 1024000
```

### OpenAI-compatible API with TPM rate limiting

When using OpenAI-compatible endpoints that enforce tokens-per-minute (TPM) limits (e.g., OpenAI API), use `--tpm` to enable proactive rate-limit tracking and `--max-context` to cap history trimming. This prevents 429 errors by throttling before the limit is hit.

For **OpenAI API Tier 1 + `gpt-5.5`**, start conservatively:

```bash
uhu --api-openai ^
  --model gpt-5.5 ^
  --ctx 128000 ^
  --max-context 16000 ^
  --tpm 30000
```

Recommended values:

| Option | Suggested | Why |
|---|---:|---|
| `--ctx` | `128000` | Use the model's large context capacity if available; this is the hard context budget uhu assumes. |
| `--max-context` | `16000` | Keeps active history smaller so Tier 1 rate limits don't get eaten by huge repeated prompts. |
| `--tpm` | `30000` | Safe starting cap for Tier 1. Raise later if you confirm your actual dashboard limit is higher. |

If your OpenAI dashboard says `gpt-5.5` has **200k TPM** or more, you can use:

```bash
--api-openai --api-key %UHU_PROJECTS_KEY% --host https://api.openai.com/v1 --model gpt-5.5 --ctx 1050000 --max-context 100000 --tpm 100000
```

Avoid setting `--max-context` near full `--ctx` on Tier 1. In this agent, each feedback round resends conversation history, so a 100k-token context can burn TPM very quickly and trigger 429s.

On OpenAI-compatible endpoints uhu also caps output per model call: `--max-out` (default 16384, clamped by `--ctx`; `0` omits the cap so the provider default applies). With thinking models billed by output tokens, sizing the output budget matters as much as the input budget — reasoning tokens count against it:

```bash
--api-openai --model gpt-5.5 --ctx 128000 --max-context 16000 --max-out 32768 --tpm 30000
```

### Provider-Specific Request Params (`--openai-extra-body`)

Some OpenAI-compatible providers accept non-standard request body fields that the OpenAI SDK doesn't have typed parameters for (e.g. OpenRouter's `reasoning` and `provider` routing). Use `--openai-extra-body` to pass a JSON file whose contents are merged into every request body:

```
uhu --api-openai --host https://openrouter.ai/api/v1 --model z-ai/glm-5.3-flash --openai-extra-body ~/.uhu/glm-extras.json
```

`~/.uhu/glm-extras.json`:
```json
{
  "reasoning": { "enabled": true },
  "provider": { "only": ["sail-research/fp8"], "allow_fallbacks": false }
}
```

The file is loaded once at startup (missing file or invalid JSON → clean error and exit). Paths support `~` and environment variable expansion. To change it mid-session, use `/llm --extra-body <path>` — the file is validated before the backend is rebuilt. Note: `/llm` resets the extra body to none when the flag is absent, so include `--extra-body <path>` on every `/llm` invocation that should keep it. Fields in the extras file override code defaults (e.g. `temperature`), since the SDK merges `extra_body` over typed params.

#### Reasoning Effort (Thinking Levels)

Reasoning models run at their default effort level unless told otherwise. Use `--think-level` (or `/think-level` mid-session) to control it:

```
uhu --model glm-5.3-flash:cloud --think-level high
uhu --api-openai --model gpt-5.5 --think-level medium
```

Levels: `off`, `low`, `medium`, `high`, `max`. Omitting the option (default) sends no parameter — the model's default applies (e.g. `max` for glm-5.3-flash). `--think-level off` disables thinking entirely via `think: false` (Ollama) / `reasoning_effort: "none"` (OpenAI-compatible) — useful for cloud models billed by output tokens. Unknown level names resolve to the model default server-side; check supported values with `ollama show <model>` (look for `thinking levels`).

| API | Wire format |
|---|---|
| Native Ollama (`--api-ollama`) | Top-level `think` param — level string, or `false` for `off` (streaming and blocking) |
| OpenAI-compatible (`--api-openai`) | `reasoning_effort` param — level string, or `"none"` for `off` |

Some providers reject the parameter or use non-standard formats. On OpenAI-compatible endpoints uhu auto-retries without `reasoning_effort` if a provider rejects it. For nested formats (e.g. OpenRouter), pass it through the extras file instead:

**OpenRouter** — nested format:
```json
{ "reasoning": { "enabled": true, "effort": "medium" } }
```

### OpenRouter Example

[OpenRouter](https://openrouter.ai) aggregates many providers behind one OpenAI-compatible endpoint — useful for trying models like `z-ai/glm-5.3-flash` without running them locally. You need an API key from [openrouter.ai/keys](https://openrouter.ai/keys).

**Step 1 — Save the key as an environment variable** (never paste it into the command line where it lands in shell history):

**Windows PowerShell** (current window only):
```powershell
$env:OPENROUTER_API_KEY = "sk-or-v1-your-key-here"
```

**Windows PowerShell** (persistent — new windows only, current window unaffected):
```powershell
setx OPENROUTER_API_KEY "sk-or-v1-your-key-here"
```

**Windows cmd** (persistent — new windows only):
```cmd
setx OPENROUTER_API_KEY "sk-or-v1-your-key-here"
```

**macOS/Linux** (add to `~/.bashrc` or `~/.zshrc`, then `source` it or reopen the terminal):
```bash
export OPENROUTER_API_KEY="sk-or-v1-your-key-here"
```

**Step 2 — Create the extras file** `~/.uhu/provider-sail-research.json`:

> ⚠️ JSON booleans are lowercase `true`/`false` — **not** Python's `True`/`False`. This is the most common mistake when hand-editing these files.

```json
{
  "provider": {
    "only": ["sail-research/us"],
    "allow_fallbacks": false
  },
  "reasoning": {
    "enabled": true
  }
}
```

- `provider.only` — pin requests to a specific OpenRouter provider (see the model page's *Providers* tab for slugs)
- `allow_fallbacks: false` — don't silently reroute to another provider if this one is down
- `reasoning.enabled: true` — request reasoning tokens for reasoning-capable models

**Step 3 — Launch** (note the shell-specific key syntax):

**Windows PowerShell:**
```powershell
uhu --api-openai --host https://openrouter.ai/api/v1 --api-key $env:OPENROUTER_API_KEY --model z-ai/glm-5.3-flash --openai-extra-body "~/.uhu/provider-sail-research.json"
```

**Windows cmd:**
```cmd
uhu --api-openai --host https://openrouter.ai/api/v1 --api-key %OPENROUTER_API_KEY% --model z-ai/glm-5.3-flash --openai-extra-body "%USERPROFILE%/.uhu/provider-sail-research.json"
```

**macOS/Linux:**
```bash
uhu --api-openai --host https://openrouter.ai/api/v1 --api-key $OPENROUTER_API_KEY --model z-ai/glm-5.3-flash --openai-extra-body ~/.uhu/provider-sail-research.json
```

**Troubleshooting:**

| Symptom | Cause | Fix |
| --- | --- | --- |
| `401 Missing Authentication header` | Key variable empty, or `%VAR%` used in PowerShell | Check with `$env:OPENROUTER_API_KEY` (PowerShell) or `echo %OPENROUTER_API_KEY%` (cmd); `%VAR%` is cmd-only syntax |
| `argument --api-key: expected one argument` | PowerShell silently drops empty variables when calling native commands | Set the variable first (Step 1); quoting `"$env:OPENROUTER_API_KEY"` turns it into an empty string instead — fix the variable, don't just quote it |
| `Expecting value: line N column M` in extras file | Python-style `True`/`False`/`None` in JSON | Use lowercase `true`/`false`/`null` |
| `--openai-extra-body file not found` | Wrong path or `~` not expanded by your shell | Quote the path so uhu expands `~` itself (it handles `~` and env vars internally) |

Practical presets:

```bash
:: safest
uhu --api-openai --model gpt-5.5 --ctx 128000 --max-context 12000 --tpm 20000

:: balanced
uhu --api-openai --model gpt-5.5 --ctx 128000 --max-context 16000 --tpm 30000

:: if dashboard confirms high TPM
uhu --api-openai --model gpt-5.5 --ctx 128000 --max-context 32000 --tpm 100000
```

Check your actual limits at [platform.openai.com → Limits](https://platform.openai.com/account/limits) to confirm your tier's TPM allowance.

### Disable streaming output

```
uhu --no-stream
```

### Specify working directory

By default, working directory is the one from which ``uhu`` was called

```
uhu --workdir /path/to/project
```

### Disable autosave and file caching

The tool saves sessions in ``.uhu/.sessions`` folder so that user can restore them using /restore command. Restoring a session inherits its name for future autosaves (e.g. restoring `MyProj1` → new autosaves become `MyProj1_YYYYMMDD_HHMM`).

```
uhu --no-autosave --no-cache
```

## Command-line Options

| Option            | Default                    | Description                                                              |
| ----------------- | -------------------------- | ------------------------------------------------------------------------ |
| `prompt`          | —                          | One-shot prompt — execute and exit (7 feedback rounds, auto-approve all) |
| `-v`, `--version` | —                          | Show version and exit                                                    |
| `--host`          | `http://localhost:11434`   | Ollama server URL                                                        |
| `--api-ollama`    | (default)                  | Use native Ollama API (default)                                          |
| `--api-openai`    | —                          | Use OpenAI-compatible API endpoint                                       |
| `--api-key`       | `ollama`                   | API key for OpenAI-compatible endpoint                                   |
| `--openai-extra-body` | —                     | Path to JSON file with extra request body params for OpenAI-compatible API (e.g. `~/.uhu/glm-extras.json`). Supports `~` and env var expansion. Loaded once at startup; use `/llm --extra-body` to change at runtime. |
| `--model`         | `glm-5.3-flash:cloud`      | Model name                                                               |
| `--ctx`           | `1024000`                  | Context window size in tokens                                            |
| `--no-stream`     | off (streaming on)         | Disable streaming output                                                 |
| `--no-log`        | off (logging on)           | Disable conversation logging                                             |
| `--sessions-dir`  | `<workdir>/.uhu/.sessions` | Directory for saved sessions                                             |
| `--no-agent`      | off (agent on)             | Disable agentic coder mode                                               |
| `--workdir`       | `.`                        | Working directory for file operations                                    |
| `--no-tools`      | off (tools on)             | Disable structured tool calls                                            |
| `--tools-mode`    | `hybrid`                   | How the model issues actions: `native` (all via tool calls), `hybrid` (default — file content via FILE/WRITE/EDIT text blocks for transparency: diffs, review, rollback; file tools as backup; other tools native), `text` (no native tool calls, text protocol only). On OpenAI-compatible backends (`--api-openai`) native/hybrid send the `tools` array without a capability probe — a non-tool-calling server just ignores it; on Ollama, native solicitation requires the model's `tools` capability via `/api/tags` (else downgraded with a warning banner) |
| `--skills`        | off                        | Enable skill invocations                                                 |
| `--vision-mode` | off                        | Native multimodal mode: a vision-capable main model sees embedded images/PDF/audio directly (see [Native multimodal mode](#native-multimodal-mode)); toggle mid-session with `/vision-mode` |
| `--skills-dir`    | `./.skills`                | Custom skill definitions directory                                       |
| `--no-autosave`   | off                        | Disable automatic session saving                                         |
| `--no-thinking`   | off (thinking on)          | Disable thinking mode for reasoning models                               |
| `--mcp`           | off                        | Enable MCP server tools (configured in `.ollama_agent.json`). Bare `--mcp` connects all servers; `--mcp name1,name2` connects only the named ones (unknown names warn and are skipped) |
| `--no-cache`      | off                        | Disable file caching to `.uhu/.cache/` directory                         |
| `--no-logo`       | off (logo on)              | Do not print the ASCII logo at startup (also auto-skipped in terminals narrower than 47 columns) |
| `--no-sound`      | off (sound on)             | Disable event sounds — "done" when user feedback is needed, "question" on confirmation prompts. macOS: `afplay`; Windows: `winsound` system scheme; Linux: `paplay`/`pw-play` + freedesktop theme; fallback: terminal bell. Toggled mid-session with `/sound` |
| `--tpm`           | —                          | TPM limit for OpenAI-compatible backends (enables proactive rate-limit tracking + aggressive 429 retry) |
| `--max-context`   | `16384` (with `--tpm`)     | Max context cap for history trimming (OpenAI-compatible + `--tpm` only; without `--tpm`, uses `--ctx`) |
| `--max-out`       | `16384`                    | Max output tokens per model call (OpenAI-compatible: `max_completion_tokens`), clamped by `--ctx`. `0` omits the cap — provider default applies. Ignored by the native Ollama API (no `num_predict` by default) |
| `--temperature`   | `0.0` (Ollama) / not sent (OpenAI-compat) | Sampling temperature 0.0–2.0 — applies to both API types; change mid-session with `/temperature` |
| `--top-p`         | not sent                   | Top-p (nucleus) sampling 0.0–1.0 — applies to both API types; change mid-session with `/top-p` |
| `--top-k`         | not sent                   | Top-k sampling 0–200 — Ollama native `options.top_k` / OpenAI-compat `extra_body.top_k` (vLLM/SGLang); change mid-session with `/top-k` |
| `--min-p`         | not sent                   | Min-p sampling 0.0–1.0 — native Ollama only (`options.min_p`); change mid-session with `/min-p` |
| `--presence-penalty` | not sent                | Presence penalty -2.0–2.0 — Ollama native `options.presence_penalty` / OpenAI-compat top-level `presence_penalty` (e.g. Qwen4 non-thinking recommends `1.5`); change mid-session with `/presence-penalty` |
| `--repeat-penalty` | not sent                  | Repetition penalty 0.5–2.0 — native Ollama only (`options.repeat_penalty`); change mid-session with `/repeat-penalty` |
| `--think-level`   | model default              | Thinking effort for reasoning models: `off`, `low`, `medium`, `high`, `max` — Ollama native sends top-level `think`, OpenAI-compatible sends `reasoning_effort`; change mid-session with `/think` |
| `--max-rounds`   | `3` (interactive) / `7` (one-shot) | Max feedback-loop rounds per message — how many action→observation→model iterations the agent runs before handing back to you. Changeable mid-session with `/max-rounds` |
| `--auto-compact` | `off`                    | Auto-compaction at 95% context pressure: `off` (default — warn only) or `on` (compact automatically). Changeable mid-session with `/auto-compact` |

## Slash Commands

| Command                            | Description                                                                                                                                                  |
| ---------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `/help`                            | Show available commands                                                                                                                                      |
| `/reset`                           | Clear conversation history (keeps system prompt)                                                                                                             |
| `/v`, `/ver`, `/version`           | Show version (also `-v` CLI flag)                                                                                                                            |
| `/history`                         | Show context usage bar                                                                                                                                       |
| `/sober`                           | Re-inject system prompt to refocus the model. Use it when you see that model becomes inadequate, but you want to preserve context and continue conversation. |
| `/nudge`                           | Inject a `[SYSTEM WARNING]` as a user message and immediately re-call the model — nudges it from narrating plans to producing action blocks that advance the current goal. |
| `/compact`                         | Summarize history into a compact briefing. Keeps recent messages verbatim (30% of context budget) and summarizes older ones.                                 |
| `/compact force`                   | Force compaction even when all messages fit the recent budget — useful for huge-context models (e.g. 1M tokens) where the proportional budget is too generous. Summarizes the whole conversation, keeping no verbatim tail. |
| `/compact memory [project\|agent]` | Compact memory file using LLM deduplication                                                                                                                  |
| `/auto-compact [on\|off]`         | Show or toggle auto-compaction at 95% context pressure (default: off — warn only; this session only)                                                          |
| `/memorize <text>`                 | Add entry to project memory (auto-classified)                                                                                                                |
| `/memorize project <text>`         | Add entry to project memory (PROJ-MEMORY.md)                                                                                                                 |
| `/memorize agent <text>`           | Add entry to agent memory (AGENT-MEMORY.md)                                                                                                                  |
| `/auto`                            | Toggle auto-all mode / show approval settings                                                                                                                |
| `/auto reset`                      | Clear session auto-approvals                                                                                                                                 |
| `/auto reset always`               | Clear persistent (always) approvals                                                                                                                          |
| `/auto reset all`                  | Clear both session and persistent approvals                                                                                                                  |
| `/diff`                             | Toggle auto-diff for edits                                                                                                                                    |
| `/timeout [sec\|reset]`             | Show or set the active model-call timeout for this session only (streaming idle gap or blocking total cap, depending on launch mode); no persistence |
| `/temperature [val\|reset]`         | Show or set sampling temperature 0.0–2.0 for this session (applies to Ollama `options.temperature` and OpenAI-compatible `temperature` param); `reset` restores the per-API default; no persistence |
| `/top-p [val\|reset]`               | Show or set top-p (nucleus) sampling 0.0–1.0 for this session — applies to both API types; `reset` restores the model default; no persistence |
| `/top-k [val\|reset]`               | Show or set top-k sampling 0–200 for this session — Ollama native `options.top_k` / OpenAI-compatible `extra_body.top_k` (vLLM/SGLang); no persistence |
| `/min-p [val\|reset]`               | Show or set min-p sampling 0.0–1.0 for this session — native Ollama only (`options.min_p`); no persistence |
| `/presence-penalty [val\|reset]`    | Show or set presence penalty -2.0–2.0 for this session — Ollama native `options.presence_penalty` / OpenAI-compatible top-level param; no persistence |
| `/repeat-penalty [val\|reset]`      | Show or set repetition penalty 0.5–2.0 for this session — native Ollama only (`options.repeat_penalty`); no persistence |
| `/think-level [lvl\|reset]`         | Show or set thinking effort (`off`, `low`, `medium`, `high`, `max`) for this session — Ollama native `think` param / OpenAI-compatible `reasoning_effort`; `reset` restores the model default; no persistence |
| `/max-rounds [N\|reset]`         | Show or set max feedback-loop rounds per message (1–20) for this session; affects every subsequent message; `reset` restores per-mode defaults (3 interactive, 7 one-shot); no persistence |
| `/sound`                            | Toggle event sounds (done/question notifications) on/off for this session — overrides `--no-sound` |
| `/llm`                              | Show current API type, model, context size, host, and extra-body path (if set)                                                                                     |
| `/llm [--api-openai\|--api-ollama] [--model <name>] [--ctx <size>] [--host <url>] [--api-key <key>] [--extra-body <path>]` | Switch LLM backend at runtime — history and running jobs are preserved. Fails if new ctx is too small for current history. `--extra-body` loads a new JSON file with provider-specific request params (validated before switching); when the flag is absent, the extra body is reset to none. |
| `/pid`                              | Show current and parent process IDs                                                                                                                               |
| `/workdir [path]`                   | Show current working directory, or switch to a new one (saves current session, resets context — equivalent to exit + relaunch with same flags in the new workdir). Blocks if jobs are running. |
| `/m` or `/multiline`               | Enter multiline mode                                                                                                                                         |
| `/attach <path>`                   | Attach file(s) to next message                                                                                                                               |
| `/attach-bin <path>`               | Attach binary file reference (for tool-based analysis)                                                                                                       |
| `/embed-bin <path>`               | Embed image directly into message (for vision models, works with `--no-tools`)                                                                              |
| `/revert-bin [all]`               | Remove embedded binaries from history (last embed-bearing message, or every message with `all`) — recovery lever when a non-vision model rejects an embed with a 400 and bricks the session |
| `/search <pattern> <glob>`         | Search across files                                                                                                                                          |
| `/peek <path>`                     | Show head+tail of a file                                                                                                                                     |
| `/cat <path>`                      | Dump text file content to console (error for binary files)                                                                                                  |
| `/ls [path]`                       | List directory contents                                                                                                                                      |
| `/tree [plain]`                    | Show directory tree (plain = flat relative paths)                                                                                                           |
| `/md <path>`                       | Create a directory                                                                                                                                           |
| `/skills`                          | List available skills                                                                                                                                        |
| `/save [name]`                     | Save session                                                                                                                                                 |
| `/restore [name\|number]`         | Restore a saved session (number = Nth newest, e.g. `/restore 1`)                                                                                            |
| `/sessions`                        | List all saved sessions                                                                                                                                      |
| `exit` / `/exit` / `/bye`          | Exit the session                                                                                                                                             |

### Keyboard Shortcuts

| Shortcut   | Action                                                                 |
| ---------- | ---------------------------------------------------------------------- |
| `Enter`    | Submit input                                                           |
| `\` + `Enter` | Line continuation (inserts newline)                                |
| `Alt+V`    | Paste from clipboard — if image, saves to `.uhu/.cache/` and adds a reference (in `--vision-mode native` it is embedded directly so the model sees it); if text, inserts into prompt |
| `Ctrl+C`   | Interrupt current model call or action                                 |

## Native multimodal mode

`--vision-mode native` (or `/vision-mode native` mid-session) lets a vision-capable **main model** look at images, PDFs and audio itself instead of detouring through the `image-analysis` tool and a second model. The default is `tools` (the `image-analysis` detour). The startup banner shows the active path as `Vision: native|tools`; `/vision-mode status` prints the mode, backend and capability row.

What changes in native mode:

- `/embed-bin <path>` and **Alt+V** paste embed the file directly into your next message — the model sees the pixels (or the PDF/audio) itself. Type your question, or press Enter to send the embed as-is.
- The model gets an **`embed-bin` tool** to load a file into its own context when it needs one (it no longer has to ask you to attach it).
- `image-analysis` is **demoted to a fallback**, never removed: the model is told to use it only when an embedded image appears blank or it wants a second opinion.
- If the server rejects the native input (HTTP 400), uhu prints a one-time notice, switches the session to the fallback path and **re-runs your turn** through `image-analysis` so nothing is lost.

What each backend accepts natively:

| Input | Native Ollama | OpenAI-compatible (`--api-openai`) |
|---|---|---|
| Images (png/jpeg/gif/bmp/webp) | yes | yes |
| PDF | no — text extracted locally (markitdown or `pypdf`) and sent as text | yes (`file` part — provider-dependent) |
| Audio (wav/mp3) | no — no fallback | yes (`input_audio` part — provider-dependent) |

Context is conserved by design: embedded binaries are **never evicted** automatically (eviction would invalidate the provider's prompt cache and cost more than it saves) — each one counts as a flat token estimate toward the 85%/95% context-pressure warnings, `/compact` keeps them verbatim, and `/save` strips them to small placeholders by default. Re-embed with the `embed-bin` tool after a restore if needed.

If the model turns out not to support the embedded binary, the server rejects the call with a 400. uhu catches that hard reject at every model-call site (`_send`, the feedback loop, the grace round): the rejected message is dropped, the session degrades to the `image-analysis` fallback, and the binaries are re-analyzed as text so your turn is not lost. If a poisoned message still slips through (e.g. from an older session), `/revert-bin` strips the binaries from history locally — no model call needed — so the session recovers.

Config (`.ollama_agent.json`, `vision_mode` section):

```json
"vision_mode": {
  "token_estimate": 1000,
  "strip_on_save": true,
  "max_side": 0
}
```

| Key | Default | Meaning |
|---|---|---|
| `token_estimate` | `1000` | Flat token estimate per embedded binary for the context-pressure check |
| `strip_on_save` | `true` | Replace embedded binaries with placeholders in saved sessions (base64 never hits disk) |
| `max_side` | `0` (off) | Downscale PNG/JPEG images to this max side (px) before embedding — needs Pillow; aspect preserved. Off by default because it is lossy: a 2-monitor screenshot (e.g. 3840×1080) shrunk to 1568 px becomes unreadable. Set per project to fit your screens (e.g. `2048`, or `3840` to keep a 2×1080p span 1:1) |

## Confirmation Options

When the agent wants to perform an action, you are prompted:
 [WRITE] app.py (42 lines) (y/N/auto/all/always/d):

| Option   | Effect                              | Scope                                |
| -------- | ----------------------------------- | ------------------------------------ |
| `y`      | Approve this one action             | One-time                             |
| `N`      | Deny this action                    | One-time                             |
| `auto`   | Auto-approve this file/command      | Current session                      |
| `all`    | Auto-approve everything             | Current session                      |
| `always` | Auto-approve in all future sessions | Persistent (`.uhu/coderconfig.json`) |
| `d`      | Show diff/details before deciding; if `llm_parser.explain` is enabled in `.ollama_agent.json`, sends the action to the Parser LLM for an independent safety explanation (what it does, side effects, SAFE/CAUTION/DANGEROUS verdict) instead of the raw diff — judged without any project context | One-time                             |

Persistent approvals are saved to `.uhu/coderconfig.json` in the project directory and loaded automatically on startup.

## Feedback Loop

When agent/tools/skills mode is active, the model's response may contain actions (WRITE, EDIT, RUN, TOOL, etc.). After executing them, the model is called again to process the results — this is the **feedback loop**. Up to 3 rounds are executed automatically.

The loop is intentionally limited to 3 rounds to keep the coding flow under control and the user attached to the process of creation. After 3 rounds, uhu asks for at least minimal user feedback before continuing — preventing the model from spiraling off on its own. You can also interrupt any round with **Ctrl+C**.

How it works:

1. **Round 1**: The model responds. Actions are parsed and executed. Observations are collected.
2. **After execution**, the loop checks what happened:
- **Actions produced observations** → model is called again to process results (`⟳ Round X/Y — model continuing...`)
- **Read-only actions only** (FILE: blocks) → model is called again, but tracked as a read-only round (`⟳ Round X/Y (reading)`). After 3 consecutive read-only rounds, the loop stops.
- **No actions at all** → the model may be stuck describing intent. A nudge is injected and the model is called again (`⟳ Round X/Y — nudging model...`)
3. **Loop detection**: If the same action signature repeats across rounds (e.g. same EDIT on same file), it's blocked and a loop warning is injected.
4. **Last round (3/3)**: Nudging is skipped — there's no point calling the model again since the loop ends. Instead, `_nudge_if_stuck` is still evaluated to determine the exit message: if the model is stuck, it falls through to `⚠ Max feedback rounds reached`; if genuinely done, it prints `✓ Done — no more actions`. Remaining actions are still processed, but the model isn't called back.
5. **Termination**: The loop ends when:
- The model produces no actions and no nudge is needed (`✓ Done`)
- Max rounds exhausted (3 by default)
- 3 consecutive read-only rounds
- User interrupts (Ctrl+C)
- An error occurs

Status indicators show what's happening:

| Indicator                                                   | Meaning                                        |
| ----------------------------------------------------------- | ---------------------------------------------- |
| `⟳ Round 2/3 — model continuing...`                         | Model produced actions, continuing             |
| `⟳ Round 2/3 (reading) — model is gathering information...` | Read-only round (FILE: blocks only)            |
| `⟳ Round 2/3 — nudging model...`                            | Model described intent but produced no actions |
| `✓ Done — no more actions`                                  | Model finished naturally                       |
| `⊘ Cancelled`                                               | User cancelled a RUN command                   |
| `⚠  Stopped after 3 read-only rounds`                       | Model kept reading without acting              |
| `⚠  Max feedback rounds (3) reached`                        | Loop limit hit — send a message to continue    |

On the last feedback round (e.g. Round 3/3), nudging is skipped — the loop is about to end, so a system nudge would be wasted. This is the point where **user input is needed** to unblock the model. Send a message to continue or redirect the conversation.

The `/sober` command re-injects the system prompt to refocus a drifting model. It's also called automatically after `/compact` to reinforce instructions.

For the same problem one level down, the `/nudge` command injects a `[SYSTEM WARNING]` telling the model to stop narrating and respond only with action blocks advancing the last request — and immediately re-calls it. Use it when the model keeps talking about what it *would* do instead of doing it.

## Context Conservation

| Limit                          | Value   | Purpose                                   |
| ------------------------------ | ------- | ----------------------------------------- |
| `MAX_OBSERVATION_CHARS`        | 4,000   | WRITE/EDIT/RUN status messages            |
| `MAX_READ_OBSERVATION_CHARS`   | 70,000  | FILE: reads (agent needs full source)     |
| `MAX_TOOL_OBSERVATION_CHARS`   | 8,000   | Tool intermediate output                  |
| `MAX_TOTAL_OBSERVATION_CHARS`  | 120,000 | Combined limit per action round           |
| `MAX_BATCH_WRITES`             | 3       | Max file changes per round before pausing |
| `MAX_FEEDBACK_ROUNDS`          | 3       | Max feedback loop iterations per message  |
| `MAX_IDENTICAL_ACTION_REPEATS` | 3       | Skip execution after this many repeats    |
| `LOOP_NUDGE_THRESHOLD`         | 2       | Warn after this many identical actions    |

## Permanent Memory

Permanent memory is a lightweight mechanism for storing instructions and ideas that guide the model across sessions. Think of it as a scratchpad for concepts in progress — an instruction stored here is meant to be tried out, and if it proves useful over time, it graduates into either a permanent product feature or a custom skill. Memory entries are not meant to accumulate forever; they are working notes that evolve or get replaced.

The agent supports two persistent memory files that are loaded into the system prompt every session:

| File              | Location                     | Scope                     |
| ----------------- | ---------------------------- | ------------------------- |
| `PROJ-MEMORY.md`  | Working directory            | Project-specific          |
| `AGENT-MEMORY.md` | Next to `.ollama_agent.json` | Agent-wide (all projects) |
| `AGENTS.md`       | Working directory            | Project-specific (read-only) |

Entries are auto-classified into five sections (priority order):

1. **Instructions** — Behavioral directives (highest priority)
2. **Preferences** — Style and format choices
3. **Conventions** — Project standards, naming, patterns
4. **Facts** — Important truths to remember
5. **Notes** — Miscellaneous

`AGENTS.md` is the cross-tool agent instructions convention (shared with other coding agents). uhu loads it like `PROJ-MEMORY.md` — project-scope, injected verbatim (its own headings carry the structure), same priority as Project Memory. It is read-only: `/memorize` and `/compact memory` never modify it.

Project memory overrides agent memory on conflicts. Size warnings appear at 40 lines; capacity limit at 50 (configurable in `.ollama_agent.json`):

```json
{
  "memory": {
 "max_lines": 50,
 "warn_threshold": 40
  }
}
```

Use `/compact memory` to deduplicate and condense a memory file using the LLM.

## Tools

Available when running with tools enabled (default):

| Tool              | Auto-approve | Description                                                                                                            |
| ----------------- |:------------:| ---------------------------------------------------------------------------------------------------------------------- |
| `read_file`       | Yes          | Read file contents (cross-platform cat)                                                                                |
| `search_in_files` | Yes          | Regex search across files (cross-platform grep)                                                                        |
| `list_files`      | Yes          | List directory contents (cross-platform ls)                                                                            |
| `find_file`       | Yes          | Find files by glob pattern                                                                                             |
| `peek_file`       | Yes          | Show head+tail of a file                                                                                               |
| `file_link`       | Yes          | Generate file:// URL for a file                                                                                        |
| `env_info`        | Yes          | System, Python, and package info; geolocation with `geo:true`                                                          |
| `mkdir`           | Yes          | Create directories (cross-platform)                                                                                    |
| `py_compile`      | Yes          | Check Python syntax, imports, run expressions                                                                          |
| `write_file`      | No           | Create/overwrite/append files                                                                                          |
| `replace_in_file` | No           | Surgical search/replace edits in files (optional `"all": true` per replacement to replace every occurrence)            |
| `copy_file`       | No           | Copy files or directories                                                                                              |
| `move_file`       | No           | Move/rename files or directories                                                                                       |
| `run_command`     | No           | Execute shell commands with structured output (timeout kills the whole process tree — grandchildren holding pipes can't hang the call) |
| `git`             | Yes          | Read-only git operations (status, diff, log)                                                                           |
| `web_search`      | No           | Search the web via DuckDuckGo (requires `ddgs` package for reliable results)                                            |
| `google_search`   | Yes          | Search the web via Google Custom Search API (⚠️ deprecated for new projects; requires API key + CX in config, `enabled: false` by default) |
| `web_fetch`       | No           | Fetch and extract web page content                                                                                     |
| `http_request`    | No           | Make HTTP requests (GET, POST, etc.)                                                                                   |
| `image_analysis`  | No           | Analyze images via vision model (optional `model` param overrides config; native Ollama or OpenAI-compatible multimodal API via `tools.image_analysis.api_type` — the OpenAI path requires the `openai` extra; `max_tokens` caps output on the OpenAI path — thinking models may need a higher value) |
| `google_calendar` | No           | Manage Google Calendar events                                                                                          |
| `weather`         | Yes          | Weather forecast via wttr.in (no API key)                                                                             |
| `token_count`     | Yes          | Estimate token count for text or a file (chars/4, words×1.3, tiktoken)                                               |
| `calculator`      | Yes          | Safely evaluate mathematical expressions (arithmetic, trig, log, constants)                                          |
| `sleep`           | Yes          | Wait up to 600s; with optional `job_id`/`process_id` watchers, exits on the earliest event (timeout, job finished, process gone) |
| `llm_query`       | No           | Send prompts to a secondary LLM                                                                                        |
| `browser`         | No           | Playwright browser automation with stealth support (navigate, extract, screenshot, PDF, click, fill, scroll, evaluate) |
| `ui_automation`   | Partial      | Automate native desktop apps: list windows, focus, send keystrokes, click, capture screen/window/region to PNG (Windows/macOS/Linux) |
| `android_build`   | No           | Android build environment detection and Gradle execution (timeout kills the whole process tree)                        |
| `model_test`      | No           | Test model compatibility with the uhu harness                                                                          |
| `job_submit`      | No           | Submit long-running background jobs (video processing, model analysis, custom commands)                              |
| `job_list`        | Yes          | List background jobs with status and progress                                                                          |
| `job_result`      | Yes          | Get output of a completed background job                                                                               |
| `job_cancel`      | No           | Cancel a running background job                                                                                        |
| `job_log`         | Yes          | Get last N log lines from a background job                                                                             |

### Waiting for jobs (sleep watch mode)

After `job_submit`, the model can wait event-driven instead of guessing a fixed duration — `sleep` exits on the earliest of timeout, the watched job reaching a terminal state, or the watched PID exiting. This saves a feedback round vs. fixed sleep + `job_list`:

```
job_submit  → returns job_id immediately
sleep       → {"seconds": 120, "job_id": "custom-001"}
            → {"event": "job_finished", "job_status": "completed", "waited": 87}
            → (or {"event": "timeout", ...} if the estimate was too short)
job_result  → fetch the job output
```

Watchers are optional: plain `{"seconds": N}` waits a fixed time (v1 behavior). Unknown job IDs and already-dead PIDs fail fast without sleeping. Design details: [dev-docs/SLEEP-WATCH-DESIGN.md](dev-docs/SLEEP-WATCH-DESIGN.md).

### Token Counting

The `token_count` tool estimates how many tokens a text or file will consume — useful for checking if content fits within a model's context window.

It provides three estimation methods:

| Method | How it works | Accuracy | Dependency |
|--------|-------------|----------|------------|
| `chars/4` | Characters ÷ 4 | Rough (~80%) | None |
| `words×1.3` | Word count × 1.3 | Rough (~85%) | None |
| `tiktoken` | OpenAI's BPE tokenizer | Exact | `pip install tiktoken` |

**tiktoken** is OpenAI's open-source tokenizer. It converts text into the actual tokens that LLMs process — the same algorithm used by GPT-4, GPT-3.5, and other models. Different models use different encodings:

- `cl100k_base` — GPT-4, GPT-3.5-turbo (default)
- `p50k_base` — Codex models
- `r50k_base` — GPT-3 (davinci)
- `o200k_base` — GPT-4o, GPT-4o-mini

The `chars/4` and `words×1.3` estimates work without any dependencies. For exact counts, install tiktoken: `pip install tiktoken`.

### Calculator

The `calculator` tool safely evaluates mathematical expressions using Python's AST parser (no `eval()`). Use it whenever you need precise computation — don't rely on mental math for anything beyond trivial arithmetic.

**Supported operations:**

| Category | Examples |
|----------|----------|
| Arithmetic | `+`, `-`, `*`, `/`, `//`, `%`, `**` |
| Trig | `sin`, `cos`, `tan`, `asin`, `acos`, `atan`, `atan2` |
| Hyperbolic | `sinh`, `cosh`, `tanh` |
| Log/Exp | `log`, `log2`, `log10`, `ln`, `exp`, `pow` |
| Rounding | `ceil`, `floor`, `round`, `abs` |
| Other | `sqrt`, `cbrt`, `factorial`, `gcd`, `hypot`, `dist`, `min`, `max`, `degrees`, `radians` |
| Constants | `pi`, `e`, `tau`, `inf`, `nan` |

**Parameters:**
- `expression` (required) — The math expression to evaluate
- `precision` (optional) — Round result to N decimal places

**Example invocations:**

Enable MCP server tools with `--mcp`. MCP servers are configured in `.ollama_agent.json` under `mcpServers`:

```json
{
  "mcpServers": {
    "mcp-imagineer": {
      "url": "http://localhost:18080/sse",
      "timeout": 120
    },
    "huggingface": {
      "url": "https://huggingface.co/mcp",
      "timeout": 120
    },
    "canva": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://mcp.canva.com/mcp"],
      "timeout": 120
    },
    "my-local-server": {
      "command": "my-mcp-server",
      "args": ["--port", "3000"],
      "env": { "API_KEY": "..." }
    }
  }
}
```

Three transport types are supported:
- **SSE** — URL ending with `/sse`: HTTP Server-Sent Events connection (e.g. `http://localhost:18080/sse`)
- **Streamable HTTP** — URL not ending with `/sse`: Direct JSON-RPC POST (e.g. `https://huggingface.co/mcp`)
- **stdio** — `command` field: Subprocess communication

Config options per server:
| Field | Required | Description |
|-------|----------|-------------|
| `url` or `command` | Yes | Server URL or executable |
| `timeout` | No | Request timeout in seconds (default: 120) |
| `auto_approve` | No | Auto-approve tool calls without confirmation (default: false) |
| `headers` | No | Custom HTTP headers (e.g. `{"Authorization": "Bearer ..."}`) |
| `args` | No | Arguments for stdio command |
| `env` | No | Environment variables for stdio command |

When `--mcp` is enabled, uhu connects to all configured servers in parallel at startup, discovers available tools, and registers them with prefixed names (e.g. `mcp_imagineer_generate_image`). The model can then invoke MCP tools using the standard `**TOOL:**` block format. Binary content (images) from MCP responses is automatically saved to the working directory.

To connect only specific servers, pass their names (comma-separated) — useful to skip slow or irrelevant servers when `mcpServers` holds many. Unknown names warn and are skipped, never a hard error:

```bash
uhu --mcp
uhu --mcp "Generate an image of a cat"
uhu --mcp --skills "Search HuggingFace for sentiment analysis models"
uhu --mcp github,playwright          # only these two servers
uhu --mcp=github                    # single-server form
```

### HuggingFace MCP example

The HuggingFace MCP server provides tools for model, dataset, space, and paper search — useful for discovering models to pull into Ollama without leaving the terminal:

```bash
# Find the best coding model that fits 16GB memory
uhu --mcp
You: Find the best Qwen3 model for coding that fits 16GB unified memory
AI: [calls mcp_huggingface_model_search] → returns ranked list with sizes
You: Pull the top result
AI: [runs ollama pull qwen3:8b-q4_K_M]
```

Available HuggingFace tools: `model_search`, `dataset_search`, `space_search`, `paper_search`, `doc_search`, and image generation (anonymous tier).

### Canva MCP example

The Canva MCP server provides design creation and editing tools via OAuth (browser login on first connect):

```json
{
  "canva": {
    "command": "npx",
    "args": ["-y", "mcp-remote", "https://mcp.canva.com/mcp"],
    "timeout": 120
  }
}
```

Requires Node.js (`npx`) installed. On first connect, a browser window opens for OAuth login. After authentication, Canva tools like `create_design`, `get_asset`, and `search_brand` become available.

## Architecture

The codebase is organized into focused modules with clear separation of concerns:

```
ollama_agent/
  cli.py              Entry point and CLI argument parsing
  session.py           ChatSession — interactive loop, feedback loop, slash commands
  llm_client.py        LLM communication (streaming, non-streaming, timeout, Ctrl+C)
  system_prompt.py     System prompt assembly (deduplicated for init + restore)
  actions.py           Action orchestration (process_actions, execute_tool, execute_skill)
  safety.py            Command safety gate, get_base_command, resolve_tool_name
  command_runner.py    Subprocess execution with streaming, timeout, encoding fallback
  approval.py          Confirmation flow, auto-approval state, config persistence
  file_executor.py     WRITE/EDIT/READ operations, FileCache, RollbackManager
  observation.py        Observation truncation to prevent context bloat
  display.py           Colored output helpers (agent_print, tool_print, show_diff)
  parser.py            Block extraction from LLM output (WRITE/EDIT/FILE/RUN/TOOL/SKILL)
  constants.py         Shared constants, prompts, safety sets, limits
  memory.py            Permanent memory (PROJ-MEMORY.md, AGENT-MEMORY.md)
  persistence.py       Session save/restore
  jobs.py              Background job system (JobManager, JobStore, thread workers)
  commands.py          Slash command handlers (CommandMixin)
  edit_utils.py        Edit summary and diff generation
  matching.py          Fuzzy/exact line matching for EDIT operations
  input_utils.py       Multiline input, paste detection, stdout reconfiguration
  spinner.py           Terminal spinner for model calls
  process.py           Process tree killing (cross-platform)
  utils.py             Misc utilities
  skills/              Skill registry + 17 built-in skills
  tools/               Tool registry + 40 built-in tools, MCP client
```

### Companion directory: `llama-huggingface/`

Experimental scripts and analysis for large models, kept out of the core package: GEMMA4-31B quantization studies ([analysis](llama-huggingface/GEMMA4-31b-ANALYSIS.md), [RunPod setup](llama-huggingface/GEMMA4-31B-RUNPOD_SETUP.md), GGUF inspection via `inspect_gguf.py`), HuggingFace→RunPod experiments ([notes](llama-huggingface/HUGGINGFACE-RUNPOD-EXPERIMENT.md)), Z-Image Turbo tests, and llama.cpp integration scripts (`test_lcpp_gemma4_31b.py`). See [llama-huggingface/README.md](llama-huggingface/README.md).

### Test Coverage

Tests are in `tests/` and run with `python -m pytest tests/ -v` (console-dependent tests skip cleanly under capture; run them with `-s` to execute):

| File | Tests | Coverage |
|---|---|---|
| `test_actions.py` | 100 | Command safety, file ops, shell execution, tool/skill dispatch, approval flow, config, caching, rollback, orchestration |
| `test_session.py` | 69 | Session init, system prompt, logging, slash commands, feedback loop, run_once, persistence, context pressure, job notifications |
| `test_parser.py` | 28 | Block extraction, parameter parsing, edit content parsing |

## Project Configuration

### CODERGUIDE.md

Place a `CODERGUIDE.md` file in your project directory for your own reference. It is **not** automatically loaded into the agent's context — use `AGENTS.md` (auto-loaded, read-only) or `PROJ-MEMORY.md` (via `/memorize project`) for instructions the agent must follow.

### .uhu/coderconfig.json

Stores persistent auto-approval settings:
    {
      "always_writes": ["src/app.py"],
      "always_runs": ["python test.py"]
    }

### .skills/

Custom skill definitions - SKILL.md directories, Python (.py) or JSON (.json) files.

Additional skill directories can be added via `extra_skills_dirs` in `.ollama_agent.json` (e.g. `~/.uhu/.ollama_agent.json`):

    {
      "extra_skills_dirs": [
        "/Users/andreis/Projects/skills-repo",
        "~/my-skills"
      ]
    }

Precedence on name collision: workdir `.skills/` > `~/.uhu/skills/` > `extra_skills_dirs`. Paths support `~` expansion; loaded in list order when skills mode is enabled (`--skills`).

## Feedback

We welcome feedback, bug reports, and suggestions:

- **Telegram:** [@MartiAi_Feedback_bot](https://t.me/MartiAi_Feedback_bot)
- **GitHub Issues:** [uhu/issues](https://github.com/andreisminsk/uhu/issues)

## License

uhu is free under standard PolyForm licenses for:

- individuals and non-commercial use — **PolyForm Noncommercial 1.0.0** ([text](https://polyformproject.org/licenses/noncommercial/1.0.0));
- small businesses — any use, including internal commercial use — with fewer than 100 workers (employees + independent contractors) and less than $1,000,000 prior-year revenue (2019, CPI-adjusted) — **PolyForm Small Business 1.0.0** ([text](https://polyformproject.org/licenses/small-business/1.0.0)).

If you qualify under more than one license, you may pick whichever you prefer. See [LICENSE](LICENSE) for full terms.

This project is AI-assisted — code was produced with the help of large language models under paid accounts. The license applies to the curated work as a whole, including human direction, review, and creative choices.

**Disclaimer:** This project is provided "as is", without warranty of any kind, express or implied, including but not limited to warranties of merchantability, fitness for a particular purpose, and noninfringement. In no event shall the authors be liable for any claim, damages, or other liability arising from the use of this software.

## Appendix A — Fixing SSL errors on macOS (python.org Python)

**Symptom:** tools that make HTTPS calls from Python (e.g. `web_search`, `web_fetch`) fail with:

```
[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate in certificate chain
```

while `curl` works fine.

**Cause:** Python installed from [python.org](https://www.python.org/downloads/) uses its own OpenSSL and does **not** read the macOS system keychain. Its certificate directory is empty until "Install Certificates.command" is run — so any HTTPS request fails verification.

**Diagnosis:**

```bash
# 1. Check which Python is in use
python3 -c "import ssl, sys; print(sys.executable); print(ssl.OPENSSL_VERSION)"

# 2. Check the framework cert directory — it is empty on a fresh install
ls -la /Library/Frameworks/Python.framework/Versions/3.13/etc/openssl/

# 3. Confirm curl works but Python's default context fails
curl -sI https://duckduckgo.com -o /dev/null -w "%{http_code}\n"
python3 -c "import urllib.request; urllib.request.urlopen('https://duckduckgo.com', timeout=10)"
```

**Fix (recommended):** run the certificate installer that ships with the framework:

```bash
bash "/Applications/Python 3.13/Install Certificates.command"
```

This pip-installs/upgrades `certifi` and symlinks its CA bundle into the framework's OpenSSL directory.

**Fix (manual fallback):** if the command file is missing, copy the certifi bundle directly:

```bash
DEST="/Library/Frameworks/Python.framework/Versions/3.13/etc/openssl"
cp "$(python3 -c 'import certifi; print(certifi.where())')" "$DEST/cert.pem"
```

**Verify:**

```bash
python3 -c "import urllib.request; urllib.request.urlopen('https://duckduckgo.com', timeout=10); print('SSL OK')"
```

> Note: if you are behind a corporate proxy with HTTPS inspection, the "self-signed certificate" may be the proxy's root CA — in that case add it to the system keychain and re-run the installer, or import it into certifi's bundle.
