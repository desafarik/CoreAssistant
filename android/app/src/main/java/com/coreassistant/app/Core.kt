package com.coreassistant.app

import android.content.Context
import android.content.SharedPreferences
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import java.io.IOException
import java.util.UUID
import java.util.concurrent.TimeUnit

// ---------------------------------------------------------------- settings

object Prefs {
    private lateinit var sp: SharedPreferences

    fun init(c: Context) {
        sp = c.getSharedPreferences("coreassistant", Context.MODE_PRIVATE)
        themeState.value = sp.getString("theme", "system") ?: "system"
        dynamicState.value = sp.getBoolean("dynamic", false)
        wakeState.value = sp.getBoolean("wake", false)
    }

    // Observable by Compose: changing them in Settings restyles the app at once.
    private val themeState = androidx.compose.runtime.mutableStateOf("system")
    private val dynamicState = androidx.compose.runtime.mutableStateOf(false)
    private val wakeState = androidx.compose.runtime.mutableStateOf(false)
    var theme: String
        get() = themeState.value
        set(v) { themeState.value = v; sp.edit().putString("theme", v).apply() }
    var dynamicColor: Boolean
        get() = dynamicState.value
        set(v) { dynamicState.value = v; sp.edit().putBoolean("dynamic", v).apply() }
    var wakeWord: Boolean
        get() = wakeState.value
        set(v) { wakeState.value = v; sp.edit().putBoolean("wake", v).apply() }

    var baseUrl: String
        get() = sp.getString("url", "") ?: ""
        set(v) = sp.edit().putString("url", v.trimEnd('/')).apply()
    var token: String
        get() = sp.getString("token", "") ?: ""
        set(v) = sp.edit().putString("token", v).apply()
    var deviceName: String
        get() = sp.getString("name", "") ?: ""
        set(v) = sp.edit().putString("name", v).apply()
    var lastSeq: Long
        get() = sp.getLong("seq", 0L)
        set(v) = sp.edit().putLong("seq", v).apply()
    var autospeak: Boolean
        get() = sp.getBoolean("autospeak", true)
        set(v) = sp.edit().putBoolean("autospeak", v).apply()

    val paired: Boolean get() = baseUrl.isNotEmpty() && token.isNotEmpty()

    // Health Connect sync: on/off, and per data type the time up to which it was sent
    var healthEnabled: Boolean
        get() = sp.getBoolean("health", false)
        set(v) = sp.edit().putBoolean("health", v).apply()
    var healthLastSync: Long
        get() = sp.getLong("health_last", 0L)
        set(v) = sp.edit().putLong("health_last", v).apply()
    fun healthSince(kind: String): Long = sp.getLong("health_since_$kind", 0L)
    fun setHealthSince(kind: String, ms: Long) = sp.edit().putLong("health_since_$kind", ms).apply()
    fun healthReset() {
        val e = sp.edit()
        sp.all.keys.filter { it.startsWith("health_since_") }.forEach { e.remove(it) }
        e.apply()
    }

    fun forget() {
        sp.edit().remove("token").remove("seq").apply()
    }
}

// ---------------------------------------------------------------- JSON helpers

val JsonElement?.obj: JsonObject get() = (this as? JsonObject) ?: JsonObject(emptyMap())
fun JsonElement?.str(key: String): String =
    ((this as? JsonObject)?.get(key) as? JsonPrimitive)?.contentOrNull ?: ""
fun JsonElement?.long(key: String): Long =
    ((this as? JsonObject)?.get(key) as? JsonPrimitive)?.longOrNull ?: 0L
fun JsonElement?.arr(): List<JsonElement> = (this as? JsonArray) ?: emptyList()

// ---------------------------------------------------------------- REST

class ApiError(val code: Int, message: String) : IOException(message)

object Api {
    val json = Json { ignoreUnknownKeys = true }
    val http: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(150, TimeUnit.SECONDS)
        .writeTimeout(60, TimeUnit.SECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .build()
    private val JSON_TYPE = "application/json".toMediaType()

    private fun request(path: String, base: String = Prefs.baseUrl, auth: Boolean = true): Request.Builder {
        val b = Request.Builder().url(base + path)
        if (auth) b.header("Authorization", "Bearer ${Prefs.token}")
        return b
    }

    private fun check(r: Response): ByteArray {
        val bytes = r.body?.bytes() ?: ByteArray(0)
        if (!r.isSuccessful) {
            val detail = runCatching {
                val d = json.parseToJsonElement(bytes.decodeToString()).obj["detail"]
                when (d) {
                    is JsonPrimitive -> d.content
                    is JsonArray -> d.joinToString("; ") { it.str("msg") }
                    else -> ""
                }
            }.getOrDefault("")
            val text = detail.ifEmpty {
                when (r.code) {
                    401 -> "телефон отвязан от сервера — подключите заново"
                    else -> "ошибка сервера ${r.code}"
                }
            }
            throw ApiError(r.code, text)
        }
        return bytes
    }

    private suspend fun exec(req: Request): ByteArray = withContext(Dispatchers.IO) {
        try {
            http.newCall(req).execute().use { check(it) }
        } catch (e: ApiError) {
            throw e
        } catch (e: IOException) {
            throw ApiError(0, "нет связи с сервером (${e.message ?: e.javaClass.simpleName}). Телефон в домашнем Wi-Fi?")
        }
    }

    private suspend fun getJson(path: String): JsonElement =
        json.parseToJsonElement(exec(request(path).get().build()).decodeToString())

    private suspend fun sendJson(method: String, path: String, body: JsonElement = JsonObject(emptyMap()),
                                 base: String = Prefs.baseUrl, auth: Boolean = true): JsonElement {
        val bytes = exec(request(path, base, auth).method(method, body.toString().toRequestBody(JSON_TYPE)).build())
        val text = bytes.decodeToString()
        return if (text.isBlank()) JsonNull else json.parseToJsonElement(text)
    }

    suspend fun pair(base: String, code: String, name: String): JsonElement =
        sendJson("POST", "/api/v1/pair", buildJsonObject { put("code", code); put("name", name) }, base, auth = false)

    suspend fun me() = getJson("/api/v1/me")
    suspend fun chats() = getJson("/api/v1/chats?limit=100").arr()
    suspend fun createChat(title: String) =
        sendJson("POST", "/api/v1/chats", buildJsonObject { put("title", title) })
    suspend fun messages(chatId: String) = getJson("/api/v1/chats/$chatId/messages?limit=200").arr()
    suspend fun send(chatId: String, text: String): String =
        sendJson("POST", "/api/v1/chats/$chatId/messages", buildJsonObject {
            put("text", text); put("client_msg_id", UUID.randomUUID().toString())
        }).str("run_id")
    suspend fun pendingApprovals() = getJson("/api/v1/approvals?status=pending").arr()
    suspend fun decide(id: String, approve: Boolean) =
        sendJson("POST", "/api/v1/approvals/$id", buildJsonObject {
            put("decision", if (approve) "approve" else "reject")
        })
    suspend fun cancel(runId: String) = sendJson("POST", "/api/v1/runs/$runId/cancel")

    suspend fun transcribe(audio: ByteArray, mime: String): String {
        val body: RequestBody = audio.toRequestBody(mime.toMediaType())
        val bytes = exec(request("/api/v1/voice/transcribe").post(body).build())
        return json.parseToJsonElement(bytes.decodeToString()).str("text")
    }

    suspend fun speak(text: String): ByteArray =
        exec(request("/api/v1/voice/speak").post(
            buildJsonObject { put("text", text) }.toString().toRequestBody(JSON_TYPE)).build())

    suspend fun voiceStatus() = getJson("/api/v1/voice")
    suspend fun voiceWarm() = sendJson("POST", "/api/v1/voice/warmup")

    // chats
    suspend fun renameChat(id: String, title: String) =
        sendJson("PATCH", "/api/v1/chats/$id", buildJsonObject { put("title", title) })
    suspend fun deleteChat(id: String) = sendJson("DELETE", "/api/v1/chats/$id")

    // files: the assistant reads "Файл: uploads/<name>" in a message
    suspend fun upload(name: String, bytes: ByteArray, mime: String): JsonElement {
        val q = java.net.URLEncoder.encode(name, "UTF-8")
        val out = exec(request("/api/v1/files?name=$q").post(bytes.toRequestBody(mime.toMediaType())).build())
        return json.parseToJsonElement(out.decodeToString())
    }

    // tasks and suggested tasks
    suspend fun tasks(status: String = "open") = getJson("/api/v1/tasks?status=$status").arr()
    suspend fun createTask(body: JsonObject) = sendJson("POST", "/api/v1/tasks", body)
    suspend fun patchTask(id: String, body: JsonObject) = sendJson("PATCH", "/api/v1/tasks/$id", body)
    suspend fun intents() = getJson("/api/v1/intents?status=suggested").arr()
    suspend fun decideIntent(id: String, action: String) =
        sendJson("POST", "/api/v1/intents/$id", buildJsonObject { put("action", action) })

    // notifications
    suspend fun notifications() = getJson("/api/v1/notifications?limit=100")
    suspend fun readNotifications() = sendJson("POST", "/api/v1/notifications/read", buildJsonObject { })

    // memory
    suspend fun memory(q: String = "", status: String = "") = getJson(buildString {
        append("/api/v1/memory?limit=200")
        if (q.isNotBlank()) append("&q=" + java.net.URLEncoder.encode(q, "UTF-8"))
        if (status.isNotBlank()) append("&status=$status")
    }).arr()
    suspend fun memoryAdd(content: String, kind: String) =
        sendJson("POST", "/api/v1/memory", buildJsonObject { put("content", content); put("kind", kind) })
    suspend fun memoryPatch(id: String, body: JsonObject) = sendJson("PATCH", "/api/v1/memory/$id", body)
    suspend fun memoryDelete(id: String) = sendJson("DELETE", "/api/v1/memory/$id")

    // research
    suspend fun research() = getJson("/api/v1/research?limit=100")
    suspend fun researchOne(id: String) = getJson("/api/v1/research/$id")
    suspend fun researchStart(question: String, depth: String) =
        sendJson("POST", "/api/v1/research", buildJsonObject { put("question", question); put("depth", depth) })
    suspend fun researchCancel(id: String) = sendJson("POST", "/api/v1/research/$id/cancel")
    suspend fun researchDelete(id: String) = sendJson("DELETE", "/api/v1/research/$id")
    suspend fun researchDocx(id: String): ByteArray =
        exec(request("/api/v1/research/$id/download?format=docx").get().build())

    // spending
    suspend fun usage(days: Int) = getJson("/api/v1/usage?days=$days")

    // smart home
    suspend fun home() = getJson("/api/v1/home")
    suspend fun homeToggle(entityId: String) =
        sendJson("POST", "/api/v1/home/toggle", buildJsonObject { put("entity_id", entityId) })
    suspend fun homeLightsOff() = sendJson("POST", "/api/v1/home/lights_off")

    // health (Health Connect -> server)
    suspend fun vitalsIngest(samples: JsonArray) =
        sendJson("POST", "/api/v1/vitals/ingest", buildJsonObject { put("samples", samples) })
    suspend fun vitalsStatus() = getJson("/api/v1/vitals/status")
    suspend fun vitalsSummary(days: Int) = getJson("/api/v1/vitals/summary?days=$days")

    // alarms
    suspend fun alarms() = getJson("/api/v1/alarms").arr()
    suspend fun alarmCreate(body: JsonObject) = sendJson("POST", "/api/v1/alarms", body)
    suspend fun alarmPatch(id: String, body: JsonObject) = sendJson("PATCH", "/api/v1/alarms/$id", body)
    suspend fun alarmDelete(id: String) = sendJson("DELETE", "/api/v1/alarms/$id")
    suspend fun alarmSkip(id: String) = sendJson("POST", "/api/v1/alarms/$id/skip")
    suspend fun alarmFired(id: String) = sendJson("POST", "/api/v1/alarms/$id/fired")
}

// ---------------------------------------------------------------- live events (/ws/session)

object Live {
    /** Run events: {seq, run_id, chat_id, type, data}. */
    val events = MutableSharedFlow<JsonObject>(extraBufferCapacity = 512)
    val connected = MutableStateFlow(false)
    val unauthorized = MutableStateFlow(false)

    /** Events with seq <= this were sent as catch-up after (re)connecting, not live. */
    @Volatile var readySeq = 0L
    private var job: Job? = null
    @Volatile private var socket: WebSocket? = null

    fun isReplay(ev: JsonObject) = ev.long("seq") <= readySeq

    fun start(scope: CoroutineScope) {
        if (job?.isActive == true) return
        job = scope.launch(Dispatchers.IO) {
            var backoff = 1000L
            while (isActive) {
                if (!Prefs.paired || unauthorized.value) { delay(2000); continue }
                val closed = CompletableDeferred<Int>()
                val url = Prefs.baseUrl.replaceFirst("http", "ws") + "/ws/session"
                val ws = Api.http.newWebSocket(Request.Builder().url(url).build(), Listener(closed))
                socket = ws
                val code = closed.await()
                socket = null
                connected.value = false
                if (code == 4401) { unauthorized.value = true; continue }
                delay(backoff)
                backoff = (backoff * 2).coerceAtMost(30_000L)
                if (code == 1000) backoff = 1000L
            }
        }
    }

    /** Reconnect now (e.g. the app came to the foreground or the network changed). */
    fun kick() {
        socket?.cancel()
    }

    fun stop() {
        job?.cancel(); job = null; socket?.cancel(); connected.value = false
    }

    private class Listener(val closed: CompletableDeferred<Int>) : WebSocketListener() {
        override fun onOpen(webSocket: WebSocket, response: Response) {
            webSocket.send(buildJsonObject { put("type", "auth"); put("token", Prefs.token) }.toString())
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            val ev = runCatching { Api.json.parseToJsonElement(text).jsonObject }.getOrNull() ?: return
            when (ev.str("type")) {
                "ready" -> {
                    val last = ev.long("last_seq")
                    readySeq = last
                    val mine = Prefs.lastSeq
                    // first start or a reset database: no history replay; a long gap: skip ahead
                    val after = if (mine <= 0 || mine > last || last - mine > 3000) last else mine
                    webSocket.send(buildJsonObject { put("type", "subscribe"); put("after_seq", after) }.toString())
                    connected.value = true
                    unauthorized.value = false
                }
                "pong", "cancel_result", "error" -> Unit
                else -> {
                    val seq = ev.long("seq")
                    if (seq > 0) {
                        if (ev.str("type") != "token" && seq > Prefs.lastSeq) Prefs.lastSeq = seq
                        events.tryEmit(ev)
                    }
                }
            }
        }

        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            webSocket.close(1000, null)
            closed.complete(code)
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            closed.complete(code)
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            closed.complete(if (response?.code == 401) 4401 else -1)
        }
    }
}

/** Plain text that reads well from Markdown (TTS and notifications). */
fun plainText(md: String): String = md
    .replace(Regex("```.*?(```|$)", RegexOption.DOT_MATCHES_ALL), " (код — в чате) ")
    .replace(Regex("(?m)^#{1,6}\\s+"), "")
    .replace(Regex("\\*\\*|__|`"), "")
    .replace(Regex("\\[([^\\]]+)]\\((https?://[^)]+)\\)"), "$1")
    .trim()
