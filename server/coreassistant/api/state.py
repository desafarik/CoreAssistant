"""Composition root: builds and holds the application services."""

import asyncio
import contextlib
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from coreassistant import __version__
from coreassistant.admin.config import ConfigService
from coreassistant.admin.secrets import SecretStore
from coreassistant.agent.accounting import DbUsageRecorder, SpendGuard
from coreassistant.agent.approvals import ApprovalBroker
from coreassistant.agent.context import ContextBuilder
from coreassistant.agent.manager import RunManager
from coreassistant.agent.research.engine import ResearchEngine
from coreassistant.agent.runtime import AgentRuntime, RunBudget
from coreassistant.agent.store import RunStore
from coreassistant.agent.summary import ChatSummarizer
from coreassistant.alarms.service import AlarmService
from coreassistant.api import telegram_menu
from coreassistant.audit.log import AuditLog
from coreassistant.config import Settings
from coreassistant.db.engine import make_engine, make_sessionmaker
from coreassistant.db.models import Base, MCPServer, Message
from coreassistant.documents import ocr
from coreassistant.events.bus import EventBus
from coreassistant.integrations.gmail import Gmail, headers
from coreassistant.integrations.google import Calendar, GoogleAccount
from coreassistant.integrations.homeassistant import HomeAssistant
from coreassistant.llm.gateway import Gateway
from coreassistant.llm.setup import build_gateway
from coreassistant.memory.context import MemoryContext
from coreassistant.memory.extract import MemoryExtractor
from coreassistant.memory.scheduler import ExtractionScheduler
from coreassistant.memory.store import MemoryStore
from coreassistant.monitors.service import MonitorService
from coreassistant.notify.service import NotificationService
from coreassistant.notify.telegram import TelegramBot
from coreassistant.scheduler.jobs import JobQueue
from coreassistant.scheduler.worker import Worker
from coreassistant.tasks.automations import AutomationService, DigestService
from coreassistant.tasks.service import TaskService
from coreassistant.tools.builtin import (
    alarm_tools,
    calendar_tools,
    home_tools,
    mail_tools,
    memory_tools,
    monitor_tools,
    register_all,
    research_tools,
    task_tools,
    vitals_tools,
    web,
)
from coreassistant.tools.hub import ToolHub
from coreassistant.tools.policy import Policy
from coreassistant.tools.providers.mcp import MCPManager
from coreassistant.vitals.store import VitalsStore
from coreassistant.voice.engine import VoiceEngine


@dataclass
class MemoryServices:
    store: MemoryStore
    extractor: MemoryExtractor
    scheduler: ExtractionScheduler
    context: MemoryContext


@dataclass
class AppState:
    settings: Settings
    engine: AsyncEngine
    sessions: async_sessionmaker
    bus: EventBus
    store: RunStore
    spend: SpendGuard
    gateway: Gateway
    hub: ToolHub
    manager: RunManager
    secrets: SecretStore
    config: ConfigService
    audit: AuditLog
    approvals: ApprovalBroker
    mcp: MCPManager
    memory: MemoryServices
    notifier: NotificationService
    telegram: TelegramBot
    tasks: TaskService
    automations: AutomationService
    digest: DigestService
    jobs: JobQueue
    worker: Worker
    research: ResearchEngine
    voice: VoiceEngine
    google: GoogleAccount
    monitors: MonitorService
    home: HomeAssistant | None = None
    vitals: VitalsStore | None = None
    alarms: AlarmService | None = None
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))


async def build_state(settings: Settings, *, gateway: Gateway | None = None,
                      create_schema: bool = False) -> AppState:
    engine = make_engine(settings.database_url)
    if create_schema:  # tests / throwaway SQLite; production uses Alembic
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    sessions = make_sessionmaker(engine)
    bus = EventBus()
    store = RunStore(sessions, bus)
    spend = SpendGuard(sessions, daily_usd=settings.daily_budget_usd,
                       run_usd=settings.run_budget_usd, tz=settings.timezone)
    recorder = DbUsageRecorder(sessions)
    if gateway is None:
        gateway = build_gateway(settings, recorder=recorder, budget=spend)
    else:
        gateway.recorder = gateway.recorder or recorder
        gateway.budget = gateway.budget or spend

    tz_ref: dict = {"tz": settings.timezone}  # live timezone (config may change it)

    def tz() -> str:
        return tz_ref["tz"]

    notifier = NotificationService(sessions, store)
    tasks = TaskService(sessions, tz=tz, notifier=notifier)
    automations = AutomationService(sessions, tz=tz, notifier=notifier)
    digest = DigestService(sessions, tasks, tz=tz, notifier=notifier)

    hub = ToolHub()
    register_all(hub, sandbox_image=settings.sandbox_image)
    mem_store = MemoryStore(sessions, gateway)
    web.searxng_url = settings.searxng_url or None
    research = ResearchEngine(sessions, gateway, search=web.search_many, fetch=web.fetch_text,
                              readable=web.readable)
    research.memory, research.notifier = mem_store, notifier
    for tool in (memory_tools.tools(mem_store) + task_tools.tools(tasks, automations)
                 + research_tools.tools(research)):
        hub.register(tool)
    extractor = MemoryExtractor(sessions, mem_store, gateway, tasks=tasks, notifier=notifier,
                                tz=tz)
    memory = MemoryServices(mem_store, extractor,
                            ExtractionScheduler(extractor, delay_s=settings.memory_extract_delay_s),
                            MemoryContext(mem_store))
    workspace = settings.resolved_workspace()
    workspace.mkdir(parents=True, exist_ok=True)
    audit = AuditLog(sessions)
    approvals = ApprovalBroker(sessions, timeout_s=settings.approval_timeout_s)
    await approvals.expire_overdue()
    runtime = AgentRuntime(
        gateway=gateway, hub=hub, policy=Policy(), store=store,
        context=ContextBuilder(sessions, tz=settings.timezone,
                               history_messages=settings.history_messages),
        workspace=workspace,
        budget=RunBudget(max_iterations=settings.run_max_iterations,
                         deadline_s=settings.run_deadline_s),
        approvals=approvals, audit=audit,
    )
    runtime.context.memory = memory.context
    manager = RunManager(store, runtime)
    manager.on_run_done.append(memory.scheduler.notify)
    summarizer = ChatSummarizer(sessions, gateway, runtime.context)
    manager.on_run_done.append(summarizer.notify)
    automations.manager = manager
    await manager.recover()

    key_file = settings.master_key_file or (settings.data_dir / "secrets" / "master.key")
    secrets = SecretStore(sessions, key_file.resolve())
    config = ConfigService(settings, sessions, secrets)
    mcp = MCPManager(hub, secrets)
    google = GoogleAccount(sessions, secrets, tz=tz)
    calendar = Calendar(google)
    gmail = Gmail(google)
    home = HomeAssistant(sessions, secrets, tz=tz)
    for tool in (calendar_tools.tools(calendar) + mail_tools.tools(gmail)
                 + home_tools.tools(home)):
        hub.register(tool)
    digest.calendar, digest.gmail = calendar, gmail

    async def mail_search(query: str, limit: int) -> list[dict]:
        out = []
        for msg in await gmail.search(query, limit):
            h = headers(msg)
            out.append({"id": msg["id"], "from": h.get("from", ""),
                        "subject": h.get("subject", ""), "date": gmail.when(msg)})
        return out

    monitors = MonitorService(sessions, tz=tz, notifier=notifier, gateway=gateway,
                              fetch_page=web.fetch_page, extract=web.extract_text,
                              mail_search=mail_search)
    for tool in monitor_tools.tools(monitors):
        hub.register(tool)
    vitals = VitalsStore(sessions, tz)
    alarms = AlarmService(sessions, tz, store)
    for tool in alarm_tools.tools(alarms):
        hub.register(tool)
    for tool in vitals_tools.tools(vitals):
        hub.register(tool)
    if settings.ocr_enabled:
        ocr.configure(settings.ocr_tesseract, settings.resolved_ocr_dir(), settings.ocr_threads)
    voice = VoiceEngine(settings.resolved_voice_dir(), ffmpeg=settings.ffmpeg,
                        threads=settings.voice_threads, asr_model=settings.voice_stt_model,
                        tts_model=settings.voice_tts_model, speed=settings.voice_speed,
                        enabled=settings.voice_enabled)
    telegram = TelegramBot(sessions, secrets)
    telegram.voice = voice
    telegram.workspace = settings.resolved_workspace()
    notifier.channels.append(telegram)
    jobs = JobQueue(sessions)
    worker = Worker(sessions, jobs, tz=tz, tick_s=settings.worker_tick_s,
                    paused_kinds=lambda: ({"automation", "monitor"} if runtime.kill_switch
                                          else set()))
    state = AppState(settings, engine, sessions, bus, store, spend, gateway, hub, manager,
                     secrets, config, audit, approvals, mcp, memory, notifier, telegram, tasks,
                     automations, digest, jobs, worker, research, voice, google, monitors)
    state._tz_ref = tz_ref
    await config.load()
    state.home = home
    state.vitals = vitals
    state.alarms = alarms
    await google.load()
    await home.load()
    from coreassistant.api.rest.voice import load_choice  # noqa: PLC0415
    await load_choice(state)
    await config.apply(state)
    tz_ref["tz"] = config.current.timezone

    # Background work: durable jobs and schedules
    memory.scheduler.jobs, memory.scheduler.worker = jobs, worker
    worker.register("memory.extract", memory.scheduler.handle_job)
    worker.register("memory.maintenance", lambda _p: memory_maintenance_once(state))
    worker.register("reminder", lambda p: tasks.fire_reminder(p["target_id"]))
    worker.register("automation", lambda p: automations.run(p["target_id"]))
    worker.register("digest", digest.send)
    summarizer.jobs, summarizer.worker = jobs, worker
    worker.register("chat.summarize", summarizer.handle_job)
    research.jobs, research.worker = jobs, worker
    worker.register("research", research.handle_job)
    worker.register("monitor", monitors.handle_job)
    monitors.jobs = jobs
    await _ensure_system_schedules(state)
    await worker.start()

    # Approvals -> notification (Telegram gets buttons)
    async def approval_notice(row) -> None:
        spec = next((s for s in hub.specs() if s.id == row.tool_id), None)
        args = ", ".join(f"{k}={str(v)[:80]}" for k, v in (row.args or {}).items())
        title = spec.title if spec else row.tool_id
        # a tool precheck already put a readable description into the reason
        body = row.reason if "\n\n" in row.reason else f"{row.reason}\n{args}"
        await notifier.send("approval", f"Нужно подтверждение: {title}",
                            body[:3000], link="#inbox",
                            data={"approval_id": str(row.id)},
                            buttons=[{"text": "✅ Разрешить", "data": f"ap:{row.id}:y"},
                                     {"text": "❌ Отклонить", "data": f"ap:{row.id}:n"}])
    approvals.listeners.append(approval_notice)

    # An approval outlives a restart: deciding it continues the interrupted run
    def schema_of(tool_id: str) -> dict | None:
        spec = next((s for s in hub.specs() if s.id == tool_id), None)
        return spec.input_schema if spec else None

    async def continue_run(row) -> None:
        run_id = await manager.resume_after_approval(row)
        if run_id is None:
            return
        t = asyncio.create_task(_report_continuation(state, run_id, row))
        _bg.add(t)
        t.add_done_callback(_bg.discard)

    approvals.schema_lookup, approvals.on_orphan = schema_of, continue_run

    async def engage_kill_switch() -> None:
        await config.update({"kill_switch": True}, None)
        await config.apply(state)
        await audit.write("telegram", "kill_switch", status="engaged")

    telegram.manager, telegram.approvals, telegram.audit = manager, approvals, audit
    telegram.on_stop = engage_kill_switch
    telegram_menu.install(telegram, digest=digest, tasks=tasks, home=home, tz=tz, audit=audit)
    await telegram.load()
    await telegram.start()

    await audit.write("system", "server_start", details={"version": __version__})
    asyncio.create_task(_connect_mcp(state))  # don't block start-up on slow servers
    return state


_bg: set[asyncio.Task] = set()


async def _report_continuation(state: "AppState", run_id, row) -> None:
    """The user decided after a restart (maybe in Telegram): tell them how it ended."""
    task = state.manager.tasks.get(run_id)
    if task:
        with contextlib.suppress(BaseException):
            await asyncio.shield(task)
    async with state.sessions() as s:
        reply = await s.scalar(select(Message.content).where(
            Message.run_id == run_id, Message.role == "assistant"))
    verb = "разрешено" if row.status == "approved" else "отклонено"
    await state.notifier.send("approval", f"Ход продолжен: действие {verb}",
                              (reply or "Ответа нет — подробности в чате.")[:3000],
                              link=f"#chat/{row.chat_id}", data={"run_id": str(run_id)})


async def _ensure_system_schedules(state: "AppState") -> None:
    from coreassistant.db.models import Schedule
    from coreassistant.scheduler.jobs import now
    async with state.sessions.begin() as s:
        exists = await s.scalar(select(Schedule).where(Schedule.kind == "memory.maintenance"))
        if exists is None:
            s.add(Schedule(kind="memory.maintenance", target_id="memory",
                           spec={"type": "interval", "minutes": 360}, enabled=True,
                           next_run_at=now()))


async def memory_maintenance_once(state: AppState) -> dict:
    """Expire temporary context, embed items that lack vectors of the current model."""
    expired = await state.memory.store.expire_due()
    embedded = await state.memory.store.reembed_missing()
    return {"expired": expired, "embedded": embedded}


async def _connect_mcp(state: AppState) -> None:
    async with state.sessions() as s:
        rows = (await s.execute(select(MCPServer).where(MCPServer.enabled.is_(True))))\
            .scalars().all()
    for row in rows:
        try:
            await state.mcp.connect(mcp_cfg(row))
        except Exception:  # noqa: BLE001 — status is shown in the panel
            pass


def mcp_cfg(row: MCPServer) -> dict:
    return {"id": str(row.id), "slug": row.slug, "name": row.name, "transport": row.transport,
            "command": row.command, "args": row.args or [], "url": row.url,
            "default_risk": row.default_risk, "tool_overrides": row.tool_overrides or {}}


async def close_state(state: AppState) -> None:
    await state.worker.stop()
    await state.telegram.stop()
    await state.manager.shutdown()
    await state.memory.scheduler.shutdown()
    await state.mcp.shutdown()
    await state.engine.dispose()
