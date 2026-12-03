"""Voice: speech → text and text → speech (local models, see coreassistant.voice).

``POST /api/v1/voice/transcribe`` — the body is the raw recording (webm/ogg/wav …).
``POST /api/v1/voice/speak`` — ``{"text": ...}`` → ``audio/wav``.
``PUT /api/v1/voice`` — ``{"voice": "ruslan", "speed": 1.0}``: which Piper voice speaks (saved).
"""

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from coreassistant.api.deps import AuthDevice, State
from coreassistant.db.models import AppSetting
from coreassistant.voice.engine import VoiceUnavailable

router = APIRouter(prefix="/api/v1/voice", tags=["voice"])
MAX_AUDIO = 25 * 1024 * 1024
SETTINGS_KEY = "voice"


class VoiceIn(BaseModel):
    voice: str | None = Field(default=None, max_length=60)
    speed: float | None = Field(default=None, ge=0.5, le=2.0)


async def load_choice(state) -> None:
    """Startup: apply the voice chosen in the panel (env settings are only the default)."""
    async with state.sessions() as s:
        row = await s.get(AppSetting, SETTINGS_KEY)
    if row:
        try:
            state.voice.set_voice(row.value.get("voice"), row.value.get("speed"))
        except ValueError:
            pass  # the chosen voice was removed from disk: keep the default


class SpeakIn(BaseModel):
    text: str = Field(min_length=1, max_length=20000)


@router.get("")
async def status(state: State, _: AuthDevice):
    return state.voice.status()


@router.put("")
async def choose(body: VoiceIn, state: State, _: AuthDevice):
    try:
        state.voice.set_voice(body.voice, body.speed)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    st = state.voice.status()
    async with state.sessions.begin() as s:
        row = await s.get(AppSetting, SETTINGS_KEY)
        value = {"voice": st["voice"], "speed": st["speed"]}
        if row is None:
            s.add(AppSetting(key=SETTINGS_KEY, value=value))
        else:
            row.value = value
    return st


@router.post("/warmup")
async def warmup(state: State, _: AuthDevice):
    """Dialogue mode calls this when it starts: models are loaded before the first phrase."""
    try:
        return await state.voice.warm()
    except VoiceUnavailable as e:
        raise HTTPException(503, f"голос не настроен: {e}") from e


@router.post("/transcribe")
async def transcribe(request: Request, state: State, _: AuthDevice):
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_AUDIO:
            raise HTTPException(413, f"запись больше {MAX_AUDIO // 1048576} МБ")
    if not data:
        raise HTTPException(422, "пустая запись")
    try:
        t = await state.voice.transcribe(bytes(data))
    except VoiceUnavailable as e:
        raise HTTPException(503, f"голос не настроен: {e}") from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return {"text": t.text, "duration_s": t.duration_s, "took_s": t.took_s}


@router.post("/speak")
async def speak(body: SpeakIn, state: State, _: AuthDevice):
    try:
        wav = await state.voice.speak_wav(body.text)
    except VoiceUnavailable as e:
        raise HTTPException(503, f"голос не настроен: {e}") from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return Response(wav, media_type="audio/wav", headers={"Cache-Control": "no-store"})
