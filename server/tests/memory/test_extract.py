import uuid

import pytest
from sqlalchemy import select

from coreassistant.db.models import Chat, MemoryItem, Message
from coreassistant.llm.types import LLMError
from coreassistant.memory.extract import (
    Candidate,
    Decision,
    Extraction,
    MemoryExtractor,
    Reconciliation,
    quote_in,
)
from coreassistant.memory.store import MemoryStore
from tests.memory.conftest import FakeGateway


class ScriptedGateway(FakeGateway):
    def __init__(self):
        super().__init__()
        self.extractions: list = []
        self.reconciliations: list = []
        self.structured_calls = 0

    async def complete_structured(self, role, messages, schema, *, ctx=None):
        self.structured_calls += 1
        queue = self.extractions if schema is Extraction else self.reconciliations
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def gw():
    return ScriptedGateway()


@pytest.fixture
def ex(sessions, gw):
    return MemoryExtractor(sessions, MemoryStore(sessions, gw), gw)


async def chat_with(sessions, *pairs) -> uuid.UUID:
    cid = uuid.uuid4()
    async with sessions.begin() as s:
        s.add(Chat(id=cid))
    for role, text in pairs:
        async with sessions.begin() as s:
            s.add(Message(chat_id=cid, role=role, content=text))
    return cid


def cand(content, kind="profile", epistemic="user_stated", conf=0.9, quote="", **kw):
    return Candidate(kind=kind, content=content, epistemic=epistemic, confidence=conf,
                     quote=quote, **kw)


async def items(sessions):
    async with sessions() as s:
        return list((await s.execute(select(MemoryItem).order_by(MemoryItem.created_at))).scalars())


async def test_policy_on_new_candidates(sessions, gw, ex):
    cid = await chat_with(sessions, ("user", "Привет! Я живу в Казани, работаю программистом. "
                                             "На этой неделе я в отпуске."),
                          ("assistant", "Понял."))
    gw.extractions = [Extraction(items=[
        cand("Пользователь живёт в Казани", quote="я живу в Казани"),
        cand("Пользователь работает в Яндексе", quote="работаю в Яндексе"),  # not said
        cand("Пользователь, вероятно, болен диабетом", epistemic="inferred", conf=0.8,
             sensitivity="sensitive"),
        cand("Ок", conf=0.9, quote="Привет"),  # noise: too short
        cand("Пользователь любит джаз", kind="preference", epistemic="inferred", conf=0.2),
        cand("Пользователь в отпуске на этой неделе", kind="context",
             quote="на этой неделе я в отпуске", expires_in_days=5),
    ])]
    rep = await ex.extract_chat(cid)
    got = {i.content: i for i in await items(sessions)}
    assert got["Пользователь живёт в Казани"].status == "confirmed"
    yandex = got["Пользователь работает в Яндексе"]
    assert yandex.status == "candidate" and yandex.epistemic == "inferred"  # quote check
    assert not any("диабет" in c for c in got)  # sensitive guess dropped
    assert not any("джаз" in c for c in got)  # low confidence dropped
    ctx = got["Пользователь в отпуске на этой неделе"]
    assert ctx.status == "confirmed" and ctx.expires_at is not None
    assert rep.added_confirmed == 2 and rep.added_candidates == 1 and len(rep.dropped) == 3
    assert gw.reconciliations == []  # memory was empty: no reconcile call


async def test_reconcile_actions(sessions, gw, ex):
    store = ex.store
    city = await store.add(kind="profile", content="Пользователь живёт в Казани",
                           status="confirmed", epistemic="user_stated", actor="t")
    car = await store.add(kind="profile", content="Пользователь ездит на Kia Rio",
                          status="confirmed", epistemic="user_stated", actor="t")
    tea = await store.add(kind="preference", content="Пользователь пьёт зелёный чай",
                          status="confirmed", epistemic="user_stated", actor="t")
    cid = await chat_with(sessions, ("user", "Да, я живу в Казани. Я продал Kia и теперь езжу "
                                             "на Camry. Иногда пью кофе."))
    gw.extractions = [Extraction(items=[
        cand("Пользователь живёт в Казани", quote="я живу в Казани"),
        cand("Пользователь ездит на Toyota Camry", quote="теперь езжу на Camry"),
        cand("Пользователь пьёт кофе", kind="preference", epistemic="inferred", conf=0.6,
             quote="Иногда пью кофе"),
        cand("Машина пользователя — Lada", quote="нет такой цитаты"),
    ])]
    gw.reconciliations = [Reconciliation(decisions=[
        Decision(index=0, action="duplicate", target_id=str(city.id)),
        Decision(index=1, action="supersede", target_id=str(car.id), reason="сменил машину"),
        Decision(index=2, action="conflict", target_id=str(tea.id)),
        Decision(index=3, action="supersede", target_id=str(uuid.uuid4())),  # hallucinated id
    ])]
    rep = await ex.extract_chat(cid)
    got = {i.content: i for i in await items(sessions)}
    assert len([c for c in got if "Казани" in c]) == 1  # duplicate: no new item
    _, sources, _ = await store.get(city.id)
    assert sources and sources[-1].quote == "я живу в Казани"
    assert got["Пользователь ездит на Kia Rio"].status == "superseded"
    assert got["Пользователь ездит на Kia Rio"].superseded_by == \
        got["Пользователь ездит на Toyota Camry"].id
    coffee = got["Пользователь пьёт кофе"]
    assert coffee.status == "candidate" and coffee.attributes["conflict_with"] == str(tea.id)
    assert got["Пользователь пьёт зелёный чай"].status == "confirmed"  # never overwritten
    assert got["Машина пользователя — Lada"].status == "candidate"  # unknown target -> add
    assert (rep.duplicates, rep.superseded, rep.conflicts) == (1, 1, 1)


async def test_inferred_cannot_supersede_confirmed(sessions, gw, ex):
    old = await ex.store.add(kind="profile", content="Пользователь живёт в Казани",
                             status="confirmed", epistemic="user_stated", actor="t")
    cid = await chat_with(sessions, ("user", "Был в Москве на выходных"))
    gw.extractions = [Extraction(items=[cand("Пользователь живёт в Москве", epistemic="inferred",
                                             conf=0.7, quote="Был в Москве")])]
    gw.reconciliations = [Reconciliation(decisions=[
        Decision(index=0, action="supersede", target_id=str(old.id))])]
    await ex.extract_chat(cid)
    got = {i.content: i for i in await items(sessions)}
    assert got["Пользователь живёт в Казани"].status == "confirmed"
    assert got["Пользователь живёт в Москве"].status == "candidate"


async def test_progress_marker_and_errors(sessions, gw, ex):
    cid = await chat_with(sessions, ("user", "Я живу в Казани"))
    gw.extractions = [LLMError("model down")]
    rep = await ex.extract_chat(cid)
    assert rep.error and await ex.pending_chats() == [cid]  # will retry
    gw.extractions = [Extraction(items=[])]
    await ex.extract_chat(cid)
    calls = gw.structured_calls
    await ex.extract_chat(cid)  # nothing new
    assert gw.structured_calls == calls
    # a chat deleted before its delayed extraction: done, not an error to retry
    rep = await ex.extract_chat(uuid.uuid4())
    assert rep.error is None and rep.dropped == ["chat deleted"]


def test_quote_matching():
    assert quote_in("я живу в Казани", "Привет! Я живу в  Казани, да.")
    assert quote_in("ёлку", "Купил елку")
    assert not quote_in("работаю в Яндексе", "Я работаю программистом")
    assert not quote_in("", "что угодно")
