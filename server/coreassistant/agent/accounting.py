"""LLM usage recording and spend limits (UsageRecorder / BudgetGuard for the Gateway)."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from coreassistant.db.models import LLMCall
from coreassistant.llm.types import BudgetExceeded, CallContext, CallRecord


class DbUsageRecorder:
    def __init__(self, sessions: async_sessionmaker):
        self.sessions = sessions

    async def record(self, rec: CallRecord) -> None:
        async with self.sessions.begin() as s:
            s.add(LLMCall(
                run_id=_uuid(rec.ctx.run_id), role=rec.role, model=rec.model,
                provider=rec.provider, prompt_tokens=rec.usage.prompt_tokens,
                completion_tokens=rec.usage.completion_tokens,
                cached_tokens=rec.usage.cached_tokens, cost_usd=rec.usage.cost_usd,
                latency_ms=rec.latency_ms, ttft_ms=rec.ttft_ms, status=rec.status,
                error=rec.error,
            ))


class SpendGuard:
    """Refuses LLM calls once the daily or per-run spend limit is reached."""

    def __init__(self, sessions: async_sessionmaker, *, daily_usd: float, run_usd: float,
                 tz: str):
        self.sessions = sessions
        self.daily_usd = daily_usd
        self.run_usd = run_usd
        self.tz = ZoneInfo(tz)

    def day_start(self) -> datetime:
        now = datetime.now(self.tz)
        return datetime.combine(now.date(), time.min, tzinfo=self.tz)

    async def spent_since(self, since: datetime) -> float:
        async with self.sessions() as s:
            v = await s.scalar(select(func.coalesce(func.sum(LLMCall.cost_usd), 0.0))
                               .where(LLMCall.created_at >= since.astimezone(UTC)))
        return float(v or 0.0)

    async def spent_by_run(self, run_id) -> float:
        async with self.sessions() as s:
            v = await s.scalar(select(func.coalesce(func.sum(LLMCall.cost_usd), 0.0))
                               .where(LLMCall.run_id == run_id))
        return float(v or 0.0)

    async def check(self, role: str, ctx: CallContext) -> None:
        if (spent := await self.spent_since(self.day_start())) >= self.daily_usd:
            raise BudgetExceeded(
                f"Дневной лимит расходов на LLM исчерпан (${spent:.2f} из ${self.daily_usd:.2f})")
        if ctx.run_id and (spent := await self.spent_by_run(_uuid(ctx.run_id))) >= self.run_usd:
            raise BudgetExceeded(
                f"Лимит расходов на один запрос исчерпан (${spent:.3f} из ${self.run_usd:.2f})")

    async def summary(self, days: int) -> dict:
        since = self.day_start() - timedelta(days=max(0, days - 1))
        async with self.sessions() as s:
            rows = (await s.execute(
                select(LLMCall.role, LLMCall.model, func.count(LLMCall.id),
                       func.sum(LLMCall.prompt_tokens), func.sum(LLMCall.completion_tokens),
                       func.coalesce(func.sum(LLMCall.cost_usd), 0.0))
                .where(LLMCall.created_at >= since.astimezone(UTC))  # SQLite compares text
                .group_by(LLMCall.role, LLMCall.model)
            )).all()
        items = [{"role": r[0], "model": r[1], "calls": r[2], "prompt_tokens": int(r[3] or 0),
                  "completion_tokens": int(r[4] or 0), "cost_usd": round(float(r[5]), 6)}
                 for r in rows]
        today = await self.spent_since(self.day_start())
        return {"since": since.isoformat(), "items": items,
                "total_cost_usd": round(sum(i["cost_usd"] for i in items), 6),
                "today_cost_usd": round(today, 6), "daily_limit_usd": self.daily_usd}


def _uuid(v):
    import uuid
    if v is None or isinstance(v, uuid.UUID):
        return v
    return uuid.UUID(str(v))
