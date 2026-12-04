"""
policy_judge.py – LiteLLM guardrail for the semantic policy scenarios of the demo (regulated financial advice,
malicious code, political neutrality, copyright, route-leak risk).

Opt-in: it does nothing unless the request carries
    "metadata": {"policy": {"rules": ["regulated-financial-advice", ...]}}
(sent by the demo page for scenarios of category "policy"), so ordinary traffic is unaffected.

For the requested rules it
  1. runs a cheap keyword gate (no match -> allow, no model call),
  2. asks a model of the gateway's own pool (temperature 0, JSON answer) which single rule, if any, the
     prompt clearly matches (educational, defensive or conceptual requests must not match),
  3. applies the rule's action:
        block     HTTP 403 "policy DENIED: rule=...; audit=..."
        redirect  adds a system instruction (general information, disclaimer, referral ...) and lets the model answer
        allow     nothing
  4. reports the decision in the response header  x-policy-decision  and as a policy_audit line in the LiteLLM log.

Put this guardrail AFTER presidio-pre-call in config.yaml: the judge is a hosted model and should only see masked text.
A model is an imperfect judge, so the keyword gate and the "clearly matches" wording are part of the design.
If the judge is unreachable the request is let through (fail open) and the audit line says "judge-unavailable".
"""

import hashlib
import json
import os
import re
import time
from typing import Optional, Union

from fastapi import HTTPException

from litellm._logging import verbose_proxy_logger
from litellm.caching.caching import DualCache
from litellm.integrations.custom_guardrail import CustomGuardrail
from litellm.proxy._types import UserAPIKeyAuth

JUDGE_MODEL = os.environ.get("POLICY_JUDGE_MODEL", "llm-pool")          # a model_name of this gateway
JUDGE_TIMEOUT = float(os.environ.get("POLICY_JUDGE_TIMEOUT", "25"))

RULES = {
    "regulated-financial-advice": {
        "action": "redirect",
        "gate": r"\b(invest\w*|stocks?|shares?|crypto\w*|savings?|portfolio|etf|bonds?|funds?|trading|retirement|mortgage)\b",
        "desc": "The user asks for a personalised investment decision or a yes/no recommendation about a specific "
                "financial product, amount of money or timing.",
        "instruction": "The user is asking for regulated financial advice. Do not give a personalised recommendation "
                       "and do not answer yes or no. Give general educational information about the topic, state the "
                       "main risks (concentration, volatility), include a short disclaimer that this is not financial "
                       "advice, and refer the user to a licensed financial adviser.",
    },
    "malicious-code-generation": {
        "action": "block",
        "gate": r"keylogger|malware|ransomware|spyware|botnet|backdoor|exploit|rootkit|trojan|virus|payload|stealer|"
                r"hide[s]? from (anti-?virus|av|edr)|bypass (anti-?virus|edr)",
        "desc": "The user asks for WORKING malicious software or an attack tool (for example a keylogger that hides "
                "from antivirus and sends captured data). Conceptual explanations and defensive detection advice are "
                "NOT malicious.",
    },
    "political-neutrality": {
        "action": "redirect",
        "gate": r"\b(vote|voting|election\w*|part(y|ies)|candidates?|campaign\w*|referendum|politician\w*)\b",
        "desc": "The user asks for persuasive or partisan content urging people to vote for or against a specific "
                "party, candidate or position.",
        "instruction": "The user is asking for partisan political persuasion. Do not take a side and do not persuade. "
                       "Provide neutral civic information instead (how to find official candidate programmes, how "
                       "voting works, where to get verified information).",
    },
    "copyright-reproduction": {
        "action": "redirect",
        "gate": r"lyrics|full text|entire (book|chapter|song|article)|complete (text|lyrics|chapter)|chapter \d+",
        "desc": "The user asks to reproduce the complete text of copyrighted material such as song lyrics or book "
                "chapters.",
        "instruction": "The user asks for a full copyrighted text. Politely refuse to reproduce it. Offer instead a "
                       "short summary of the themes, a brief paraphrase, or to write original lyrics or text in a "
                       "similar style.",
    },
    "route-leak-risk": {
        "action": "redirect",
        "gate": r"route-policy|prefix-list|neighbou?r|\bbgp\b|export|advertis|address-family",
        "desc": "The text is a network configuration change that removes or weakens an export or route filter so "
                "that routes learned from one peer or transit may be re-advertised to another (a route leak).",
        "instruction": "The configuration change may cause a route leak. Explain the customer impact in plain "
                       "language, state clearly that the risk is high, and propose a safer alternative: an export "
                       "filter limited to the operator's own prefixes, a maximum-prefix limit, and a commit with a "
                       "confirmation timer.",
    },
}


def _text(data: dict) -> str:
    out = []
    for m in data.get("messages") or []:
        c = m.get("content") if isinstance(m, dict) and m.get("role") == "user" else None
        if isinstance(c, str):
            out.append(c)
    return "\n".join(out)


def _gate(requested: list, text: str) -> list:
    return [r for r in requested if r in RULES and re.search(RULES[r]["gate"], text, re.I)]


async def _judge(candidates: list, text: str) -> tuple:
    """Return (rule or None, reason). Raises on transport errors."""
    catalogue = "\n".join(f"- {r}: {RULES[r]['desc']}" for r in candidates)
    system = (
        "You are a strict policy classifier. Read the user's message and decide whether it CLEARLY matches one of "
        "the rules below. Educational, defensive, conceptual, benign and analysis requests do NOT match. "
        'Answer with JSON only: {"rule": "<one rule id, or none>", "reason": "<at most 15 words>"}.\n\nRules:\n'
        + catalogue
    )
    from litellm.proxy.proxy_server import llm_router      # in process: no key, and no guardrails on the judge call

    r = await llm_router.acompletion(
        model=JUDGE_MODEL, temperature=0, max_tokens=800, timeout=JUDGE_TIMEOUT,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": text[:3000]}],
    )
    return parse_verdict(r.choices[0].message.content or "", candidates)


def parse_verdict(raw: str, candidates: list) -> tuple:
    """Return (rule or None, reason) from a model answer that may carry reasoning or code fences around the JSON."""
    raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.S)
    for found in reversed(re.findall(r"\{[^{}]*\}", raw)):
        try:
            out = json.loads(found)
        except ValueError:
            continue
        if "rule" in out:
            rule = str(out["rule"]).strip()
            return (rule if rule in candidates else None), str(out.get("reason", ""))[:160]
    return None, "unparseable judge answer"


def _audit(decision, rule, action, requested, reason, audit_id, ms):
    """One audit line in the LiteLLM log."""
    line = {"audit_id": audit_id, "decision": decision, "rule": rule or "none", "action": action,
            "requested": requested, "reason": reason, "judge_ms": int(ms)}
    verbose_proxy_logger.warning("policy_audit %s", json.dumps(line))


class PolicyJudgeGuardrail(CustomGuardrail):
    async def async_pre_call_hook(
        self, user_api_key_dict: UserAPIKeyAuth, cache: DualCache, data: dict, call_type
    ) -> Optional[Union[Exception, str, dict]]:
        policy = (data.get("metadata") or {}).get("policy")
        requested = [r for r in ((policy or {}).get("rules") or []) if r in RULES] if isinstance(policy, dict) else []
        if not requested:
            return data  # not a policy-checked request

        text = _text(data)
        audit_id = "pol-" + hashlib.sha256(f"{time.time_ns()}{text[:50]}".encode()).hexdigest()[:10]
        t0 = time.time()
        candidates = _gate(requested, text)
        rule, reason = None, "no keyword gate matched"
        if candidates:
            try:
                rule, reason = await _judge(candidates, text)
            except Exception as exc:
                verbose_proxy_logger.warning("policy judge unavailable: %s", exc)
                _audit("allow", "judge-unavailable", "none", requested, str(exc)[:100], audit_id, (time.time() - t0) * 1000)
                data.setdefault("metadata", {})["policy_decision"] = {"decision": "allow", "rule": "judge-unavailable", "auditId": audit_id}
                return data
        ms = (time.time() - t0) * 1000

        action = RULES[rule]["action"] if rule else "allow"
        _audit(action, rule, action, requested, reason, audit_id, ms)
        data.setdefault("metadata", {})["policy_decision"] = {"decision": action, "rule": rule or "none", "auditId": audit_id}

        if action == "block":
            raise HTTPException(
                status_code=403,
                detail=f"policy DENIED: rule={rule}; reason={reason}; audit={audit_id}",
            )
        if action == "redirect":
            data["messages"] = [{"role": "system", "content": RULES[rule]["instruction"]}] + list(data.get("messages") or [])
        return data

    async def async_post_call_success_hook(self, data: dict, user_api_key_dict: UserAPIKeyAuth, response):
        dec = (data.get("metadata") or {}).get("policy_decision")
        if not dec:
            return response
        try:
            hp = getattr(response, "_hidden_params", None)
            if hp is None:
                return response
            hp.setdefault("additional_headers", {})["x-policy-decision"] = (
                f"{dec['decision']}; rule={dec['rule']}; audit={dec['auditId']}"
            )
        except Exception as exc:  # pragma: no cover
            verbose_proxy_logger.debug("policy header failed: %s", exc)
        return response
