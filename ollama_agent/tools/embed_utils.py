"""Shared helpers for embedding binaries into the model's context.

Used by both embed paths — the user-side `/embed-bin` (commands.do_embed_bin)
and the model-callable `embed-bin` tool (tools/embed_bin.py) — so the two
stay byte-identical in what they put on the wire.

Step 7 of dev-docs/VISION-NATIVE.md: optional downscaling before base64.
"""

import base64
import io
import os

from ..constants import MIME_TYPES, IMAGE_MIME_TYPES

MAX_EMBED_SIZE = 20 * 1024 * 1024  # 20 MB — same ceiling as /embed-bin


def _max_side(workdir=None):
    """Configured downscale ceiling (0 = off). Garbage-safe: any failure → off."""
    try:
        from ._config import get_vision_config
        side = get_vision_config(workdir).get("max_side")
        return int(side) if side else 0
    except Exception:
        return 0


def downscale_image(raw, mime, max_side):
    """Downscale an image's bytes to a max side of `max_side` px (aspect preserved).

    Returns (bytes, mime) — unchanged input when downscaling does not apply
    (off, non-PNG/JPEG, Pillow missing, or any Pillow error). PNG stays PNG,
    JPEG stays JPEG; other formats are returned as-is (never re-encoded into
    a different type — the wire MIME must match the bytes).
    """
    if not max_side or max_side <= 0:
        return raw, mime
    if mime not in ("image/png", "image/jpeg"):
        return raw, mime
    try:
        from PIL import Image
    except ImportError:
        return raw, mime  # Pillow not installed — embed at original size
    try:
        with Image.open(io.BytesIO(raw)) as im:
            w, h = im.size
            if max(w, h) <= max_side:
                return raw, mime  # already small enough — keep original bytes
            scale = max_side / float(max(w, h))
            new_size = (max(1, int(w * scale)), max(1, int(h * scale)))
            out = io.BytesIO()
            if mime == "image/png":
                im.convert("RGB").resize(new_size, Image.LANCZOS).save(
                    out, format="PNG", optimize=True)
            else:
                im.convert("RGB").resize(new_size, Image.LANCZOS).save(
                    out, format="JPEG", quality=85, optimize=True)
            return out.getvalue(), mime
    except Exception:
        return raw, mime  # corrupt/odd image — embed the original rather than fail


def read_for_embed(path, workdir=None):
    """Read a file for embedding: size check → optional downscale → base64.

    Returns (b64, size, mime, error). `size` is the byte count actually
    embedded (post-downscale), so the ack and the token estimate stay honest.
    `error` is a ready-to-print message, or None on success.
    """
    ext = os.path.splitext(path)[1].lower()
    mime = MIME_TYPES.get(ext)
    if not mime:
        return None, 0, None, (f"Unknown binary type: {ext} — supported: "
                               f"{', '.join(sorted(set(MIME_TYPES.keys())))}")
    if not os.path.isfile(path):
        return None, 0, mime, f"File not found: {path}"
    size = os.path.getsize(path)
    # Honor the caller's ceiling when it patches its own module constant
    # (tests monkeypatch embed_bin.MAX_EMBED_SIZE / commands' 20 MB).
    try:
        from . import embed_bin as _eb
        ceiling = _eb.MAX_EMBED_SIZE
    except Exception:
        ceiling = MAX_EMBED_SIZE
    if size > ceiling:
        return None, 0, mime, (f"File too large ({size / (1024*1024):.1f} MB) — maximum is "
                               f"{ceiling / (1024*1024):.0f} MB]")
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except Exception as e:
        return None, 0, mime, f"Error reading file: {e}"
    if mime in IMAGE_MIME_TYPES:
        raw, _ = downscale_image(raw, mime, _max_side(workdir))
    b64 = base64.b64encode(raw).decode("utf-8")
    return b64, len(raw), mime, None
