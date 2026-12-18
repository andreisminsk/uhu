"""Tests for the iterative OpenAI fallback chain in _call_create.

Field case 2026-12-18 (gpt-6.3-astra via ouhu.bat): the server rejects
reasoning_effort AND function tools in /v1/chat/completions. The old
single-shot chain let the second rejection escape as an uncaught 400 —
the reasoning_effort handler retried, the retry hit the tools rejection,
and no handler caught it. The chain is now iterative with kwargs-guarded
handlers, plus sticky drop flags so rejected params stop being sent.
"""

from ollama_agent.backends import OpenAIBackend


def _build_backend(**kw):
    defaults = dict(think_level="off", tools_schemas=[{"type": "function",
                   "function": {"name": "get_time", "parameters": {"type": "object",
                   "properties": {}}}}])
    defaults.update(kw)
    return OpenAIBackend("http://localhost:9999/v1", "k", "t", 48000, **defaults)


class _FakeCompletions:
    """Records create() kwargs; configurable rejection script."""

    def __init__(self, calls, reject=lambda kw: []):
        self._calls = calls
        self._reject = reject

    def create(self, **kwargs):
        self._calls.append(kwargs)
        for reason in self._reject(kwargs):
            if reason:
                raise RuntimeError(reason)
        return "ok"


def _wire(be, completions):
    be.client = type("C", (), {})()
    be.client.chat = type("Chat", (), {})()
    be.client.chat.completions = completions


# ── The field case: tools + reasoning_effort both rejected ──────────

def test_tools_and_reasoning_effort_both_stripped_iteratively():
    """gpt-6.3-astra: first 400 names reasoning_effort, retry names tools —
    both must be stripped before success, not escape as an uncaught error."""
    calls = []

    def reject(kw):
        if "tools" in kw:
            return ["Function tools with reasoning_effort are not supported "
                    "for gpt-6.3-astra in /v1/chat/completions."]
        if "reasoning_effort" in kw:
            return ["Unsupported value: 'reasoning_effort' does not support "
                    "'none' with this model."]
        return []

    be = _build_backend()
    _wire(be, _FakeCompletions(calls, reject=reject))
    assert be._call_create([{"role": "user", "content": "x"}], stream=False) == "ok"
    assert len(calls) == 3  # initial + 2 fallbacks, no escape
    assert "reasoning_effort" in calls[0] and "tools" in calls[0]
    assert "reasoning_effort" not in calls[1] and "tools" in calls[1]
    assert "tools" not in calls[2] and "reasoning_effort" not in calls[2]


def test_tools_drop_is_sticky_across_calls():
    """After the server rejects tools once, subsequent _build_create_kwargs
    must omit them — no 400+retry burned on every call."""
    calls = []

    def reject(kw):
        if "tools" in kw:
            return ["Function tools with reasoning_effort are not supported."]
        return []

    be = _build_backend()
    _wire(be, _FakeCompletions(calls, reject=reject))
    assert be._call_create([{"role": "user", "content": "x"}], stream=False) == "ok"
    n_first = len(calls)  # initial + fallbacks on the first call
    assert be._call_create([{"role": "user", "content": "y"}], stream=False) == "ok"
    # Sticky: the second call succeeded on its FIRST attempt — no 400+retry burned
    assert len(calls) == n_first + 1
    assert "tools" not in calls[-1]
    assert be._tools_dropped is True


def test_reasoning_effort_drop_is_sticky_across_calls():
    calls = []

    def reject(kw):
        if "reasoning_effort" in kw:
            return ["Unsupported value: 'reasoning_effort' does not support 'none'."]
        return []

    be = _build_backend(tools_schemas=None)
    _wire(be, _FakeCompletions(calls, reject=reject))
    assert be._call_create([{"role": "user", "content": "x"}], stream=False) == "ok"
    n_first = len(calls)  # initial + 1 fallback on the first call
    assert be._call_create([{"role": "user", "content": "y"}], stream=False) == "ok"
    # Sticky: the second call succeeded on its FIRST attempt
    assert len(calls) == n_first + 1
    assert "reasoning_effort" not in calls[-1]
    assert be._reasoning_dropped is True


def test_fresh_backend_resets_drop_flags():
    be = _build_backend()
    be._tools_dropped = True
    be._reasoning_dropped = True
    be2 = _build_backend()
    assert be2._tools_dropped is False and be2._reasoning_dropped is False


# ── Chain still handles the classic single-param rejections ─────────

def test_temperature_rejection_still_handled():
    calls = []
    be = _build_backend(tools_schemas=None, think_level=None, temperature=0.7)
    _wire(be, _FakeCompletions(calls, reject=lambda kw: ["temperature not supported"]
                               if "temperature" in kw else []))
    assert be._call_create([{"role": "user", "content": "x"}], stream=False) == "ok"
    assert "temperature" not in calls[1]


def test_temperature_and_top_p_rejected_together():
    calls = []
    be = _build_backend(tools_schemas=None, think_level=None,
                        temperature=0.7, top_p=0.9)
    _wire(be, _FakeCompletions(calls, reject=lambda kw:
                               ["temperature and top_p are not supported"]
                               if "temperature" in kw else []))
    assert be._call_create([{"role": "user", "content": "x"}], stream=False) == "ok"
    assert "temperature" not in calls[1] and "top_p" not in calls[1]


def test_stream_options_rejection_still_handled():
    calls = []
    be = _build_backend(tools_schemas=None, think_level=None)
    _wire(be, _FakeCompletions(calls, reject=lambda kw: ["stream_options rejected"]
                               if "stream_options" in kw else []))
    assert be._call_create([{"role": "user", "content": "x"}], stream=True) == "ok"
    assert "stream_options" not in calls[1]


def test_extra_body_top_k_rejection_still_handled():
    calls = []
    be = _build_backend(tools_schemas=None, think_level=None, top_k=20)
    _wire(be, _FakeCompletions(calls, reject=lambda kw: ["top_k unrecognized"]
                               if kw.get("extra_body", {}).get("top_k") else []))
    assert be._call_create([{"role": "user", "content": "x"}], stream=False) == "ok"
    assert calls[1].get("extra_body") is None


def test_presence_penalty_rejection_still_handled():
    calls = []
    be = _build_backend(tools_schemas=None, think_level=None, presence_penalty=1.5)
    _wire(be, _FakeCompletions(calls, reject=lambda kw: ["presence_penalty unsupported"]
                               if "presence_penalty" in kw else []))
    assert be._call_create([{"role": "user", "content": "x"}], stream=False) == "ok"
    assert "presence_penalty" not in calls[1]


# ── Cap chain and error passthrough ─────────────────────────────────

def test_cap_chain_max_completion_to_max_tokens_to_none():
    calls = []

    def reject(kw):
        if "max_completion_tokens" in kw:
            return ["max_completion_tokens is not recognized"]
        if "max_tokens" in kw:
            return ["max_tokens unsupported"]
        return []

    be = _build_backend(tools_schemas=None, think_level=None)
    _wire(be, _FakeCompletions(calls, reject=reject))
    assert be._call_create([{"role": "user", "content": "x"}], stream=False) == "ok"
    assert len(calls) == 3
    assert "max_tokens" not in calls[2] and "max_completion_tokens" not in calls[2]


def test_unknown_error_still_raises():
    import pytest
    calls = []
    be = _build_backend(tools_schemas=None, think_level=None)
    _wire(be, _FakeCompletions(calls, reject=lambda kw: ["insufficient_quota"]))
    with pytest.raises(RuntimeError):
        be._call_create([{"role": "user", "content": "x"}], stream=False)
    assert len(calls) == 1  # no handler matched → no blind retries


def test_handlers_are_kwargs_guarded_no_spin():
    """An error naming a param that is already stripped must not re-fire its
    handler — the loop must not spin on unproductive retries."""
    calls = []
    be = _build_backend(tools_schemas=None, think_level=None)
    _wire(be, _FakeCompletions(calls, reject=lambda kw:
                               ["Function tools with reasoning_effort are not supported"]
                               if len(calls) < 3 else []))
    import pytest
    with pytest.raises(RuntimeError):
        be._call_create([{"role": "user", "content": "x"}], stream=False)
    assert len(calls) == 1  # error names tools/reasoning_effort, neither in kwargs → raise
