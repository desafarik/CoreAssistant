import asyncio
import json
import time

import pytest

from coreassistant.agent.research.check import fix_citations, quote_score
from coreassistant.agent.research.engine import norm_url
from tests.api.conftest import send, wait_run

FACT = ("Столица Франции — Париж, крупнейший город страны с населением более двух "
        "миллионов человек в пределах административных границ.")
PAGE = "Заголовок страницы\n\n" + "Вводный текст о географии Европы. " * 10 + FACT


def page(n: int) -> str:
    return PAGE + f"\nУникальная часть страницы номер {n}."


# ---------- deterministic checks ----------

def test_quote_score_tolerates_formatting_not_paraphrase():
    text = "Он сказал: «Столица Франции —\nПариж», и ушёл. Население: 2,1 млн."
    assert quote_score('столица франции - париж" и ушел', text) == 1.0
    assert quote_score("Столица Франции — Париж", text) == 1.0
    assert quote_score("главный город Франции называется Париж", text) < 0.5
    assert quote_score("", text) == 0.0
    assert quote_score("Лион", text) == 0.0


def test_fix_citations():
    fixed, st = fix_citations("Париж [1]. Лион [7]. Оба [1, 2] и [2][9] .", {1, 2})
    assert fixed == "Париж [1]. Лион. Оба [1][2] и [2]."
    assert st == {"cited": [1, 2], "dangling_removed": 2}


def test_parse_facts_is_lenient():
    from coreassistant.agent.research.engine import parse_facts
    text = ('Вот факты:\n```json\n{"items": [{"fact": "Париж — столица", "citation": "x y"},'
            ' "просто строка", {"nope": 1}]}\n```')
    facts = parse_facts(text)
    assert [(f.claim, f.quote) for f in facts] == [("Париж — столица", "x y"),
                                                   ("просто строка", "")]
    assert parse_facts("[]") == [] and parse_facts("нет фактов") == []


def test_norm_url():
    assert norm_url("https://WWW.Site.ru/a/?utm_source=x&id=1#top") == "https://site.ru/a?id=1"


# ---------- the pipeline ----------

@pytest.fixture
def rclient(make_client):
    c = make_client(worker_tick_s=0.2)
    eng = c.app.state.core.research
    eng.fetched = []

    async def search(q, limit):
        base = "en" if "capital" in q else "ru"
        return [{"title": f"Столица Франции {base} {i}", "url": f"https://{base}{i}.test/p",
                 "description": "Париж"} for i in range(1, 3)] + [
            {"title": "Дубль", "url": "https://www.ru1.test/p/?utm_source=x"}]

    async def fetch(url):
        eng.fetched.append(url)
        if "en2" in url:
            raise OSError("connection reset")
        return url, page(len(eng.fetched))

    eng.search, eng.fetch = search, fetch
    return c


def wait_research(c, rid, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = c.get(f"/api/v1/research/{rid}").json()
        if r["status"] in ("done", "failed", "cancelled"):
            return r
        time.sleep(0.1)
    raise AssertionError(f"research did not finish: {r['status']} {r['progress']}")


def script_research(llm):
    llm.script = [
        ("text", json.dumps({"subquestions": [
            {"question": "Какая столица у Франции?", "queries": ["столица франции",
                                                                 "france capital"]}]})),
        ("text", json.dumps({"picks": [4, 2, 1]})),  # 4 = en2.test: fails, backups follow
    ]
    notes = json.dumps({"facts": [
        {"claim": "Столица Франции — Париж", "quote": FACT[:80]},
        {"claim": "В Париже 40 миллионов жителей",
         "quote": "население Парижа составляет сорок миллионов человек"}]})
    llm.default = ("text", notes)


def test_research_report_checks(rclient, llm):
    c = rclient
    script_research(llm)
    eng = c.app.state.core.research
    synth = ("## Краткий ответ\n\nСтолица Франции — Париж [1]. По другим данным — Лион [42].\n\n"
             "## Подробно\n\nПариж — крупнейший город [1][3].")
    orig = eng._synthesize

    async def synth_with_text(*a, **kw):
        llm.script = [("text", synth)]
        return await orig(*a, **kw)
    eng._synthesize = synth_with_text

    rid = c.post("/api/v1/research", json={"question": "Какая столица у Франции?",
                                           "depth": "quick"}).json()["id"]
    rep = wait_research(c, rid)
    assert rep["status"] == "done", rep["error"]
    text = rep["report"]
    assert "[42]" not in text and "Лион." in text  # dangling citation removed
    assert "## Не удалось подтвердить" in text and "40 миллионов" in text
    assert "## Источники" in text
    st = rep["stats"]
    assert st["dangling_removed"] == 1 and st["verified"] >= 1
    assert 0 < st["verified_ratio"] < 1

    by_status = {s["url"]: s["status"] for s in rep["sources"]}
    assert by_status["https://en2.test/p"] == "failed"
    assert sum(1 for v in by_status.values() if v == "read") == 3
    assert len(rep["sources"]) == 4  # the utm duplicate of ru1 was merged
    assert any(cl["verified"] for cl in rep["claims"])
    assert not all(cl["verified"] for cl in rep["claims"])

    md = c.get(f"/api/v1/research/{rid}/download")
    assert md.status_code == 200 and md.text.startswith("# Какая столица")
    docx = c.get(f"/api/v1/research/{rid}/download?format=docx")
    assert docx.status_code == 200 and docx.content.startswith(b"PK")
    assert "wordprocessingml" in docx.headers["content-type"]
    assert ".docx" in docx.headers["content-disposition"]
    from coreassistant.documents import docx_text
    assert "Какая столица" in docx_text(docx.content)
    assert c.get(f"/api/v1/research/{rid}/download?format=pdf").status_code == 422
    notes = c.get("/api/v1/notifications").json()["items"]
    assert any(n["kind"] == "research" and n["link"] == f"#research/{rid}" for n in notes)
    lst = c.get("/api/v1/research").json()
    assert lst["items"][0]["id"] == rid and lst["running"] == 0

    assert c.delete(f"/api/v1/research/{rid}").status_code == 204
    assert c.get(f"/api/v1/research/{rid}").status_code == 404


def test_research_cancel(rclient, llm):
    c = rclient
    eng = c.app.state.core.research

    async def slow_search(q, limit):
        await asyncio.sleep(3)
        return []
    eng.search = slow_search
    rid = c.post("/api/v1/research", json={"question": "долгий вопрос"}).json()["id"]
    deadline = time.monotonic() + 5
    while c.get(f"/api/v1/research/{rid}").json()["status"] != "running":
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert c.post(f"/api/v1/research/{rid}/cancel").json()["status"] == "cancelled"
    time.sleep(3.5)
    assert c.get(f"/api/v1/research/{rid}").json()["status"] == "cancelled"
    assert c.post(f"/api/v1/research/{rid}/cancel").status_code == 409


def test_research_failure_is_reported(rclient, llm):
    c = rclient
    eng = c.app.state.core.research

    async def nothing(q, limit):
        return []
    eng.search = nothing
    rid = c.post("/api/v1/research", json={"question": "вопрос без ответа"}).json()["id"]
    rep = wait_research(c, rid)
    assert rep["status"] == "failed" and "поиск не дал результатов" in rep["error"]


def test_assistant_starts_research_from_chat(rclient, llm):
    c = rclient
    llm.script = [("tool", "research__start", {"question": "Сравни тарифы мобильной связи",
                                               "depth": "quick"}),
                  ("text", "Запустил исследование, пришлю результат.")]
    chat = c.post("/api/v1/chats", json={}).json()["id"]
    run = wait_run(c, send(c, chat, "исследуй тарифы мобильной связи")["run_id"])
    assert run["status"] == "succeeded"
    [r] = c.get("/api/v1/research").json()["items"]
    assert r["origin"] == "chat" and r["chat_id"] == chat and r["depth"] == "quick"
    wait_research(c, r["id"])

    llm.script = [("tool", "research__get", {}), ("text", "Вот статус.")]
    wait_run(c, send(c, chat, "что там с исследованием?")["run_id"])
    tool_msg = llm.requests[-1]["messages"][-1]["content"]
    assert "Сравни тарифы" in tool_msg and "<untrusted" in tool_msg


def test_upload_files(client, settings):
    r = client.post("/api/v1/files?name=../../data.csv", content=b"a,b\n1,2\n")
    assert r.status_code == 201 and r.json()["path"] == "uploads/data.csv"
    r2 = client.post("/api/v1/files?name=data.csv", content=b"a,b\n3,4\n")
    assert r2.json()["path"] == "uploads/data (2).csv"
    assert (settings.resolved_workspace() / "uploads" / "data.csv").read_bytes() == b"a,b\n1,2\n"
    assert client.post("/api/v1/files?name=empty.txt", content=b"").status_code == 422
    names = [i["name"] for i in client.get("/api/v1/files").json()["items"]]
    assert set(names) == {"data.csv", "data (2).csv"}

    # downloads: any workspace file, never outside it or from hidden folders
    root = settings.resolved_workspace()
    (root / "documents").mkdir()
    (root / "documents" / "Отчёт.docx").write_bytes(b"PK-doc")
    (root / ".trash").mkdir()
    (root / ".trash" / "old.txt").write_text("x")
    r = client.get("/api/v1/files/download", params={"path": "documents/Отчёт.docx"})
    assert r.status_code == 200 and r.content == b"PK-doc"
    assert "wordprocessingml" in r.headers["content-type"]
    assert client.get("/api/v1/files/download",
                      params={"path": "uploads/data.csv"}).content == b"a,b\n1,2\n"
    for bad, code in [("../secret.txt", 400), (".trash/old.txt", 404),
                      ("documents/none.docx", 404), ("documents", 404)]:
        assert client.get("/api/v1/files/download", params={"path": bad}).status_code == code
