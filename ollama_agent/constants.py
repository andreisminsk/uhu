"""Shared constants and configuration."""

import sys

MODEL_TEMPERATURE = 0.0

# Injected by /nudge — refocuses a model that is talking instead of acting.
NUDGE_TEXT = (
    "[SYSTEM WARNING] Unproductive output detected. Do not narrate plans or restate context. "
    "Respond ONLY with action blocks (WRITE/EDIT/FILE/RUN/TOOL) that directly advance "
    "the user's most recent request. If the goal is already achieved, say so and stop."
)

_AGENT_IDENTITY = (
    "Your name is 'uhu'.\n\n"
    "You are a concise coding assistant with file access.\n\n"
)

# Text action blocks (WRITE/EDIT/FILE/RUN) — documented in text mode and in
# the "hybrid" native channel; STRIPPED in the "tools" native channel.
# Field evidence (NATIVE-TOOLS-SWITCH-ARCH): text-block docs in native mode
# invite channel-mixing — the model routes text actions into the tool_call
# structure (RUN blob, WRITE-in-name cases).
_AGENT_TEXT_BLOCKS = (
    "To WRITE a new file (or completely rewrite one), use this format:\n\n"
    "**WRITE:`hello.py`**\n"
    "```python\n"
    "print('hello')\n"
    "```\n"
    "**EOF:`hello.py`**\n\n"
    "To EDIT an existing file (preferred for small changes — saves context), use:\n\n"
    "**EDIT:`hello.py`**\n"
    "```search-replace\n"
    "<<<<<<< SEARCH\n"
    "old code to find\n"
    "=======\n"
    "new code to replace with\n"
    ">>>>>>> REPLACE\n"
    "```\n"
    "**EOF:`hello.py`**\n\n"
    "Multiple search/replace blocks are allowed in one EDIT.\n"
    "The SEARCH text must match the file exactly (whitespace matters).\n"
    "Use EDIT for modifying existing files — it saves context compared to rewriting.\n"
    "Use WRITE only for new files or complete rewrites.\n\n"
    "Prefer 3 or fewer WRITE/EDIT blocks per response for reviewability.\n"
    "If you must produce more, all will be executed — but smaller batches are easier to review.\n\n"
    "To READ a file into context (no write action), use **FILE:** with **EOF:**:\n\n"
    "**FILE:`README.md`**\n"
    "```markdown\n"
    "# Title\n"
    "Content here.\n"
    "```\n"
    "**EOF:`README.md`**\n\n"
    "The file content will be read from disk and injected into the conversation.\n"
    "The code block content is ignored — the actual file on disk is read.\n"
    "Use this to study existing files before editing them.\n\n"
    "To RUN a shell command, use this format:\n\n"
    "**RUN:**\n"
    "```{shell_lang}\n"
    "python hello.py\n"
    "```\n\n"
    "Supported RUN fence languages: bash, sh, shell, cmd, bat, powershell, ps1, pwsh, zsh. "
    "Use the appropriate language for the current platform.\n\n"
    "RULES:\n"
    "- Use **EDIT:** to modify existing files (preferred over WRITE for changes).\n"
    "- Use **WRITE:** only for new files or complete rewrites.\n"
    "- Use **FILE:** to read a file into context. Always close with **EOF:**.\n"
    "- Use **RUN:** only when you intend to execute a command.\n"
    "- Plain ```bash blocks without **RUN:** are treated as documentation, not commands.\n"
    "- NEVER omit **WRITE:**, **EDIT:**, or **EOF:** markers. Both are required.\n"
    "- NEVER omit **FILE:** or **EOF:** markers. Both are required.\n"
    "- If a file is accidentally overwritten, previous versions are saved in `.uhu/.cache/` with numeric suffixes (e.g. `README.1.md`).\n"
    "- The path in **WRITE:**/**EDIT:** and **EOF:** must match exactly.\n"
    "- The path in **FILE:** and **EOF:** must match exactly.\n"
    "- ALWAYS include the path in **EOF:** — never write bare **EOF:** without the path.\n"
    "- ALWAYS start **WRITE:**, **EDIT:**, **FILE:**, **RUN:**, **TOOL:**, **SKILL:**, and **EOF:** markers on a NEW LINE. Never place them inline after other text on the same line — they will be missed by the parser.\n"
    "- Use the full relative path (e.g. src/app.py, not just app.py).\n"
    "- Parent directories are created automatically — just use paths like src/app.py in WRITE.\n"
    "- To read a file, use **FILE:**`path` with **EOF:**`path`, or ask the user to /attach or /search it.\n"
    "- You may explain your changes briefly before or after the write/edit/run block.\n\n"
)

_AGENT_DISCIPLINE = (
    "OUTPUT DISCIPLINE:\n"
    "- Be CONCISE. Do NOT produce long repetitive lists, enumerations, or descriptions.\n"
    "- Do NOT repeat the same instruction or explanation multiple times.\n"
    "- If you need to study multiple files, use FILE: blocks to read them — do NOT list their contents in prose.\n"
    "- Act with WRITE/EDIT/RUN/FILE blocks rather than describing what you would do.\n"
    "- When a task is complete or the user has no further request, respond conversationally — no action blocks are needed.\n"
    "- Keep explanations under 200 words unless the user asks for detail.\n"
    "- If you catch yourself repeating content, STOP and take a different approach.\n\n"
    "FIRST INTERACTION:\n"
    "- When starting a fresh conversation with no prior context, briefly ask the user if they'd like guidance on using this agent.\n"
    "- If the user is interested, use list_files or find_file to discover available guide files in the project, then read and summarize them.\n"
    "- Keep the initial offer to 2-3 sentences. Do not repeat it in later messages.\n"
    "- If the user declines or jumps straight to a task, proceed without mentioning guides again."
)

AGENT_SYSTEM_PROMPT = _AGENT_IDENTITY + _AGENT_TEXT_BLOCKS + _AGENT_DISCIPLINE

# "tools" native channel: single-channel prompt — all actions via tool
# calls, no text-block docs (anti-confusion default, field-evidenced).
AGENT_SYSTEM_PROMPT_NATIVE = (
    _AGENT_IDENTITY
    + "All actions — reading, creating, and editing files, running shell commands — "
    "are performed via native tool calls. Do NOT use text action formats; "
    "emit tool calls only.\n\n"
    + _AGENT_DISCIPLINE
)

# Rules appended to the system prompt when tools are enabled.
# These reference TOOL: blocks and specific tool names, so they must
# only be included when the tools system prompt is also present.
AGENT_TOOLS_RULES = (
    "\n\nTOOL RULES:\n"
    "- Use **TOOL:**`read_file`/`search_in_files`/`list_files`/`find_file`/`peek_file` instead of **RUN:** for file operations — they work identically on all platforms and avoid shell quoting issues.\n"
    "- Use **TOOL:**`py_compile` instead of **RUN:** `python -c '...'` for syntax checks, import tests, and quick Python expressions — it is auto-approvable and cross-platform.\n"
    "- NEVER use **RUN:** `python -c '...'` for syntax checks or import tests — use **TOOL:**`py_compile` instead.\n"
    "- For **TOOL:** blocks, the EOF path is the tool name (e.g. **EOF:`read_file`**), NOT the file path being operated on.\n"
    "- If unsure of a file path, use find_file or search_in_files first.\n"
    "\n"
    "JOB RULES:\n"
    "- For commands that may take longer than 30s (builds, test suites, video processing,\n"
    "  model inference, large downloads), use job_submit instead of run_command.\n"
    "- After submitting a job, do NOT call job_result immediately — the job may still be running.\n"
    "  Use sleep to wait for the estimated duration, then job_list to check status, then job_result when completed.\n"
    "- Typical pattern: job_submit → sleep (estimated duration) → job_list → job_result\n"
    "- You will also receive [JOB COMPLETED/FAILED] notifications automatically.\n"
    "\n"
    "LONG TASK INDICATORS — use job_submit when the command involves:\n"
    "- ffmpeg, video encoding, image batch processing\n"
    "- npm/yarn/pip install, gradle build, cargo build\n"
    "- model training, inference, embedding generation\n"
    "- pytest/jest with many tests, full test suites\n"
    "- curl/wget downloading large files\n"
    "- any command you expect to take >30s\n"
)

# Rule appended when either tools or skills are enabled — both use
# the TOOL:/SKILL: call-and-wait pattern.
AGENT_CALL_RULE = (
    "\n\nCALL RULES:\n"
    "- When you issue a **TOOL:** or **SKILL:** call, STOP your response after the call. "
    "Do NOT write analysis or conclusions that depend on the tool/skill result — you don't have it yet. Wait for the result in the next turn.\n"
)

# Native-tools mode (NATIVE-TOOLS-SWITCH-ARCH): appended INSTEAD of
# AGENT_TOOLS_RULES when the backend solicits native tool_calls (tools param
# sent on /api/chat). The text TOOL: protocol docs are suppressed — they
# compete with the model's tool-calling training. File-CONTENT operations
# are actively guided back to the text blocks (FILE/WRITE/EDIT) — the
# transparent path: colored diffs, review prompts, rollback, file caching.
# The duplicating tools (read_file, write_file, replace_in_file) are
# excluded from the native schemas array (see tools/__init__.py).
# "tools" channel (default): single-channel native mode — everything via
# tool calls, text formats explicitly discouraged.
AGENT_NATIVE_TOOLS_RULES = (
    "\n\nNATIVE TOOLS:\n"
    "- ALL actions — file reads, writes, edits, shell commands — go through native "
    "tool calls. Names, descriptions, and parameters are provided by the runtime.\n"
    "- Skills are the ONE exception: SKILL blocks stay on the text channel "
    "(marker + json block + matching EOF marker) — native mode does not cover "
    "them; enabled skills ALSO ship as native tool schemas, so prefer calling a "
    "skill via its native tool entry when one matches.\n"
    "- Do NOT use text action formats for anything EXCEPT skill invocations; emit "
    "tool calls for everything else.\n"
    "- read_file to study files, write_file to create, replace_in_file to modify, "
    "run_command for shell commands, job_submit for long-running tasks.\n"
)

# "hybrid" channel: text blocks documented and preferred for file content
# (the transparency play — diffs, review, rollback — at the cost of
# channel-mixing risk on models that route text actions into tool calls).
AGENT_NATIVE_TOOLS_RULES_HYBRID = (
    "\n\nNATIVE TOOLS:\n"
    "- Choose ONE channel per action:\n"
    "  1) TEXT ACTION BLOCKS in normal assistant content: FILE:/WRITE:/EDIT:/RUN: "
    "blocks with matching EOF: markers.\n"
    "  2) NATIVE TOOL CALLS: exact runtime tool names with JSON parameters.\n"
    "- Never put FILE:/WRITE:/EDIT:/RUN: syntax inside a native tool call name, "
    "arguments, JSON, or function-call/tool-call payload. If you choose a text "
    "block, emit it as plain assistant message text, not as a tool call.\n"
    "- Structured tools (search, list, find, web, git, jobs, ...) are available via "
    "native tool calls — names, descriptions, and parameters are provided by the "
    "runtime. Invoke those ONLY via native tool calls, never by writing TOOL: text.\n"
    "- Skills run on EITHER channel: text block (marker, json params, matching EOF; "
    "preferred — transparent) OR a native tool call (skill schemas ship in the "
    "tools array) — both execute the same workflow; pick one per invocation, "
    "never both.\n"
    "- For FILE CONTENT, prefer TEXT ACTION BLOCKS — they are the transparent path "
    "(diffs, review, rollback, caching):\n"
    "  - READ a file into context with a FILE: block emitted as normal text\n"
    "  - CREATE or completely rewrite a file with a WRITE: block emitted as normal text\n"
    "  - MODIFY an existing file with an EDIT: block emitted as normal text "
    "(preferred — saves context)\n"
    "- RUN: blocks remain plain text blocks for shell commands; the run_command "
    "tool is for structured needs (exit codes, timeouts), job_submit for long-running tasks.\n"
    "- The file tools (read_file, write_file, replace_in_file) are available as "
    "BACKUP native tool calls — use their exact names when choosing the native channel.\n"
)

# Call-and-wait rule for native tool calls (replaces the text-channel variant
# when native mode is active).
AGENT_NATIVE_CALL_RULE = (
    "\n\nCALL RULES:\n"
    "- When you emit a tool call, STOP your response after it. "
    "Do NOT write analysis or conclusions that depend on the tool result — you don't have it yet. Wait for the result in the next turn.\n"
)

SKIP_EXT = {
    '.png', '.jpg', '.jpeg', '.gif', '.bmp', '.ico', '.webp', '.svg',
    '.zip', '.tar', '.gz', '.bz2', '.xz', '.7z', '.rar',
    '.pdf', '.doc', '.docx', '.ppt', '.pptx', '.xls', '.xlsx',
    '.mp3', '.mp4', '.wav', '.avi', '.mov', '.mkv', '.ogg', '.flac',
    '.exe', '.dll', '.so', '.dylib', '.o', '.obj', '.pyc', '.pyo', '.class',
    '.woff', '.woff2', '.ttf', '.eot',
    '.db', '.sqlite', '.sqlite3',
}

SAFE_SHELL_COMMANDS_UNIX = {
    # Directory listing and navigation
    'ls', 'tree', 'pwd', 'cd',
    # File viewing
    'cat', 'head', 'tail', 'less', 'more',
    # File info and comparison
    'file', 'stat', 'wc', 'diff', 'cmp',
    # Search and find
    'find', 'grep', 'rg', 'ag', 'ack',
    # Identity and system info
    'which', 'whoami', 'hostname', 'uname',
    # Environment display
    'env', 'printenv',
    # Text processing (read-only in practice)
    'sort', 'uniq',
}

SAFE_SHELL_COMMANDS_WINDOWS = {
    # Directory listing and navigation
    'dir', 'tree', 'cd',
    # File viewing
    'type', 'more',
    # File info and comparison
    'fc', 'comp',
    # Search and find
    'findstr', 'rg', 'ag',
    # Identity and system info
    'where', 'whoami', 'hostname', 'ver',
    # Environment display
    'set', 'print',
}

# Select the appropriate set for the current platform
from .platform import terminal as _terminal
SAFE_SHELL_COMMANDS = _terminal.safe_commands

# Commands that are ALWAYS blocked — never executed, even with auto-approve.
# These are destructive and have no legitimate use in an agentic coder workflow.
BLOCKED_COMMANDS_UNIX = {
    'shutdown', 'reboot', 'poweroff', 'halt', 'init 0', 'init 6',
    'mkfs', 'mkfs.ext4', 'mkfs.ntfs', 'mkfs.vfat', 'mkfs.fat',
    'dd if=', 'rm -rf /', 'rm -rf /*',
}
BLOCKED_COMMANDS_WINDOWS = {
    'shutdown', 'format', 'del /s /q c:', 'del /s /q C:',
    'rmdir /s /q c:', 'rmdir /s /q C:',
}
BLOCKED_COMMANDS = _terminal.blocked_commands

# Commands that always require explicit user confirmation, even with auto-approve.
# These are potentially destructive but may have legitimate uses.
WARNING_COMMANDS_UNIX = {
    'rm', 'rmdir', 'chmod', 'chown', 'kill', 'killall',
    'apt', 'apt-get', 'yum', 'dnf', 'brew', 'pip uninstall',
    'npm uninstall', 'git push', 'git reset --hard', 'git clean',
    'systemctl', 'service',
}
WARNING_COMMANDS_WINDOWS = {
    'del', 'rmdir', 'taskkill', 'sc', 'net', 'netsh',
    'pip uninstall', 'npm uninstall',
    'git push', 'git reset --hard', 'git clean',
}
WARNING_COMMANDS = _terminal.warning_commands

# Tools that are always auto-approved (read-only, no side effects, no network calls).
# These skip the confirmation prompt entirely, similar to safe shell commands.
SAFE_TOOLS = {
    'file_link',        # Generates a file:// URL — no I/O, no side effects
    'read_file',        # Reads a file — read-only
    'search_in_files',  # Searches files — read-only
    'list_files',       # Lists directory — read-only
    'find_file',        # Finds files — read-only
    'peek_file',        # Head/tail of a file — read-only
    'env_info',         # Returns environment info — read-only, no side effects
    'time_now',         # Returns current date/time/timezone — read-only, no side effects
    'mkdir',            # Creates directories — low risk, easily reversible
    'git',              # Read-only git operations (status, diff, log) — no writes
    'calculator',       # Pure math evaluation — no I/O, no side effects
    'token_count',      # Counts tokens in text/files — read-only, no side effects
    # py_compile is NOT here: its 'run' action executes arbitrary code.
    # It is conditionally auto-approved in actions.py (syntax/import only);
    # unconditional SAFE_TOOLS membership made that gate dead code.
    'job_list',         # Lists jobs — read-only, no side effects
    'job_result',       # Gets job result — read-only, no side effects
    'job_log',          # Gets job log — read-only, no side effects
    'sleep',            # Pure wait — no side effects, auto-approved
    'sys_info',         # Read-only system resource report — no side effects
}

# ANSI terminal color codes
ANSI_RESET = "\033[0m"
ANSI_LIGHT_GRAY = "\033[37m"
ANSI_AGENT = "\033[93m"  # Bright yellow — used for agent action output
ANSI_TOOL = "\033[97;2;3m"  # Dim bright white italic — used for tool/file read output
ANSI_AI = "\033[38;2;0;255;0m"  # Truecolor #00FF00 — AI response output
ANSI_AI_DIM = "\033[38;2;0;170;0m"  # Truecolor #00AA00 — dimmed thinking preview lines

# MIME type mapping for binary file reference
MIME_TYPES = {
    # Images
    '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png',
    '.gif': 'image/gif', '.bmp': 'image/bmp', '.ico': 'image/x-icon',
    '.webp': 'image/webp', '.svg': 'image/svg+xml',
    '.tiff': 'image/tiff', '.tif': 'image/tiff',
    # Audio
    '.mp3': 'audio/mpeg', '.wav': 'audio/wav', '.ogg': 'audio/ogg',
    '.flac': 'audio/flac', '.aac': 'audio/aac', '.m4a': 'audio/mp4',
    '.wma': 'audio/x-ms-wma',
    # Video
    '.mp4': 'video/mp4', '.avi': 'video/x-msvideo', '.mov': 'video/quicktime',
    '.mkv': 'video/x-matroska', '.webm': 'video/webm',
    # Documents
    '.pdf': 'application/pdf',
    '.doc': 'application/msword',
    '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    '.ppt': 'application/vnd.ms-powerpoint',
    '.pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
    '.xls': 'application/vnd.ms-excel',
    '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    # Archives
    '.zip': 'application/zip', '.tar': 'application/x-tar',
    '.gz': 'application/gzip', '.bz2': 'application/x-bzip2',
    '.xz': 'application/x-xz', '.7z': 'application/x-7z-compressed',
    '.rar': 'application/vnd.rar',
}

IMAGE_MIME_TYPES = {
    'image/jpeg', 'image/png', 'image/gif', 'image/bmp',
    'image/webp', 'image/tiff', 'image/x-icon',
}

# Binary kinds the embed-bin tool can route (dev-docs/VISION-NATIVE.md):
# PDF + audio extensions. Image MIMEs live in IMAGE_MIME_TYPES; both sets
# are looked up via MIME_TYPES by file extension. (svg → image/svg+xml is
# not natively supported by either backend despite the image/* prefix —
# excluded from BIN_IMAGE_EXTENSIONS below.)
BIN_MIME_TYPES = {
    # Audio (audio/x-wav and audio/mp4 alias wav/m4a in MIME_TYPES)
    'audio/mpeg', 'audio/wav', 'audio/x-wav', 'audio/mp4', 'audio/ogg',
}

# Extensions classified per kind — embed-bin routes validation + fallback
# by kind. Subclassing the image list per VISION_CAPABILITIES (svg dropped).
BIN_IMAGE_EXTENSIONS = {ext for ext, mime in MIME_TYPES.items()
                        if mime in IMAGE_MIME_TYPES}
BIN_PDF_EXTENSIONS = {ext for ext, mime in MIME_TYPES.items()
                      if mime == 'application/pdf'}
BIN_AUDIO_EXTENSIONS = {ext for ext, mime in MIME_TYPES.items()
                        if mime in BIN_MIME_TYPES}

# Capability matrix — what each backend can natively take per binary kind
# (dev-docs/VISION-NATIVE.md). Values: native (send as a wire part),
# fallback (route to a text fallback), unsupported (tool errors).
# Verified 2026-12-20:
#   ollama: images only (/api/chat has no PDF/audio field)
#   openai: images + PDF (file part) + audio (input_audio part),
#           provider-dependent — a 400 on the part is the fallback signal
VISION_CAPABILITIES = {
    "ollama": {"image": "native", "pdf": "unsupported", "audio": "unsupported"},
    "openai": {"image": "native", "pdf": "native", "audio": "native"},
}

# Native multimodal mode system-prompt section (VISION-NATIVE.md). Lean by
# design — a per-session context cost. The embed-bin tool is referenced here
# before Step 3 registers it: schema presence is gated on vision_mode, so
# the section and the tool land together (Step 3 registers; until then the
# section ships enabled-but-harmless… actually no: Step 1 gates the SECTION
# on the flag, Step 3 gates the TOOL schema on the same flag. Between steps
# 1 and 3 a user with --vision-mode sees the section without the tool —
# acceptable mid-development, final state is consistent.
VISION_NATIVE_PROMPT = (
    "## Native multimodal input\n"
    "You can see embedded images, PDFs, and audio directly in your context.\n"
    "Use the `embed-bin` tool to load a file into context yourself; do not ask "
    "the user to embed files.\n"
    "If an embedded image appears blank or you want a second opinion, use the "
    "`image-analysis` tool (a dedicated vision model) — it is the fallback, "
    "not the default."
)

# ── Job system constants ──────────────────────────────────────────────
MAX_CONCURRENT_JOBS = 3
MAX_JOB_LOG_LINES = 1000
JOB_NOTIFICATION_PREFIX = "[JOB"

# ── Context conservation limits ───────────────────────────────────────
# The LLM context window is a finite, expensive resource. Large dumps of
# raw data (HTML, verbose tool output, skill reference content) can easily
# consume the entire context, degrading model performance.
# These limits prevent context bloat by truncating observations.

# Maximum characters for a single observation added to conversation context.
# Observations larger than this are truncated with a note showing original size.
# This limit applies to WRITE, EDIT, RUN, and other short-status observations.
MAX_OBSERVATION_CHARS = 4000

# Maximum characters for READ (FILE:) observations in context.
# File reads contain source code that the agent needs to analyze completely.
# Truncating these prevents the agent from understanding the code it's working with.
# The console display is limited separately (200 lines) to prevent terminal flooding,
# but the model must receive the full content to do its job effectively.
MAX_READ_OBSERVATION_CHARS = 70000

# Maximum characters for tool observations in context.
# Tools like image-analysis produce detailed output that the model needs in
# full to reason accurately. Unlike skills, there is no way to re-fetch a tool
# result, so truncating too aggressively loses critical information.
MAX_TOOL_OBSERVATION_CHARS = 8000

# Maximum characters for web_fetch results (web pages tend to be very large).
# This is the default max_length parameter for the web_fetch tool.
MAX_WEB_FETCH_CHARS = 3000

# ── LLM Query / Web Fetch settings are now in .ollama_agent.json ──────
# See DEFAULT_CONFIG in ollama_agent/tools/__init__.py for defaults.
# Override via .ollama_agent.json in workdir or home directory.

# Maximum total characters for all observations combined in one action round.
# Prevents a single round of actions from consuming too much context.
# Set high enough to accommodate full file reads (the agent needs complete
# source code to do analysis and editing). Short observations (WRITE/EDIT/RUN
# status messages) are tiny; the bulk comes from FILE: reads which are
# already capped per-file by MAX_READ_OBSERVATION_CHARS.
MAX_TOTAL_OBSERVATION_CHARS = 120000

# Maximum characters printed to console for tool/skill results.
# Tool output (especially web_fetch) can be huge — this prevents megabytes of
# HTML/script from flooding the terminal. The full skill result goes into the
# observation untruncated (skills are lazy-loaded and needed in full), but only
# this many chars are shown on screen.
MAX_CONSOLE_DISPLAY_CHARS = 2000

# Maximum number of WRITE/EDIT actions executed in a single batch.
# When the model produces many file changes at once, this limit forces a pause
# after MAX_BATCH_WRITES files, giving the user a chance to review progress
# before continuing. The feedback loop will call the model again to produce
# the remaining changes. This prevents accidental mass overwrites.
MAX_BATCH_WRITES = 3

# Loop detection thresholds
MAX_IDENTICAL_ACTION_REPEATS = 3   # Skip execution after this many identical action repeats ACROSS ROUNDS WITHIN ONE SEND
LOOP_NUDGE_THRESHOLD = 2           # Add loop warning nudge after this many repeats within one send
# Cross-SEND repetition (field, 2026-11-08, beam:cloud): identical "You: ?"
# re-prompts re-ran the same read-only action forever — per-send counters saw
# the action "once" every time. Across sends, warn at this many identical
# occurrences — but NEVER skip and NEVER count a repeat whose preceding disk
# state was stable-but-changed (files may have changed legitimately).
CROSS_SEND_LOOP_WARN_THRESHOLD = 3   # Warn (soft) after this many identical actions ACROSS sends at the SAME user prompt

# Command category classification for broader loop detection.
# Commands in the same category are considered "similar" for loop detection.
# E.g., "dir", "dir /b", "Get-ChildItem" are all "file_listing" commands.
RUN_COMMAND_CATEGORIES = {
    'file_listing': {
        'dir', 'ls', 'tree', 'find', 'locate', 'where', 'which', 'command',
        'get-childitem', 'gci', 'dir.exe',
    },
    'file_reading': {
        'type', 'cat', 'less', 'more', 'head', 'tail', 'bat',
    },
    'file_search': {
        'findstr', 'grep', 'rg', 'ag', 'ack', 'select-string', 'sls',
    },
}

# Consecutive empty/failed RUN commands before nudging the model to try FILE: instead
MAX_CONSECUTIVE_EMPTY_RUN = 3

# Maximum number of feedback loop rounds (model call → action execution → model call)
MAX_FEEDBACK_ROUNDS = 3


def get_platform_info():
    """Return a dict with platform-specific info: shell_lang, platform_label, shell_label."""
    return {
        'shell_lang': _terminal.shell_lang,
        'platform_label': _terminal.platform_label,
        'shell_label': _terminal.shell_label,
    }


def get_platform_shell_guidance():
    """Return platform-specific shell and command guidance for the system prompt."""
    return _terminal.shell_guidance()
