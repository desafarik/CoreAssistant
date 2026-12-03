package com.coreassistant.app

import android.content.Context
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.media.MediaRecorder
import android.os.Build
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File

/** Push-to-talk recording (AAC/M4A, the server decodes it with ffmpeg) and reply playback. */
class Voice(private val context: Context) {
    private var recorder: MediaRecorder? = null
    private var file: File? = null
    private var player: MediaPlayer? = null
    private var started = 0L

    val recording get() = recorder != null
    val playing get() = player != null

    fun startRecording() {
        stopPlayback()
        val f = File(context.cacheDir, "rec.m4a")
        val r = if (Build.VERSION.SDK_INT >= 31) MediaRecorder(context) else @Suppress("DEPRECATION") MediaRecorder()
        r.setAudioSource(MediaRecorder.AudioSource.VOICE_RECOGNITION)
        r.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
        r.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
        r.setAudioChannels(1)
        r.setAudioSamplingRate(16000)
        r.setAudioEncodingBitRate(48000)
        r.setOutputFile(f.absolutePath)
        r.prepare()
        r.start()
        recorder = r
        file = f
        started = System.currentTimeMillis()
    }

    /** Stops and returns the recording, or null if it was too short to hold a word. */
    fun stopRecording(): ByteArray? {
        val r = recorder ?: return null
        recorder = null
        val long = System.currentTimeMillis() - started > 600
        runCatching { r.stop() }
        r.release()
        val f = file ?: return null
        return if (long && f.length() > 0) f.readBytes() else null
    }

    fun cancelRecording() {
        stopRecording()
    }

    suspend fun play(wav: ByteArray, onDone: () -> Unit = {}) {
        stopPlayback()
        val f = withContext(Dispatchers.IO) { File(context.cacheDir, "say.wav").apply { writeBytes(wav) } }
        val p = MediaPlayer()
        p.setAudioAttributes(AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_ASSISTANT)
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
        p.setDataSource(f.absolutePath)
        p.setOnCompletionListener { stopPlayback(); onDone() }
        p.prepare()
        p.start()
        player = p
    }

    fun stopPlayback() {
        player?.let { runCatching { it.stop() }; it.release() }
        player = null
    }
}
