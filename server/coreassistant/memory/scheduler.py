"""Debounced extraction: a chat is processed after it has been idle for ``delay_s``.

Stage 3 runs this inside the api process; stage 4 moves it to the worker queue.
"""

import asyncio
import contextlib
import logging
import uuid

from coreassistant.memory.extract import MemoryExtractor, Report

log = logging.getLogger(__name__)


class ExtractionScheduler:
    def __init__(self, extractor: MemoryExtractor, *, delay_s: float = 300):
        self.extractor = extractor
        self.delay_s = delay_s
        self.enabled = True
        self._tasks: dict[uuid.UUID, asyncio.Task] = {}
        self._lock = asyncio.Lock()  # one extraction at a time (free models rate-limit)
        self.last_reports: list[Report] = []
        self.jobs = None  # JobQueue (stage 4): durable, survives restarts
        self.worker = None

    def notify(self, chat_id: uuid.UUID) -> None:
        if not self.enabled:
            return
        if self.jobs is not None:
            asyncio.create_task(self._enqueue(chat_id))
            return
        old = self._tasks.pop(chat_id, None)
        if old and not old.done():
            old.cancel()
        self._tasks[chat_id] = asyncio.create_task(self._later(chat_id))

    async def _enqueue(self, chat_id: uuid.UUID) -> None:
        from datetime import UTC, datetime, timedelta
        await self.jobs.enqueue("memory.extract", {"chat_id": str(chat_id)},
                                run_after=datetime.now(UTC) + timedelta(seconds=self.delay_s),
                                dedupe_key=f"memory:{chat_id}")
        if self.worker is not None and self.delay_s <= 1:
            self.worker.wake()

    async def handle_job(self, payload: dict) -> dict:
        rep = await self.run(uuid.UUID(payload["chat_id"]))
        if rep.error:
            raise RuntimeError(rep.error)  # retried by the queue with backoff
        return rep.__dict__

    async def _later(self, chat_id: uuid.UUID) -> None:
        try:
            await asyncio.sleep(self.delay_s)
            await self.run(chat_id)
        except asyncio.CancelledError:
            pass
        finally:
            if self._tasks.get(chat_id) is asyncio.current_task():
                self._tasks.pop(chat_id, None)

    async def run(self, chat_id: uuid.UUID) -> Report:
        async with self._lock:
            try:
                rep = await self.extractor.extract_chat(chat_id)
            except Exception as e:  # noqa: BLE001 — never kill the server over memory
                log.exception("memory extraction failed")
                rep = Report(str(chat_id), error=f"{type(e).__name__}: {e}")
        self.last_reports = ([rep] + self.last_reports)[:20]
        return rep

    async def run_pending(self) -> list[Report]:
        return [await self.run(cid) for cid in await self.extractor.pending_chats()]

    async def shutdown(self) -> None:
        for t in list(self._tasks.values()):
            t.cancel()
            with contextlib.suppress(BaseException):
                await t
        self._tasks.clear()
