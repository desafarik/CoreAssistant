package com.coreassistant.app

import android.Manifest
import android.app.Application
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.ProcessLifecycleOwner
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.launch
import java.util.concurrent.ConcurrentHashMap

class App : Application() {
    override fun onCreate() {
        super.onCreate()
        Prefs.init(this)
        Notes.channels(this)
        if (Prefs.healthEnabled) Health.schedule(this)
        Alarms.load(this)
    }
}

/** Runs started from this phone: their answers are announced when the app is in the background. */
object MyRuns {
    val ids: MutableSet<String> = ConcurrentHashMap.newKeySet()
    val text = ConcurrentHashMap<String, StringBuilder>()
}

fun appInForeground(): Boolean =
    ProcessLifecycleOwner.get().lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)

// ---------------------------------------------------------------- notifications

object Notes {
    const val CH_LIVE = "live"
    const val CH_APPROVAL = "approvals"
    const val CH_NOTIFY = "notify"
    const val CH_ANSWER = "answers"
    const val ID_LIVE = 1
    private val shownApprovals: MutableSet<String> = ConcurrentHashMap.newKeySet()

    fun channels(c: Context) {
        val nm = c.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CH_LIVE, "Связь с ассистентом", NotificationManager.IMPORTANCE_MIN)
            .apply { description = "Постоянный значок: приложение на связи и ждёт событий" })
        nm.createNotificationChannel(NotificationChannel(CH_APPROVAL, "Подтверждения", NotificationManager.IMPORTANCE_HIGH)
            .apply { description = "Ассистент просит разрешения на действие" })
        nm.createNotificationChannel(NotificationChannel(CH_NOTIFY, "Уведомления ассистента", NotificationManager.IMPORTANCE_DEFAULT)
            .apply { description = "Напоминания, дайджест, слежение за изменениями" })
        nm.createNotificationChannel(NotificationChannel(CH_ANSWER, "Ответы", NotificationManager.IMPORTANCE_DEFAULT)
            .apply { description = "Ответ готов, пока приложение свёрнуто" })
    }

    fun openApp(c: Context, chatId: String? = null, req: Int = 0): PendingIntent {
        val i = Intent(c, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        if (!chatId.isNullOrEmpty()) i.putExtra("chat_id", chatId)
        return PendingIntent.getActivity(c, req, i, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
    }

    private fun canPost(c: Context) = Build.VERSION.SDK_INT < 33 ||
        ContextCompat.checkSelfPermission(c, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED

    @Suppress("MissingPermission")
    fun post(c: Context, id: Int, n: Notification) {
        if (canPost(c)) NotificationManagerCompat.from(c).notify(id, n)
    }

    fun cancel(c: Context, id: Int) = NotificationManagerCompat.from(c).cancel(id)

    fun live(c: Context, online: Boolean): Notification =
        NotificationCompat.Builder(c, CH_LIVE)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(if (online) "Ассистент на связи" else "Нет связи с сервером")
            .setContentText(if (online) "Подтверждения и уведомления придут сюда" else "Подключусь, когда телефон будет в домашней сети")
            .setOngoing(true)
            .setSilent(true)
            .setContentIntent(openApp(c))
            .build()

    fun approvalId(approvalId: String) = 1000 + (approvalId.hashCode() and 0x7ffffff)

    fun approval(c: Context, approvalId: String, chatId: String, title: String, reason: String) {
        if (!shownApprovals.add(approvalId)) return
        val head = reason.lineSequence().firstOrNull { it.isNotBlank() }?.trim().orEmpty()
        val body = reason.trim().take(1500)
        fun action(approve: Boolean) = PendingIntent.getBroadcast(
            c, approvalId.hashCode() * 2 + if (approve) 1 else 0,
            Intent(c, ApprovalReceiver::class.java)
                .putExtra("id", approvalId).putExtra("approve", approve).putExtra("title", title),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val n = NotificationCompat.Builder(c, CH_APPROVAL)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle("✋ Нужно подтверждение: $title")
            .setContentText(head.ifEmpty { title })
            .setStyle(NotificationCompat.BigTextStyle().bigText(body.ifEmpty { title }))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setCategory(NotificationCompat.CATEGORY_MESSAGE)
            .setContentIntent(openApp(c, chatId, approvalId.hashCode()))
            .addAction(0, "Разрешить", action(true))
            .addAction(0, "Отклонить", action(false))
            .setAutoCancel(true)
            .build()
        post(c, approvalId(approvalId), n)
    }

    fun approvalDone(c: Context, approvalId: String) {
        cancel(c, approvalId(approvalId))
    }

    fun simple(c: Context, channel: String, id: Int, title: String, text: String, chatId: String? = null) {
        val n = NotificationCompat.Builder(c, channel)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(title)
            .setContentText(text.lineSequence().firstOrNull().orEmpty())
            .setStyle(NotificationCompat.BigTextStyle().bigText(text.take(3000)))
            .setContentIntent(openApp(c, chatId, id))
            .setAutoCancel(true)
            .build()
        post(c, id, n)
    }
}

// ---------------------------------------------------------------- foreground service

/**
 * Keeps the WebSocket to the server open while the app is in the background, so approvals
 * and notifications arrive at once — without Google Firebase (the server is on the home LAN).
 */
class LiveService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        val n = Notes.live(this, Live.connected.value)
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(Notes.ID_LIVE, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_REMOTE_MESSAGING)
        } else {
            startForeground(Notes.ID_LIVE, n)
        }
        Live.start(scope)
        scope.launch {
            Live.connected.collectLatest { online ->
                Notes.post(this@LiveService, Notes.ID_LIVE, Notes.live(this@LiveService, online))
                if (online) { syncApprovals(); Alarms.refresh(this@LiveService) }
            }
        }
        scope.launch { Live.events.collect { handle(it) } }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int = START_STICKY

    override fun onDestroy() {
        scope.cancel()
        Live.stop()
        super.onDestroy()
    }

    private suspend fun syncApprovals() {
        runCatching { Api.pendingApprovals() }.getOrNull()?.forEach { a ->
            Notes.approval(this, a.str("id"), a.str("chat_id"), a.str("title").ifEmpty { a.str("tool_id") }, a.str("reason"))
        }
    }

    private fun handle(ev: kotlinx.serialization.json.JsonObject) {
        val data = ev["data"].obj
        val runId = ev.str("run_id")
        val chatId = ev.str("chat_id")
        val replay = Live.isReplay(ev)
        when (ev.str("type")) {
            // replayed ones too: still pending after a reconnect (shown once per id)
            "approval_required" -> {
                Notes.approval(this, data.str("approval_id"), chatId,
                    data.str("title").ifEmpty { data.str("tool") }, data.str("reason"))
            }
            "approval_resolved" -> Notes.approvalDone(this, data.str("approval_id"))
            "alarms_changed" -> if (!replay) Alarms.refreshSoon(this)
            "notification" -> if (!replay) {
                val id = 5000 + (data.str("id").hashCode() and 0xffffff)
                Notes.simple(this, Notes.CH_NOTIFY, id, data.str("title"), plainText(data.str("body")))
            }
            "token" -> if (runId in MyRuns.ids) {
                MyRuns.text.getOrPut(runId) { StringBuilder() }.append(data.str("text"))
            }
            "run_finished" -> if (runId in MyRuns.ids) {
                MyRuns.ids.remove(runId)
                val text = MyRuns.text.remove(runId)?.toString().orEmpty()
                if (!appInForeground() && text.isNotBlank()) {
                    Notes.simple(this, Notes.CH_ANSWER, 9000 + (runId.hashCode() and 0xffff),
                        "Ответ готов", plainText(text), chatId)
                }
            }
        }
    }

    companion object {
        fun start(c: Context) {
            if (!Prefs.paired) return
            ContextCompat.startForegroundService(c, Intent(c, LiveService::class.java))
        }

        fun stop(c: Context) {
            c.stopService(Intent(c, LiveService::class.java))
        }
    }
}

/** "Разрешить" / "Отклонить" straight from the notification. */
class ApprovalReceiver : BroadcastReceiver() {
    override fun onReceive(c: Context, intent: Intent) {
        val id = intent.getStringExtra("id") ?: return
        val approve = intent.getBooleanExtra("approve", false)
        val title = intent.getStringExtra("title").orEmpty()
        val pending = goAsync()
        CoroutineScope(Dispatchers.IO).launch {
            try {
                Api.decide(id, approve)
                Notes.approvalDone(c, id)
                Notes.simple(c, Notes.CH_NOTIFY, Notes.approvalId(id),
                    if (approve) "✅ Разрешено" else "⛔ Отклонено", title)
            } catch (e: Exception) {
                Notes.simple(c, Notes.CH_NOTIFY, Notes.approvalId(id), "Не получилось: $title",
                    e.message ?: "ошибка")
            } finally {
                pending.finish()
            }
        }
    }
}

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(c: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED || intent.action == Intent.ACTION_MY_PACKAGE_REPLACED) {
            Prefs.init(c)
            LiveService.start(c)
        }
    }
}
