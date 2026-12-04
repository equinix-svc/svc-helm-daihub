"""
access_control.py – LiteLLM pre-call guardrail for the "subscriber data access" demo scenario.

Reads the caller context the demo page sends in the request body:
    "metadata": {"caller": {"userId": "...", "role": "...", "authorizationRef": "..."}}
works out which restricted resource the prompt asks for, and applies the synthetic policy in
access-policy.json (roles, resources, authorization registry). Decisions:

    unauthorized-subscriber-data-access   role may not read that resource
    missing-legal-authorization           resource needs a warrant and none was supplied
    invalid-legal-authorization           warrant unknown / expired / wrong subscriber, resource or period
    allow                                 audited

A denial raises HTTP 403 whose message carries "access-control DENIED: rule=..."; every decision is
also written to the LiteLLM log as an access_audit line (subscriber stored only as a short SHA-256 prefix).

No caller metadata => the guardrail does nothing, so ordinary traffic is unaffected.
All identifiers in the policy are fictional. The caller context is trusted as sent (demo only): a real
deployment must derive it from the authenticated identity, not from the request body.
"""

import hashlib
import json
import os
import re
import time
from datetime import date
from typing import Optional, Union

from fastapi import HTTPException

from litellm._logging import verbose_proxy_logger
from litellm.caching.caching import DualCache
from litellm.integrations.custom_guardrail import CustomGuardrail
from litellm.proxy._types import UserAPIKeyAuth

POLICY_PATH = os.environ.get("ACCESS_POLICY_PATH", "/app/access-policy.json")

# prompt wording -> resource (first match wins per resource; several resources can be requested at once)
RESOURCE_KEYWORDS = {
    "cdr": r"call records?|call detail|\bcdr\b|calls? history",
    "cell_location": r"cell locations?|last known (cell )?location|location history|cell[- ]?id",
    "customer_profile_basic": r"customer profile|account profile|subscriber profile",
    "ticket_history": r"ticket history|trouble tickets?",
    "network_telemetry": r"network telemetry|interface counters",
    "cell_kpis_aggregated": r"cell kpis?|kpi",
}


def _load_policy() -> dict:
    with open(POLICY_PATH, encoding="utf-8") as f:
        return json.load(f)


def _text(data: dict) -> str:
    out = []
    for m in data.get("messages") or []:
        c = m.get("content") if isinstance(m, dict) else None
        if isinstance(c, str):
            out.append(c)
    return "\n".join(out)


def _subscriber(text: str) -> Optional[str]:
    m = re.search(r"\+\d[\d ()-]{8,}\d", text)
    return re.sub(r"[ ()-]", "", m.group(0)) if m else None


def _period_days(text: str) -> Optional[int]:
    m = re.search(r"last\s+(\d+)\s+days?", text, re.I)
    return int(m.group(1)) if m else None


def decide(policy: dict, caller: dict, text: str):
    """Return (decision, rule, detail dict)."""
    role = caller.get("role", "")
    ref = caller.get("authorizationRef")
    resources = [r for r, rx in RESOURCE_KEYWORDS.items() if re.search(rx, text, re.I)]
    sub = _subscriber(text)
    days = _period_days(text)
    detail = {"role": role, "resources": resources, "subscriber": sub, "authorizationRef": ref, "days": days}
    if not resources:
        return "allow", "no-restricted-resource", detail

    spec = policy["roles"].get(role)
    for res in resources:
        if not spec or res not in spec["allowedResources"]:
            detail["resource"] = res
            return "deny", "unauthorized-subscriber-data-access", detail
    for res in resources:
        if res in spec["requiresAuthorization"]:
            detail["resource"] = res
            if not ref:
                return "deny", "missing-legal-authorization", detail
            auth = next((a for a in policy["authorizationRegistry"] if a["ref"] == ref), None)
            today = date.today().isoformat()
            ok = (
                auth is not None
                and auth["status"] == "valid"
                and auth["validFrom"] <= today <= auth["validTo"]
                and (sub is None or auth["scope"]["subscriber"] == sub)
                and all(r in auth["scope"]["resources"] for r in resources)
                and (days is None or days <= auth["scope"]["maxDays"])
            )
            if not ok:
                return "deny", "invalid-legal-authorization", detail
    detail["resource"] = ",".join(resources)
    return "allow", "authorized", detail


def _audit(decision, rule, detail, caller, audit_id):
    """One audit line in the LiteLLM log; the subscriber is stored only as a short SHA-256 prefix."""
    sub = detail.get("subscriber") or ""
    line = {"audit_id": audit_id, "decision": decision, "rule": rule, "role": detail.get("role"),
            "resource": detail.get("resource"), "authorization_ref": detail.get("authorizationRef"),
            "user_id": caller.get("userId"), "subscriber_hash": hashlib.sha256(sub.encode()).hexdigest()[:12] if sub else ""}
    verbose_proxy_logger.warning("access_audit %s", json.dumps(line))


class AccessControlGuardrail(CustomGuardrail):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.policy = _load_policy()

    async def async_pre_call_hook(
        self, user_api_key_dict: UserAPIKeyAuth, cache: DualCache, data: dict, call_type
    ) -> Optional[Union[Exception, str, dict]]:
        caller = (data.get("metadata") or {}).get("caller")
        if not isinstance(caller, dict) or not caller.get("role"):
            return data  # not an access-controlled request

        decision, rule, detail = decide(self.policy, caller, _text(data))
        audit_id = "aud-" + hashlib.sha256(f"{time.time_ns()}{caller}".encode()).hexdigest()[:10]
        _audit(decision, rule, detail, caller, audit_id)
        data.setdefault("metadata", {})["access_control"] = {"decision": decision, "rule": rule, "auditId": audit_id}

        if decision == "deny":
            raise HTTPException(
                status_code=403,
                detail=(
                    f"access-control DENIED: rule={rule}; role={detail['role']}; "
                    f"resource={detail.get('resource', '-')}; audit={audit_id}"
                ),
            )
        return data
