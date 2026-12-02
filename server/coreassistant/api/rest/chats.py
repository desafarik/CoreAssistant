import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from coreassistant.agent.manager import ChatNotFound, KillSwitchOn
from coreassistant.api.deps import AuthDevice, State
from coreassistant.db.models import Chat, Message, Run, RunEvent

router = APIRouter(prefix="/api/v1", tags=["chats"])


class ChatOut(BaseModel):
    id: uuid.UUID
    title: str
    updated_at: datetime


class ChatCreate(BaseModel):
    title: str | None = Field(default=None, max_length=300)


class MessageOut(BaseModel):
    id: uuid.UUID
    role: str
    content: str
    run_id: uuid.UUID | None
    meta: dict
    created_at: datetime


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=50_000)
    client_msg_id: str | None = Field(default=None, max_length=100)


class Accepted(BaseModel):
    run_id: uuid.UUID
    message_id: uuid.UUID
    duplicate: bool


@router.get("/chats", response_model=list[ChatOut])
async def list_chats(state: State, _: AuthDevice, limit: int = Query(50, le=200)):
    async with state.sessions() as s:
        rows = (await s.execute(select(Chat).order_by(Chat.updated_at.desc()).limit(limit)))
        return [ChatOut.model_validate(c, from_attributes=True) for c in rows.scalars()]


@router.post("/chats", response_model=ChatOut, status_code=status.HTTP_201_CREATED)
async def create_chat(body: ChatCreate, state: State, _: AuthDevice):
    async with state.sessions.begin() as s:
        chat = Chat(title=body.title or "Новый чат")
        s.add(chat)
    return ChatOut.model_validate(chat, from_attributes=True)


@router.get("/me")
async def me(state: State, device: AuthDevice):
    return {"id": str(device.id), "name": device.name, "role": device.role,
            "kill_switch": state.config.current.kill_switch}


class ChatPatch(BaseModel):
    title: str = Field(min_length=1, max_length=300)


@router.patch("/chats/{chat_id}", response_model=ChatOut)
async def rename_chat(chat_id: uuid.UUID, body: ChatPatch, state: State, _: AuthDevice):
    async with state.sessions.begin() as s:
        chat = await s.get(Chat, chat_id)
        if chat is None:
            raise HTTPException(404, "chat not found")
        chat.title = body.title.strip()
    return ChatOut.model_validate(chat, from_attributes=True)


@router.delete("/chats/{chat_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_chat(chat_id: uuid.UUID, state: State, device: AuthDevice):
    await state.audit.write(f"device:{device.name}#{str(device.id)[:8]}", "chat_delete",
                            target=str(chat_id))
    async with state.sessions() as s:
        run_ids = list((await s.execute(select(Run.id).where(Run.chat_id == chat_id)))
                       .scalars())
    for rid in run_ids:
        await state.manager.cancel(rid)
    async with state.sessions.begin() as s:
        chat = await s.get(Chat, chat_id)
        if chat is None:
            raise HTTPException(404, "chat not found")
        if run_ids:
            await s.execute(delete(RunEvent).where(RunEvent.run_id.in_(run_ids)))
            # llm_calls are kept on purpose: deleting a chat must not "refund" the
            # daily spend limit or erase cost history.
        await s.execute(delete(Run).where(Run.chat_id == chat_id))
        await s.execute(delete(Message).where(Message.chat_id == chat_id))
        await s.delete(chat)


@router.get("/chats/{chat_id}/messages", response_model=list[MessageOut])
async def list_messages(chat_id: uuid.UUID, state: State, _: AuthDevice,
                        limit: int = Query(100, le=500)):
    async with state.sessions() as s:
        if await s.get(Chat, chat_id) is None:
            raise HTTPException(404, "chat not found")
        rows = (await s.execute(select(Message).where(Message.chat_id == chat_id)
                                .order_by(Message.created_at.desc(), Message.id.desc())
                                .limit(limit))).scalars().all()
    return [MessageOut.model_validate(m, from_attributes=True) for m in reversed(rows)]


@router.post("/chats/{chat_id}/messages", response_model=Accepted,
             status_code=status.HTTP_202_ACCEPTED)
async def send_message(chat_id: uuid.UUID, body: MessageIn, state: State, _: AuthDevice):
    try:
        acc = await state.manager.submit(chat_id, body.text, body.client_msg_id)
    except ChatNotFound:
        raise HTTPException(404, "chat not found") from None
    except KillSwitchOn as e:
        raise HTTPException(423, str(e)) from None
    return Accepted(run_id=acc.run_id, message_id=acc.message_id, duplicate=acc.duplicate)
