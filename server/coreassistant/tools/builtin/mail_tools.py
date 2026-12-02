"""Gmail tools: search, read, draft, send a draft.

Letters are written by strangers, so read results are untrusted (they taint the run).
Drafts are harmless (L1): nothing leaves the mailbox. Sending is L4 — always asks the user,
and the approval card shows the real recipients and subject: the tool refuses to send if
the `to`/`subject` arguments don't match the draft, so the card can't be misleading.
"""

from coreassistant.integrations.gmail import Gmail, addresses, headers
from coreassistant.integrations.google import GoogleError, GoogleNotConnected
from coreassistant.tools.spec import FunctionTool, Risk, ToolContext, ToolResult, ToolSpec


def tools(gm: Gmail) -> list[FunctionTool]:
    async def guarded(fn):
        try:
            return await fn()
        except GoogleNotConnected as e:
            return ToolResult(f"{e}. Скажи пользователю, как подключить почту.", is_error=True)
        except ValueError as e:
            return ToolResult(f"Ошибка: {e}", is_error=True)
        except GoogleError as e:
            return ToolResult(str(e), is_error=True)

    async def search(args: dict, ctx: ToolContext) -> ToolResult:
        async def run():
            q = (args.get("query") or "").strip()
            items = await gm.search(q, int(args.get("limit") or 15))
            if not items:
                return ToolResult(f"По запросу «{q or 'in:inbox'}» писем нет.")
            return ToolResult(f"Письма по запросу «{q or 'in:inbox'}» "
                              "(id | дата | от | тема | метки | начало):\n"
                              + "\n".join(gm.line(m) for m in items))
        return await guarded(run)

    async def read(args: dict, ctx: ToolContext) -> ToolResult:
        async def run():
            return ToolResult(gm.full_text(await gm.get(args["message_id"])))
        return await guarded(run)

    async def draft(args: dict, ctx: ToolContext) -> ToolResult:
        async def run():
            d = await gm.create_draft(args.get("to", ""), args.get("subject", ""),
                                      args["body"], cc=args.get("cc", ""),
                                      reply_to_id=args.get("reply_to_id"))
            msg = await gm.get_draft(d["id"])
            h = headers(msg.get("message") or {})
            return ToolResult(f"Черновик сохранён в Gmail (id черновика: {d['id']}). "
                              f"Кому: {h.get('to', '?')}; тема: {h.get('subject', '')}. "
                              "Его видно в Gmail → Черновики. Отправить — только если "
                              "пользователь прямо попросит (mail__send).")
        return await guarded(run)

    async def send(args: dict, ctx: ToolContext) -> ToolResult:
        async def run():
            d = await gm.get_draft(args["draft_id"])
            msg = d.get("message") or {}
            real_to = gm.recipients(msg)
            claimed = addresses(args.get("to", ""))
            subj = headers(msg).get("subject", "")
            if claimed != real_to or args.get("subject", "").strip() != subj.strip():
                return ToolResult(
                    f"Не отправлено: в черновике получатели {', '.join(sorted(real_to))} и "
                    f"тема «{subj}». Повтори mail__send с этими to и subject, чтобы "
                    "пользователь видел в подтверждении, кому уходит письмо.", is_error=True)
            sent = await gm.send_draft(args["draft_id"])
            return ToolResult(f"Письмо отправлено (id {sent.get('id')}) — кому: "
                              f"{', '.join(sorted(real_to))}; тема: «{subj}».")
        return await guarded(run)

    return [
        FunctionTool(ToolSpec(
            id="mail.search", title="Почта: поиск", risk=Risk.READ, result_trust="untrusted",
            description="Найти письма в Gmail пользователя. query — синтаксис поиска Gmail: "
                        "«is:unread», «from:ivan@x.ru», «subject:счёт», «newer_than:3d», "
                        "«has:attachment», слова. Пусто — входящие. Возвращает список с id.",
            input_schema={"type": "object", "properties": {
                "query": {"type": "string", "maxLength": 500},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50}}}), search),
        FunctionTool(ToolSpec(
            id="mail.read", title="Почта: прочитать письмо", risk=Risk.READ,
            result_trust="untrusted",
            description="Прочитать письмо целиком по id из mail__search.",
            input_schema={"type": "object", "required": ["message_id"], "properties": {
                "message_id": {"type": "string"}}}), read),
        FunctionTool(ToolSpec(
            id="mail.draft", title="Почта: черновик", risk=Risk.DRAFT,
            description="Создать черновик письма в Gmail (не отправляет). Ответ на письмо — "
                        "reply_to_id (id письма): получатель и тема подставятся сами. Подпись — "
                        "как просил пользователь, без выдуманных данных.",
            input_schema={"type": "object", "required": ["body"], "properties": {
                "to": {"type": "string", "description": "адрес(а) через запятую"},
                "cc": {"type": "string"},
                "subject": {"type": "string", "maxLength": 300},
                "body": {"type": "string", "minLength": 1, "maxLength": 20000},
                "reply_to_id": {"type": "string"}}}), draft),
        FunctionTool(ToolSpec(
            id="mail.send", title="Почта: отправить черновик", risk=Risk.FORBIDDEN_AUTONOMOUS,
            description="Отправить ранее созданный черновик — только когда пользователь прямо "
                        "просит отправить. to и subject — точно как в черновике (видны "
                        "пользователю в подтверждении).",
            input_schema={"type": "object", "required": ["draft_id", "to", "subject"],
                          "properties": {"draft_id": {"type": "string"},
                                         "to": {"type": "string"},
                                         "subject": {"type": "string"}}}), send),
    ]
