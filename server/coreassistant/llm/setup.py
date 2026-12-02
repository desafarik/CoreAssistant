"""Build a Gateway from Settings."""

from coreassistant.config import Settings
from coreassistant.llm.gateway import BudgetGuard, Gateway, RoleConfig, UsageRecorder
from coreassistant.llm.providers.openai_compatible import OpenAICompatibleProvider, Timeouts


def build_gateway(
    settings: Settings,
    *,
    recorder: UsageRecorder | None = None,
    budget: BudgetGuard | None = None,
) -> Gateway:
    providers = {
        "openrouter": OpenAICompatibleProvider(
            "openrouter",
            settings.openrouter_base_url,
            settings.openrouter_api_key.get_secret_value() if settings.openrouter_api_key else None,
            extra_headers={"X-Title": "CoreAssistant"},
            key_hint="CA_OPENROUTER_API_KEY",
            # Privacy: do not route to providers that store/train on prompts.
            extra_body={"provider": settings.openrouter_provider_prefs}
            if settings.openrouter_provider_prefs else None,
        ),
    }
    roles: dict[str, RoleConfig] = {}
    for name, raw in settings.llm_roles.items():
        raw = dict(raw)
        t = raw.pop("timeouts", None) or {}
        roles[name] = RoleConfig(
            models=list(raw.pop("models")),
            provider=raw.pop("provider", "openrouter"),
            params=raw.pop("params", {}),
            timeouts=Timeouts(**t),
        )
    return Gateway(providers, roles, recorder=recorder, budget=budget)
