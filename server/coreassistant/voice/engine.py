"""Local speech: recognition (GigaAM via sherpa-onnx) and synthesis (Piper via sherpa-onnx).

Everything runs in-process on the CPU, offline. Models are loaded lazily on first use and
kept in memory; inference runs in a worker thread under a lock (the recognizers are not
re-entrant, and two parallel jobs on 6 cores only slow each other down).

Audio in any container the browser or Telegram produce (webm/ogg opus, m4a, wav …) is
decoded to 16 kHz mono PCM by ffmpeg. Output is WAV for the panel and OGG/Opus for
Telegram voice messages.
"""

import array
import asyncio
import contextlib
import io
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

ASR_RATE = 16000
MAX_INPUT_S = 300  # longer recordings are cut
MAX_SPEAK_CHARS = 2500


class VoiceUnavailable(RuntimeError):
    """Voice is not set up (no models / no ffmpeg / package missing)."""


@dataclass
class Transcript:
    text: str
    duration_s: float
    took_s: float


def _voice_name(folder: Path) -> str:
    parts = folder.name.split("-")  # vits-piper-ru_RU-dmitri-medium
    return parts[3] if len(parts) >= 5 else folder.name


def _find(root: Path, pattern: str) -> Path | None:
    hits = sorted(p for p in root.glob(pattern) if p.is_dir()) if root.is_dir() else []
    return hits[-1] if hits else None


class VoiceEngine:
    def __init__(self, voice_dir: Path, *, ffmpeg: str = "", threads: int = 4,
                 asr_model: str = "", tts_model: str = "", speed: float = 1.0,
                 enabled: bool = True):
        self.enabled = enabled
        self.dir = voice_dir
        self.ffmpeg = ffmpeg or shutil.which("ffmpeg") or ""
        self.threads = threads
        self.speed = speed
        self.asr_dir = (voice_dir / asr_model) if asr_model else _find(voice_dir, "*giga-am*")
        self.tts_dir = (voice_dir / tts_model) if tts_model else _find(voice_dir, "vits-piper-*")
        self._asr = None
        self._tts = None
        self._asr_lock = threading.Lock()
        self._tts_lock = threading.Lock()

    # ---------- status ----------

    def problems(self) -> list[str]:
        if not self.enabled:
            return ["голос выключен (CA_VOICE_ENABLED=false)"]
        out = []
        try:
            import sherpa_onnx  # noqa: F401
        except ImportError:
            out.append("не установлен пакет sherpa-onnx (pip install -e \".[voice]\")")
        if not self.ffmpeg:
            out.append("не найден ffmpeg (CA_FFMPEG или PATH)")
        if not (self.asr_dir and (self.asr_dir / "tokens.txt").is_file()):
            out.append(f"нет модели распознавания в {self.dir}")
        if not (self.tts_dir and any(self.tts_dir.glob("*.onnx"))):
            out.append(f"нет голоса для озвучки в {self.dir}")
        return out

    def status(self) -> dict:
        problems = self.problems()
        return {"available": not problems, "problems": problems,
                "stt": self.asr_dir.name if self.asr_dir else None,
                "tts": self.tts_dir.name if self.tts_dir else None,
                "voice": _voice_name(self.tts_dir) if self.tts_dir else None,
                "voices": self.voices(), "speed": self.speed,
                "loaded": {"stt": self._asr is not None, "tts": self._tts is not None}}

    def _require(self) -> None:
        problems = self.problems()
        if problems:
            raise VoiceUnavailable("; ".join(problems))

    # ---------- voice choice ----------

    def voices(self) -> list[str]:
        """Installed Piper voices: folder vits-piper-<lang>-<name>-<quality> → <name>."""
        if not self.dir.is_dir():
            return []
        return sorted(_voice_name(p) for p in self.dir.glob("vits-piper-*")
                      if p.is_dir() and any(p.glob("*.onnx")))

    def set_voice(self, name: str | None = None, speed: float | None = None) -> None:
        """Switch the synthesis voice and/or tempo; the new voice loads on the next phrase."""
        if speed is not None:
            if not 0.5 <= speed <= 2.0:
                raise ValueError("скорость — от 0.5 до 2")
            self.speed = speed
        if name:
            hits = [p for p in self.dir.glob("vits-piper-*") if _voice_name(p) == name]
            if not hits:
                raise ValueError(f"голос «{name}» не установлен")
            with self._tts_lock:
                if self.tts_dir != hits[0]:
                    self.tts_dir = hits[0]
                    self._tts = None

    # ---------- models ----------

    def _recognizer(self):
        if self._asr is None:
            import sherpa_onnx as so
            d = self.asr_dir
            model = next(iter(sorted(d.glob("model*.onnx"))), None)
            if model is None:
                raise VoiceUnavailable(f"в {d} нет model*.onnx")
            t = time.monotonic()
            self._asr = so.OfflineRecognizer.from_nemo_ctc(
                model=str(model), tokens=str(d / "tokens.txt"), num_threads=self.threads)
            log.info("voice: STT %s loaded in %.1fs", d.name, time.monotonic() - t)
        return self._asr

    def _synth(self):
        if self._tts is None:
            import sherpa_onnx as so
            d = self.tts_dir
            model = next(p for p in sorted(d.glob("*.onnx")))
            espeak = d / "espeak-ng-data"
            t = time.monotonic()
            self._tts = so.OfflineTts(so.OfflineTtsConfig(model=so.OfflineTtsModelConfig(
                vits=so.OfflineTtsVitsModelConfig(
                    model=str(model), tokens=str(d / "tokens.txt"),
                    data_dir=str(espeak) if espeak.is_dir() else ""),
                num_threads=self.threads)))
            log.info("voice: TTS %s loaded in %.1fs", d.name, time.monotonic() - t)
        return self._tts

    # ---------- ffmpeg ----------

    def _ffmpeg(self, args: list[str], data: bytes) -> bytes:
        p = subprocess.run([self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", *args],
                           input=data, capture_output=True, timeout=120, check=False)
        if p.returncode != 0:
            err = p.stderr.decode("utf-8", "replace").strip().splitlines()
            raise ValueError("не удалось разобрать аудио: " + (err[-1] if err else "ffmpeg"))
        return p.stdout

    def decode(self, data: bytes) -> list[float]:
        # A temp file, not a pipe: MP4/M4A (Safari, iOS) keeps its index at the end and
        # cannot be demuxed from a non-seekable stream.
        fd, tmp = tempfile.mkstemp(prefix="ca-voice-", suffix=".bin")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            pcm = self._ffmpeg(["-i", tmp, "-t", str(MAX_INPUT_S), "-vn", "-ac", "1",
                                "-ar", str(ASR_RATE), "-f", "f32le", "pipe:1"], b"")
        finally:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
        samples = array.array("f")
        samples.frombytes(pcm[: len(pcm) - len(pcm) % 4])
        return samples.tolist()

    # ---------- blocking work (runs in a thread) ----------

    def _transcribe(self, data: bytes) -> Transcript:
        self._require()
        samples = self.decode(data)
        duration = len(samples) / ASR_RATE
        if duration < 0.3:
            return Transcript("", duration, 0.0)
        with self._asr_lock:
            t = time.monotonic()
            rec = self._recognizer()
            stream = rec.create_stream()
            stream.accept_waveform(ASR_RATE, samples)
            rec.decode_stream(stream)
            text = stream.result.text.strip()
            took = time.monotonic() - t
        return Transcript(text, round(duration, 2), round(took, 2))

    def _pcm(self, text: str) -> tuple[bytes, int]:
        self._require()
        text = speakable(text)
        if not text:
            raise ValueError("нечего озвучивать")
        with self._tts_lock:
            audio = self._synth().generate(text, sid=0, speed=self.speed)
        if not audio.samples:
            raise ValueError("синтез вернул пустой звук")
        pcm = array.array("h", (max(-32768, min(32767, int(x * 32767))) for x in audio.samples))
        return pcm.tobytes(), audio.sample_rate

    def _wav(self, text: str) -> bytes:
        pcm, rate = self._pcm(text)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm)
        return buf.getvalue()

    def _ogg(self, text: str) -> bytes:
        pcm, rate = self._pcm(text)
        return self._ffmpeg(["-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", "pipe:0",
                             "-c:a", "libopus", "-b:a", "32k", "-f", "ogg", "pipe:1"], pcm)

    def _warm(self) -> dict:
        """Load both models now (dialogue mode: the first phrase must not wait ~seconds)."""
        self._require()
        t = time.monotonic()
        with self._asr_lock:
            self._recognizer()
        with self._tts_lock:
            self._synth()
        return {"took_s": round(time.monotonic() - t, 2)}

    # ---------- async API ----------

    async def warm(self) -> dict:
        return await asyncio.to_thread(self._warm)

    async def transcribe(self, data: bytes) -> Transcript:
        return await asyncio.to_thread(self._transcribe, data)

    async def speak_wav(self, text: str) -> bytes:
        return await asyncio.to_thread(self._wav, text)

    async def speak_ogg(self, text: str) -> bytes:
        return await asyncio.to_thread(self._ogg, text)


# ---------------------------------------------------------------- text for speech

_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️‍]")
_REPL = (("₽", " руб."), ("€", " евро"), ("%", " процентов"),
         ("&", " и "), ("→", " — "), ("≈", " около "), ("×", " на "))


def speakable(text: str, limit: int = MAX_SPEAK_CHARS) -> str:
    """Markdown answer → plain text a TTS voice can read. Code, not an LLM: cheap and exact."""
    t = str(text or "")
    t = re.sub(r"```.*?(```|$)", " (фрагмент кода пропущен). ", t, flags=re.S)
    lines, table = [], False
    for line in t.splitlines():
        s = line.strip()
        if s.startswith("|") and s.count("|") >= 2:
            if not table:
                lines.append("Таблица — смотрите в чате.")
            table = True
            continue
        table = False
        s = re.sub(r"^#{1,6}\s+", "", s)
        s = re.sub(r"^([-*+•]|\d{1,3}[.)])\s+", "", s)
        s = re.sub(r"^>\s?", "", s)
        if re.fullmatch(r"([-*_]\s*){3,}", s):
            continue
        if s and not re.search(r"[.!?:;…]$", s):
            s += "."
        lines.append(s)
    t = " ".join(x for x in lines if x)
    t = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1", t)
    t = re.sub(r"https?://\S+", "ссылка", t)
    t = re.sub(r"\[\d+(?:[,\s]+\d+)*\]", "", t)  # citations [1], [2, 3]
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"(\*\*|__|~~|\*|_(?=\S)|(?<=\S)_)", "", t)
    t = _EMOJI.sub("", t)
    for a, b in _REPL:
        t = t.replace(a, b)
    t = re.sub(r"\s+([.,!?;:])", r"\1", t)
    t = re.sub(r"\.{2,}", ".", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    if len(t) > limit:
        cut = t[:limit]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        t = (cut[: end + 1] if end > limit // 2 else cut) + " Дальше — в чате."
    return t
