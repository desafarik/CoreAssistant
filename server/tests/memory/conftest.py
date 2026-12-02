import os

import pytest

from coreassistant.db.engine import make_engine, make_sessionmaker
from coreassistant.db.models import Base
from coreassistant.llm.types import LLMError

# Vectors by topic: texts mentioning the same topic word get the same direction.
TOPICS = ["город", "кот", "работ", "чай", "машин", "отпуск", "аллерг"]
SYNONYMS = {"живу": "город", "питом": "кот", "профес": "работ", "попить": "чай",
            "езжу": "машин", "отдых": "отпуск", "нельзя есть": "аллерг"}


def topic_vec(text: str) -> list[float]:
    t = text.lower()
    for syn, topic in SYNONYMS.items():
        if syn in t:
            t += " " + topic
    v = [1.0 if w in t else 0.0 for w in TOPICS] + [0.01]
    return v


class FakeGateway:
    def __init__(self):
        self.embed_model = "fake/embed"
        self.calls = 0
        self.fail = False

    async def embed(self, texts, *, ctx=None, model=None):
        self.calls += 1
        if self.fail:
            raise LLMError("embeddings down")
        return [topic_vec(t) for t in texts], self.embed_model


@pytest.fixture
async def sessions(tmp_path):
    url = os.environ.get("CA_TEST_DATABASE_URL")
    engine = make_engine(url or f"sqlite+aiosqlite:///{(tmp_path / 'm.db').as_posix()}")
    async with engine.begin() as conn:
        if url:
            from sqlalchemy import text
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield make_sessionmaker(engine)
    await engine.dispose()


@pytest.fixture
def fake_gateway():
    return FakeGateway()
