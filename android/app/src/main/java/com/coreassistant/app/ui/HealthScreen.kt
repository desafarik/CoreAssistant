package com.coreassistant.app.ui

import android.content.Intent
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Bedtime
import androidx.compose.material.icons.outlined.DirectionsWalk
import androidx.compose.material.icons.outlined.FavoriteBorder
import androidx.compose.material.icons.outlined.HealthAndSafety
import androidx.compose.material.icons.outlined.MonitorHeart
import androidx.compose.material.icons.outlined.Sync
import androidx.compose.material.icons.outlined.Waves
import androidx.compose.material.icons.rounded.AutoAwesome
import androidx.compose.material3.Button
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.SegmentedButton
import androidx.compose.material3.SegmentedButtonDefaults
import androidx.compose.material3.SingleChoiceSegmentedButtonRow
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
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
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.PermissionController
import com.coreassistant.app.Api
import com.coreassistant.app.Health
import com.coreassistant.app.Prefs
import com.coreassistant.app.arr
import com.coreassistant.app.obj
import com.coreassistant.app.str
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.intOrNull

private fun JsonElement?.int(k: String): Int? = ((this as? JsonObject)?.get(k) as? JsonPrimitive)?.intOrNull
private fun JsonElement?.dbl(k: String): Double? = ((this as? JsonObject)?.get(k) as? JsonPrimitive)?.doubleOrNull
private fun hm(min: Int) = if (min >= 60) "${min / 60} ч ${"%02d".format(min % 60)} мин" else "$min мин"
private fun hhmm(iso: String) = iso.substringAfter('T').take(5)
private fun ddmm(iso: String) = iso.take(10).split('-').let { if (it.size == 3) "${it[2]}.${it[1]}" else iso }

@Composable
fun HealthScreen(onBack: () -> Unit, onAsk: (String) -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val snack = remember { SnackbarHostState() }
    var sdk by remember { mutableIntStateOf(Health.status(ctx)) }
    var granted by remember { mutableStateOf<Set<String>?>(null) }
    var status by remember { mutableStateOf<JsonElement?>(null) }
    var summary by remember { mutableStateOf<JsonElement?>(null) }
    var days by remember { mutableIntStateOf(7) }
    var error by remember { mutableStateOf("") }
    val progress by Health.progress.collectAsState()

    suspend fun reload() {
        try {
            status = Api.vitalsStatus(); summary = Api.vitalsSummary(days); error = ""
        } catch (e: Exception) { error = e.message ?: "" }
    }
    fun syncNow() = Health.syncSoon(ctx) // WorkManager: keeps going when the screen is closed
    val finished by Health.finished.collectAsState()
    val syncError by Health.lastError.collectAsState()
    LaunchedEffect(finished) { if (finished > 0) reload() }

    val ask = rememberLauncherForActivityResult(PermissionController.createRequestPermissionResultContract()) { got ->
        granted = got
        if (got.any { it in Health.READ }) {
            Prefs.healthEnabled = true
            Health.schedule(ctx)
            syncNow()
        }
    }
    LaunchedEffect(Unit) {
        sdk = Health.status(ctx)
        granted = runCatching { Health.granted(ctx) }.getOrDefault(emptySet())
        reload()
        val stale = System.currentTimeMillis() - Prefs.healthLastSync > 30 * 60_000
        if (granted.orEmpty().any { it in Health.READ }) {
            if (!Prefs.healthEnabled) { Prefs.healthEnabled = true; Health.schedule(ctx) }
            if (stale) syncNow()
        }
    }
    LaunchedEffect(days) { if (status != null) reload() }

    SubScreen("Здоровье", onBack, snack) { pad ->
        LazyColumn(Modifier.padding(pad), contentPadding = PaddingValues(16.dp, 8.dp, 16.dp, 32.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)) {
            if (sdk != HealthConnectClient.SDK_AVAILABLE) {
                item {
                    EmptyState(Icons.Outlined.HealthAndSafety, "Нужен Health Connect",
                        "Через него приложение читает данные Samsung Health и других фитнес-приложений.") {
                        Button({
                            ctx.startActivity(Intent(Intent.ACTION_VIEW,
                                Uri.parse("market://details?id=${Health.HC_PACKAGE}")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                        }) { Text("Установить") }
                    }
                }
                return@LazyColumn
            }
            val g = granted
            val reads = g.orEmpty().count { it in Health.READ }
            if (g != null && reads < Health.READ.size || g != null && Health.BACKGROUND !in g) {
                item {
                    CardBox {
                        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                IconBadge(Icons.Outlined.HealthAndSafety, MaterialTheme.colorScheme.primary)
                                Spacer(Modifier.width(12.dp))
                                Text(if (reads == 0) "Подключите данные о здоровье" else "Доступ дан не ко всему",
                                    style = MaterialTheme.typography.titleMedium)
                            }
                            Text("Разрешите чтение пульса, сна, шагов и остального, а также «в фоне» и «за всё время» — " +
                                "тогда сервер будет получать данные сам раз в час.",
                                style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            Text("В Samsung Health: Настройки → Health Connect → разрешить Samsung Health запись всех данных.",
                                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            Button({ ask.launch(Health.ALL) }) { Text("Разрешить доступ") }
                        }
                    }
                }
            }
            item {
                CardBox {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f)) {
                                Text("Синхронизация", style = MaterialTheme.typography.titleSmall)
                                val last = status.str("last_sync")
                                Text(
                                    (if (last.isEmpty()) "ещё не было" else "сервер получил данные ${whenText(last, true)}") +
                                        (status.int("total")?.let { " · записей: $it" } ?: ""),
                                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                            FilledTonalButton({ syncNow() }, enabled = progress.isEmpty() && reads > 0) {
                                Icon(Icons.Outlined.Sync, null, Modifier.size(18.dp)); Spacer(Modifier.width(6.dp)); Text("Сейчас")
                            }
                        }
                        if (progress.isEmpty() && syncError.isNotEmpty()) {
                            Text("Прервалась: $syncError — продолжится сама", style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.error)
                        }
                        if (progress.isNotEmpty()) {
                            LinearProgressIndicator(Modifier.fillMaxWidth())
                            Text(progress, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    }
                }
            }
            if (error.isNotEmpty()) item { ErrorBanner(error) { scope.launch { reload() } } }
            item {
                SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
                    listOf(1 to "Сегодня", 7 to "Неделя", 30 to "Месяц", 90 to "3 мес").forEachIndexed { i, (k, v) ->
                        SegmentedButton(days == k, { days = k }, SegmentedButtonDefaults.itemShape(i, 4)) { Text(v) }
                    }
                }
            }
            val d = summary.obj["data"]
            val heart = d.obj["heart"]
            val sleep = d.obj["sleep"]
            val steps = d.obj["steps"]
            if (summary != null && heart.obj.isEmpty() && sleep.obj.isEmpty() && steps.obj.isEmpty()) {
                item { EmptyState(Icons.Outlined.MonitorHeart, "Пока нет данных за этот период",
                    "Носите часы и синхронизируйте Samsung Health с Health Connect.") }
            }
            if (heart.obj.isNotEmpty() || sleep.obj.isNotEmpty() || steps.obj.isNotEmpty()) {
                item {
                    Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        Metric(Icons.Outlined.FavoriteBorder, "Пульс покоя", heart.int("resting")?.let { "$it" } ?: "—", "уд/мин", Modifier.weight(1f))
                        Metric(Icons.Outlined.Waves, "Напряжение", heart.dbl("stress_share")?.let { "${(it * 100).toInt()}%" } ?: "—",
                            "покоя с высоким пульсом", Modifier.weight(1f))
                    }
                }
                item {
                    Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        Metric(Icons.Outlined.Bedtime, "Сон", sleep.int("avg_minutes")?.let { hm(it) } ?: "—", "в среднем", Modifier.weight(1f))
                        Metric(Icons.Outlined.DirectionsWalk, "Шаги", steps.int("avg")?.let { "%,d".format(it).replace(',', ' ') } ?: "—",
                            "в день", Modifier.weight(1f))
                    }
                }
            }
            val hours = heart.obj["by_hour"].arr()
            if (hours.isNotEmpty()) item {
                CardBox {
                    Column(Modifier.padding(16.dp)) {
                        Text("Когда пульс в покое выше обычного", style = MaterialTheme.typography.titleSmall)
                        Text("доля замеров без движения с пульсом ≥${heart.int("stress_threshold") ?: "—"} по часам суток",
                            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        Spacer(Modifier.height(12.dp))
                        HourBars(hours)
                        val top = heart.obj["stress_hours"].arr()
                        if (top.isNotEmpty()) {
                            Spacer(Modifier.height(8.dp))
                            Text("Чаще всего: " + top.joinToString(", ") {
                                val h = it.int("hour") ?: 0
                                "%02d–%02d".format(h, (h + 1) % 24)
                            }, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
                        }
                    }
                }
            }
            val eps = heart.obj["stress_episodes"].arr()
            val high = heart.obj["high_at_rest"].arr()
            if (eps.isNotEmpty() || high.isNotEmpty()) item {
                CardBox {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Text("Эпизоды", style = MaterialTheme.typography.titleSmall)
                        eps.take(5).forEach { e ->
                            EpisodeRow("${ddmm(e.str("start"))} ${hhmm(e.str("start"))}–${hhmm(e.str("end"))}",
                                "до ${e.int("max")} уд/мин", LocalWarn())
                        }
                        if (high.isNotEmpty()) {
                            Text("Выше 100 в покое: ${heart.int("high_at_rest_count")}", style = MaterialTheme.typography.labelLarge,
                                color = MaterialTheme.colorScheme.error, modifier = Modifier.padding(top = 6.dp))
                            high.take(4).forEach { e ->
                                EpisodeRow("${ddmm(e.str("start"))} ${hhmm(e.str("start"))}, ${e.int("minutes")} мин",
                                    "до ${e.int("max")}", MaterialTheme.colorScheme.error)
                            }
                        }
                    }
                }
            }
            val nights = sleep.obj["nights"].arr()
            if (nights.isNotEmpty()) item {
                CardBox {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Text("Сон", style = MaterialTheme.typography.titleSmall)
                        nights.takeLast(7).reversed().forEach { n ->
                            val st = n.obj["stages"].obj
                            val parts = listOf("deep" to "глуб.", "rem" to "REM").mapNotNull { (k, v) ->
                                st[k]?.let { "$v ${hm((it as JsonPrimitive).intOrNull ?: 0)}" } }
                            EpisodeRow("${ddmm(n.str("date"))}  ${n.str("bed")}–${n.str("wake")}",
                                hm(n.int("minutes") ?: 0) + if (parts.isNotEmpty()) " · " + parts.joinToString(", ") else "",
                                MaterialTheme.colorScheme.primary)
                        }
                    }
                }
            }
            if (heart.obj.isNotEmpty() || nights.isNotEmpty()) item {
                OutlinedButton({
                    onAsk("Посмотри мои данные о здоровье за последние $days дн.: в какие часы у меня больше " +
                        "напряжения, бывает ли слишком высокий пульс в покое, как я сплю. Дай короткую сводку и советы.")
                }, Modifier.fillMaxWidth()) {
                    Icon(Icons.Rounded.AutoAwesome, null, Modifier.size(18.dp)); Spacer(Modifier.width(8.dp)); Text("Спросить ассистента")
                }
            }
            item {
                Text("Напряжение — оценка: пульс заметно выше вашего обычного, когда вы не двигаетесь и не спите. " +
                    "Это не диагноз; при тревожных симптомах — к врачу. Сырые данные хранятся только на вашем сервере, " +
                    "модели получают лишь готовые цифры сводки.",
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

@Composable
private fun LocalWarn(): Color = LocalExtra.current.warn

@Composable
private fun Metric(icon: ImageVector, label: String, value: String, sub: String, modifier: Modifier) {
    CardBox(modifier) {
        Column(Modifier.padding(14.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(icon, null, Modifier.size(18.dp), tint = MaterialTheme.colorScheme.primary)
                Spacer(Modifier.width(6.dp))
                Text(label, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Spacer(Modifier.height(4.dp))
            Text(value, style = MaterialTheme.typography.headlineSmall)
            Text(sub, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

@Composable
private fun EpisodeRow(left: String, right: String, color: Color) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Canvas(Modifier.size(8.dp)) { drawCircle(color) }
        Spacer(Modifier.width(10.dp))
        Text(left, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
        Text(right, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

@Composable
private fun HourBars(hours: List<JsonElement>) {
    val share = FloatArray(24)
    val has = BooleanArray(24)
    hours.forEach { h ->
        val i = h.int("hour") ?: return@forEach
        share[i] = (h.dbl("stress_share") ?: 0.0).toFloat(); has[i] = true
    }
    val max = maxOf(share.maxOrNull() ?: 0f, 0.1f)
    val hot = LocalExtra.current.warn
    val calm = MaterialTheme.colorScheme.primary
    val empty = MaterialTheme.colorScheme.surfaceVariant
    Canvas(Modifier.fillMaxWidth().height(110.dp)) {
        val w = size.width / 24f
        for (i in 0 until 24) {
            val frac = share[i] / max
            val h = if (has[i]) maxOf(frac * size.height, 4f) else 4f
            val c = if (!has[i]) empty else if (frac > 0.6f) hot else calm.copy(alpha = 0.35f + 0.65f * frac)
            drawRoundRect(c, Offset(i * w + w * 0.15f, size.height - h), Size(w * 0.7f, h), CornerRadius(4f, 4f))
        }
    }
    Row(Modifier.fillMaxWidth()) {
        listOf("00", "06", "12", "18").forEach { s ->
            Text(s, Modifier.weight(1f), style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}
