package com.coreassistant.app.ui

import android.app.NotificationManager
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.OpenInNew
import androidx.compose.material.icons.outlined.AccessAlarm
import androidx.compose.material.icons.outlined.Alarm
import androidx.compose.material.icons.outlined.DeleteOutline
import androidx.compose.material.icons.outlined.EventBusy
import androidx.compose.material.icons.outlined.MoreVert
import androidx.compose.material.icons.outlined.NotificationsActive
import androidx.compose.material.icons.rounded.Add
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TimePicker
import androidx.compose.material3.rememberTimePickerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.coreassistant.app.Alarms
import com.coreassistant.app.Alarms.bool
import com.coreassistant.app.Alarms.int
import com.coreassistant.app.Api
import com.coreassistant.app.arr
import com.coreassistant.app.str
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.put
import java.time.Duration
import java.time.ZonedDateTime

private fun untilText(at: ZonedDateTime): String {
    val d = Duration.between(ZonedDateTime.now(), at)
    val h = d.toHours(); val m = d.toMinutes() % 60
    return if (h >= 24) "через ${h / 24} д ${h % 24} ч" else if (h > 0) "через $h ч $m мин" else "через ${maxOf(m, 1)} мин"
}

@Composable
fun AlarmsScreen(onBack: () -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val snack = remember { SnackbarHostState() }
    val alarms by Alarms.list.collectAsState()
    var editing by remember { mutableStateOf<JsonObject?>(null) }
    var creating by remember { mutableStateOf(false) }
    var menuFor by remember { mutableStateOf<String?>(null) }
    var error by remember { mutableStateOf("") }

    suspend fun act(msg: String = "", block: suspend () -> Unit) {
        try { block(); Alarms.refresh(ctx); error = ""; if (msg.isNotEmpty()) snack.showSnackbar(msg) }
        catch (e: Exception) { error = e.message ?: "" }
    }
    LaunchedEffect(Unit) {
        if (Alarms.list.value.isEmpty()) Alarms.load(ctx)
        try { Api.alarms(); Alarms.refresh(ctx); error = "" } catch (e: Exception) { error = e.message ?: "" }
    }
    val nm = ctx.getSystemService(NotificationManager::class.java)
    val fullScreenOk = Build.VERSION.SDK_INT < 34 || nm.canUseFullScreenIntent()

    SubScreen("Будильники", onBack, snack, fab = {
        ExtendedFloatingActionButton(onClick = { creating = true }, icon ={ Icon(Icons.Rounded.Add, null) }, text = { Text("Будильник") })
    }) { pad ->
        LazyColumn(Modifier.padding(pad), contentPadding = PaddingValues(16.dp, 8.dp, 16.dp, 96.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            if (!fullScreenOk) item {
                CardBox {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text("Разрешите показ поверх экрана блокировки", style = MaterialTheme.typography.titleSmall)
                        Text("Иначе будильник придёт обычным уведомлением, без полноэкранного окна.",
                            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        Button({
                            ctx.startActivity(Intent(Settings.ACTION_MANAGE_APP_USE_FULL_SCREEN_INTENT,
                                Uri.parse("package:${ctx.packageName}")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                        }) { Text("Открыть настройку") }
                    }
                }
            }
            if (error.isNotEmpty()) item { ErrorBanner(error) { scope.launch { act {} } } }
            val next = alarms.mapNotNull { a -> Alarms.next(a)?.let { a to it } }.minByOrNull { it.second }
            if (next != null) item {
                Row(Modifier.padding(horizontal = 4.dp, vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                    Icon(Icons.Outlined.NotificationsActive, null, Modifier.size(18.dp), tint = MaterialTheme.colorScheme.primary)
                    Spacer(Modifier.width(8.dp))
                    Text("Ближайший ${untilText(next.second)}", style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.primary)
                }
            }
            if (alarms.isEmpty()) item {
                EmptyState(Icons.Outlined.Alarm, "Будильников нет",
                    "Добавьте здесь или попросите ассистента: «разбуди меня в 7:30 по будням».")
            }
            items(alarms, key = { it.str("id") }) { a ->
                val id = a.str("id")
                val on = a.bool("enabled")
                val nxt = Alarms.next(a)
                CardBox(Modifier.clickable { editing = a }) {
                    Row(Modifier.padding(start = 18.dp, end = 6.dp, top = 12.dp, bottom = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text("%02d:%02d".format(a.int("hour"), a.int("minute")), fontSize = 40.sp, fontWeight = FontWeight.Light,
                                color = if (on) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.6f))
                            val sub = buildList {
                                if (a.str("label").isNotEmpty()) add(a.str("label"))
                                add(Alarms.repeatText(a))
                                if (on && a.str("skip_until").isNotEmpty() && nxt != null) add("пропуск, затем ${nxt.dayOfMonth}.%02d".format(nxt.monthValue))
                            }.joinToString(" · ")
                            Text(sub, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            if (on && nxt != null) Text(untilText(nxt), style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.primary)
                            if (a.str("origin") == "chat") Pill("поставил ассистент", MaterialTheme.colorScheme.tertiary, Modifier.padding(top = 4.dp))
                        }
                        Switch(on, { v -> scope.launch { act { Api.alarmPatch(id, buildJsonObject { put("enabled", v) }) } } })
                        Column {
                            IconButton({ menuFor = id }) { Icon(Icons.Outlined.MoreVert, "Ещё") }
                            DropdownMenu(menuFor == id, { menuFor = null }) {
                                if (on && a["days"].arr().isNotEmpty()) DropdownMenuItem(text = { Text("Пропустить ближайший") },
                                    leadingIcon = { Icon(Icons.Outlined.EventBusy, null) }, onClick = {
                                        menuFor = null; scope.launch { act("Ближайший звонок пропущен") { Api.alarmSkip(id) } }
                                    })
                                DropdownMenuItem(text = { Text("Добавить в «Часы»") },
                                    leadingIcon = { Icon(Icons.AutoMirrored.Outlined.OpenInNew, null) }, onClick = {
                                        menuFor = null; runCatching { Alarms.copyToClock(ctx, a) }
                                    })
                                DropdownMenuItem(text = { Text("Удалить") }, leadingIcon = { Icon(Icons.Outlined.DeleteOutline, null) }, onClick = {
                                    menuFor = null; scope.launch { act("Будильник удалён") { Api.alarmDelete(id) } }
                                })
                            }
                        }
                    }
                }
            }
            item {
                TextButton({ runCatching { Alarms.openClock(ctx) } }, Modifier.fillMaxWidth()) {
                    Icon(Icons.Outlined.AccessAlarm, null, Modifier.size(18.dp)); Spacer(Modifier.width(8.dp))
                    Text("Будильники в приложении «Часы»")
                }
            }
        }
    }
    val target = editing
    if (creating || target != null) {
        AlarmEditor(target, onDismiss = { creating = false; editing = null }) { body ->
            creating = false; editing = null
            scope.launch {
                act(if (target == null) "Будильник поставлен" else "Сохранено") {
                    if (target == null) Api.alarmCreate(body) else Api.alarmPatch(target.str("id"), body)
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
private fun AlarmEditor(a: JsonObject?, onDismiss: () -> Unit, onSave: (JsonObject) -> Unit) {
    val time = rememberTimePickerState(a?.int("hour") ?: 7, a?.int("minute") ?: 0, is24Hour = true)
    var days by remember { mutableStateOf(a?.get("days").arr().mapNotNull { (it as? JsonPrimitive)?.intOrNull }.toSet()) }
    var label by remember { mutableStateOf(a?.str("label").orEmpty()) }
    var snooze by remember { mutableIntStateOf((a?.int("snooze_min") ?: 0).takeIf { it > 0 } ?: 10) }
    var vibrate by remember { mutableStateOf(a?.bool("vibrate") ?: true) }
    AlertDialog(onDismiss,
        title = { Text(if (a == null) "Новый будильник" else "Будильник") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                TimePicker(time)
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    (0..6).forEach { d ->
                        FilterChip(d in days, { days = if (d in days) days - d else days + d }, label = { Text(Alarms.weekdayShort(d)) })
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    TextButton({ days = setOf(0, 1, 2, 3, 4) }) { Text("Будни") }
                    TextButton({ days = (0..6).toSet() }) { Text("Каждый день") }
                    TextButton({ days = emptySet() }) { Text("Один раз") }
                }
                OutlinedTextField(label, { label = it.take(100) }, Modifier.fillMaxWidth(), label = { Text("Подпись") }, singleLine = true)
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Отложить на", Modifier.weight(1f))
                    listOf(5, 10, 15).forEach { m ->
                        FilterChip(snooze == m, { snooze = m }, label = { Text("$m") }, modifier = Modifier.padding(start = 6.dp))
                    }
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Вибрация", Modifier.weight(1f)); Switch(vibrate, { vibrate = it })
                }
            }
        },
        confirmButton = {
            TextButton({
                onSave(buildJsonObject {
                    put("hour", time.hour); put("minute", time.minute)
                    put("days", JsonArray(days.sorted().map { JsonPrimitive(it) }))
                    put("label", label.trim()); put("snooze_min", snooze); put("vibrate", vibrate)
                    put("enabled", true)
                    if (a != null) put("skip_until", kotlinx.serialization.json.JsonNull)
                })
            }) { Text("Сохранить") }
        },
        dismissButton = { TextButton(onDismiss) { Text("Отмена") } })
}
