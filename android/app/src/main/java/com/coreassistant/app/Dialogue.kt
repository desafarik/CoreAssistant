package com.coreassistant.app

import android.annotation.SuppressLint
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaPlayer
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.NoiseSuppressor
import android.content.Context
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.atomic.AtomicInteger
import kotlin.coroutines.resume
import kotlin.math.sqrt

/**
 * Hands-free conversation, the same design as the panel's 🎧: an energy VAD cuts phrases, the
 * server recognises them (local GigaAM), the answer is spoken sentence by sentence while the
 * model is still writing, and talking over the assistant interrupts it. With the wake word on,
 * only phrases that start with «Ассистент…» are sent.
 */
class Dialogue(
    private val context: Context,
    private val scope: CoroutineScope,
    private val onPhrase: suspend (String) -> Unit,
    private val onQuit: () -> Unit,
) {
    enum class St { Off, Loading, Listen, Hear, Think, Speak }

    val state = MutableStateFlow(St.Off)
    val level = MutableStateFlow(0f)
    val asleep = MutableStateFlow(false)

    private var rec: AudioRecord? = null
    private var loop: Job? = null
    private var aec: AcousticEchoCanceler? = null
    private var ns: NoiseSuppressor? = null

    // VAD
    private var noise = 0.004
    private var echo = 0.0
    private var loud = 0
    private var inSpeech = false
    private var silence = 0.0
    private val preroll = ArrayDeque<ShortArray>()
    private val frames = mutableListOf<ShortArray>()
    @Volatile private var ready = false

    // speech output
    private data class Item(val epoch: Int, val text: String, val audio: Deferred<ByteArray?>)
    private val queue = Channel<Item>(Channel.UNLIMITED)
    private val pending = AtomicInteger(0)
    @Volatile private var epoch = 0
    @Volatile private var player: MediaPlayer? = null
    private var speaker: Job? = null
    private val spoken = StringBuilder()

    // runs whose answers are spoken
    private class RunText { val buf = StringBuilder(); var code = false; var table = false; var said = false }
    private val runs = HashMap<String, RunText>()

    private var awakeUntil = 0L
    private var followUp = false

    val on get() = state.value != St.Off
    private fun speaking() = player != null || pending.get() > 0
    private fun awake() = !Prefs.wakeWord || System.currentTimeMillis() < awakeUntil

    @SuppressLint("MissingPermission") // the caller asks for RECORD_AUDIO first
    fun start() {
        if (on) return
        state.value = St.Loading
        noise = 0.004; echo = 0.0; loud = 0; inSpeech = false; silence = 0.0
        preroll.clear(); frames.clear(); spoken.clear(); runs.clear()
        awakeUntil = 0; followUp = false; ready = false
        val min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val r = AudioRecord(MediaRecorder.AudioSource.VOICE_COMMUNICATION, RATE, AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT, maxOf(min, FRAME * 8))
        if (AcousticEchoCanceler.isAvailable()) aec = AcousticEchoCanceler.create(r.audioSessionId)?.apply { enabled = true }
        if (NoiseSuppressor.isAvailable()) ns = NoiseSuppressor.create(r.audioSessionId)?.apply { enabled = true }
        r.startRecording()
        rec = r
        speaker = scope.launch { speakLoop() }
        loop = scope.launch(Dispatchers.IO) {
            val buf = ShortArray(FRAME)
            while (isActive && rec === r) {
                var n = 0
                while (n < FRAME) { val got = r.read(buf, n, FRAME - n); if (got <= 0) break; n += got }
                if (n < FRAME) continue
                frame(buf.copyOf())
            }
        }
        scope.launch {
            runCatching { Api.voiceWarm() }.onFailure {
                stop(); return@launch
            }
            ready = true
            setListen()
            say(if (Prefs.wakeWord) "Я рядом. Скажите «Ассистент», когда понадоблюсь." else "Слушаю.")
        }
    }

    fun stop() {
        if (!on) return
        state.value = St.Off
        interrupt()
        loop?.cancel(); speaker?.cancel()
        rec?.let { runCatching { it.stop() }; it.release() }
        rec = null
        aec?.release(); ns?.release(); aec = null; ns = null
        level.value = 0f
    }

    private fun setListen() {
        if (followUp) { followUp = false; awakeUntil = System.currentTimeMillis() + FOLLOW_MS }
        asleep.value = !awake()
        if (on) state.value = St.Listen
    }

    // ---------------------------------------------------------------- input

    private fun frame(x: ShortArray) {
        if (!on) return
        var sum = 0.0
        for (v in x) { val f = v / 32768.0; sum += f * f }
        val rms = sqrt(sum / x.size)
        level.value = maxOf(rms.toFloat(), level.value * 0.8f)
        if (!ready) return
        if (state.value == St.Listen) asleep.value = !awake()
        val frameS = x.size.toDouble() / RATE
        val talking = speaking()
        if (!inSpeech) {
            val base = maxOf(noise * 2.5, 0.006)
            val thr = if (talking) maxOf(base, echo * 2.5, 0.03) else base
            val need = kotlin.math.ceil((if (talking) 0.4 else 0.25) / frameS).toInt()
            preroll.addLast(x); if (preroll.size > PREROLL) preroll.removeFirst()
            if (rms > thr) loud++ else {
                loud = 0
                if (talking) echo = echo * 0.95 + rms * 0.05 else noise = minOf(0.05, noise * 0.98 + rms * 0.02)
            }
            if (loud >= need) {
                inSpeech = true
                frames.clear(); frames.addAll(preroll); preroll.clear(); silence = 0.0
                if (awake() || talking) interrupt() // barge-in
                state.value = St.Hear
            }
            return
        }
        frames += x
        silence = if (rms < maxOf(noise * 2, 0.005)) silence + frameS else 0.0
        if (silence >= END_SILENCE_S || frames.size * frameS > MAX_S) {
            inSpeech = false; loud = 0
            val phrase = frames.toList(); frames.clear()
            scope.launch { phrase(phrase) }
        }
    }

    private suspend fun phrase(pcm: List<ShortArray>) {
        val seconds = pcm.sumOf { it.size }.toDouble() / RATE
        if (seconds < 0.5) { if (speaking()) state.value = St.Speak else setListen(); return }
        state.value = St.Think
        var text = runCatching { Api.transcribe(wav(pcm), "audio/wav").trim() }.getOrDefault("")
        if (!on) return
        if (text.isEmpty() || echoLike(text)) { if (speaking()) state.value = St.Speak else setListen(); return }
        if (!awake()) {
            val m = WAKE.find(text)
            if (m == null) { setListen(); return }
            text = text.substring(m.range.last + 1).trim()
            if (!text.any { it.isLetterOrDigit() }) { followUp = true; say("Да?"); return }
        }
        if (QUIT.matches(text.lowercase())) { say("Хорошо, заканчиваем."); kotlinx.coroutines.delay(1600); onQuit(); return }
        awakeUntil = System.currentTimeMillis() + 120_000
        followUp = true
        onPhrase(text)
    }

    private fun echoLike(text: String): Boolean {
        val words = Regex("[а-яёa-z0-9]{3,}").findAll(text.lowercase()).map { it.value }.toList()
        if (words.isEmpty()) return true
        val said = spoken.toString().lowercase()
        return words.count { said.contains(it) }.toDouble() / words.size >= 0.7
    }

    private fun wav(pcm: List<ShortArray>): ByteArray {
        val n = pcm.sumOf { it.size }
        val data = ByteBuffer.allocate(n * 2).order(ByteOrder.LITTLE_ENDIAN)
        pcm.forEach { f -> f.forEach { data.putShort(it) } }
        val out = ByteArrayOutputStream()
        val h = ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN)
        h.put("RIFF".toByteArray()); h.putInt(36 + n * 2); h.put("WAVE".toByteArray())
        h.put("fmt ".toByteArray()); h.putInt(16); h.putShort(1); h.putShort(1); h.putInt(RATE)
        h.putInt(RATE * 2); h.putShort(2); h.putShort(16)
        h.put("data".toByteArray()); h.putInt(n * 2)
        out.write(h.array()); out.write(data.array())
        return out.toByteArray()
    }

    // ---------------------------------------------------------------- answers

    fun track(runId: String) { runs[runId] = RunText(); state.value = St.Think }
    fun tracks(runId: String) = runId in runs

    fun approvalNeeded() = say("Нужно ваше подтверждение — оно на экране.")

    fun feed(runId: String, text: String) {
        val st = runs[runId] ?: return
        st.buf.append(text)
        while (true) {
            val m = Regex("\\n+|[.!?…]+[\"»)]*\\s+").find(st.buf) ?: break
            val end = m.range.last + 1
            segment(st, st.buf.substring(0, end)); st.buf.delete(0, end)
        }
        if (st.buf.length > 280 && !st.code) {
            val cut = maxOf(st.buf.lastIndexOf(", "), st.buf.lastIndexOf("; "))
            if (cut > 80) { segment(st, st.buf.substring(0, cut + 1)); st.buf.delete(0, cut + 2) }
        }
    }

    fun finish(runId: String, status: String) {
        val st = runs.remove(runId) ?: return
        segment(st, st.buf.toString())
        if (status != "succeeded" && status != "cancelled" && !st.said) say("Не получилось ответить — подробности в чате.")
        if (!speaking()) setListen()
    }

    private fun segment(st: RunText, seg: String) {
        for (line in seg.split("\n")) {
            val l = line.trim()
            if (l.isEmpty()) continue
            if (l.startsWith("```")) { st.code = !st.code; if (st.code) say("Код — в чате."); continue }
            if (st.code) continue
            if (Regex("^\\|.*\\|").containsMatchIn(l)) { if (!st.table) say("Таблица — в чате."); st.table = true; continue }
            st.table = false
            if (l.any { it.isLetterOrDigit() }) { st.said = true; say(plainText(l)) }
        }
    }

    fun say(text: String) {
        if (!on || text.isBlank()) return
        val e = epoch
        pending.incrementAndGet()
        val audio = scope.async(Dispatchers.IO) { runCatching { Api.speak(text) }.getOrNull() }
        queue.trySend(Item(e, text, audio))
    }

    private suspend fun speakLoop() {
        for (item in queue) {
            try {
                if (item.epoch != epoch) continue
                val bytes = item.audio.await() ?: continue
                if (item.epoch != epoch || !on) continue
                state.value = St.Speak
                spoken.append(' ').append(item.text)
                if (spoken.length > 4000) spoken.delete(0, spoken.length - 4000)
                play(bytes)
            } finally {
                pending.decrementAndGet()
                if (!speaking() && on && !inSpeech) {
                    if (runs.isEmpty()) setListen() else state.value = St.Think
                }
            }
        }
    }

    private suspend fun play(wav: ByteArray) {
        val f = withContext(Dispatchers.IO) { File(context.cacheDir, "dlg-${System.nanoTime()}.wav").apply { writeBytes(wav) } }
        try {
            suspendCancellableCoroutine { cont ->
                val p = MediaPlayer()
                var released = false
                fun done() {
                    if (player === p) player = null
                    if (!released) { released = true; runCatching { p.stop() }; runCatching { p.release() } }
                    if (cont.isActive) cont.resume(Unit)
                }
                p.setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ASSISTANT)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
                p.setDataSource(f.absolutePath)
                p.setOnCompletionListener { synchronized(this) { done() } }
                p.setOnErrorListener { _, _, _ -> synchronized(this) { done() }; true }
                player = p
                stopCurrent = { synchronized(this) { done() } }
                p.prepare(); p.start()
                cont.invokeOnCancellation { synchronized(this) { done() } }
            }
        } finally { stopCurrent = null; f.delete() }
    }

    @Volatile private var stopCurrent: (() -> Unit)? = null

    /** Stop talking now: drop queued sentences and the current one. */
    fun interrupt() {
        epoch++
        stopCurrent?.invoke()
    }

    /** The user's new phrase cancels the old answer; its late tokens are not spoken. */
    fun forgetRuns() { runs.clear() }

    companion object {
        const val RATE = 16000
        const val FRAME = 512 // 32 ms
        const val PREROLL = 16
        const val END_SILENCE_S = 0.8
        const val MAX_S = 30.0
        const val FOLLOW_MS = 8000L
        val WAKE = Regex("^[\\s,.!?-]*(?:(?:эй|слушай|окей|ок|о)[\\s,]+)?(?:а+с+и+с+т+е+н+т\\S*|ассистен\\S*|помощни\\S*)[\\s,.!?-]*",
            RegexOption.IGNORE_CASE)
        val QUIT = Regex("^(хватит|стоп|выход|закончим|заканчиваем|пока|отбой)[\\s.!,]*$")
    }
}
