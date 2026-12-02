import uuid

import pytest
from sqlalchemy import select

from coreassistant.db.engine import make_engine, make_sessionmaker
from coreassistant.db.models import Base, Schedule
from coreassistant.monitors.service import (
    MonitorService,
    Verdict,
    diff_lines,
    normalize,
    select_text,
)
from coreassistant.tools.builtin import monitor_tools
from coreassistant.tools.spec import ToolContext

URL = "https://shop.example/lonax"


class Notifier:
    def __init__(self):
        self.sent = []

    async def send(self, kind, title, body, link=None, data=None):
        self.sent.append((kind, title, body))


class Gateway:
    def __init__(self):
        self.verdicts = []
        self.calls = []

    async def complete_structured(self, role, messages, model, ctx=None):
        self.calls.append((role, messages, ctx))
        return self.verdicts.pop(0)


class Jobs:
    def __init__(self):
        self.queued = []

    async def enqueue(self, kind, payload, dedupe_key=None):
        self.queued.append((kind, payload))


class Pages:
    def __init__(self):
        self.html = "<html><body><h1>Lonax</h1><p class='price'>12 000 ₽</p></body></html>"
        self.error = None

    async def __call__(self, url):
        if self.error:
            raise self.error
        return url, self.html


@pytest.fixture
async def env(tmp_path):
    engine = make_engine(f"sqlite+aiosqlite:///{(tmp_path / 'm.db').as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    pages, notifier, gw, jobs, mail = Pages(), Notifier(), Gateway(), Jobs(), []

    async def mail_search(query, limit):
        return list(mail)

    svc = MonitorService(make_sessionmaker(engine), tz=lambda: "Europe/Moscow", notifier=notifier,
                         gateway=gw, fetch_page=pages, mail_search=mail_search)
    svc.jobs = jobs
    yield svc, pages, notifier, gw, jobs, mail
    await engine.dispose()


def test_helpers():
    assert normalize("  a \n\n a\r\n b   c \n") == ["a", "b c"]
    assert diff_lines(["a", "b"], ["a", "c"]) == (["c"], ["b"])
    html = "<div><p class='price'>10 ₽</p><p>x</p></div>"
    assert select_text(html, ".price") == "10 ₽"
    with pytest.raises(ValueError, match="ничего не нашёл"):
        select_text(html, ".nope")


async def test_validation(env):
    svc = env[0]
    for kind, cfg, interval in [("page", {"url": "ftp://x"}, 60), ("mail", {}, 60),
                                ("rss", {"url": URL}, 60), ("page", {"url": URL}, 5)]:
        with pytest.raises(ValueError):
            await svc.create("t", kind, cfg, interval)


async def test_create_schedules_and_queues_first_check(env):
    svc, _, _, _, jobs, _ = env
    m = await svc.create("", "page", {"url": URL, "condition": " ", "selector": ".price"}, 30)
    assert m.title == URL and m.config == {"url": URL, "selector": ".price"}
    assert jobs.queued == [("monitor", {"target_id": str(m.id)})]
    async with svc.sessions() as s:
        sch = (await s.execute(select(Schedule))).scalar_one()
    assert sch.kind == "monitor" and sch.spec == {"type": "interval", "minutes": 30}
    [d] = await svc.list_items()
    assert d["next_check_at"] and d["last_status"] == "new"

    await svc.update(m.id, enabled=False)
    async with svc.sessions() as s:
        assert (await s.execute(select(Schedule))).first() is None
    assert (await svc.check(m.id)) == {"skipped": "disabled or deleted"}
    assert await svc.delete(m.id) and not await svc.delete(m.id)


async def test_page_without_condition_reports_changed_lines(env):
    svc, pages, notifier, gw, _, _ = env
    m = await svc.create("Матрас", "page", {"url": URL})
    assert (await svc.check(m.id))["status"] == "baseline"
    assert (await svc.check(m.id))["status"] == "unchanged"
    pages.html = pages.html.replace("12 000", "9 900")
    r = await svc.check(m.id)
    assert r == {"status": "notified", "notified": True, "llm_calls": 0}
    [(kind, title, body)] = notifier.sent
    assert kind == "monitor" and title == "Изменилось: Матрас"
    assert "+ 9 900 ₽" in body and "− 12 000 ₽" in body and URL in body
    assert gw.calls == []
    m = await svc.get(m.id)
    assert m.checks == 3 and m.last_changed_at and m.last_notified_at


async def test_page_condition_judged_only_on_change(env):
    svc, pages, notifier, gw, _, _ = env
    m = await svc.create("Матрас", "page", {"url": URL, "condition": "цена ниже 10 000 ₽",
                                             "selector": ".price"})
    gw.verdicts = [Verdict(met=False, value="12 000 ₽", message="Цена 12 000 ₽")]
    assert (await svc.check(m.id))["status"] == "baseline"
    assert (await svc.check(m.id))["status"] == "unchanged"  # no LLM when nothing changed
    assert len(gw.calls) == 1
    role, messages, ctx = gw.calls[0]
    assert role == "monitor" and ctx.principal == f"monitor:{m.id}"
    assert "цена ниже 10 000 ₽" in messages[0]["content"]
    assert messages[1]["content"].startswith("<<<DATA") and "12 000" in messages[1]["content"]

    pages.html = pages.html.replace("12 000", "9 900")
    gw.verdicts = [Verdict(met=True, value="9 900 ₽", message="Цена упала до 9 900 ₽")]
    r = await svc.check(m.id)
    assert r == {"status": "notified", "notified": True, "llm_calls": 1}
    assert "+ 9 900 ₽" in gw.calls[1][1][1]["content"]
    [(_, title, body)] = notifier.sent
    assert title == "Условие выполнено: Матрас" and "9 900" in body

    # still met with the same value → no repeat; a new lower value → notify again
    pages.html = pages.html.replace("<h1>", "<h1>!")  # outside the selector: unchanged
    assert (await svc.check(m.id))["status"] == "unchanged"
    pages.html = pages.html.replace("9 900", "9 500")
    gw.verdicts = [Verdict(met=True, value="9 500 ₽", message="9 500 ₽")]
    assert (await svc.check(m.id))["notified"] is True
    assert len(notifier.sent) == 2
    [d] = await svc.list_items()
    assert d["met"] is True and d["value"] == "9 500 ₽" and d["llm_calls"] == 3


async def test_condition_already_met_on_first_check(env):
    svc, _, notifier, gw, _, _ = env
    m = await svc.create("t", "page", {"url": URL, "condition": "есть цена"})
    gw.verdicts = [Verdict(met=True, value="12 000 ₽", message="Цена есть")]
    assert (await svc.check(m.id))["status"] == "notified"
    assert notifier.sent[0][1] == "Условие уже выполняется: t"


async def test_config_change_resets_baseline(env):
    svc, _, _, _, jobs, _ = env
    m = await svc.create("t", "page", {"url": URL})
    await svc.check(m.id)
    m = await svc.update(m.id, config={"url": URL + "?v=2"})
    assert m.last_status == "new" and m.state == {} and len(jobs.queued) == 2
    assert (await svc.check(m.id))["status"] == "baseline"


async def test_errors_alert_once_after_three(env):
    svc, pages, notifier, _, _, _ = env
    m = await svc.create("t", "page", {"url": URL})
    pages.error = ConnectionError("timeout")
    for _ in range(4):
        r = await svc.check(m.id)
    assert r == {"status": "error", "error": "ConnectionError: timeout"}
    assert len(notifier.sent) == 1 and "не работает" in notifier.sent[0][1]
    pages.error = None
    assert (await svc.check(m.id))["status"] == "baseline"
    m = await svc.get(m.id)
    assert m.error_count == 0 and m.last_error is None

    m2 = await svc.create("bad", "page", {"url": URL, "selector": ".nope"})
    r = await svc.check(m2.id)
    assert r["status"] == "error" and "ничего не нашёл" in r["error"]


async def test_mail_monitor(env):
    svc, _, notifier, gw, _, mail = env
    mail.append({"id": "a", "from": "HR", "subject": "Старое"})
    m = await svc.create("Челны-Холод", "mail", {"query": "Челны-Холод"})
    assert (await svc.check(m.id))["status"] == "baseline"
    assert (await svc.check(m.id))["status"] == "unchanged"
    mail.insert(0, {"id": "b", "from": "HR <hr@x.ru>", "subject": "Приглашение"})
    assert (await svc.check(m.id))["status"] == "notified"
    [(_, title, body)] = notifier.sent
    assert title == "Новое письмо: Челны-Холод" and "Приглашение" in body
    assert "Старое" not in body and gw.calls == []


async def test_tools(env):
    svc = env[0]
    create, list_, delete = monitor_tools.tools(svc)
    ctx = ToolContext(run_id=None, principal="secretary", workspace=None)
    r = await create.invoke({"kind": "page", "title": "Матрас", "url": URL,
                          "condition": "цена ниже 10 000 ₽"}, ctx)
    assert not r.is_error and "цена ниже 10 000 ₽" in r.content
    r = await create.invoke({"kind": "page", "title": "x", "url": "nope"}, ctx)
    assert r.is_error
    r = await list_.invoke({}, ctx)
    assert "Матрас" in r.content and URL in r.content
    mid = (await svc.list_items())[0]["id"]
    assert (await delete.invoke({"monitor_id": "bad"}, ctx)).is_error
    assert not (await delete.invoke({"monitor_id": mid}, ctx)).is_error
    assert (await list_.invoke({}, ctx)).content == "Слежений нет."
    assert await svc.get(uuid.UUID(mid)) is None
