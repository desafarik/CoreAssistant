"""Memory evals against the live configuration (models, key) of this server.

    python -m evals.memory.run            # both suites
    python -m evals.memory.run retrieval  # one suite

Each suite works in a throwaway SQLite DB; nothing touches the real memory.
Retrieval: recall@1 / @3 of the hybrid search (and lexical-only for comparison).
Extraction: expected facts found, and trap phrases that must NOT become memories.
"""

import asyncio
import json
import sys
import tempfile
import time
import uuid
from pathlib import Path

from coreassistant.admin.config import OPENROUTER_KEY, ConfigService
from coreassistant.admin.secrets import SecretStore
from coreassistant.config import Settings
from coreassistant.db.engine import make_engine, make_sessionmaker
from coreassistant.db.models import Base, Chat, MemoryItem, Message
from coreassistant.llm.gateway import RoleConfig
from coreassistant.llm.providers.openai_compatible import Timeouts
from coreassistant.llm.setup import build_gateway
from coreassistant.memory.extract import MemoryExtractor
from coreassistant.memory.store import MemoryStore

HERE = Path(__file__).parent
STATUS_RANK = {"candidate": 0, "confirmed": 1}


async def live_gateway():
    settings = Settings()
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    secrets = SecretStore(sessions, (settings.master_key_file or settings.data_dir / "secrets"
                                     / "master.key").resolve())
    cfg = await ConfigService(settings, sessions, secrets).load()
    key = await secrets.get(OPENROUTER_KEY)
    await engine.dispose()
    gw = build_gateway(settings)
    gw.providers["openrouter"].set_api_key(key)
    gw.providers["openrouter"].set_extra_body(
        {"provider": {"data_collection": cfg.data_collection}})
    gw.roles = {n: RoleConfig(models=r.models, params={"temperature": r.temperature,
                                                       "max_tokens": r.max_tokens},
                              timeouts=Timeouts(ttft_s=r.ttft_s, total_s=r.total_s))
                for n, r in cfg.llm_roles.items()}
    gw.embed_model = cfg.embedding_model
    return gw


async def temp_sessions():
    path = Path(tempfile.mkdtemp()) / "eval.db"
    engine = make_engine(f"sqlite+aiosqlite:///{path.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, make_sessionmaker(engine)


async def retrieval(gw) -> dict:
    data = json.loads((HERE / "retrieval.json").read_text(encoding="utf-8"))
    out = {}
    for label, model in (("hybrid", gw.embed_model), ("lexical-only", None)):
        engine, sessions = await temp_sessions()
        gw.embed_model = model
        store = MemoryStore(sessions, gw)
        ids = []
        for f in data["facts"]:
            ids.append((await store.add(kind="fact", content=f, status="confirmed",
                                        epistemic="user_stated", actor="eval")).id)
        r1 = r3 = 0
        misses = []
        for q, idx in data["queries"]:
            got = [h.item.id for h in await store.search(q, k=3)]
            r1 += bool(got) and got[0] == ids[idx]
            r3 += ids[idx] in got
            if not got or got[0] != ids[idx]:
                misses.append(q)
        n = len(data["queries"])
        out[label] = {"recall@1": f"{r1}/{n}", "recall@3": f"{r3}/{n}", "misses@1": misses[:8]}
        await engine.dispose()
    return out


async def extraction(gw) -> dict:
    data = json.loads((HERE / "extraction.json").read_text(encoding="utf-8"))
    found = expected = traps = 0
    details = []
    for d in data["dialogs"]:
        engine, sessions = await temp_sessions()
        store = MemoryStore(sessions, gw)
        ex = MemoryExtractor(sessions, store, gw)
        cid = uuid.uuid4()
        async with sessions.begin() as s:
            s.add(Chat(id=cid))
        for role, text in d["messages"]:
            async with sessions.begin() as s:
                s.add(Message(chat_id=cid, role=role, content=text))
            await asyncio.sleep(0.01)
        t = time.monotonic()
        rep = await ex.extract_chat(cid)
        async with sessions() as s:
            from sqlalchemy import select
            items = list((await s.execute(select(MemoryItem))).scalars())
        await engine.dispose()
        ok = []
        for e in d["expect"]:
            expected += 1
            hit = next((it for it in items if all(w.lower() in it.content.lower() for w in e["all"])
                        and ("kind" not in e or it.kind == e["kind"])
                        and STATUS_RANK.get(it.status, -1) >= STATUS_RANK[e.get("status",
                                                                               "candidate")]),
                       None)
            found += hit is not None
            ok.append(bool(hit))
        bad = [it.content for it in items for w in d["forbid"] if w.lower() in it.content.lower()]
        traps += len(bad)
        details.append({"dialog": d["name"], "expected_ok": ok, "false_memories": bad,
                        "saved": [f"[{it.status}/{it.kind}] {it.content}" for it in items],
                        "error": rep.error, "s": round(time.monotonic() - t, 1)})
    return {"expected_found": f"{found}/{expected}", "false_memories": traps,
            "dialogs": details}


async def main():
    gw = await live_gateway()
    suites = sys.argv[1:] or ["retrieval", "extraction"]
    res = {}
    if "retrieval" in suites:
        res["retrieval"] = await retrieval(gw)
        gw = await live_gateway()
    if "extraction" in suites:
        res["extraction"] = await extraction(gw)
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
