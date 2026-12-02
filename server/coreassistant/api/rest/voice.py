"""Voice: speech → text and text → speech (local models, see coreassistant.voice).

``POST /api/v1/voice/transcribe`` — the body is the raw recording (webm/ogg/wav …).
``POST /api/v1/voice/speak`` — ``{"text": ...}`` → ``audio/wav``.
"""

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from coreassistant.api.deps import AuthDevice, State
from coreassistant.voice.engine import VoiceUnavailable

router = APIRouter(prefix="/api/v1/voice", tags=["voice"])
MAX_AUDIO = 25 * 1024 * 1024


class SpeakIn(BaseModel):
    text: str = Field(min_length=1, max_length=20000)


@router.get("")
async def status(state: State, _: AuthDevice):
    return state.voice.status()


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
