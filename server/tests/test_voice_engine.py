"""Text-for-speech cleanup (always) and the real local models (only if downloaded)."""

from pathlib import Path

import pytest

from coreassistant.config import SERVER_DIR
from coreassistant.voice.engine import VoiceEngine, speakable


def test_speakable_strips_markdown():
    md = ("## Итог\n\n| Модель | Цена |\n|---|---|\n| A | 1 ₽ |\n\n"
          "**Lonax** стоит 11 928 ₽ [1], [2, 3]. См. [сайт](https://ex.com) и https://a.b/c 🙂\n"
          "- пункт один\n1. пункт два\n> цитата\n---\n```py\nprint(1)\n```")
    s = speakable(md)
    assert s.startswith("Итог. Таблица — смотрите в чате.")
    assert "Lonax стоит 11 928 руб." in s
    for junk in ("|", "**", "[1]", "[2, 3]", "https://", "🙂", "#", "print(1)", "---", ">"):
        assert junk not in s, junk
    assert "сайт" in s and "ссылка" in s
    assert "пункт один. пункт два. цитата." in s
    assert "фрагмент кода пропущен" in s


def test_speakable_limits_length():
    s = speakable("Предложение номер один. " * 500, limit=300)
    assert len(s) < 360 and s.endswith("Дальше — в чате.")
    assert speakable("") == "" and speakable("```\ncode") == "(фрагмент кода пропущен)."


VOICE_DIR = SERVER_DIR / "data" / "voice"
REAL = VoiceEngine(VOICE_DIR)


@pytest.mark.skipif(bool(REAL.problems()), reason="voice models / ffmpeg not installed")
async def test_real_round_trip():
    wav = await REAL.speak_wav("Завтра в десять утра встреча с врачом.")
    assert wav[:4] == b"RIFF"
    t = await REAL.transcribe(wav)
    assert "врач" in t.text.lower() and t.duration_s > 1
    ogg = await REAL.speak_ogg("Проверка.")
    assert ogg[:4] == b"OggS"
    with pytest.raises(ValueError):
        await REAL.transcribe(b"definitely not audio")
    assert isinstance(Path(REAL.status()["stt"]), Path)
