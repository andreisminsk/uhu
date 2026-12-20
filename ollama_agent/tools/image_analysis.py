"""image-analysis tool — analyze images using a vision-capable Ollama model."""

import base64
import os

from ..constants import MIME_TYPES, IMAGE_MIME_TYPES
from ..utils import coerce_timeout


class ImageAnalysisTool:
    name = "image-analysis"
    do_not_truncate_observations = True
    parameters = {
        "path": {"type": "string", "description": "Path to the image file — any valid path works directly; /attach-bin is NOT required (it only adds the file to chat context)", "required": True},
        "prompt": {"type": "string", "description": "Question or instruction about the image (default: describe in detail)", "required": False},
        "model": {"type": "string", "description": "Override the configured model", "required": False},
        "timeout": {"type": "integer", "description": "Override the configured timeout in seconds (default 120)", "required": False},
        "max_tokens": {"type": "integer", "description": "Max output tokens (OpenAI-compatible path; default from config or 4096)", "required": False},
    }
    description = (
        "Analyze an image file using a vision-capable model. "
        "Params: {\"path\": \"<file_path>\", \"prompt\": \"<optional question>\", "
        "\"model\": \"<optional model override>\", \"timeout\": \"<optional timeout in seconds>\", "
        "\"max_tokens\": \"<optional max output tokens>\"}"
    )
    system_prompt = (
        "## image-analysis\n"
        "Analyzes an image file using a vision-capable model. The tool reads the file\n"
        "from disk itself — pass any valid image path directly; do NOT ask the user\n"
        "to /attach-bin the file first (that only adds a reference to chat context,\n"
        "it is not required for this tool).\n"
        "Parameters (JSON object):\n"
        "- path (string, required): Path to the image file (relative to workdir or absolute)\n"
        "- prompt (string, optional, default \"Describe this image in detail.\"): Question or instruction about the image\n"
        "- model (string, optional): Override the configured model (default from .ollama_agent.json)\n"
        "- timeout (integer, optional): Override the configured timeout in seconds (default: 120)\n"
        "- max_tokens (integer, optional): Max output tokens (OpenAI-compatible path; default from config or 4096)"
    )

    def _get_tool_config(self, workdir=None):
        """Load image_analysis config from .ollama_agent.json."""
        from ._config import load_config, DEFAULT_CONFIG
        config = load_config(workdir)
        tool_config = config.get("tools", {}).get("image_analysis", DEFAULT_CONFIG["tools"]["image_analysis"])
        base_url = tool_config.get("base_url", "http://localhost:11434/")
        model = tool_config.get("model", "glm-5.3-flash:cloud")
        api_type = tool_config.get("api_type", "ollama")
        return base_url, model, api_type

    def get_details(self, params, workdir=None):
        """Return extra info for confirmation details display."""
        base_url, model, api_type = self._get_tool_config(workdir)
        return f"  model: {model}\n  base_url: {base_url}\n  api_type: {api_type}"

    def execute(self, params, workdir=None):
        path = params.get("path", params.get("file", ""))
        prompt = params.get("prompt", "Describe this image in detail.")

        if not path:
            return "[Error: 'path' parameter is required for image-analysis]"

        # Resolve path relative to workdir
        full_path = os.path.join(workdir or ".", path) if not os.path.isabs(path) else path
        full_path = os.path.normpath(full_path)

        if not os.path.isfile(full_path):
            return f"[Error: File not found: {full_path}]"

        # Validate image type
        ext = os.path.splitext(full_path)[1].lower()
        mime = MIME_TYPES.get(ext, "")
        if mime not in IMAGE_MIME_TYPES:
            supported = ", ".join(sorted(IMAGE_MIME_TYPES))
            return f"[Error: Not an image file (got {mime or 'unknown'} for {ext}). Supported MIME types: {supported}]"

        # Check file size (max 20MB)
        size = os.path.getsize(full_path)
        max_size = 20 * 1024 * 1024
        if size > max_size:
            return f"[Error: Image too large ({size / (1024*1024):.1f} MB). Maximum: 20 MB]"

        # Load config (single load, shared by base_url/model/api_type/timeout/api_key/max_tokens)
        from ._config import load_config, DEFAULT_CONFIG
        config = load_config(workdir)
        tool_config = config.get("tools", {}).get("image_analysis", DEFAULT_CONFIG["tools"]["image_analysis"])
        base_url = tool_config.get("base_url", "http://localhost:11434/")
        model = tool_config.get("model", "glm-5.3-flash:cloud")
        api_type = tool_config.get("api_type", "ollama")
        timeout = coerce_timeout(params.get("timeout") or tool_config.get("timeout", 120), default=120)
        api_key = tool_config.get("api_key") or os.environ.get("OLLAMA_API_KEY") or "ollama"
        max_tokens_cfg = tool_config.get("max_tokens", 4096)

        # Per-call overrides. max_tokens is a token count, not a timeout —
        # coerce to a positive int (numeric strings accepted, like
        # coerce_timeout; bool/None/unparsable/non-positive → config default).
        model = params.get("model") or model
        _mt = params.get("max_tokens")
        if _mt is None or isinstance(_mt, bool):
            _mt = max_tokens_cfg
        try:
            max_tokens = int(float(_mt))
        except (TypeError, ValueError):
            max_tokens = 0
        if max_tokens <= 0:
            max_tokens = int(max_tokens_cfg) if max_tokens_cfg else 4096

        # Read and base64 encode the image
        try:
            with open(full_path, "rb") as f:
                image_data = base64.b64encode(f.read()).decode("utf-8")
        except Exception as e:
            return f"[Error: Failed to read image: {e}]"

        def _call():
            if api_type == "openai":
                # Use OpenAI-compatible API
                try:
                    from openai import OpenAI
                except ImportError:
                    raise RuntimeError("openai package required for OpenAI API. Run: pip install openai")

                # Ensure /v1 suffix (without duplicating it)
                api_base = base_url.rstrip("/")
                if not api_base.endswith("/v1"):
                    api_base += "/v1"
                client = OpenAI(base_url=api_base, api_key=api_key)

                # Build multimodal message for OpenAI API
                messages = [{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:{mime};base64,{image_data}"
                            }
                        }
                    ]
                }]

                # max_completion_tokens is the modern param; older gateways
                # only accept max_tokens. Try modern first, fall back on
                # rejection (field case 2026-12-18, gpt-6.3-astra: rejects
                # max_tokens with "Use 'max_completion_tokens' instead").
                try:
                    response = client.chat.completions.create(
                        model=model,
                        messages=messages,
                        max_completion_tokens=max_tokens,
                        timeout=timeout
                    )
                except Exception as e:
                    err_str = str(e).lower()
                    if "max_completion_tokens" in err_str or "max_tokens" in err_str:
                        response = client.chat.completions.create(
                            model=model,
                            messages=messages,
                            max_tokens=max_tokens,
                            timeout=timeout
                        )
                    else:
                        raise
                choice = response.choices[0]
                content = getattr(choice.message, "content", None)
                if not content or not content.strip():
                    reasoning = getattr(choice.message, "model_extra", None) or {}
                    hint = " (thinking tokens may have consumed the budget)" if reasoning.get("reasoning") or reasoning.get("reasoning_content") else ""
                    raise RuntimeError(
                        f"Empty completion{hint}. If this persists, raise max_tokens — "
                        f"thinking models can burn the cap on hidden reasoning before a visible token"
                    )
                return content
            else:
                # Native Ollama API — timeout passed to the client so the HTTP
                # request self-terminates and the timed-out worker thread exits
                # instead of leaking.
                from ollama import Client
                client = Client(host=base_url, timeout=timeout)
                response = client.chat(
                    model=model,
                    messages=[{
                        "role": "user",
                        "content": prompt,
                        "images": [image_data]
                    }]
                )
                return response["message"]["content"]

        # Execute with timeout using threading; on timeout the worker returns a
        # clear error but the daemon thread dies with the process.
        import threading
        result_holder = [None]
        error_holder = [None]
        done_event = threading.Event()

        def _worker():
            try:
                result_holder[0] = _call()
            except Exception as e:
                error_holder[0] = e
            else:
                # Defensive: an API that returns an empty/None content with no
                # exception (some gateways do) still surfaces a clear error.
                if not result_holder[0] or not str(result_holder[0]).strip():
                    error_holder[0] = RuntimeError(
                        "Empty response from vision model (no exception). "
                        "If this persists, raise max_tokens — thinking models can burn the output cap "
                        "on hidden reasoning before a visible token"
                    )
                    result_holder[0] = None
            finally:
                done_event.set()

        try:
            worker = threading.Thread(target=_worker, daemon=True)
            worker.start()

            if not done_event.wait(timeout=timeout):
                return f"[Error: Image analysis timed out after {timeout:g}s (model: {model}, api_type: {api_type})]"

            if error_holder[0]:
                raise error_holder[0]

            return f"[image-analysis | model: {model} | base_url: {base_url} | api_type: {api_type}]\n\n{result_holder[0]}"

        except KeyboardInterrupt:
            raise
        except Exception as e:
            return f"[Error: Image analysis failed (model: {model}, base_url: {base_url}, api_type: {api_type}): {e}]"
