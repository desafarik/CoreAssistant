"""Statistics for the admin dashboard.

Aggregation is done in Python over the period's rows: portable between SQLite and
Postgres, and the volumes of a single-user system are small (thousands of rows/month).
"""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from coreassistant.db.models import Chat, LLMCall, Message, Run, RunStep

MAX_ROWS = 100_000


def _pct(values: list[int], p: float) -> int | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, int(round(p * (len(s) - 1))))]


def _aware(dt: datetime, tz: ZoneInfo) -> datetime:
    from datetime import UTC
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).astimezone(tz)


async def dashboard(sessions: async_sessionmaker, tz_name: str, days: int) -> dict:
    tz = ZoneInfo(tz_name)
    today = datetime.now(tz).date()
    first = today - timedelta(days=days - 1)
    since = datetime.combine(first, datetime.min.time(), tzinfo=tz)

    async with sessions() as s:
        calls = (await s.execute(
            select(LLMCall.created_at, LLMCall.role, LLMCall.model, LLMCall.status,
                   LLMCall.cost_usd, LLMCall.prompt_tokens, LLMCall.completion_tokens,
                   LLMCall.latency_ms, LLMCall.ttft_ms, LLMCall.error)
            .where(LLMCall.created_at >= since).limit(MAX_ROWS))).all()
        runs = (await s.execute(
            select(Run.id, Run.created_at, Run.finished_at, Run.status, Run.error, Run.usage,
                   Run.tainted, Run.chat_id)
            .where(Run.created_at >= since).order_by(Run.created_at.desc())
            .limit(MAX_ROWS))).all()
        tool_steps = (await s.execute(
            select(RunStep.data, RunStep.status)
            .where(RunStep.kind == "tool", RunStep.started_at >= since)
            .limit(MAX_ROWS))).all()
        msg_count = await s.scalar(select(func.count(Message.id))
                                   .where(Message.created_at >= since))
        chats_total = await s.scalar(select(func.count(Chat.id)))

    series = {first + timedelta(days=i): {"cost_usd": 0.0, "llm_calls": 0, "runs": 0,
                                          "errors": 0}
              for i in range(days)}
    by_model: dict[tuple, dict] = defaultdict(lambda: {"calls": 0, "errors": 0, "cost_usd": 0.0,
                                                        "prompt_tokens": 0,
                                                        "completion_tokens": 0,
                                                        "ttft": [], "latency": []})
    ttfts, latencies, errors = [], [], []
    for c in calls:
        day = _aware(c.created_at, tz).date()
        cost = float(c.cost_usd or 0)
        if day in series:
            series[day]["cost_usd"] += cost
            series[day]["llm_calls"] += 1
            if c.status != "ok":
                series[day]["errors"] += 1
        m = by_model[(c.role, c.model)]
        m["calls"] += 1
        m["cost_usd"] += cost
        m["prompt_tokens"] += c.prompt_tokens
        m["completion_tokens"] += c.completion_tokens
        if c.status != "ok":
            m["errors"] += 1
            errors.append({"at": c.created_at.isoformat(), "source": f"LLM {c.model}",
                           "message": (c.error or "")[:300]})
        else:
            latencies.append(c.latency_ms)
            m["latency"].append(c.latency_ms)
            if c.ttft_ms is not None:
                ttfts.append(c.ttft_ms)
                m["ttft"].append(c.ttft_ms)

    run_status = Counter()
    durations = []
    for r in runs:
        run_status[r.status] += 1
        day = _aware(r.created_at, tz).date()
        if day in series:
            series[day]["runs"] += 1
        if r.finished_at:
            durations.append(int((r.finished_at - r.created_at).total_seconds() * 1000))
        if r.status == "failed" and r.error:
            errors.append({"at": r.created_at.isoformat(), "source": "Ход",
                           "message": r.error[:300], "run_id": str(r.id)})

    tools = defaultdict(Counter)
    for data, status in tool_steps:
        tools[(data or {}).get("tool", "?")][status] += 1

    total_cost = sum(float(c.cost_usd or 0) for c in calls)
    return {
        "since": since.isoformat(),
        "days": days,
        "totals": {
            "cost_usd": round(total_cost, 6),
            "llm_calls": len(calls),
            "llm_errors": sum(1 for c in calls if c.status != "ok"),
            "prompt_tokens": sum(c.prompt_tokens for c in calls),
            "completion_tokens": sum(c.completion_tokens for c in calls),
            "runs": len(runs),
            "runs_tainted": sum(1 for r in runs if r.tainted),
            "messages": int(msg_count or 0),
            "chats_total": int(chats_total or 0),
            "avg_run_cost_usd": round(total_cost / len(runs), 6) if runs else 0.0,
            "ttft_p50_ms": _pct(ttfts, .5), "ttft_p95_ms": _pct(ttfts, .95),
            "latency_p50_ms": _pct(latencies, .5),
            "run_duration_p50_ms": _pct(durations, .5),
        },
        "runs_by_status": dict(run_status),
        "series": [{"date": d.isoformat(), **{k: round(v, 6) if isinstance(v, float) else v
                                              for k, v in vals.items()}}
                   for d, vals in series.items()],
        "by_model": sorted([
            {"role": role, "model": model, "calls": v["calls"], "errors": v["errors"],
             "cost_usd": round(v["cost_usd"], 6), "prompt_tokens": v["prompt_tokens"],
             "completion_tokens": v["completion_tokens"],
             "ttft_p50_ms": _pct(v["ttft"], .5), "latency_p50_ms": _pct(v["latency"], .5)}
            for (role, model), v in by_model.items()], key=lambda x: -x["cost_usd"]),
        "tools": sorted([{"tool": t, "total": sum(c.values()), **dict(c)}
                         for t, c in tools.items()], key=lambda x: -x["total"]),
        "recent_errors": sorted(errors, key=lambda e: e["at"], reverse=True)[:15],
    }
