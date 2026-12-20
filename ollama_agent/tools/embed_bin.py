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
                return self._extract_pdf_text(full_path)  # text extraction = the fallback path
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
            if kind == "image":
                pending.append({"filename": filename, "mime": mime, "size": size,
                                "base64": b64, "path": full_path})
            else:
                # PDF/audio: session._drain_tool_embeds routes them into
                # msg["binaries"] (the OpenAI `file`/`input_audio` parts);
                # native Ollama strips `binaries` (no native field).
                pending.append({"filename": filename, "mime": mime, "size": size,
                                "base64": b64, "path": full_path, "kind": kind,
                                "format": "wav" if ext == ".wav" else
                                          ("mp3" if ext == ".mp3" else mime.split("/")[1].split(";")[0])})
            if size < 1024:
                size_str = f"{size} B"
            elif size < 1024 * 1024:
                size_str = f"{size / 1024:.1f} KB"
            else:
                size_str = f"{size / (1024 * 1024):.1f} MB"
            return (f"[embedded: {filename} ({mime}, {size_str}) — visible in your next message]")

        # status == "fallback" — text extraction (Step 6): markitdown if
        # installed, else pypdf, else a clear error naming both. The extracted
        # text IS the tool observation (no synthetic message — it's plain text).
        if kind == "pdf":
            return self._extract_pdf_text(full_path)
        return (f"[Error: {kind} is not natively supported by the {backend_kind} backend "
                f"and has no text fallback.]")

    @staticmethod
    def _extract_pdf_text(full_path):
        """Extract PDF text without a second model call.

        Try markitdown (handles more formats, heavier import), then pypdf.
        Neither is installed → a clear error naming the optional extras.
        """
        try:
            from markitdown import MarkItDown
            text = MarkItDown().convert(full_path).text_content
            if text and text.strip():
                return f"[pdf text-extracted: {os.path.basename(full_path)}]\n\n{text}"
        # markitdown installed but failed on this file / no module —
        # fall through to pypdf before giving up (field 2026-12-20: a
        # markitdown convert error must not mask the pypdf path).
        except ImportError:
            pass
        except Exception:
            pass  # extraction error or no module — try pypdf
        try:
            from pypdf import PdfReader
            reader = PdfReader(full_path)
            text = "\n".join((page.extract_text() or "") for page in reader.pages)
            if text and text.strip():
                return f"[pdf text-extracted: {os.path.basename(full_path)}]\n\n{text}"
            return ("[Error: PDF has no extractable text (likely scanned images) — "
                    "no vision path on this backend. Use an OpenAI-compatible backend "
                    "for native PDF input.]")
        except ImportError:
            return (f"[Error: PDF text extraction needs markitdown or pypdf — "
                    f"neither is installed (pip install pypdf).]")
        except Exception as e:
            return f"[Error: PDF text extraction failed (pypdf): {e}]"
