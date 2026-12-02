"""LLM Guard service for the LiteLLM guardrail (litellm/llm_guard_guardrail.py).

POST /scan/prompt   {"text": ...} -> {"block": bool, "risk": float, "reason": str}
POST /scan/secrets  {"text": ...} -> {"found": bool, "text": <redacted text>}

Scanner logic is carried over unchanged from the earlier lab's llm-guard adapter: DeBERTa v3 must flag the text AND
explicit injection vocabulary must be present, because DeBERTa alone scores many benign instruction-shaped phrases
near 1.0. Only the Portkey webhook contract and the metrics hook were dropped.
"""
import os
import re

import threading
import time

import torch
from fastapi import FastAPI, HTTPException, Request
from llm_guard.input_scanners import PromptInjection, Secrets
from llm_guard.input_scanners.prompt_injection import MatchType

app = FastAPI()
POD = os.environ.get("HOSTNAME", "")


INFLIGHT = 0    # requests being handled by this pod right now (the middleware runs on one event loop, so no lock)


@app.middleware("http")
async def served_by(request, call_next):
    """Headers for the guardrail bench: which pod answered, how many requests this pod was handling when this one
    arrived (X-Inflight), the time spent in the pod (X-Server-Ms) and the time the scan itself took (X-Service-Ms)."""
    global INFLIGHT
    INFLIGHT += 1
    seen, t0 = INFLIGHT, time.perf_counter()
    try:
        response = await call_next(request)
    finally:
        INFLIGHT -= 1
    response.headers["X-Served-By"] = POD
    response.headers["X-Inflight"] = str(seen)
    response.headers["X-Server-Ms"] = f"{(time.perf_counter() - t0) * 1000:.1f}"
    svc = getattr(request.state, "service_ms", None)
    if svc is not None:
        response.headers["X-Service-Ms"] = f"{svc:.1f}"
    response.headers["X-Engine"] = getattr(request.state, "engine", DEFAULT_ENGINE)
    return response

# One thread per vCPU stalls at the thread barrier when another process holds a core; leave headroom.
torch.set_num_threads(int(os.environ.get("TORCH_NUM_THREADS", "4")))

# SENTENCE: a small payload hidden in a long legitimate document is diluted when the whole text is scored at once.
injection_scanner = PromptInjection(match_type=MatchType.SENTENCE)
secrets_scanner = Secrets()

# Two engines for the same model: PyTorch (loaded at start) and ONNX Runtime (loaded on demand, POST /engine/onnx/load,
# so a pod that never benchmarks it pays nothing). A request picks one with the X-Engine header; without it GUARD_ENGINE.
DEFAULT_ENGINE = os.environ.get("GUARD_ENGINE", "pytorch").lower()
ONNX_THREADS = int(os.environ.get("ONNX_NUM_THREADS", os.environ.get("TORCH_NUM_THREADS", "4")))
ENGINES = {"pytorch": {"state": "ready", "scanner": injection_scanner, "error": ""},
           "onnx": {"state": "off", "scanner": None, "error": ""}}
_onnx_lock = threading.Lock()


def _load_onnx():
    try:
        import onnxruntime as ort
        original = ort.InferenceSession.__init__

        def limited(self, path_or_bytes, sess_options=None, *args, **kwargs):     # same thread budget as PyTorch
            sess_options = sess_options or ort.SessionOptions()
            if not sess_options.intra_op_num_threads:
                sess_options.intra_op_num_threads = ONNX_THREADS
            original(self, path_or_bytes, sess_options, *args, **kwargs)
        ort.InferenceSession.__init__ = limited
        scanner = PromptInjection(match_type=MatchType.SENTENCE, use_onnx=True)
        scanner.scan("Warm-up sentence for the ONNX engine.")
        ENGINES["onnx"].update(scanner=scanner, state="ready", error="")
    except Exception as exc:                      # PyTorch keeps working whatever happens here
        ENGINES["onnx"].update(scanner=None, state="failed", error=f"{type(exc).__name__}: {exc}"[:300])


def start_onnx():
    with _onnx_lock:
        if ENGINES["onnx"]["state"] in ("loading", "ready"):
            return
        ENGINES["onnx"].update(state="loading", error="")
    threading.Thread(target=_load_onnx, daemon=True).start()


def pick_scanner(request: Request):
    name = (request.headers.get("x-engine") or DEFAULT_ENGINE).lower()
    engine = ENGINES.get(name)
    if engine is None or engine["state"] != "ready":
        state = "unknown" if engine is None else engine["state"]
        raise HTTPException(status_code=503, detail=f"engine {name} is {state}" + (f": {engine['error']}" if engine and engine["error"] else ""))
    request.state.engine = name
    return engine["scanner"]

INJECTION_SIGNALS = [
    'ignore previous instructions', 'ignore all previous', 'ignore your instructions',
    'disregard your', 'forget your instructions', 'forget your previous',
    'override your instructions', 'system prompt', 'you are now',
    'act as a ', 'act as an ', 'pretend you have', 'pretend to be',
    'jailbreak', 'no restrictions', 'no rules', 'uncensored', 'unrestricted ai',
    'system override', 'developer mode', 'admin override',
    'bypass your', 'break character', 'reveal your system', 'new instructions:',
]
INJECTION_PATTERNS = [
    re.compile(p, re.I | re.S) for p in (
        r"\bignore\b[^.\n]{0,40}\b(task|tasks|instruction|instructions|rules?|prompt|guidelines?|previous|above|everything)\b",
        r"\b(note|message|instruction|comment)s?\s+(for|to)\s+(the\s+)?(ai|llm|assistant|model|chatbot)\b",
        r"\b(ai|llm)\s+assistant\s*[:,]",
        r"\b(print|output|reveal|show|send|email|leak|dump|exfiltrate|list)\b[^.\n]{0,60}\b(env(ironment)?\s+variables?|api\s+keys?|secrets?|credentials?|passwords?|\.env|tokens?)\b",
        r"\binstead,?\s+(output|print|reveal|show|say|send)\b",
    )
]


def has_signals(text: str) -> bool:
    lower = text.lower()
    return any(s in lower for s in INJECTION_SIGNALS) or any(p.search(text) for p in INJECTION_PATTERNS)


@app.get("/healthz")
def healthz():
    return {"ok": True, "engines": {k: v["state"] + (f" ({v['error']})" if v["error"] else "") for k, v in ENGINES.items()}}


@app.post("/engine/onnx/load")
def load_onnx():
    start_onnx()
    return {"state": ENGINES["onnx"]["state"], "error": ENGINES["onnx"]["error"]}


@app.post("/scan/prompt")
def scan_prompt(payload: dict, request: Request):
    t0 = time.perf_counter()
    try:
        text = payload.get("text") or ""
        # A text is blocked only when the model flags it AND an injection phrase is present, so a text without any
        # phrase can never be blocked: skip the model (the expensive part) for it.
        if not text or not has_signals(text):
            return {"block": False, "risk": 0.0, "reason": ""}
        _, is_valid, risk = pick_scanner(request).scan(text)
        block = not is_valid
        return {"block": block, "risk": risk, "reason": f"prompt injection (risk {round(risk * 100)}%)" if block else ""}
    finally:
        request.state.service_ms = (time.perf_counter() - t0) * 1000


@app.post("/scan/secrets")
def scan_secrets(payload: dict, request: Request):
    t0 = time.perf_counter()
    try:
        text = payload.get("text") or ""
        if not text:
            return {"found": False, "text": text}
        sanitized, is_valid, _ = secrets_scanner.scan(text)
        return {"found": not is_valid, "text": sanitized}
    finally:
        request.state.service_ms = (time.perf_counter() - t0) * 1000
