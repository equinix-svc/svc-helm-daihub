"""rag_augment.py - LiteLLM pre-call guardrail: retrieve top-k chunks from the in-cluster rag-service and prepend
them as a system message. Opt-in per request ("guardrails": ["rag-augment"]). Retrieval failure never blocks the call.

The knowledge base is metadata.rag.kb (default "shared"). "mine" (a user's private documents) works only for requests
made with the chat page's demo key: that key stays inside the cluster, so the X-WebAuth-User header of such a request
is the one the chat page's browser login set. Any other caller gets nothing from "mine".
"""
import os

import httpx

from litellm._logging import verbose_proxy_logger
from litellm.integrations.custom_guardrail import CustomGuardrail

URL = os.environ.get("RAG_URL", "http://rag-service:8000")
TOP_K = int(os.environ.get("RAG_TOP_K", "3"))
MAX_CHARS = int(os.environ.get("RAG_MAX_CONTEXT_CHARS", "6000"))
PAGE_KEY = os.environ.get("RAG_PAGE_KEY_ALIAS", "chat-demo")


def _target(user_api_key_dict, data: dict) -> tuple[str, str]:
    """(knowledge base, owner). The owner is never taken from the request body."""
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    rag = meta.get("rag") if isinstance(meta.get("rag"), dict) else {}
    kb = str(rag.get("kb") or "shared")
    if kb != "mine" or getattr(user_api_key_dict, "key_alias", None) != PAGE_KEY:
        return kb, ""
    headers = (data.get("proxy_server_request") or {}).get("headers") or {}
    return kb, next((str(v) for k, v in headers.items() if k.lower() == "x-webauth-user"), "")


class RagAugmentGuardrail(CustomGuardrail):
    async def async_pre_call_hook(self, user_api_key_dict, cache, data: dict, call_type):
        messages = list(data.get("messages") or [])
        query = next((m["content"] for m in reversed(messages)
                      if m.get("role") == "user" and isinstance(m.get("content"), str)), "")
        if not query:
            return data
        kb, owner = _target(user_api_key_dict, data)
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                r = await client.post(f"{URL}/retrieve", json={"query": query, "top_k": TOP_K, "kb": kb, "owner": owner})
                r.raise_for_status()
                chunks = r.json().get("chunks", [])
        except Exception as exc:
            verbose_proxy_logger.warning("RAG retrieval failed, continuing without context: %s", exc)
            return data
        parts, total = [], 0
        for i, c in enumerate(chunks):
            if total + len(c["text"]) > MAX_CHARS:
                break
            parts.append(f"[Context {i + 1}] ({c['source']}): {c['text']}")
            total += len(c["text"])
        if parts:
            data["messages"] = [{"role": "system", "content": "Retrieved context:\n\n" + "\n\n".join(parts)}, *messages]
        return data
