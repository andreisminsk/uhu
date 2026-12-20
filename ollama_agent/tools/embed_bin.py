"""embed-bin tool — the model's way to load a binary into its own context.

Design: dev-docs/VISION-NATIVE.md (Step 3). Registered only in native
multimodal mode (--vision-native / /vision-native on): schema presence is
the lever, like file tools in the hybrid channel.
"""

import base64
import os

from ..constants import (
    MIME_TYPES,
    IMAGE_MIME_TYPES,
    BIN_MIME_TYPES,
    BIN_IMAGE_EXTENSIONS,
    BIN_PDF_EXTENSIONS,
    BIN_AUDIO_EXTENSIONS,
    VISION_CAPABILITIES,
)

MAX_EMBED_SIZE = 20 * 1024 * 1024  # 20 MB — same ceiling as /embed-bin


class EmbedBinTool:
    """Model-callable embed: append the binary to session.pending_embeds.

    Returns a short text ack as the tool result — a tool result cannot carry
    an image (OpenAI 'tool' role is text-only; _wire_tool_results would drop
    it). The harness drains pending_embeds into a synthetic user message
    right after the tool results; the model sees the pixels on its next turn.
    """

    name = "embed-bin"
    do_not_truncate_observations = True
    wants_context = ("pending_embeds",)  # opt-in context kwarg (no change for other tools)
    parameters = {
        "path": {"type": "string", "description": "Image/PDF/audio file, relative to workdir or absolute", "required": True},
        "reason": {"type": "string", "description": "One line, shown to the user in the confirmation prompt", "required": False},
    }
    description = (
        "Load an image, PDF, or audio file from disk into your own multimodal "
        "context (you will see it in your next message). "
        "Params: {\"path\": \"<file_path>\", \"reason\": \"<optional one-line reason>\"}"
    )
    system_prompt = (
        "## embed-bin\n"
        "Loads an image, PDF, or audio file into YOUR OWN context — you see the "
        "content directly in your next message (this is the native multimodal path, "
        "no second model involved).\n"
        "Parameters (JSON object):\n"
        "- path (string, required): Image/PDF/audio file, relative to workdir or absolute\n"
        "- reason (string, optional): One line shown to the user in the confirmation prompt\n"
        "Returns an ack; the content appears in your NEXT message. Use it instead of "
        "asking the user to attach files. `image-analysis` remains the fallback for "
        "a second opinion or when embedding fails."
    )

    def _classify(self, mime):
        if mime in IMAGE_MIME_TYPES:
            return "image"
        if mime == "application/pdf":
            return "pdf"
        if mime in BIN_MIME_TYPES:
            return "audio"
        return None

    def execute(self, params, workdir=None, context=None):
        path = (params.get("path") or params.get("file") or "").strip()
        if not path:
            return "[Error: 'path' parameter is required for embed-bin]"

        full_path = os.path.join(workdir or ".", path) if not os.path.isabs(path) else path
        full_path = os.path.normpath(full_path)
        if not os.path.isfile(full_path):
            return f"[Error: File not found: {full_path}]"

        ext = os.path.splitext(full_path)[1].lower()
        mime = MIME_TYPES.get(ext)
        if not mime:
            return (f"[Error: Unknown binary type: {ext} — supported: "
                    f"{', '.join(sorted(set(MIME_TYPES.keys())))}]")

        kind = self._classify(mime)
        if kind is None:
            # Type the mode doesn't cover on ANY backend (video, archives, docx...)
            return (f"[Error: {mime} is not supported by native multimodal input "
                    f"(kinds: image, pdf, audio). Use /attach-bin for a text reference.]")

        # Backend kind comes from the embedding context when available
        # (session fills it); default to the matrix's generic openai row so a
        # context-less direct call still validates sanely.
        backend_kind = (context or {}).get("backend_kind", "openai")
        caps = VISION_CAPABILITIES.get(backend_kind, {})
        status = caps.get(kind, "unsupported")
        if status == "unsupported":
            if kind == "pdf":
                return (f"[Error: {kind.capitalize()} is not natively supported by the {backend_kind} "
                        f"backend. Fallback: extract text (docx2md-style) — available in a later step.]")
            if kind == "audio":
                return (f"[Error: Audio is not natively supported by the {backend_kind} "
                        f"backend — no native path and no fallback. Transcribe it yourself "
                        f"(e.g. RUN: a whisper CLI) or tell the user.]")
            return (f"[Error: {kind} is not natively supported by the {backend_kind} backend.]")

        # size ceiling — same as /embed-bin
        size = os.path.getsize(full_path)
        if size > MAX_EMBED_SIZE:
            return (f"[Error: File too large ({size / (1024*1024):.1f} MB) — maximum is "
                    f"{MAX_EMBED_SIZE / (1024*1024):.0f} MB]")

        try:
            with open(full_path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode("utf-8")
        except Exception as e:
            return f"[Error reading file: {e}]"

        filename = os.path.basename(full_path)
        if status == "native":
            pending = (context or {}).get("pending_embeds")
            if pending is None:
                return "[Error: embed-bin requires an embedding context (pending_embeds) — not available]"
            pending.append({"filename": filename, "mime": mime, "size": size,
                            "base64": b64, "path": full_path})
            if size < 1024:
                size_str = f"{size} B"
            elif size < 1024 * 1024:
                size_str = f"{size / 1024:.1f} KB"
            else:
                size_str = f"{size / (1024 * 1024):.1f} MB"
            return (f"[embedded: {filename} ({mime}, {size_str}) — visible in your next message]")

        # status == "fallback" — text-extraction path lands in Step 6
        return f"[Error: {kind} fallback (text extraction) is not implemented yet — available in Step 6]"
