"""Throwaway test: run ImageAnalysisTool.execute() against the qwen4 server.

Simulates a config layer pointing at http://127.0.0.1:8080 (OpenAI path)
WITHOUT touching any real config file — monkeypatches load_config in-process.
"""
import sys, os, json, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ollama_agent.tools._config as cfg_mod

def fake_load_config(workdir=None):
    return {"tools": {"image_analysis": {
        "base_url": "http://127.0.0.1:8080",
        "model": "qwen4-35b-a3b-ud-q4_k_xl",
        "api_type": "openai",
        "api_key": "ollama",
        "timeout": 120,
        "max_tokens": 16384,
    }}}

# Scoped patch: restore the real load_config afterwards so a manual run of
# this script can't poison a later in-process consumer (regression suite).
_real_load_config = cfg_mod.load_config
cfg_mod.load_config = fake_load_config

from ollama_agent.tools.image_analysis import ImageAnalysisTool

tool = ImageAnalysisTool()
t0 = time.time()
out = tool.execute({
    "path": r"C:\Users\andreis\Pictures\Screenshots\Screenshot 2026-12-13 084739.png",
    "prompt": "Describe this screenshot in detail: what application/window is shown, what text is visible, and what state is it in?",
}, workdir=os.getcwd())
elapsed = time.time() - t0
cfg_mod.load_config = _real_load_config

print(f"=== elapsed: {elapsed:.1f}s ===")
print(out)
