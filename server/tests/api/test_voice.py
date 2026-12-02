from coreassistant.voice.engine import Transcript, VoiceUnavailable


class FakeVoice:
    def __init__(self):
        self.heard = b""
        self.spoken = []

    def status(self):
        return {"available": True, "problems": []}

    async def transcribe(self, data):
        self.heard = data
        if data == b"garbage":
            raise ValueError("не удалось разобрать аудио: bad")
        return Transcript("Привет, это проверка.", 1.5, 0.2)

    async def speak_wav(self, text):
        self.spoken.append(text)
        return b"RIFF....WAVEfmt "


def test_voice_not_configured(client):
    # tmp data_dir: no models downloaded
    st = client.get("/api/v1/voice").json()
    assert st["available"] is False and st["problems"]
    r = client.post("/api/v1/voice/transcribe", content=b"\x00" * 100)
    assert r.status_code == 503 and "голос не настроен" in r.json()["detail"]
    assert client.post("/api/v1/voice/speak", json={"text": "привет"}).status_code == 503


def test_transcribe_and_speak(client):
    fake = FakeVoice()
    client.app.state.core.voice = fake
    r = client.post("/api/v1/voice/transcribe", content=b"OggS-audio",
                    headers={"Content-Type": "application/octet-stream"})
    assert r.status_code == 200
    assert r.json() == {"text": "Привет, это проверка.", "duration_s": 1.5, "took_s": 0.2}
    assert fake.heard == b"OggS-audio"
    assert client.post("/api/v1/voice/transcribe", content=b"garbage").status_code == 422
    assert client.post("/api/v1/voice/transcribe", content=b"").status_code == 422

    r = client.post("/api/v1/voice/speak", json={"text": "**Готово**"})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert r.content.startswith(b"RIFF") and fake.spoken == ["**Готово**"]
    assert client.post("/api/v1/voice/speak", json={"text": ""}).status_code == 422


def test_voice_requires_auth(client):
    del client.headers["Authorization"]
    assert client.get("/api/v1/voice").status_code == 401
    assert client.post("/api/v1/voice/transcribe", content=b"x").status_code == 401


def test_csp_allows_blob_audio(client):
    csp = client.get("/ui/").headers["content-security-policy"]
    assert "media-src 'self' blob:" in csp


def test_unavailable_is_raised_before_work(tmp_path):
    import asyncio

    from coreassistant.voice.engine import VoiceEngine

    v = VoiceEngine(tmp_path, ffmpeg="ffmpeg")
    try:
        asyncio.run(v.transcribe(b"x"))
    except VoiceUnavailable as e:
        assert "модели распознавания" in str(e)
    else:
        raise AssertionError("expected VoiceUnavailable")
    assert VoiceEngine(tmp_path, enabled=False).problems() == [
        "голос выключен (CA_VOICE_ENABLED=false)"]
