"""identity_tags.py - tags every request with who sent it, for Palo Alto Prisma AIRS (and any guardrail that reads them).

pre_call: sets request metadata `app_name` and `app_user`, which the panw_prisma_airs guardrail forwards to Prisma AIRS
          (it adds the prefix "LiteLLM-" to app_name), so the Prisma AIRS dashboards and logs show who sent each scan.
  app_name = <hub name>-<team alias, else key alias, else user id>   taken from the authenticated key, so a client cannot
             choose it (any app_name sent by the client is replaced)
  app_user = the OpenAI `user` field when the application sends one (the end user), else the key's user email or id,
             else the same value as app_name
Put this guardrail BEFORE the panw_prisma_airs entries in config.yaml. HUB_NAME (env) names the deployment, e.g. dai-hub-ne.
"""
import os
import re

from litellm.integrations.custom_guardrail import CustomGuardrail

HUB = os.environ.get("HUB_NAME", "dai-hub")


def _clean(value, limit: int) -> str:
    return re.sub(r"[^A-Za-z0-9._@-]+", "-", str(value)).strip("-")[:limit] or "unknown"


class IdentityTagsGuardrail(CustomGuardrail):
    async def async_pre_call_hook(self, user_api_key_dict, cache, data: dict, call_type):
        who = (getattr(user_api_key_dict, "team_alias", None) or getattr(user_api_key_dict, "key_alias", None)
               or getattr(user_api_key_dict, "user_id", None) or "anonymous")
        user = (data.get("user") or getattr(user_api_key_dict, "end_user_id", None)
                or getattr(user_api_key_dict, "user_email", None) or getattr(user_api_key_dict, "user_id", None) or who)
        if not isinstance(data.get("metadata"), dict):
            data["metadata"] = {}
        data["metadata"]["app_name"] = _clean(f"{HUB}-{who}", 60)
        data["metadata"]["app_user"] = _clean(user, 80)
        return data
