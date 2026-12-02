"""Research reports: start, follow progress, read, download, delete."""

import re
import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from coreassistant.api.deps import AuthDevice, State
from coreassistant.api.rest.approvals import actor
from coreassistant.api.rest.tasks import iso
from coreassistant.db.models import ResearchClaim, ResearchReport, ResearchSource
from coreassistant.documents import markdown_to_docx

router = APIRouter(prefix="/api/v1", tags=["research"])


class ResearchIn(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    depth: Literal["quick", "standard", "deep"] = "standard"


def brief(r: ResearchReport) -> dict:
    return {"id": str(r.id), "question": r.question, "depth": r.depth, "status": r.status,
            "stage": r.stage, "progress": r.progress or {}, "stats": r.stats or {},
            "error": r.error, "origin": r.origin,
            "chat_id": str(r.chat_id) if r.chat_id else None,
            "created_at": iso(r.created_at), "finished_at": iso(r.finished_at)}


async def _get(state, report_id: uuid.UUID) -> ResearchReport:
    async with state.sessions() as s:
        r = await s.get(ResearchReport, report_id)
    if r is None:
        raise HTTPException(404, "исследование не найдено")
    return r


@router.post("/research", status_code=201)
async def start_research(body: ResearchIn, state: State, device: AuthDevice):
    r = await state.research.create(body.question, body.depth)
    await state.audit.write(actor(device), "research_start", target=str(r.id),
                            details={"depth": body.depth, "question": body.question[:300]})
    return brief(r)


@router.get("/research")
async def list_research(state: State, _: AuthDevice, limit: int = Query(50, ge=1, le=200)):
    async with state.sessions() as s:
        rows = (await s.execute(select(ResearchReport)
                                .order_by(ResearchReport.created_at.desc())
                                .limit(limit))).scalars().all()
        running = await s.scalar(select(func.count(ResearchReport.id)).where(
            ResearchReport.status.in_(("queued", "running"))))
    return {"items": [brief(r) for r in rows], "running": running or 0}


@router.get("/research/{report_id}")
async def get_research(report_id: uuid.UUID, state: State, _: AuthDevice):
    r = await _get(state, report_id)
    async with state.sessions() as s:
        sources = (await s.execute(select(ResearchSource)
                                   .where(ResearchSource.report_id == report_id)
                                   .order_by(ResearchSource.n))).scalars().all()
        claims = (await s.execute(select(ResearchClaim)
                                  .where(ResearchClaim.report_id == report_id)
                                  .order_by(ResearchClaim.source_n))).scalars().all()
    per_source: dict[int, list] = {}
    for c in claims:
        per_source.setdefault(c.source_n, []).append(c)
    return {**brief(r), "report": r.report, "plan": r.plan or {},
            "sources": [{"n": x.n, "url": x.url, "title": x.title, "snippet": x.snippet,
                         "query": x.query, "status": x.status, "error": x.error,
                         "chars": len(x.text or ""),
                         "claims": len(per_source.get(x.n, [])),
                         "verified": sum(c.verified for c in per_source.get(x.n, []))}
                        for x in sources],
            "claims": [{"source_n": c.source_n, "claim": c.claim, "quote": c.quote,
                        "verified": c.verified, "score": c.score} for c in claims]}


@router.get("/research/{report_id}/download")
async def download_research(report_id: uuid.UUID, state: State, _: AuthDevice,
                            fmt: Literal["md", "docx"] = Query("md", alias="format")):
    r = await _get(state, report_id)
    if r.status != "done":
        raise HTTPException(409, "отчёт ещё не готов")
    name = re.sub(r"[^\w\- ]+", "", r.question)[:60].strip() or "research"
    if fmt == "docx":
        body = markdown_to_docx(r.report, r.question)
        media = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    else:
        body = f"# {r.question}\n\n{r.report}\n"
        media = "text/markdown; charset=utf-8"
    return Response(body, media_type=media, headers={
        "Content-Disposition": f"attachment; filename=research.{fmt}; "
                               f"filename*=UTF-8''{_quote(name)}.{fmt}"})


def _quote(s: str) -> str:
    from urllib.parse import quote
    return quote(s)


@router.post("/research/{report_id}/cancel")
async def cancel_research(report_id: uuid.UUID, state: State, device: AuthDevice):
    await _get(state, report_id)
    if not await state.research.cancel(report_id):
        raise HTTPException(409, "исследование уже завершено")
    await state.audit.write(actor(device), "research_cancel", target=str(report_id))
    return brief(await _get(state, report_id))


@router.delete("/research/{report_id}", status_code=204)
async def delete_research(report_id: uuid.UUID, state: State, device: AuthDevice):
    r = await _get(state, report_id)
    if r.status in ("queued", "running"):
        await state.research.cancel(report_id)
    async with state.sessions.begin() as s:
        await s.execute(delete(ResearchClaim).where(ResearchClaim.report_id == report_id))
        await s.execute(delete(ResearchSource).where(ResearchSource.report_id == report_id))
        await s.execute(delete(ResearchReport).where(ResearchReport.id == report_id))
    await state.audit.write(actor(device), "research_delete", target=str(report_id))
