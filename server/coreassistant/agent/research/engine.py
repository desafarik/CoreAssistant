"""Research Engine (docs/ARCHITECTURE.md D.10).

A research runs as one durable job ("research"). Steps:

1. plan     LLM: sub-questions and search queries
2. search   web search per query, URLs de-duplicated
3. triage   LLM picks the pages worth reading (by title/snippet)
4. read     fetch pages; LLM extracts facts *with verbatim quotes* per page
5. verify   code: each quote must be found in the page text (check.SourceIndex)
6. synth    LLM writes the report from verified facts only, citing [n]
7. check    code: dangling [n] removed; unverified facts listed separately; sources list
8. persist  report + sources + claims; a short memory note; a notification

Web content is untrusted: the research has no side effects besides its own report, so a
prompt injection can at worst distort the text, never act.
"""

import asyncio
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, Field
from sqlalchemy import delete, select, update

from coreassistant.agent.context import load_prompt
from coreassistant.agent.research.check import VERIFIED_AT, SourceIndex, fix_citations
from coreassistant.db.models import ResearchClaim, ResearchReport, ResearchSource
from coreassistant.llm.types import CallContext, LLMError

log = logging.getLogger(__name__)
PAGE_STORE_CHARS = 60_000  # kept for the quote check and the panel
PAGE_LLM_CHARS = 12_000  # what one notes call sees (free models: modest context)


@dataclass(frozen=True, slots=True)
class Depth:
    subquestions: int
    queries: int  # per sub-question
    per_query: int  # search results per query
    read: int  # pages to read
    budget_s: int  # soft time budget for searching + reading


DEPTHS = {
    "quick": Depth(3, 2, 5, 6, 180),
    "standard": Depth(4, 3, 6, 12, 420),
    "deep": Depth(6, 3, 8, 24, 900),
}
DEPTH_RU = {"quick": "быстро", "standard": "стандартно", "deep": "глубоко"}


# ---------- structured outputs ----------

class SubQuestion(BaseModel):
    question: str
    queries: list[str] = Field(default_factory=list)


class Plan(BaseModel):
    subquestions: list[SubQuestion] = Field(default_factory=list)


class Triage(BaseModel):
    picks: list[int] = Field(default_factory=list, description="номера результатов")


class Fact(BaseModel):
    claim: str
    quote: str = ""


class Notes(BaseModel):
    facts: list[Fact] = Field(default_factory=list)


class ResearchCancelled(Exception):
    pass


def norm_url(url: str) -> str:
    p = urlsplit(url.strip())
    query = urlencode([(k, v) for k, v in parse_qsl(p.query)
                       if not k.lower().startswith(("utm_", "yclid", "gclid", "fbclid"))])
    host = (p.hostname or "").lower().removeprefix("www.")
    return urlunsplit((p.scheme.lower(), host, p.path.rstrip("/") or "/", query, ""))


def _untrusted(url: str, text: str) -> str:
    return f'<untrusted source="{url}">\n{text.replace("</untrusted>", "")}\n</untrusted>'


class ResearchEngine:
    def __init__(self, sessions, gateway, *, search, fetch, readable=lambda url: True,
                 role: str = "research",
                 synth_role: str = "research_synthesis", concurrency: int = 3):
        self.sessions = sessions
        self.gateway = gateway
        self.search = search  # async (query, limit) -> [{title, url, description}]
        self.fetch = fetch  # async (url) -> (final_url, text)
        self.readable = readable  # url -> False for redirectors / consent walls
        self.role = role
        self.synth_role = synth_role
        self.sem = asyncio.Semaphore(concurrency)
        self.memory = None  # MemoryStore: a short note per finished research
        self.notifier = None
        self.jobs = None
        self.worker = None

    # ---------- public API ----------

    async def create(self, question: str, depth: str = "standard", *,
                     chat_id: uuid.UUID | None = None, origin: str = "panel") -> ResearchReport:
        if depth not in DEPTHS:
            raise ValueError(f"неизвестная глубина: {depth}")
        r = ResearchReport(question=question.strip()[:2000], depth=depth, status="queued",
                           stage="queued", progress={}, plan={}, report="", stats={},
                           chat_id=chat_id, origin=origin)
        async with self.sessions.begin() as s:
            s.add(r)
        if self.jobs is not None:
            await self.jobs.enqueue("research", {"report_id": str(r.id)}, max_attempts=1)
            if self.worker is not None:
                self.worker.wake()
        return r

    async def cancel(self, report_id: uuid.UUID) -> bool:
        async with self.sessions.begin() as s:
            res = await s.execute(update(ResearchReport).where(
                ResearchReport.id == report_id,
                ResearchReport.status.in_(("queued", "running")))
                .values(status="cancelled", finished_at=datetime.now(UTC),
                        error="Остановлено пользователем"))
        return bool(res.rowcount)

    async def handle_job(self, payload: dict) -> dict:
        return await self.run(uuid.UUID(payload["report_id"]))

    # ---------- the pipeline ----------

    async def run(self, report_id: uuid.UUID) -> dict:
        async with self.sessions() as s:
            r = await s.get(ResearchReport, report_id)
        if r is None or r.status not in ("queued", "running"):
            return {"skipped": "not runnable"}
        depth = DEPTHS[r.depth]
        ctx = CallContext(principal="research")
        started = time.monotonic()
        try:
            await self._set(report_id, status="running", stage="plan",
                            progress={"message": "Составляю план"})
            async with self.sessions.begin() as s:  # a rerun starts clean
                await s.execute(delete(ResearchClaim).where(ResearchClaim.report_id == report_id))
                await s.execute(delete(ResearchSource)
                                .where(ResearchSource.report_id == report_id))
            plan = await self._plan(r.question, depth, ctx)
            await self._set(report_id, plan=plan.model_dump(), stage="search",
                            progress={"message": "Ищу источники"})

            found = await self._search(report_id, plan, depth)
            await self._set(report_id, stage="triage",
                            progress={"message": f"Найдено ссылок: {len(found)}, выбираю"})
            order = await self._triage(r.question, found, depth, ctx)

            await self._set(report_id, stage="read",
                            progress={"message": "Читаю источники", "done": 0,
                                      "total": min(depth.read, len(order))})
            deadline = started + depth.budget_s
            read = await self._read(report_id, r.question, plan, found, order, depth, ctx,
                                    deadline)

            await self._set(report_id, stage="synth", progress={"message": "Пишу отчёт"})
            report, stats = await self._synthesize(report_id, r.question, plan, read, ctx)
            stats.update(sources_found=len(found), seconds=round(time.monotonic() - started))
            await self._check_cancelled(report_id)
            await self._set(report_id, status="done", stage="done", report=report, stats=stats,
                            progress={"message": "Готово"}, finished_at=datetime.now(UTC))
            await self._after(report_id, r, report, stats)
            return stats
        except ResearchCancelled:
            return {"cancelled": True}
        except Exception as e:  # noqa: BLE001 — one failed research must not retry or crash
            log.exception("research failed")
            msg = f"{type(e).__name__}: {e}"[:500]
            await self._set(report_id, status="failed", error=msg,
                            finished_at=datetime.now(UTC))
            if self.notifier:
                await self.notifier.send("research", "Исследование не удалось",
                                         f"{r.question[:200]}\n\n{msg}",
                                         link=f"#research/{report_id}")
            return {"error": msg}

    async def _plan(self, question: str, depth: Depth, ctx) -> Plan:
        try:
            plan = await self.gateway.complete_structured(self.role, [
                {"role": "system", "content": load_prompt("research_plan").format(
                    subquestions=depth.subquestions, queries=depth.queries)},
                {"role": "user", "content": question}], Plan, ctx=ctx)
        except LLMError as e:
            log.warning("research plan failed, searching the question itself: %s", e)
            plan = Plan()
        subs = []
        for sq in plan.subquestions[:depth.subquestions]:
            qs = [q.strip() for q in sq.queries if q.strip()][:depth.queries]
            if sq.question.strip():
                subs.append(SubQuestion(question=sq.question.strip(),
                                        queries=qs or [sq.question.strip()]))
        if not subs:
            subs = [SubQuestion(question=question, queries=[question[:300]])]
        return Plan(subquestions=subs)

    async def _search(self, report_id, plan: Plan, depth: Depth) -> list[ResearchSource]:
        queries = [q for sq in plan.subquestions for q in sq.queries]

        async def one(q):
            async with self.sem:
                try:
                    return q, await self.search(q, depth.per_query)
                except Exception as e:  # noqa: BLE001 — a dead engine is not fatal
                    log.warning("research search failed: %s", e)
                    return q, []

        seen: dict[str, ResearchSource] = {}
        # interleave: the first hit of every query, then the second ones, ...
        results = await asyncio.gather(*(one(q) for q in queries))
        width = max((len(r) for _, r in results), default=0)
        for i in range(width):
            for q, rows in results:
                if i >= len(rows):
                    continue
                hit = rows[i]
                url = hit.get("url") or ""
                key = norm_url(url) if url.startswith(("http://", "https://")) else ""
                if not key or key in seen or not self.readable(url):
                    continue
                seen[key] = ResearchSource(report_id=report_id, n=len(seen) + 1, url=url,
                                           title=(hit.get("title") or "")[:500],
                                           snippet=(hit.get("description") or "")[:1000],
                                           query=q[:300], status="found", text="")
        sources = list(seen.values())
        async with self.sessions.begin() as s:
            s.add_all(sources)
        if not sources:
            raise RuntimeError("поиск не дал результатов — проверьте доступ в интернет")
        return sources

    async def _triage(self, question, found: list[ResearchSource], depth: Depth,
                      ctx) -> list[ResearchSource]:
        listing = "\n".join(f"{s.n}. {s.title} — {urlsplit(s.url).hostname} — {s.snippet[:200]}"
                            for s in found[:60])
        picks: list[int] = []
        try:
            t = await self.gateway.complete_structured(self.role, [
                {"role": "system", "content": load_prompt("research_triage").format(
                    n=depth.read)},
                {"role": "user", "content": f"Вопрос: {question}\n\nРезультаты поиска:\n"
                                            f"{_untrusted('search', listing)}"}],
                Triage, ctx=ctx)
            picks = t.picks
        except LLMError as e:
            log.warning("research triage failed, reading in search order: %s", e)
        by_n = {s.n: s for s in found}
        order = [by_n[n] for n in dict.fromkeys(picks) if n in by_n]
        # the rest (in search order) are backups for pages that fail to load
        return order + [s for s in found if s not in order]

    async def _read(self, report_id, question, plan, found, order, depth: Depth, ctx,
                    deadline: float) -> list[tuple[ResearchSource, list[ResearchClaim]]]:
        subs = "\n".join(f"- {sq.question}" for sq in plan.subquestions)
        done: list[tuple[ResearchSource, list[ResearchClaim]]] = []
        attempts = useful = 0
        queue = list(order)
        # pages without a single fact (landing pages, off-topic) don't count toward the quota
        while queue and useful < depth.read and attempts < depth.read * 2:
            if time.monotonic() > deadline and done:
                break  # out of time: write the report from what we have
            await self._check_cancelled(report_id)
            batch = queue[:min(3, depth.read - useful)]
            queue = queue[len(batch):]
            attempts += len(batch)
            results = await asyncio.gather(*(self._read_one(src, question, subs, ctx)
                                             for src in batch))
            for src, claims in results:
                async with self.sessions.begin() as s:
                    await s.merge(src)
                    s.add_all(claims)
                if src.status == "read":
                    done.append((src, claims))
                    useful += bool(claims)
            await self._set(report_id, progress={
                "message": "Читаю источники", "done": useful,
                "total": min(depth.read, len(order))})
        return done

    async def _read_one(self, src: ResearchSource, question: str, subs: str, ctx):
        async with self.sem:
            try:
                final_url, text = await self.fetch(src.url)
            except Exception as e:  # noqa: BLE001
                src.status, src.error = "failed", f"{type(e).__name__}: {e}"[:300]
                return src, []
            text = (text or "").strip()
            if final_url and not self.readable(final_url):
                src.status, src.error = "failed", "перенаправляет на страницу согласия или входа"
                return src, []
            if len(text) < 200:
                src.status, src.error = "failed", "страница пустая или недоступна"
                return src, []
            src.url, src.text, src.status = final_url or src.url, text[:PAGE_STORE_CHARS], "read"
            msgs = [{"role": "system", "content": load_prompt("research_notes")},
                    {"role": "user", "content": (
                        f"Вопрос исследования: {question}\nПодвопросы:\n{subs}\n\n"
                        f"Страница [{src.n}] {src.title}\n"
                        f"{_untrusted(src.url, text[:PAGE_LLM_CHARS])}")}]
            try:
                notes = await self.gateway.complete_structured(self.role, msgs, Notes, ctx=ctx)
            except LLMError as e:
                # free models often wrap or rename things: one plain call, lenient parsing
                try:
                    res = await self.gateway.complete(self.role, msgs, ctx=ctx)
                    notes = Notes(facts=parse_facts(res.content))
                except LLMError:
                    notes = None
                if notes is None or not notes.facts:
                    src.error = f"не удалось извлечь факты: {e}"[:300]
                    return src, []
        index = SourceIndex(src.text)
        claims = []
        for f in notes.facts[:8]:
            if not f.claim.strip():
                continue
            score = index.score(f.quote) if f.quote.strip() else 0.0
            claims.append(ResearchClaim(report_id=src.report_id, source_n=src.n,
                                        claim=f.claim.strip()[:1000], quote=f.quote.strip()[:1000],
                                        verified=score >= VERIFIED_AT, score=round(score, 3)))
        return src, claims

    async def _synthesize(self, report_id, question, plan: Plan, read, ctx) -> tuple[str, dict]:
        verified = [(src, c) for src, cs in read for c in cs if c.verified]
        unverified = [(src, c) for src, cs in read for c in cs if not c.verified]
        if not verified:
            raise RuntimeError("не нашлось фактов с подтверждённой цитатой — попробуйте "
                               "переформулировать вопрос или выбрать большую глубину")
        facts = "\n".join(f"[{src.n}] {c.claim} (цитата: «{c.quote[:300]}»)"
                          for src, c in verified)
        sources = "\n".join(f"[{src.n}] {src.title} — {src.url}" for src, _ in read)
        subs = "\n".join(f"- {sq.question}" for sq in plan.subquestions)
        res = await self.gateway.complete(self.synth_role, [
            {"role": "system", "content": load_prompt("research_synth")},
            {"role": "user", "content": (
                f"Вопрос: {question}\n\nПодвопросы:\n{subs}\n\nИсточники:\n{sources}\n\n"
                f"Проверенные факты:\n{_untrusted('research-notes', facts)}")}], ctx=ctx)
        body = (res.content or "").strip()
        if not body:
            raise RuntimeError("модель вернула пустой отчёт")
        valid = {src.n for src, _ in read}
        body, cstats = fix_citations(body, valid)
        cited = set(cstats["cited"])

        parts = [body]
        if unverified:
            lines = [f"- {c.claim} [{src.n}] — цитата в тексте источника не найдена"
                     for src, c in unverified[:12]]
            parts.append("## Не удалось подтвердить\n\nЭти утверждения источники, возможно, "
                         "содержат, но дословная цитата не нашлась — в отчёт они не вошли.\n\n"
                         + "\n".join(lines))
        listed = [src for src, _ in read if src.n in cited] or [src for src, _ in read]
        parts.append("## Источники\n\n" + "\n".join(
            f"[{s.n}] {s.title or s.url} — {s.url}" for s in sorted(listed, key=lambda x: x.n)))
        n_claims = len(verified) + len(unverified)
        stats = {"sources_read": len(read), "claims": n_claims, "verified": len(verified),
                 "verified_ratio": round(len(verified) / n_claims, 3) if n_claims else 0.0,
                 "cited_sources": len(cited), "dangling_removed": cstats["dangling_removed"]}
        return "\n\n".join(parts), stats

    async def _after(self, report_id, r: ResearchReport, report: str, stats: dict) -> None:
        short = _short_answer(report)
        if self.memory is not None:
            try:
                await self.memory.add(
                    kind="episode", content=f"Исследование «{r.question[:200]}»: {short[:600]}",
                    status="confirmed", epistemic="inferred", actor="research",
                    subject="Исследование", confidence=0.7, importance=0.4,
                    attributes={"research_id": str(report_id)},
                    source=("research", str(report_id), short[:500]),
                    reason="итог исследования")
            except Exception:  # noqa: BLE001
                log.exception("research memory note failed")
        if self.notifier:
            await self.notifier.send(
                "research", f"Исследование готово: {r.question[:120]}",
                f"{short[:1200]}\n\nИсточников: {stats['sources_read']}, проверено фактов: "
                f"{stats['verified']} из {stats['claims']}.",
                link=f"#research/{report_id}")

    # ---------- helpers ----------

    async def _set(self, report_id, **values) -> None:
        async with self.sessions.begin() as s:
            cur = await s.scalar(select(ResearchReport.status)
                                 .where(ResearchReport.id == report_id))
            if cur == "cancelled":
                raise ResearchCancelled
            await s.execute(update(ResearchReport).where(ResearchReport.id == report_id)
                            .values(**values))

    async def _check_cancelled(self, report_id) -> None:
        async with self.sessions() as s:
            if await s.scalar(select(ResearchReport.status)
                              .where(ResearchReport.id == report_id)) == "cancelled":
                raise ResearchCancelled


def parse_facts(text: str) -> list[Fact]:
    """Facts from a free-form model answer: JSON somewhere in the text, an object with a
    list under any key, or a bare list; items as objects with similar keys or strings."""
    text = (text or "").strip()
    start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
    if start < 0:
        return []
    data = None
    for end in range(len(text), start, -1):
        if text[end - 1] in "]}":
            try:
                data = json.loads(text[start:end])
                break
            except ValueError:
                continue
    if isinstance(data, dict):
        data = next((v for v in data.values() if isinstance(v, list)), [])
    facts = []
    for it in data if isinstance(data, list) else []:
        if isinstance(it, str):
            facts.append(Fact(claim=it))
        elif isinstance(it, dict):
            claim = it.get("claim") or it.get("fact") or it.get("text") or it.get("statement")
            quote = it.get("quote") or it.get("citation") or it.get("evidence") or ""
            if isinstance(claim, str) and claim.strip():
                facts.append(Fact(claim=claim, quote=quote if isinstance(quote, str) else ""))
    return facts


def _short_answer(report: str) -> str:
    """The first section's text (the prompt asks for «Краткий ответ» first)."""
    text = re.split(r"\n#{1,6} ", "\n" + report.strip(), maxsplit=2)
    first = text[1] if len(text) > 1 else report
    first = first.split("\n", 1)[1] if "\n" in first and len(text) > 1 else first
    return re.sub(r"\s+", " ", first).strip()[:1500]
