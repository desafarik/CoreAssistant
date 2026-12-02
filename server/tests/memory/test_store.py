from datetime import timedelta

import pytest

from coreassistant.memory.store import MemoryStore, now


@pytest.fixture
def store(sessions, fake_gateway):
    return MemoryStore(sessions, fake_gateway)


async def add(store, content, kind="fact", status="confirmed", **kw):
    return await store.add(kind=kind, content=content, status=status,
                           epistemic=kw.pop("epistemic", "user_stated"), actor="test", **kw)


async def test_add_with_source_and_history(store):
    it = await add(store, "Пользователь живёт в Набережных Челнах", kind="profile",
                   source=("message", "chat-1", "я живу в Челнах"))
    assert it.embedding and it.embed_model == "fake/embed"
    item, sources, history = await store.get(it.id)
    assert sources[0].quote == "я живу в Челнах"
    assert [h.op for h in history] == ["add"]


async def test_hybrid_search_semantic_and_lexical(store):
    await add(store, "Пользователь живёт в Набережных Челнах")
    await add(store, "У пользователя кот Барсик")
    await add(store, "Пользователь предпочитает зелёный чай")
    hits = await store.search("В каком городе я живу?", k=3)
    assert "Челнах" in hits[0].item.content
    hits = await store.search("Барсик", k=1)  # pure lexical
    assert "Барсик" in hits[0].item.content and hits[0].fts_rank == 1


async def test_inactive_items_are_not_found(store):
    a = await add(store, "Пользователь ездит на Kia Rio")
    b = await add(store, "Пользователь ездит на Toyota Camry")
    await store.supersede(a.id, b.id, actor="test", reason="сменил машину")
    c = await add(store, "Пользователь на этой неделе в отпуске", kind="context",
                  expires_at=now() - timedelta(minutes=1))
    d = await add(store, "Пользователь не любит машины с вариатором", status="candidate")
    await store.update(d.id, actor="test", op="retract", status="retracted")
    found = {h.item.id for h in await store.search("на какой машине я езжу", k=10)}
    assert b.id in found and a.id not in found and d.id not in found
    assert c.id not in {h.item.id for h in await store.search("отпуск", k=10)}
    assert await store.expire_due() == 1
    item, _, history = await store.get(c.id)
    assert item.status == "expired" and history[-1].op == "expire"


async def test_candidates_rank_below_confirmed(store):
    conf = await add(store, "Пользователь пьёт зелёный чай")
    cand = await add(store, "Пользователь пьёт чай с мятой", status="candidate",
                     epistemic="inferred", confidence=0.6)
    hits = await store.search("что мне попить", k=2)
    assert [h.item.id for h in hits] == [conf.id, cand.id]


async def test_works_without_embeddings_and_backfills(store, fake_gateway):
    fake_gateway.fail = True
    it = await add(store, "У пользователя аллергия на арахис")
    assert it.embedding is None
    assert (await store.search("арахис", k=1))[0].item.id == it.id  # lexical still works
    fake_gateway.fail = False
    assert await store.reembed_missing() == 1
    item, _, _ = await store.get(it.id)
    assert item.embedding and item.embed_model == "fake/embed"


async def test_hard_delete_erases_content_everywhere(store):
    it = await add(store, "Пароль от вайфая — 12345", sensitivity="sensitive",
                   source=("message", "c", "пароль 12345"))
    await store.update(it.id, actor="test", content="Пароль от вайфая — 54321")
    assert await store.hard_delete(it.id, actor="test")
    assert await store.get(it.id) is None
    async with store.sessions() as s:
        from sqlalchemy import select

        from coreassistant.db.models import MemoryHistory, MemorySource
        hist = (await s.execute(select(MemoryHistory).where(
            MemoryHistory.memory_id == it.id))).scalars().all()
        assert [h.op for h in hist] == ["add", "update", "hard_delete"]
        assert all(h.before is None and h.after is None for h in hist)
        assert not (await s.execute(select(MemorySource))).scalars().all()
