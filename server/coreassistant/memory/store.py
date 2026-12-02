"""Memory store: items with status/epistemic/provenance/time, history, hybrid search.

docs/ARCHITECTURE.md D.5. Search = vector (pgvector, cosine) + lexical (Postgres FTS
with russian morphology) fused with Reciprocal Rank Fusion; on SQLite (tests) the same
is computed in Python. Superseded / retracted / expired items are never returned.
"""

import math
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from coreassistant.db.models import MemoryHistory, MemoryItem, MemorySource
from coreassistant.llm.gateway import Gateway
from coreassistant.llm.types import CallContext, LLMError

KINDS = ("profile", "preference", "behavior", "fact", "project_note", "decision",
         "commitment", "context", "episode")
ACTIVE = ("confirmed", "candidate")
STATUSES = ("candidate", "confirmed", "superseded", "retracted", "expired")
RRF_K = 60
POOL = 30
_WORD = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)
_STOP = {"как", "что", "где", "когда", "какой", "какая", "какие", "какую", "мой", "моя", "мое",
         "моё", "мои", "моего", "моей", "моих", "мне", "меня", "я", "ты", "у", "в", "на", "и",
         "а", "по", "с", "к", "о", "об", "из", "за", "для", "это", "the", "is", "of", "a"}


def now() -> datetime:
    return datetime.now(UTC)


def snapshot(item: MemoryItem) -> dict:
    return {"kind": item.kind, "content": item.content, "status": item.status,
            "epistemic": item.epistemic, "confidence": item.confidence,
            "sensitivity": item.sensitivity, "subject": item.subject}


def _stems(s: str) -> set[str]:
    return {w.lower()[:5] for w in _WORD.findall(s or "") if len(w) > 2 and w.lower() not in _STOP}


def _cos(a: list[float], b: list[float]) -> float:
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b, strict=False)) / (na * nb) if na and nb else 0.0


@dataclass(slots=True)
class Hit:
    item: MemoryItem
    score: float
    vec_rank: int | None = None
    fts_rank: int | None = None


class MemoryStore:
    def __init__(self, sessions: async_sessionmaker, gateway: Gateway | None):
        self.sessions = sessions
        self.gateway = gateway

    @property
    def _pg(self) -> bool:
        return self.sessions.kw["bind"].dialect.name == "postgresql"

    async def embed(self, texts: list[str]) -> tuple[list[list[float]] | None, str | None]:
        """Embeddings are best-effort: without them items are still found lexically and
        get vectors later (reembed_missing)."""
        if not self.gateway or not self.gateway.embed_model or not texts:
            return None, None
        try:
            vectors, model = await self.gateway.embed(texts, ctx=CallContext(principal="memory"))
            return vectors, model
        except (LLMError, OSError, KeyError, TypeError, ValueError):
            return None, None  # lexical search still works; vectors are backfilled later

    # ---------- writes ----------

    async def add(self, *, kind: str, content: str, status: str, epistemic: str, actor: str,
                  confidence: float = 1.0, subject: str = "", sensitivity: str = "normal",
                  attributes: dict | None = None, expires_at: datetime | None = None,
                  valid_from: datetime | None = None, source: tuple | None = None,
                  reason: str = "", importance: float = 0.5) -> MemoryItem:
        if kind not in KINDS:
            raise ValueError(f"unknown memory kind: {kind}")
        vectors, model = await self.embed([content])
        item = MemoryItem(kind=kind, content=content.strip(), subject=subject[:200],
                          attributes=attributes or {}, status=status, epistemic=epistemic,
                          confidence=confidence, sensitivity=sensitivity, valid_from=valid_from,
                          expires_at=expires_at, importance=importance,
                          embedding=vectors[0] if vectors else None, embed_model=model)
        async with self.sessions.begin() as s:
            s.add(item)
            await s.flush()
            if source:
                s.add(MemorySource(memory_id=item.id, source_type=source[0],
                                   source_ref=str(source[1] or "")[:300], quote=source[2] or ""))
            s.add(MemoryHistory(memory_id=item.id, op="add", after=snapshot(item), actor=actor,
                                reason=reason))
        return item

    async def update(self, item_id: uuid.UUID, *, actor: str, reason: str = "",
                     op: str = "update", **fields) -> MemoryItem:
        allowed = {"content", "kind", "status", "epistemic", "confidence", "sensitivity",
                   "subject", "attributes", "expires_at", "valid_to", "superseded_by",
                   "importance"}
        if bad := set(fields) - allowed:
            raise ValueError(f"cannot update: {bad}")
        if "kind" in fields and fields["kind"] not in KINDS:
            raise ValueError(f"unknown memory kind: {fields['kind']}")
        if "status" in fields and fields["status"] not in STATUSES:
            raise ValueError(f"unknown status: {fields['status']}")
        new_vec = None
        if "content" in fields:
            fields["content"] = fields["content"].strip()
            vectors, model = await self.embed([fields["content"]])
            new_vec = (vectors[0], model) if vectors else (None, None)
        async with self.sessions.begin() as s:
            item = await s.get(MemoryItem, item_id)
            if item is None:
                raise LookupError("memory not found")
            before = snapshot(item)
            for k, v in fields.items():
                setattr(item, k, v)
            if new_vec is not None:
                item.embedding, item.embed_model = new_vec
            item.updated_at = now()
            s.add(MemoryHistory(memory_id=item.id, op=op, before=before, after=snapshot(item),
                                actor=actor, reason=reason))
        return item

    async def add_source(self, item_id: uuid.UUID, source: tuple) -> None:
        async with self.sessions.begin() as s:
            s.add(MemorySource(memory_id=item_id, source_type=source[0],
                               source_ref=str(source[1] or "")[:300], quote=source[2] or ""))

    async def supersede(self, old_id: uuid.UUID, new_id: uuid.UUID, *, actor: str,
                        reason: str = "") -> None:
        await self.update(old_id, actor=actor, reason=reason, op="supersede",
                          status="superseded", valid_to=now(), superseded_by=new_id)

    async def hard_delete(self, item_id: uuid.UUID, *, actor: str) -> bool:
        """Right to be forgotten: content, vector and sources are removed; history keeps
        only the fact of deletion (no content)."""
        async with self.sessions.begin() as s:
            item = await s.get(MemoryItem, item_id)
            if item is None:
                return False
            await s.delete(item)
            await s.execute(update(MemoryHistory).where(MemoryHistory.memory_id == item_id)
                            .values(before=None, after=None))
            s.add(MemoryHistory(memory_id=item_id, op="hard_delete", actor=actor,
                                reason="удалено навсегда"))
        return True

    async def touch(self, ids: list[uuid.UUID]) -> None:
        if not ids:
            return
        async with self.sessions.begin() as s:
            await s.execute(update(MemoryItem).where(MemoryItem.id.in_(ids)).values(
                access_count=MemoryItem.access_count + 1, last_accessed_at=now()))

    # ---------- reads ----------

    async def get(self, item_id: uuid.UUID) -> tuple[MemoryItem, list[MemorySource],
                                                     list[MemoryHistory]] | None:
        async with self.sessions() as s:
            item = await s.get(MemoryItem, item_id)
            if item is None:
                return None
            sources = (await s.execute(select(MemorySource).where(
                MemorySource.memory_id == item_id).order_by(MemorySource.id))).scalars().all()
            history = (await s.execute(select(MemoryHistory).where(
                MemoryHistory.memory_id == item_id).order_by(MemoryHistory.id))).scalars().all()
        return item, list(sources), list(history)

    def _live(self, q, statuses=ACTIVE, kinds=None):
        t = now()
        q = q.where(MemoryItem.status.in_(statuses),
                    or_(MemoryItem.expires_at.is_(None), MemoryItem.expires_at > t),
                    or_(MemoryItem.valid_to.is_(None), MemoryItem.valid_to > t))
        if kinds:
            q = q.where(MemoryItem.kind.in_(kinds))
        return q

    async def list_items(self, *, kind: str | None = None, status: str | None = None,
                   limit: int = 100, offset: int = 0) -> list[MemoryItem]:
        async with self.sessions() as s:
            q = select(MemoryItem)
            if kind:
                q = q.where(MemoryItem.kind == kind)
            if status:
                q = q.where(MemoryItem.status == status)
            q = q.order_by(MemoryItem.updated_at.desc()).offset(offset).limit(limit)
            return list((await s.execute(q)).scalars())

    async def pinned(self, kinds: tuple, limit: int = 40) -> list[MemoryItem]:
        """Confirmed, currently valid items that always go into the context."""
        async with self.sessions() as s:
            q = self._live(select(MemoryItem), ("confirmed",), kinds)
            q = q.order_by(MemoryItem.importance.desc(), MemoryItem.updated_at.desc()).limit(limit)
            return list((await s.execute(q)).scalars())

    async def counts(self) -> dict:
        async with self.sessions() as s:
            rows = (await s.execute(select(MemoryItem.status, func.count(MemoryItem.id))
                                    .group_by(MemoryItem.status))).all()
        return {st: n for st, n in rows}

    async def search(self, query: str, *, k: int = 8, kinds: tuple | None = None,
                     statuses: tuple = ACTIVE, exclude: set | None = None) -> list[Hit]:
        query = (query or "").strip()
        if not query:
            return []
        exclude = exclude or set()
        vectors, model = await self.embed([query])
        qvec = vectors[0] if vectors else None
        if self._pg:
            vec_ids, fts_ids = await self._search_pg(query, qvec, model, statuses, kinds)
        else:
            vec_ids, fts_ids = await self._search_py(query, qvec, model, statuses, kinds)
        scores: dict[uuid.UUID, list] = {}
        for rank, i in enumerate(vec_ids):
            scores.setdefault(i, [0.0, None, None])
            scores[i][0] += 1 / (RRF_K + rank + 1)
            scores[i][1] = rank + 1
        for rank, i in enumerate(fts_ids):
            scores.setdefault(i, [0.0, None, None])
            scores[i][0] += 1 / (RRF_K + rank + 1)
            scores[i][2] = rank + 1
        ids = [i for i in scores if i not in exclude]
        if not ids:
            return []
        async with self.sessions() as s:
            items = {it.id: it for it in (await s.execute(
                select(MemoryItem).where(MemoryItem.id.in_(ids)))).scalars()}
        hits = []
        for i in ids:
            it = items.get(i)
            if it is None:
                continue
            weight = 1.0 if it.status == "confirmed" else 0.6
            sc, vr, fr = scores[i]
            hits.append(Hit(it, sc * weight, vr, fr))
        hits.sort(key=lambda h: -h.score)
        return hits[:k]

    async def _search_pg(self, query, qvec, model, statuses, kinds):
        where = ["status = ANY(:statuses)", "(expires_at IS NULL OR expires_at > now())",
                 "(valid_to IS NULL OR valid_to > now())"]
        params: dict = {"statuses": list(statuses), "pool": POOL}
        if kinds:
            where.append("kind = ANY(:kinds)")
            params["kinds"] = list(kinds)
        cond = " AND ".join(where)
        async with self.sessions() as s:
            vec_ids = []
            if qvec is not None:
                vec = "[" + ",".join(f"{x:.7g}" for x in qvec) + "]"
                rows = await s.execute(text(
                    f"SELECT id FROM memory_items WHERE {cond} AND embed_model = :model "
                    "AND embedding IS NOT NULL ORDER BY embedding <=> CAST(:qv AS vector) "
                    "LIMIT :pool"), {**params, "model": model, "qv": vec})
                vec_ids = [r[0] for r in rows]
            words = [w for w in _WORD.findall(query.lower()) if w not in _STOP and len(w) > 1]
            fts_ids = []
            if words:
                tsq = " | ".join(dict.fromkeys(words))
                rows = await s.execute(text(
                    f"SELECT id FROM memory_items WHERE {cond} AND "
                    "to_tsvector('russian', content) @@ to_tsquery('russian', :tsq) "
                    "ORDER BY ts_rank_cd(to_tsvector('russian', content), "
                    "to_tsquery('russian', :tsq)) DESC LIMIT :pool"), {**params, "tsq": tsq})
                fts_ids = [r[0] for r in rows]
        return vec_ids, fts_ids

    async def _search_py(self, query, qvec, model, statuses, kinds):
        async with self.sessions() as s:
            rows = (await s.execute(self._live(select(MemoryItem), statuses, kinds))).scalars()
            items = list(rows)
        vec_ids = []
        if qvec is not None:
            scored = [(it.id, _cos(qvec, it.embedding)) for it in items
                      if it.embedding and it.embed_model == model]
            vec_ids = [i for i, _ in sorted(scored, key=lambda x: -x[1])[:POOL]]
        q = _stems(query)
        lex = [(it.id, len(q & _stems(it.content))) for it in items] if q else []
        fts_ids = [i for i, n in sorted(lex, key=lambda x: -x[1]) if n > 0][:POOL]
        return vec_ids, fts_ids

    # ---------- maintenance ----------

    async def reembed_missing(self, limit: int = 256) -> int:
        """Embed items without a vector of the current model (new model / outages)."""
        model = self.gateway.embed_model if self.gateway else None
        if not model:
            return 0
        async with self.sessions() as s:
            items = list((await s.execute(select(MemoryItem).where(
                MemoryItem.status.in_(ACTIVE),
                or_(MemoryItem.embed_model.is_(None), MemoryItem.embed_model != model))
                .limit(limit))).scalars())
        done = 0
        for i in range(0, len(items), 32):
            batch = items[i:i + 32]
            vectors, used = await self.embed([it.content for it in batch])
            if not vectors:
                break
            async with self.sessions.begin() as s:
                for it, vec in zip(batch, vectors, strict=True):
                    await s.execute(update(MemoryItem).where(MemoryItem.id == it.id)
                                    .values(embedding=vec, embed_model=used))
            done += len(batch)
        return done

    async def expire_due(self, actor: str = "system:consolidation") -> int:
        async with self.sessions() as s:
            ids = list((await s.execute(select(MemoryItem.id).where(
                MemoryItem.status.in_(ACTIVE), MemoryItem.expires_at.is_not(None),
                MemoryItem.expires_at <= now()))).scalars())
        for i in ids:
            await self.update(i, actor=actor, op="expire", status="expired",
                              reason="истёк срок актуальности")
        return len(ids)
