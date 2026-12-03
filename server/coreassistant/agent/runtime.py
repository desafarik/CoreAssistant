"""Agent runtime: the tool-calling loop.

Ported from CrewAI Hub ``_call_llm_tool_loop`` / ``_handle_loop_event`` (ADR-002):
kept — streaming with tool-call fragment assembly, deterministic order of tool
messages, token repetition guard, the event vocabulary. Added — run budget
(iterations / USD / deadline), policy check before every call, taint tracking,
persisted steps and events, cancellation.
"""

import asyncio
import json
import uuid
from dataclasses import dataclass

from coreassistant.agent.approvals import ApprovalBroker
from coreassistant.agent.approvals import Decision as Verdict
from coreassistant.agent.context import ContextBuilder
from coreassistant.agent.store import EventEmitter, RunStore
from coreassistant.audit.log import AuditLog
from coreassistant.llm.gateway import Gateway
from coreassistant.llm.stream import ToolCallAccumulator, finalize
from coreassistant.llm.types import (
    CallContext,
    ContentDelta,
    LLMError,
    ReasoningDelta,
    StreamDone,
    ToolCallPart,
)
from coreassistant.tools.hub import ToolHub
from coreassistant.tools.policy import Decision, Policy
from coreassistant.tools.spec import ToolContext

PREVIEW_CHARS = 2000


@dataclass(slots=True)
class RunBudget:
    max_iterations: int = 12
    deadline_s: float = 300.0


@dataclass(slots=True)
class Resume:
    """A run that died with the server while waiting for an approval; the user has
    decided since. The continuation run replays that one call with the decision."""
    approval_id: uuid.UUID
    call_id: str
    tool_id: str
    verdict: Verdict  # approved (with the final args) | rejected


@dataclass(slots=True)
class RunRequest:
    run_id: uuid.UUID
    chat_id: uuid.UUID
    principal: str = "secretary"
    role: str = "chat"
    tainted: bool = False  # inherited by a continuation run
    resume: Resume | None = None


class RepetitionGuard:
    """Swallow tokens once the model starts looping (same 200-char tail 3+ times
    within the last 600 chars). Ported as-is from the donor."""

    def __init__(self) -> None:
        self.buf = ""

    def accept(self, token: str) -> bool:
        self.buf = (self.buf + token)[-600:]
        tail = self.buf[-200:]
        return not (len(self.buf) >= 600 and tail and self.buf.count(tail) >= 3)


class KillSwitchEngaged(Exception):
    """The administrator pulled the kill switch: stop before the next step."""


def wrap_untrusted(source: str, content: str) -> str:
    safe = content.replace("</untrusted>", "&lt;/untrusted&gt;")
    return f'<untrusted source="{source}">\n{safe}\n</untrusted>'


class AgentRuntime:
    def __init__(self, *, gateway: Gateway, hub: ToolHub, policy: Policy, store: RunStore,
                 context: ContextBuilder, workspace, budget: RunBudget,
                 approvals: ApprovalBroker | None = None, audit: AuditLog | None = None):
        self.gateway = gateway
        self.hub = hub
        self.policy = policy
        self.store = store
        self.context = context
        self.workspace = workspace
        self.budget = budget
        self.approvals = approvals
        self.audit = audit
        self.kill_switch = False  # set from the admin panel

    async def _audit(self, req: "RunRequest", tool_id: str, status: str, risk, details: dict):
        if self.audit:
            await self.audit.write(f"agent:{req.principal}", "tool_call", target=tool_id,
                                   status=status, risk=risk, run_id=req.run_id, details=details)

    def _check_kill_switch(self) -> None:
        if self.kill_switch:
            raise KillSwitchEngaged

    async def execute(self, req: RunRequest) -> None:
        emitter = EventEmitter(self.store, req.run_id, req.chat_id)
        state = _RunState()
        state.tainted = req.tainted
        await self.store.set_status(req.run_id, "running")
        await emitter.emit("run_started", {"principal": req.principal})
        try:
            async with asyncio.timeout(self.budget.deadline_s) as deadline:
                state.deadline = deadline  # extended by the time spent waiting for approvals
                await self._loop(req, emitter, state)
            status, error = "succeeded", None
        except asyncio.CancelledError:
            status, error = "cancelled", None
            if (state.approval_id is not None and self.approvals is not None
                    and self.approvals.shutting_down):
                status, error = "failed", ("Прерван остановкой сервера; после решения по "
                                           "подтверждению ход продолжится")
            elif state.approval_id is not None and self.approvals is not None:
                # stopped by the user before the wait began: nobody may continue it later
                await asyncio.shield(self.approvals.finish(state.approval_id, "cancelled"))
        except KillSwitchEngaged:
            status, error = "cancelled", "Остановлено стоп-краном"
        except TimeoutError:
            status, error = "failed", f"Превышено время выполнения ({self.budget.deadline_s:.0f} с)"
        except LLMError as e:
            status, error = "failed", str(e)
        except Exception as e:  # never leave a run hanging in "running"
            status, error = "failed", f"Внутренняя ошибка: {type(e).__name__}: {e}"

        try:
            await asyncio.shield(self._finish(req, emitter, state, status, error))
        finally:
            emitter.close()
        if status == "cancelled" or state.awaiting_approval:
            raise asyncio.CancelledError

    async def _finish(self, req, emitter, state, status, error) -> None:
        text = state.final_text or state.partial_text()
        message_id = None
        if text:
            meta = {"tool_calls": state.tool_log}
            if status != "succeeded":
                meta["interrupted"] = status
            message_id = await self.store.save_assistant_message(req.chat_id, req.run_id, text,
                                                                 meta)
        if error:
            await emitter.emit("error", {"message": error})
        usage = await self.store.finish_run(req.run_id, status, error)
        await emitter.emit("run_finished", {
            "status": status, "usage": usage,
            "message_id": str(message_id) if message_id else None})

    async def _loop(self, req: RunRequest, emitter: EventEmitter, state: "_RunState") -> None:
        messages = await self.context.build(req.chat_id, req.principal)
        toolset = self.policy.toolset_for(req.principal, self.hub.specs())
        schemas = self.hub.schemas(toolset) or None
        ctx = CallContext(run_id=str(req.run_id), principal=req.principal)
        tool_ctx = ToolContext(run_id=str(req.run_id), principal=req.principal,
                               chat_id=str(req.chat_id) if req.chat_id else None,
                               workspace=self.workspace)
        if req.resume is not None:
            await self._replay_decided_call(req, emitter, state, messages, tool_ctx)

        for iteration in range(self.budget.max_iterations):
            self._check_kill_switch()
            content, calls = await self._llm_step(req, emitter, state, messages, schemas, ctx,
                                                  iteration)
            if not calls:
                state.final_text = content
                return
            messages.append({"role": "assistant", "content": content or None,
                             "tool_calls": calls})
            state.parts.clear()  # text before tool calls is an interim remark
            state.interim = content or ""  # shown to the user next to an approval request
            for call in calls:
                result = await self._tool_step(req, emitter, state, call, tool_ctx, iteration)
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})

        # Iteration budget exhausted: force a final answer without tools (donor: crew max_iter).
        messages.append({"role": "system", "content": (
            "Лимит шагов для этого запроса исчерпан. Больше не вызывай инструменты: дай итоговый "
            "ответ по уже собранной информации и честно скажи, что не успел сделать.")})
        content, _ = await self._llm_step(req, emitter, state, messages, None, ctx,
                                          self.budget.max_iterations)
        state.final_text = content

    async def _replay_decided_call(self, req, emitter, state, messages, tool_ctx) -> None:
        r = req.resume
        spec = next((s for s in self.hub.specs() if s.id == r.tool_id), None)
        fn = spec.function_name if spec else r.tool_id.replace(".", "__")
        args = r.verdict.args  # approved: final (maybe edited) args; rejected: the proposed ones
        call = {"id": r.call_id, "type": "function",
                "function": {"name": fn, "arguments": json.dumps(args, ensure_ascii=False)}}
        messages[0]["content"] += (
            "\n\n## Продолжение прерванного хода\n\nПредыдущий ход по последнему сообщению "
            "пользователя прервался перезапуском сервера, пока ждал подтверждения действия. "
            "Пользователь уже принял решение — результат ниже. Продолжи выполнение просьбы "
            "с этого места, не повторяй уже сделанное.")
        messages.append({"role": "assistant", "content": None, "tool_calls": [call]})
        result = await self._tool_step(req, emitter, state, call, tool_ctx, 0,
                                       preapproved=(r.verdict, r.approval_id))
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})

    async def _llm_step(self, req, emitter, state, messages, schemas, ctx, idx):
        step_id = await self.store.start_step(req.run_id, len(state.steps_done), "llm",
                                              {"iteration": idx})
        acc = ToolCallAccumulator()
        guard = RepetitionGuard()
        done = StreamDone()
        try:
            async for ev in self.gateway.stream(req.role, messages, tools=schemas, ctx=ctx):
                if isinstance(ev, ContentDelta):
                    if guard.accept(ev.text):
                        state.parts.append(ev.text)
                        await emitter.text("token", ev.text)
                elif isinstance(ev, ReasoningDelta):
                    await emitter.text("reasoning", ev.text)
                elif isinstance(ev, ToolCallPart):
                    acc.add(ev)
                elif isinstance(ev, StreamDone):
                    done = ev
        except BaseException as e:
            await asyncio.shield(self.store.finish_step(
                step_id, "failed", {"error": f"{type(e).__name__}: {e}"}))
            raise
        await emitter.flush()
        content, calls = finalize("".join(state.parts), acc.calls())
        state.steps_done.append(step_id)
        await self.store.finish_step(step_id, "succeeded", {
            "model": done.model, "finish_reason": done.finish_reason,
            "tool_calls": [c["function"]["name"] for c in calls]})
        return content, calls

    async def _tool_step(self, req, emitter, state, call, tool_ctx, idx,
                         preapproved: tuple[Verdict, uuid.UUID] | None = None) -> str:
        fn_name = call["function"]["name"]
        raw_args = call["function"]["arguments"]
        spec = self.hub.spec_by_function(fn_name)
        tool_id = spec.id if spec else fn_name
        base = {"call_id": call["id"], "tool": tool_id, "args": _preview(raw_args, 500),
                "risk": int(spec.risk) if spec else None}
        await emitter.emit("tool_call", {**base, "status": "started"})
        step_id = await self.store.start_step(req.run_id, len(state.steps_done), "tool",
                                              {"tool": tool_id, "args": _preview(raw_args, 4000)})
        state.steps_done.append(step_id)

        try:
            args = json.loads(raw_args or "{}") if isinstance(raw_args, str) else dict(raw_args)
        except json.JSONDecodeError:
            args = None
        risk = int(spec.risk) if spec else None

        if spec is None or tool_id not in self.policy.toolset_for(req.principal, [spec]):
            verdict_status, reason = "denied", "инструмент недоступен"
        elif not isinstance(args, dict):
            verdict_status, reason = "allowed", ""  # the hub reports the bad JSON to the model
        else:
            verdict = self.policy.evaluate(req.principal, spec, tainted=state.tainted, args=args)
            verdict_status = {Decision.ALLOW: "allowed", Decision.DENY: "denied",
                              Decision.NEEDS_APPROVAL: "needs_approval"}[verdict.decision]
            reason = verdict.reason

        approval_id = None
        decision = None
        if preapproved is not None and verdict_status != "denied":
            decision, approval_id = preapproved  # decided by the user before a restart
        elif verdict_status == "needs_approval" and self.approvals is not None:
            # Don't ask the user about a call that cannot succeed; give them a readable
            # description of what they approve (tools with a precheck).
            error, about = await self.hub.precheck(fn_name, args)
            if error:
                await self.store.finish_step(step_id, "failed", {"result": error})
                await emitter.emit("tool_call", {**base, "status": "failed", "result": error})
                state.tool_log.append({"tool": tool_id, "status": "failed"})
                return error + " (пользователя не спрашивали: исправь и вызови снова)"
            if about:
                reason = f"{reason}\n\n{about}"
            decision, approval_id = await self._ask_approval(req, emitter, state, call, spec,
                                                             args, reason, base)
        if decision is not None:
            if decision.status == "approved":
                verdict_status, raw_args = "allowed", json.dumps(decision.args,
                                                                ensure_ascii=False)
                base["args"] = _preview(raw_args, 500)
            else:
                verdict_status = decision.status  # rejected | expired
                reason = {"rejected": "пользователь отклонил действие"
                          + (f": {decision.comment}" if decision.comment else ""),
                          "expired": "пользователь не подтвердил действие вовремя"}[decision.status]

        if verdict_status != "allowed":
            text = f"Не выполнено: {reason}."
            if verdict_status == "needs_approval":  # no approver available (e.g. background)
                text += " Действие требует подтверждения пользователя."
            await self.store.finish_step(step_id, verdict_status, {"reason": reason})
            await emitter.emit("tool_call", {**base, "status": verdict_status, "reason": reason})
            await self._audit(req, tool_id, verdict_status, risk,
                              {"args": _preview(str(raw_args), 1000), "reason": reason,
                               "approval_id": str(approval_id) if approval_id else None})
            state.tool_log.append({"tool": tool_id, "status": verdict_status})
            return json.dumps({"error": text}, ensure_ascii=False)

        self._check_kill_switch()
        if approval_id:
            await emitter.emit("tool_call", {**base, "status": "started"})
        result = await self.hub.invoke(fn_name, raw_args, tool_ctx)
        status = "failed" if result.is_error else "done"
        await self._audit(req, tool_id, status, risk,
                          {"args": _preview(str(raw_args), 1000),
                           "result": _preview(result.content, 300),
                           "approval_id": str(approval_id) if approval_id else None,
                           "tainted_run": state.tainted})
        if result.untrusted and not state.tainted:
            state.tainted = True
            await self.store.mark_tainted(req.run_id)
        await self.store.finish_step(step_id, status, {"result": _preview(result.content, 4000),
                                                       "untrusted": result.untrusted})
        await emitter.emit("tool_call", {**base, "status": status,
                                         "result": _preview(result.content, PREVIEW_CHARS)})
        state.tool_log.append({"tool": tool_id, "status": status})
        return wrap_untrusted(tool_id, result.content) if result.untrusted else result.content

    async def _ask_approval(self, req, emitter, state, call, spec, args, reason, base):
        # status first: whoever sees the pending approval must see the run waiting
        await self.store.set_status(req.run_id, "awaiting_approval")
        state.awaiting_approval = True  # stays set if cancelled while waiting (see execute)
        row = await self.approvals.request(
            run_id=req.run_id, chat_id=req.chat_id, call_id=call["id"], tool_id=spec.id,
            risk=int(spec.risk), args=args, input_schema=spec.input_schema, reason=reason,
            explanation=state.interim)
        state.approval_id = row.id
        await emitter.emit("tool_call", {**base, "status": "awaiting_approval",
                                         "approval_id": str(row.id), "reason": reason})
        await emitter.emit("approval_required", {
            "approval_id": str(row.id), "call_id": call["id"], "tool": spec.id,
            "title": spec.title, "risk": int(spec.risk), "args": args, "reason": reason,
            "explanation": state.interim, "expires_at": row.expires_at.isoformat()})
        loop = asyncio.get_running_loop()
        started = loop.time()
        decision = await self.approvals.wait(row.id)
        state.approval_id = None
        state.awaiting_approval = False
        if state.deadline is not None and state.deadline.when() is not None:
            # Waiting for a human must not eat the run's own time budget.
            state.deadline.reschedule(state.deadline.when() + (loop.time() - started))
        await self.store.set_status(req.run_id, "running")
        await emitter.emit("approval_resolved", {"approval_id": str(row.id),
                                                 "call_id": call["id"],
                                                 "status": decision.status})
        return decision, row.id


class _RunState:
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.final_text: str = ""
        self.interim: str = ""
        self.deadline: asyncio.Timeout | None = None
        self.tainted = False
        self.awaiting_approval = False
        self.approval_id: uuid.UUID | None = None
        self.tool_log: list[dict] = []
        self.steps_done: list[uuid.UUID] = []

    def partial_text(self) -> str:
        return "".join(self.parts).strip()


def _preview(text: str, n: int) -> str:
    text = text or ""
    return text if len(text) <= n else text[:n] + "…"
