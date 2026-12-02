from coreassistant.memory.extract import Extraction, IntentCandidate, MemoryExtractor
from coreassistant.memory.store import MemoryStore
from coreassistant.tasks.service import TaskService
from tests.memory.test_extract import ScriptedGateway, chat_with


def intent(title, quote, *, explicit=False, conf=0.9, kind="task", due=None):
    return IntentCandidate(kind=kind, title=title, quote=quote, explicit=explicit,
                           confidence=conf, due=due)


async def test_intents_become_tasks_or_suggestions(sessions):
    gw = ScriptedGateway()
    tasks = TaskService(sessions, tz=lambda: "Europe/Moscow")
    ex = MemoryExtractor(sessions, MemoryStore(sessions, gw), gw, tasks=tasks,
                         tz=lambda: "Europe/Moscow")
    await tasks.create("Позвонить в банк")  # already a task: no duplicate suggestion
    cid = await chat_with(sessions, (
        "user", "Запиши: оплатить интернет до 2026-12-10. Ещё надо бы как-нибудь разобрать "
                "гараж. И позвонить в банк. Может, когда-нибудь выучу испанский."),
        ("assistant", "Хорошо."))
    gw.extractions = [Extraction(intents=[
        intent("Оплатить интернет", "оплатить интернет до 2026-12-10", explicit=True,
               due="2026-12-10"),
        intent("Разобрать гараж", "надо бы как-нибудь разобрать гараж", conf=0.7),
        intent("Позвонить в банк", "позвонить в банк", explicit=True),
        intent("Выучить испанский", "когда-нибудь выучу испанский", kind="idea", explicit=True),
        intent("Купить слона", "купить слона", explicit=True),  # not said: dropped
        intent("Помыть", "Хорошо", conf=0.3),  # low confidence: dropped
    ])]
    rep = await ex.extract_chat(cid)
    assert rep.tasks_created == 1 and rep.intents_suggested == 2
    open_titles = {t.title: t for t in await tasks.list_items()}
    assert set(open_titles) == {"Позвонить в банк", "Оплатить интернет"}
    paid = open_titles["Оплатить интернет"]
    assert paid.origin == "intent" and paid.source_chat_id == cid
    assert paid.due_at is not None
    suggested = {i.title for i in await tasks.intents()}
    assert suggested == {"Разобрать гараж", "Выучить испанский"}

    # accept a suggestion -> task; dismiss -> gone from the inbox
    garage = next(i for i in await tasks.intents() if i.title == "Разобрать гараж")
    it = await tasks.decide_intent(garage.id, "accept")
    assert it.status == "accepted" and it.task_id
    spanish = next(i for i in await tasks.intents() if i.title == "Выучить испанский")
    await tasks.decide_intent(spanish.id, "dismiss")
    assert await tasks.intents() == []
    assert "Разобрать гараж" in {t.title for t in await tasks.list_items()}
