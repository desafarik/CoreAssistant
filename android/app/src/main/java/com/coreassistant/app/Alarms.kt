package com.coreassistant.app

import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.media.RingtoneManager
import android.os.Build
import android.os.Bundle
import android.os.IBinder
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Alarm
import androidx.compose.material.icons.outlined.AlarmOff
import androidx.compose.material.icons.outlined.Snooze
import androidx.compose.material3.Button
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.coreassistant.app.ui.AppTheme
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonPrimitive
import java.time.DayOfWeek
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.ZoneId
import java.time.ZonedDateTime

/**
 * Alarms live on the server (so the assistant can manage them); the phone keeps a cached copy,
 * schedules each one with AlarmManager.setAlarmClock (exact, shown in the status bar, survives
 * Doze) and rings with a full-screen activity. The cache makes alarms work without the network
 * and after a reboot.
 */
object Alarms {
    val list = MutableStateFlow<List<JsonObject>>(emptyList())
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private const val CACHE = "alarms_cache"
    private const val SCHEDULED = "alarms_scheduled"
    const val EXTRA_ID = "alarm_id"
    const val EXTRA_LABEL = "alarm_label"
    const val EXTRA_SNOOZE = "alarm_snooze"
    const val SNOOZE_ID = "snooze"

    private fun sp(c: Context) = c.getSharedPreferences("alarms", Context.MODE_PRIVATE)

    fun load(c: Context) {
        val raw = sp(c).getString(CACHE, "[]") ?: "[]"
        list.value = runCatching { Api.json.parseToJsonElement(raw).arr().map { it.obj } }.getOrDefault(emptyList())
    }

    private fun save(c: Context, items: List<JsonObject>) {
        list.value = items.sortedWith(compareBy({ it.int("hour") }, { it.int("minute") }))
        sp(c).edit().putString(CACHE, JsonArray(items).toString()).apply()
    }

    /** Fetch from the server, cache, reschedule. Errors keep the cached schedule. */
    suspend fun refresh(c: Context) {
        val items = runCatching { Api.alarms().map { it.obj } }.getOrNull() ?: return
        save(c, items)
        schedule(c)
    }

    fun refreshSoon(c: Context) { scope.launch { refresh(c.applicationContext) } }

    fun JsonElement?.int(k: String): Int = ((this as? JsonObject)?.get(k) as? JsonPrimitive)?.intOrNull ?: 0
    fun JsonElement?.bool(k: String): Boolean = ((this as? JsonObject)?.get(k) as? JsonPrimitive)?.booleanOrNull ?: false

    /** Next ring in the phone's zone (same rules as the server's alarms.service.next_fire). */
    fun next(a: JsonObject, now: ZonedDateTime = ZonedDateTime.now()): ZonedDateTime? {
        if (!a.bool("enabled")) return null
        val h = a.int("hour"); val m = a.int("minute")
        val days = a["days"].arr().mapNotNull { (it as? JsonPrimitive)?.intOrNull }.toSet()
        val zone = now.zone
        if (days.isEmpty()) {
            val date = a.str("date")
            if (date.isNotEmpty()) {
                val t = LocalDateTime.of(LocalDate.parse(date), java.time.LocalTime.of(h, m)).atZone(zone)
                return if (t.isAfter(now)) t else null
            }
            val t = now.withHour(h).withMinute(m).withSecond(0).withNano(0)
            return if (t.isAfter(now)) t else t.plusDays(1)
        }
        val skip = a.str("skip_until").takeIf { it.isNotEmpty() }?.let { LocalDate.parse(it) }
        for (i in 0..14) {
            val d = now.toLocalDate().plusDays(i.toLong())
            val wd = d.dayOfWeek.value - 1 // 0 = Monday
            if (wd !in days || (skip != null && !d.isAfter(skip))) continue
            val t = LocalDateTime.of(d, java.time.LocalTime.of(h, m)).atZone(zone)
            if (t.isAfter(now)) return t
        }
        return null
    }

    private fun pending(c: Context, id: String, label: String, snooze: Boolean = false): PendingIntent {
        val i = Intent(c, AlarmReceiver::class.java).putExtra(EXTRA_ID, id).putExtra(EXTRA_LABEL, label)
            .putExtra(EXTRA_SNOOZE, snooze).setAction("alarm:$id")
        return PendingIntent.getBroadcast(c, id.hashCode(), i,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
    }

    private fun showIntent(c: Context): PendingIntent =
        PendingIntent.getActivity(c, 7, Intent(c, MainActivity::class.java).putExtra("open", "alarms"),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)

    fun schedule(c: Context) {
        val am = c.getSystemService(AlarmManager::class.java)
        val old = sp(c).getStringSet(SCHEDULED, emptySet()).orEmpty()
        val now = sp(c)
        val ids = HashSet<String>()
        for (a in list.value) {
            val id = a.str("id")
            val at = next(a) ?: continue
            if (Build.VERSION.SDK_INT >= 31 && !am.canScheduleExactAlarms()) break
            am.setAlarmClock(AlarmManager.AlarmClockInfo(at.toInstant().toEpochMilli(), showIntent(c)),
                pending(c, id, a.str("label")))
            ids += id
        }
        for (id in old - ids) {
            if (id != SNOOZE_ID) am.cancel(pending(c, id, ""))
        }
        now.edit().putStringSet(SCHEDULED, ids + old.filter { it == SNOOZE_ID }).apply()
        AlarmWidget.update(c)
    }

    fun snooze(c: Context, id: String, label: String, minutes: Int) {
        val am = c.getSystemService(AlarmManager::class.java)
        val at = System.currentTimeMillis() + minutes * 60_000L
        if (Build.VERSION.SDK_INT >= 31 && !am.canScheduleExactAlarms()) return
        am.setAlarmClock(AlarmManager.AlarmClockInfo(at, showIntent(c)), pending(c, SNOOZE_ID, label, snooze = true)
            .also { }) // one snooze slot at a time
        sp(c).edit().putString("snooze_for", id).apply()
    }

    /** After ringing: a one-off is done (locally at once, on the server when reachable). */
    fun fired(c: Context, id: String) {
        if (id == SNOOZE_ID || id.isEmpty()) return
        val items = list.value.map { a ->
            if (a.str("id") == id && a["days"].arr().isEmpty()) JsonObject(a + ("enabled" to JsonPrimitive(false))) else a
        }
        save(c, items)
        schedule(c)
        scope.launch { runCatching { Api.alarmFired(id) } }
    }

    fun byId(id: String): JsonObject? = list.value.firstOrNull { it.str("id") == id }

    fun weekdayShort(i: Int): String = listOf("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")[i]

    fun repeatText(a: JsonObject): String {
        val days = a["days"].arr().mapNotNull { (it as? JsonPrimitive)?.intOrNull }.sorted()
        return when {
            days == (0..6).toList() -> "каждый день"
            days == listOf(0, 1, 2, 3, 4) -> "по будням"
            days == listOf(5, 6) -> "по выходным"
            days.isNotEmpty() -> days.joinToString(", ") { weekdayShort(it).lowercase() }
            a.str("date").isNotEmpty() -> "один раз, " + a.str("date").split("-").let { "${it[2]}.${it[1]}" }
            else -> "один раз"
        }
    }

    /** Copy into the system Clock app (Samsung/Google): it then lives there independently. */
    fun copyToClock(c: Context, a: JsonObject) {
        val days = a["days"].arr().mapNotNull { (it as? JsonPrimitive)?.intOrNull }
            .map { if (it == 6) java.util.Calendar.SUNDAY else it + 2 } // Mon=2 … Sat=7, Sun=1
        val i = Intent(android.provider.AlarmClock.ACTION_SET_ALARM)
            .putExtra(android.provider.AlarmClock.EXTRA_HOUR, a.int("hour"))
            .putExtra(android.provider.AlarmClock.EXTRA_MINUTES, a.int("minute"))
            .putExtra(android.provider.AlarmClock.EXTRA_MESSAGE, a.str("label").ifEmpty { "CoreAssistant" })
            .putExtra(android.provider.AlarmClock.EXTRA_VIBRATE, a.bool("vibrate"))
            .putExtra(android.provider.AlarmClock.EXTRA_SKIP_UI, false)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        if (days.isNotEmpty()) i.putExtra(android.provider.AlarmClock.EXTRA_DAYS, ArrayList(days))
        c.startActivity(i)
    }

    fun openClock(c: Context) {
        c.startActivity(Intent(android.provider.AlarmClock.ACTION_SHOW_ALARMS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }
}

class AlarmReceiver : BroadcastReceiver() {
    override fun onReceive(c: Context, intent: Intent) {
        when (intent.action) {
            Intent.ACTION_BOOT_COMPLETED, Intent.ACTION_TIME_CHANGED, Intent.ACTION_TIMEZONE_CHANGED,
            Intent.ACTION_MY_PACKAGE_REPLACED, "android.app.action.SCHEDULE_EXACT_ALARM_PERMISSION_STATE_CHANGED" -> {
                Prefs.init(c); Alarms.load(c); Alarms.schedule(c)
                return
            }
        }
        val svc = Intent(c, RingService::class.java).putExtras(intent)
        ContextCompat.startForegroundService(c, svc)
    }
}

/** Plays the alarm sound and vibration until dismissed/snoozed (or 10 minutes pass). */
class RingService : Service() {
    private var player: MediaPlayer? = null
    private var vibrator: Vibrator? = null
    private val stopper = android.os.Handler(android.os.Looper.getMainLooper())
    private var id = ""
    private var label = ""

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_DISMISS -> { finishRing(); return START_NOT_STICKY }
            ACTION_SNOOZE -> {
                val a = Alarms.byId(id)
                Alarms.snooze(this, id, label, (a?.let { with(Alarms) { it.int("snooze_min") } } ?: 0).takeIf { it > 0 } ?: 10)
                finishRing(); return START_NOT_STICKY
            }
        }
        Prefs.init(this)
        if (Alarms.list.value.isEmpty()) Alarms.load(this)
        val snoozed = intent?.getBooleanExtra(Alarms.EXTRA_SNOOZE, false) == true
        id = if (snoozed) getSharedPreferences("alarms", MODE_PRIVATE).getString("snooze_for", "") ?: ""
             else intent?.getStringExtra(Alarms.EXTRA_ID).orEmpty()
        label = intent?.getStringExtra(Alarms.EXTRA_LABEL).orEmpty()
        val n = notification()
        if (Build.VERSION.SDK_INT >= 34) startForeground(ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK)
        else startForeground(ID, n)
        if (!snoozed) Alarms.fired(this, id)
        startSound()
        stopper.postDelayed({ finishRing() }, 10 * 60_000L)
        return START_NOT_STICKY
    }

    private fun notification(): Notification {
        val nm = getSystemService(NotificationManager::class.java)
        if (nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL, "Будильник", NotificationManager.IMPORTANCE_HIGH).apply {
                setSound(null, null); enableVibration(false)
                lockscreenVisibility = Notification.VISIBILITY_PUBLIC
            })
        }
        val full = PendingIntent.getActivity(this, 11, Intent(this, AlarmActivity::class.java)
            .putExtra(Alarms.EXTRA_LABEL, label).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_NO_USER_ACTION),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        fun action(a: String, req: Int) = PendingIntent.getService(this, req,
            Intent(this, RingService::class.java).setAction(a), PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val time = java.text.SimpleDateFormat("HH:mm", java.util.Locale.getDefault()).format(java.util.Date())
        return NotificationCompat.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle("Будильник $time")
            .setContentText(label.ifEmpty { "Пора вставать" })
            .setCategory(NotificationCompat.CATEGORY_ALARM)
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setOngoing(true)
            .setFullScreenIntent(full, true)
            .setContentIntent(full)
            .addAction(0, "Отложить", action(ACTION_SNOOZE, 12))
            .addAction(0, "Выключить", action(ACTION_DISMISS, 13))
            .build()
    }

    private fun startSound() {
        val uri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM)
            ?: RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE)
        player = runCatching {
            MediaPlayer().apply {
                setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ALARM)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION).build())
                setDataSource(this@RingService, uri)
                isLooping = true
                prepare(); start()
            }
        }.getOrNull()
        val vibrate = Alarms.byId(id)?.let { with(Alarms) { it.bool("vibrate") } } ?: true
        if (vibrate) {
            vibrator = if (Build.VERSION.SDK_INT >= 31) getSystemService(VibratorManager::class.java).defaultVibrator
                       else @Suppress("DEPRECATION") getSystemService(Vibrator::class.java)
            vibrator?.vibrate(VibrationEffect.createWaveform(longArrayOf(0, 800, 600), 0))
        }
    }

    private fun finishRing() {
        stopper.removeCallbacksAndMessages(null)
        runCatching { player?.stop(); player?.release() }
        player = null
        vibrator?.cancel()
        sendBroadcast(Intent(AlarmActivity.CLOSE).setPackage(packageName))
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        stopper.removeCallbacksAndMessages(null)
        runCatching { player?.release() }
        vibrator?.cancel()
        super.onDestroy()
    }

    companion object {
        const val ID = 4242
        const val CHANNEL = "alarm"
        const val ACTION_DISMISS = "com.coreassistant.alarm.DISMISS"
        const val ACTION_SNOOZE = "com.coreassistant.alarm.SNOOZE"
    }
}

/** Full-screen ringing screen, shown over the lock screen. */
class AlarmActivity : ComponentActivity() {
    private val closer = object : BroadcastReceiver() {
        override fun onReceive(c: Context, i: Intent) = finish()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (Build.VERSION.SDK_INT >= 27) { setShowWhenLocked(true); setTurnScreenOn(true) }
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        ContextCompat.registerReceiver(this, closer, android.content.IntentFilter(CLOSE), ContextCompat.RECEIVER_NOT_EXPORTED)
        val label = intent.getStringExtra(Alarms.EXTRA_LABEL).orEmpty()
        fun send(action: String) {
            startService(Intent(this, RingService::class.java).setAction(action)); finish()
        }
        setContent {
            AppTheme {
                Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
                    Column(Modifier.fillMaxSize().padding(32.dp), horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.Center) {
                        Icon(Icons.Outlined.Alarm, null, Modifier.size(56.dp), tint = MaterialTheme.colorScheme.primary)
                        Spacer(Modifier.height(16.dp))
                        Text(java.text.SimpleDateFormat("HH:mm", java.util.Locale.getDefault()).format(java.util.Date()),
                            fontSize = 84.sp, fontWeight = FontWeight.Light)
                        Text(label.ifEmpty { "Будильник" }, style = MaterialTheme.typography.titleLarge,
                            color = MaterialTheme.colorScheme.onSurfaceVariant)
                        Spacer(Modifier.height(64.dp))
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                            FilledTonalButton({ send(RingService.ACTION_SNOOZE) }, Modifier.weight(1f).height(64.dp)) {
                                Icon(Icons.Outlined.Snooze, null); Spacer(Modifier.width(8.dp)); Text("Отложить")
                            }
                            Button({ send(RingService.ACTION_DISMISS) }, Modifier.weight(1f).height(64.dp)) {
                                Icon(Icons.Outlined.AlarmOff, null); Spacer(Modifier.width(8.dp)); Text("Выключить")
                            }
                        }
                    }
                }
            }
        }
    }

    override fun onDestroy() {
        runCatching { unregisterReceiver(closer) }
        super.onDestroy()
    }

    companion object { const val CLOSE = "com.coreassistant.alarm.CLOSE" }
}

/** Home-screen widget: the next CoreAssistant alarm; tap opens the alarms screen. */
class AlarmWidget : android.appwidget.AppWidgetProvider() {
    override fun onUpdate(c: Context, mgr: android.appwidget.AppWidgetManager, ids: IntArray) = update(c)

    companion object {
        fun update(c: Context) {
            val mgr = android.appwidget.AppWidgetManager.getInstance(c)
            val ids = mgr.getAppWidgetIds(android.content.ComponentName(c, AlarmWidget::class.java))
            if (ids.isEmpty()) return
            if (Alarms.list.value.isEmpty()) Alarms.load(c)
            val next = Alarms.list.value.mapNotNull { a -> Alarms.next(a)?.let { a to it } }.minByOrNull { it.second }
            val v = android.widget.RemoteViews(c.packageName, R.layout.widget_alarm)
            if (next == null) {
                v.setTextViewText(R.id.widget_time, "—")
                v.setTextViewText(R.id.widget_sub, "Будильников нет")
            } else {
                val (a, at) = next
                val today = java.time.LocalDate.now()
                val day = when (at.toLocalDate()) {
                    today -> "сегодня"
                    today.plusDays(1) -> "завтра"
                    else -> Alarms.weekdayShort(at.dayOfWeek.value - 1).lowercase() + ", %02d.%02d".format(at.dayOfMonth, at.monthValue)
                }
                v.setTextViewText(R.id.widget_time, "%02d:%02d".format(at.hour, at.minute))
                v.setTextViewText(R.id.widget_sub, listOf(day, a.str("label")).filter { it.isNotEmpty() }.joinToString(" · "))
            }
            val open = PendingIntent.getActivity(c, 8, Intent(c, MainActivity::class.java).putExtra("open", "alarms")
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
            v.setOnClickPendingIntent(R.id.widget_root, open)
            mgr.updateAppWidget(ids, v)
        }
    }
}
