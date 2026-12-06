"""Explicitly gated connector for the W1 synthetic pilot."""

import httpx

from ..files import read_private
from ..model_provider import build_model
from ..providers.kimi import STANDARD_RATES, Kimi
from ..settings import KIMI_OFFICIAL, KIMI_STANDARD, Settings
from .contracts import Rejected

PROFILE = "kimi"
ENDPOINT = KIMI_OFFICIAL.rstrip("/") + "/chat/completions"


def require_approval(*, approved, synthetic_egress, budget, profile, model_id):
    if not approved or not synthetic_egress or type(budget) is not int or budget <= 0:
        raise Rejected("paid_approval_required")
    if profile != PROFILE or model_id != KIMI_STANDARD:
        raise Rejected("unapproved_model_profile")


def build_paid_model(env_file, http):
    read_private(env_file, limit=0)
    settings = Settings(_env_file=env_file)
    model = build_model(settings, http, PROFILE)
    if (
        not isinstance(model, Kimi)
        or not model.official
        or model.name != KIMI_STANDARD
        or str(model.client.base_url).rstrip("/") != KIMI_OFFICIAL.rstrip("/")
        or not model.json_mode
        or model.effort != "low"
        or model.reasoning_reserve != 768
        or model.rates != STANDARD_RATES
        or model.client.max_retries != 0
    ):
        raise Rejected("paid_provider_contract_mismatch")
    return model


class AttemptGate:
    """Check the outgoing route and reject any second HTTP request per article."""

    def __init__(self):
        self.attempts = 0

    def reset(self):
        self.attempts = 0

    async def verify(self, request: httpx.Request):
        if self.attempts or request.method != "POST" or str(request.url) != ENDPOINT:
            raise Rejected("unexpected_http_attempt")
        self.attempts += 1
