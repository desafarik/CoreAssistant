import pytest
from sqlalchemy import update

from coreassistant.audit.log import AuditLog
from coreassistant.db.engine import make_engine, make_sessionmaker
from coreassistant.db.models import ActionLog, Base


@pytest.fixture
async def audit(tmp_path):
    engine = make_engine(f"sqlite+aiosqlite:///{(tmp_path / 'a.db').as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield AuditLog(make_sessionmaker(engine))
    await engine.dispose()


async def test_chain_verifies_and_detects_tampering(audit):
    for i in range(5):
        await audit.write("agent:secretary", "tool_call", target=f"files.write#{i}", status="done",
                          risk=2, details={"args": {"path": f"Заметка {i}.md"}, "n": 1.5})
    assert await audit.verify() == {"ok": True, "checked": 5, "broken_at": None}

    async with audit.sessions.begin() as s:  # someone edits history
        await s.execute(update(ActionLog).where(ActionLog.id == 3).values(status="failed"))
    res = await audit.verify()
    assert res["ok"] is False and res["broken_at"] == 3


async def test_deleting_a_row_breaks_the_chain(audit):
    for i in range(3):
        await audit.write("device:x", "config", target=str(i))
    async with audit.sessions.begin() as s:
        row = await s.get(ActionLog, 2)
        await s.delete(row)
    assert (await audit.verify())["broken_at"] == 3


async def test_list_filters_and_clips_long_values(audit):
    await audit.write("a", "tool_call", details={"result": "x" * 5000})
    await audit.write("a", "config")
    items = await audit.list(kind="tool_call")
    assert len(items) == 1 and len(items[0]["details"]["result"]) < 2100
