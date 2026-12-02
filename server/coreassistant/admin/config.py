"""Runtime settings edited from the admin panel.

Defaults come from env (``Settings``); the panel stores overrides in ``app_settings``.
``apply()`` pushes the effective values into live objects — gateway roles and API key,
spend limits, run budget, context builder, policy — so changes work without a restart.
"""

import uuid
from typing import TYPE_CHECKING, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy.ext.asyncio import async_sessionmaker

from coreassistant.config import Settings
from coreassistant.db.models import AppSetting, utcnow
from coreassistant.llm.gateway import RoleConfig
from coreassistant.llm.providers.openai_compatible import Timeouts
from coreassistant.tools.policy import DEFAULT_GRANTS, Grant
from coreassistant.tools.spec import Risk

if TYPE_CHECKING:
    from coreassistant.api.state import AppState

OPENROUTER_KEY = "openrouter_api_key"
_SETTINGS_KEY = "runtime"


class RoleSettings(BaseModel):
    models: list[str] = Field(min_length=1, max_length=5)
    temperature: float = Field(0.3, ge=0, le=2)
    max_tokens: int = Field(4000, ge=64, le=200_000)
    ttft_s: float = Field(30, ge=1, le=300)
    total_s: float = Field(600, ge=10, le=3600)
    # OpenRouter "reasoning.effort" for thinking models; "" = the model's default.
    # "low" keeps a thinking model from spending the whole max_tokens before answering.
    reasoning_effort: Literal["", "low", "medium", "high"] = ""

    def params(self) -> dict:
        p = {"temperature": self.temperature, "max_tokens": self.max_tokens}
        if self.reasoning_effort:
            p["reasoning"] = {"effort": self.reasoning_effort}
        return p

    @field_validator("models")
    @classmethod
    def _clean(cls, v: list[str]) -> list[str]:
        out = [m.strip() for m in v if m and m.strip()]
        if not out:
            raise ValueError("нужна хотя бы одна модель")
        return out


class GrantSettings(BaseModel):
    pattern: str = Field(min_length=1, max_length=100)
    max_auto_risk: int = Field(ge=0, le=4)
    paths: list[str] = Field(default=[], max_length=50)  # files.* only inside these globs
    domains: list[str] = Field(default=[], max_length=50)  # web.fetch only to these hosts

    @field_validator("paths", "domains")
    @classmethod
    def _strip(cls, v: list[str]) -> list[str]:
        return [x.strip() for x in v if x and x.strip()]


def _seen(grants: dict) -> list[str]:
    return sorted(f"{p}|{g['pattern']}" for p, gs in grants.items() for g in gs)


def merge_new_grants(defaults: dict, stored: dict) -> dict:
    """Stored overrides on top of defaults, plus default grants introduced since they were
    saved (e.g. a new tool namespace)."""
    out = {**defaults, **stored}
    if "grants" not in stored:
        return out
    seen = set(stored.get("grants_seen") or _seen(stored["grants"]))
    grants = {p: list(gs) for p, gs in stored["grants"].items()}
    for principal, gs in defaults["grants"].items():
        for g in gs:
            key = f"{principal}|{g['pattern']}"
            if key not in seen:
                grants.setdefault(principal, []).append(g)
                seen.add(key)
    out["grants"], out["grants_seen"] = grants, sorted(seen)
    return out


class RuntimeConfig(BaseModel):
    llm_roles: dict[str, RoleSettings]
    data_collection: Literal["deny", "allow"] = "deny"
    daily_budget_usd: float = Field(ge=0, le=1000)
    run_budget_usd: float = Field(ge=0, le=100)
    run_max_iterations: int = Field(ge=1, le=50)
    run_deadline_s: int = Field(ge=10, le=3600)
    history_messages: int = Field(ge=2, le=200)
    timezone: str
    custom_instructions: str = Field("", max_length=4000)
    disabled_tools: list[str] = []
    grants: dict[str, list[GrantSettings]]
    # "principal|pattern" of default grants already offered: a default added in a later
    # version is merged in once; one the admin removed is not brought back.
    grants_seen: list[str] = Field(default_factory=list)
    approval_timeout_s: int = Field(900, ge=30, le=86400)
    # "" = no embeddings: memory search is lexical only
    embedding_model: str = Field("nvidia/nemotron-3.5-embed-1b:free", max_length=200)
    memory_enabled: bool = True
    memory_extract_delay_s: int = Field(300, ge=0, le=86400)
    digest_enabled: bool = True
    digest_time: str = Field("08:30", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    kill_switch: bool = False

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise ValueError(f"неизвестный часовой пояс: {v}") from e
        return v

    @model_validator(mode="after")
    def _chat_role(self):
        if "chat" not in self.llm_roles:
            raise ValueError("роль 'chat' обязательна")
        return self


def defaults_from(settings: Settings) -> RuntimeConfig:
    roles = {}
    for name, raw in settings.llm_roles.items():
        params, t = raw.get("params", {}), raw.get("timeouts", {})
        roles[name] = RoleSettings(
            models=raw["models"], temperature=params.get("temperature", 0.3),
            max_tokens=params.get("max_tokens", 4000), ttft_s=t.get("ttft_s", 30),
            total_s=t.get("total_s", 600),
            reasoning_effort=(params.get("reasoning") or {}).get("effort", ""))
    return RuntimeConfig(
        llm_roles=roles,
        data_collection=settings.openrouter_provider_prefs.get("data_collection", "deny"),
        daily_budget_usd=settings.daily_budget_usd, run_budget_usd=settings.run_budget_usd,
        run_max_iterations=settings.run_max_iterations, run_deadline_s=settings.run_deadline_s,
        history_messages=settings.history_messages, timezone=settings.timezone,
        grants={p: [GrantSettings(pattern=g.tool_pattern, max_auto_risk=int(g.max_auto_risk),
                                  paths=list(g.paths), domains=list(g.domains))
                    for g in gs] for p, gs in DEFAULT_GRANTS.items()},
        grants_seen=[f"{p}|{g.tool_pattern}" for p, gs in DEFAULT_GRANTS.items() for g in gs],
        approval_timeout_s=settings.approval_timeout_s,
        embedding_model=settings.embedding_model,
        memory_enabled=settings.memory_enabled,
        memory_extract_delay_s=settings.memory_extract_delay_s,
        digest_enabled=settings.digest_enabled, digest_time=settings.digest_time,
    )


class ConfigService:
    def __init__(self, settings: Settings, sessions: async_sessionmaker, secrets):
        self.settings = settings
        self.sessions = sessions
        self.secrets = secrets
        self.defaults = defaults_from(settings)
        self.current = self.defaults
        self.updated_at = None

    async def load(self) -> RuntimeConfig:
        async with self.sessions() as s:
            row = await s.get(AppSetting, _SETTINGS_KEY)
        if row:
            try:
                self.current = RuntimeConfig.model_validate(
                    merge_new_grants(self.defaults.model_dump(), dict(row.value)))
                self.updated_at = row.updated_at
            except ValueError:
                self.current = self.defaults  # stored overrides became invalid: fall back
        return self.current

    async def update(self, patch: dict, by: uuid.UUID | None) -> RuntimeConfig:
        new = RuntimeConfig.model_validate({**self.current.model_dump(), **patch})
        async with self.sessions.begin() as s:
            row = await s.get(AppSetting, _SETTINGS_KEY)
            value = new.model_dump()
            if row is None:
                s.add(AppSetting(key=_SETTINGS_KEY, value=value, updated_by=by))
            else:
                row.value, row.updated_at, row.updated_by = value, utcnow(), by
        self.current, self.updated_at = new, utcnow()
        return new

    async def reset(self) -> RuntimeConfig:
        async with self.sessions.begin() as s:
            row = await s.get(AppSetting, _SETTINGS_KEY)
            if row:
                await s.delete(row)
        self.current, self.updated_at = self.defaults, None
        return self.current

    async def api_key(self) -> tuple[str | None, str]:
        """(key, source): the panel wins over env."""
        stored = await self.secrets.get(OPENROUTER_KEY)
        if stored:
            return stored, "panel"
        env = self.settings.openrouter_api_key
        if env:
            return env.get_secret_value(), "env"
        return None, "none"

    async def apply(self, state: "AppState") -> None:
        c = self.current
        gw = state.gateway
        gw.roles = {
            name: RoleConfig(models=r.models, provider="openrouter",
                             params=r.params(),
                             timeouts=Timeouts(ttft_s=r.ttft_s, total_s=r.total_s))
            for name, r in c.llm_roles.items()
        }
        provider = gw.providers.get("openrouter")
        if provider is not None:
            key, _ = await self.api_key()
            provider.set_api_key(key)
            provider.set_extra_body({"provider": {"data_collection": c.data_collection}})

        state.spend.daily_usd, state.spend.run_usd = c.daily_budget_usd, c.run_budget_usd
        rt = state.manager.runtime
        rt.budget.max_iterations, rt.budget.deadline_s = c.run_max_iterations, c.run_deadline_s
        rt.context.tz, rt.context.history_messages = c.timezone, c.history_messages
        rt.context.custom_instructions = c.custom_instructions
        rt.policy.grants = {p: [Grant(g.pattern, Risk(g.max_auto_risk), tuple(g.paths),
                                      tuple(g.domains)) for g in gs]
                            for p, gs in c.grants.items()}
        if rt.approvals is not None:
            rt.approvals.timeout_s = c.approval_timeout_s
        gw.embed_model = c.embedding_model
        memory = getattr(state, "memory", None)
        if memory is not None:
            memory.context.enabled = c.memory_enabled
            memory.scheduler.enabled = c.memory_enabled
            memory.scheduler.delay_s = c.memory_extract_delay_s
        tz_ref = getattr(state, "_tz_ref", None)
        if tz_ref is not None:
            tz_ref["tz"] = c.timezone
        digest = getattr(state, "digest", None)
        if digest is not None:
            await digest.sync_schedule(c.digest_enabled, c.digest_time)
        rt.policy.disabled = set(c.disabled_tools)
        state.spend.tz = ZoneInfo(c.timezone)
        rt.kill_switch = c.kill_switch
        if c.kill_switch:
            await state.manager.shutdown()  # cancel everything in flight
