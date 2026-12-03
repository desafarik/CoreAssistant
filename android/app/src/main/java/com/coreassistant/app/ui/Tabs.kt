package com.coreassistant.app.ui

import android.app.DatePickerDialog
import android.app.TimePickerDialog
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Alarm
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.Event
import androidx.compose.material.icons.outlined.Inbox
import androidx.compose.material.icons.outlined.Lightbulb
import androidx.compose.material.icons.outlined.TaskAlt
import androidx.compose.material.icons.rounded.Add
import androidx.compose.material.icons.rounded.Blinds
import androidx.compose.material.icons.rounded.Close
import androidx.compose.material.icons.rounded.Flag
import androidx.compose.material.icons.rounded.Home
import androidx.compose.material.icons.rounded.Lightbulb
import androidx.compose.material.icons.rounded.LightMode
import androidx.compose.material.icons.rounded.Power
import androidx.compose.material.icons.rounded.Palette
import androidx.compose.material.icons.rounded.Air
import androidx.compose.material.icons.rounded.WaterDrop
import androidx.compose.material.icons.rounded.Snooze
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.Icon
import androidx.compose.material3.LargeTopAppBar
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SegmentedButton
import androidx.compose.material3.SegmentedButtonDefaults
import androidx.compose.material3.SingleChoiceSegmentedButtonRow
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.coreassistant.app.Api
import com.coreassistant.app.Badges
import com.coreassistant.app.Live
import com.coreassistant.app.Notes
import com.coreassistant.app.arr
import com.coreassistant.app.long
import com.coreassistant.app.str
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.time.Instant
import java.time.ZoneId
import java.time.ZonedDateTime
import java.util.Calendar

// ---------------------------------------------------------------- inbox

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun InboxTab(onChat: (String) -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val approvals = remember { mutableStateListOf<JsonElement>() }
    val intents = remember { mutableStateListOf<JsonElement>() }
    var error by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(true) }
    var refreshing by remember { mutableStateOf(false) }
    val snack = remember { SnackbarHostState() }
    val scroll = TopAppBarDefaults.exitUntilCollapsedScrollBehavior()
    suspend fun load() {
        try {
            val a = Api.pendingApprovals(); val i = Api.intents()
            approvals.clear(); approvals.addAll(a); intents.clear(); intents.addAll(i); error = ""
        } catch (e: Exception) { error = e.message ?: "" }
        loading = false
        Badges.inbox = approvals.size + intents.size
    }
    LaunchedEffect(Unit) { load() }
    LaunchedEffect(Unit) {
        Live.events.collect { if (it.str("type") in setOf("approval_required", "approval_resolved", "run_finished")) load() }
    }
    Scaffold(Modifier.nestedScroll(scroll.nestedScrollConnection), snackbarHost = { SnackbarHost(snack) },
        topBar = { LargeTopAppBar(title = { Text("Входящие") }, scrollBehavior = scroll) }) { pad ->
        PullToRefreshBox(refreshing, { scope.launch { refreshing = true; load(); refreshing = false } }, Modifier.padding(pad).fillMaxSize()) {
            LazyColumn(contentPadding = PaddingValues(16.dp, 4.dp, 16.dp, 24.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                if (error.isNotEmpty()) item { ErrorBanner(error) { scope.launch { load() } } }
                if (loading) item { Loading(Modifier.fillMaxWidth().height(200.dp)) }
                else if (approvals.isEmpty() && intents.isEmpty()) item {
                    EmptyState(Icons.Outlined.Inbox, "Всё разобрано", "Здесь появятся действия, которые ждут вашего решения, и задачи, замеченные в разговорах.")
                }
                if (approvals.isNotEmpty()) item { SectionTitle("Ждут подтверждения", Modifier.padding(start = 0.dp)) }
                items(approvals, key = { "a" + it.str("id") }) { a ->
                    Column {
                        ApprovalCard(a) { approve ->
                            scope.launch {
                                try { Api.decide(a.str("id"), approve); Notes.approvalDone(ctx, a.str("id")); load() }
                                catch (e: Exception) { snack.showSnackbar(e.message ?: "ошибка") }
                            }
                        }
                        if (a.str("chat_id").isNotEmpty()) TextButton(onClick = { onChat(a.str("chat_id")) }) { Text("Открыть чат") }
                    }
                }
                if (intents.isNotEmpty()) item { SectionTitle("Похоже на задачи", Modifier.padding(start = 0.dp)) }
                items(intents, key = { "i" + it.str("id") }) { i ->
                    CardBox {
                        Column(Modifier.padding(16.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                IconBadge(Icons.Outlined.Lightbulb, MaterialTheme.colorScheme.secondary, 36.dp)
                                Spacer(Modifier.width(12.dp))
                                Text(i.str("title"), style = MaterialTheme.typography.titleMedium, modifier = Modifier.weight(1f))
                            }
                            if (i.str("quote").isNotEmpty()) {
                                Spacer(Modifier.height(8.dp))
                                Text("«${i.str("quote")}»", style = MaterialTheme.typography.bodyMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                            val due = i.str("due_hint").ifEmpty { whenText(i.str("due_at"), true) }
                            if (due.isNotEmpty()) { Spacer(Modifier.height(6.dp)); Pill("срок: $due", MaterialTheme.colorScheme.primary) }
                            Spacer(Modifier.height(12.dp))
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                FilledTonalButton(onClick = { scope.launch { runCatching { Api.decideIntent(i.str("id"), "accept") }; load(); snack.showSnackbar("Добавлено в задачи") } }) {
                                    Icon(Icons.Rounded.Add, null, Modifier.size(18.dp)); Spacer(Modifier.width(6.dp)); Text("В задачи")
                                }
                                OutlinedButton(onClick = { scope.launch { runCatching { Api.decideIntent(i.str("id"), "snooze") }; load() } }) {
                                    Icon(Icons.Rounded.Snooze, null, Modifier.size(18.dp))
                                }
                                OutlinedButton(onClick = { scope.launch { runCatching { Api.decideIntent(i.str("id"), "dismiss") }; load() } }) {
                                    Icon(Icons.Rounded.Close, null, Modifier.size(18.dp))
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

// ---------------------------------------------------------------- tasks

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun TasksTab() {
    val scope = rememberCoroutineScope()
    val tasks = remember { mutableStateListOf<JsonElement>() }
    var filter by remember { mutableStateOf("open") }
    var error by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(true) }
    var refreshing by remember { mutableStateOf(false) }
    var editing by remember { mutableStateOf<JsonElement?>(null) }
    var creating by remember { mutableStateOf(false) }
    val scroll = TopAppBarDefaults.exitUntilCollapsedScrollBehavior()
    suspend fun load() {
        try { val l = Api.tasks(filter); tasks.clear(); tasks.addAll(l); error = "" } catch (e: Exception) { error = e.message ?: "" }
        loading = false
    }
    LaunchedEffect(filter) { loading = true; load() }
    LaunchedEffect(Unit) { Live.events.collect { if (it.str("type") == "run_finished") load() } }
    Scaffold(Modifier.nestedScroll(scroll.nestedScrollConnection),
        topBar = { LargeTopAppBar(title = { Text("Задачи") }, scrollBehavior = scroll) },
        floatingActionButton = {
            ExtendedFloatingActionButton(icon = { Icon(Icons.Rounded.Add, null) }, text = { Text("Задача") }, onClick = { creating = true })
        }) { pad ->
        PullToRefreshBox(refreshing, { scope.launch { refreshing = true; load(); refreshing = false } }, Modifier.padding(pad).fillMaxSize()) {
            LazyColumn(contentPadding = PaddingValues(bottom = 96.dp)) {
                item {
                    LazyRow(contentPadding = PaddingValues(horizontal = 16.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        val opts = listOf("open" to "Открытые", "done" to "Выполненные", "all" to "Все")
                        items(opts) { (k, v) -> FilterChip(filter == k, { filter = k }, label = { Text(v) }) }
                    }
                }
                if (error.isNotEmpty()) item { ErrorBanner(error) { scope.launch { load() } } }
                if (loading) item { Loading(Modifier.fillMaxWidth().height(200.dp)) }
                else if (tasks.isEmpty()) item {
                    EmptyState(Icons.Outlined.TaskAlt, if (filter == "open") "Нет открытых задач" else "Пусто",
                        "Добавьте задачу или скажите в чате: «напомни завтра в 10 позвонить врачу».")
                }
                items(tasks, key = { it.str("id") }) { t -> TaskRow(t, onToggle = {
                    scope.launch {
                        val done = t.str("status") == "done"
                        runCatching { Api.patchTask(t.str("id"), buildJsonObject { put("status", if (done) "planned" else "done") }) }
                        load()
                    }
                }, onClick = { editing = t }) }
            }
        }
    }
    if (creating || editing != null) {
        TaskSheet(editing, onDismiss = { creating = false; editing = null }) { body ->
            val e = editing
            creating = false; editing = null
            scope.launch {
                runCatching { if (e == null) Api.createTask(body) else Api.patchTask(e.str("id"), body) }
                    .onFailure { error = it.message ?: "" }
                load()
            }
        }
    }
}

@Composable
private fun TaskRow(t: JsonElement, onToggle: () -> Unit, onClick: () -> Unit) {
    val done = t.str("status") == "done"
    val s = MaterialTheme.colorScheme
    val due = parseIso(t.str("due_at"))
    val overdue = due != null && !done && due < System.currentTimeMillis()
    Row(Modifier.fillMaxWidth().clickable(onClick = onClick).padding(horizontal = 8.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Checkbox(done, { onToggle() })
        Column(Modifier.weight(1f)) {
            Text(t.str("title"), style = MaterialTheme.typography.bodyLarge, maxLines = 2, overflow = TextOverflow.Ellipsis,
                textDecoration = if (done) TextDecoration.LineThrough else null,
                color = if (done) s.onSurfaceVariant else s.onSurface)
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.padding(top = 3.dp)) {
                if (due != null) Pill(whenText(t.str("due_at"), true), if (overdue) s.error else s.primary)
                if (t.str("remind_at").isNotEmpty() && !done) Pill("⏰ " + whenText(t.str("remind_at"), true), s.secondary)
                if (t.str("project").isNotEmpty()) Pill(t.str("project"), s.onSurfaceVariant)
                if (t.long("priority") == 1L) Pill("важно", s.error)
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun TaskSheet(task: JsonElement?, onDismiss: () -> Unit, onSave: (kotlinx.serialization.json.JsonObject) -> Unit) {
    val ctx = LocalContext.current
    val sheet = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    var title by remember { mutableStateOf(task?.str("title").orEmpty()) }
    var notes by remember { mutableStateOf(task?.str("notes").orEmpty()) }
    var due by remember { mutableStateOf(parseIso(task?.str("due_at"))) }
    var remind by remember { mutableStateOf(parseIso(task?.str("remind_at"))) }
    var priority by remember { mutableStateOf((task?.long("priority") ?: 2L).toInt().coerceIn(1, 3)) }
    fun pick(initial: Long?, set: (Long) -> Unit) {
        val c = Calendar.getInstance().apply { if (initial != null) timeInMillis = initial else { add(Calendar.HOUR_OF_DAY, 1); set(Calendar.MINUTE, 0) } }
        DatePickerDialog(ctx, { _, y, m, d ->
            TimePickerDialog(ctx, { _, h, min ->
                c.set(y, m, d, h, min, 0); set(c.timeInMillis)
            }, c.get(Calendar.HOUR_OF_DAY), c.get(Calendar.MINUTE), true).show()
        }, c.get(Calendar.YEAR), c.get(Calendar.MONTH), c.get(Calendar.DAY_OF_MONTH)).show()
    }
    fun iso(ms: Long) = ZonedDateTime.ofInstant(Instant.ofEpochMilli(ms), ZoneId.systemDefault()).toOffsetDateTime().toString()
    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = sheet) {
        Column(Modifier.padding(horizontal = 20.dp).padding(bottom = 28.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text(if (task == null) "Новая задача" else "Задача", style = MaterialTheme.typography.titleLarge)
            OutlinedTextField(title, { title = it }, label = { Text("Что сделать") }, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(notes, { notes = it }, label = { Text("Заметки") }, modifier = Modifier.fillMaxWidth(), minLines = 2)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                AssistChip(onClick = { pick(due) { due = it } }, leadingIcon = { Icon(Icons.Outlined.Event, null) },
                    label = { Text(due?.let { whenText(Instant.ofEpochMilli(it).atZone(ZoneId.systemDefault()).toOffsetDateTime().toString(), true) } ?: "Срок") })
                AssistChip(onClick = { pick(remind) { remind = it } }, leadingIcon = { Icon(Icons.Outlined.Alarm, null) },
                    label = { Text(remind?.let { whenText(Instant.ofEpochMilli(it).atZone(ZoneId.systemDefault()).toOffsetDateTime().toString(), true) } ?: "Напомнить") })
            }
            if (due != null || remind != null) TextButton(onClick = { due = null; remind = null }) { Text("Убрать срок и напоминание") }
            Text("Важность", style = MaterialTheme.typography.labelLarge)
            SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
                listOf(1 to "Высокая", 2 to "Обычная", 3 to "Низкая").forEachIndexed { idx, (v, l) ->
                    SegmentedButton(priority == v, { priority = v }, SegmentedButtonDefaults.itemShape(idx, 3),
                        icon = { if (v == 1) Icon(Icons.Rounded.Flag, null, Modifier.size(16.dp)) }) { Text(l) }
                }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                if (task != null && task.str("status") != "done") OutlinedButton(onClick = {
                    onSave(buildJsonObject { put("status", "done") })
                }, modifier = Modifier.weight(1f)) { Icon(Icons.Outlined.CheckCircle, null); Spacer(Modifier.width(6.dp)); Text("Выполнено") }
                Button(enabled = title.isNotBlank(), modifier = Modifier.weight(1f), onClick = {
                    onSave(buildJsonObject {
                        put("title", title.trim()); put("notes", notes); put("priority", priority)
                        val dueAt = due
                        val remindAt = remind
                        if (dueAt != null) put("due_at", iso(dueAt)) else if (task != null) put("clear_due", true)
                        if (remindAt != null) put("remind_at", iso(remindAt)) else if (task != null) put("clear_remind", true)
                    })
                }) { Text("Сохранить") }
            }
        }
    }
}

// ---------------------------------------------------------------- home

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HomeTab() {
    val scope = rememberCoroutineScope()
    var data by remember { mutableStateOf<JsonElement?>(null) }
    var error by remember { mutableStateOf("") }
    var refreshing by remember { mutableStateOf(false) }
    val busy = remember { mutableStateMapOf<String, Boolean>() }
    val over = remember { mutableStateMapOf<String, Boolean>() }
    val snack = remember { SnackbarHostState() }
    val scroll = TopAppBarDefaults.exitUntilCollapsedScrollBehavior()
    suspend fun load() {
        try { data = Api.home(); over.clear(); error = "" } catch (e: Exception) { error = e.message ?: "" }
    }
    LaunchedEffect(Unit) { load() }
    Scaffold(Modifier.nestedScroll(scroll.nestedScrollConnection), snackbarHost = { SnackbarHost(snack) },
        topBar = { LargeTopAppBar(title = { Text(data?.str("location")?.ifEmpty { null } ?: "Дом") }, scrollBehavior = scroll) }) { pad ->
        PullToRefreshBox(refreshing, { scope.launch { refreshing = true; load(); refreshing = false } }, Modifier.padding(pad).fillMaxSize()) {
            val d = data
            LazyColumn(contentPadding = PaddingValues(16.dp, 4.dp, 16.dp, 24.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                if (error.isNotEmpty()) item { ErrorBanner(error) { scope.launch { load() } } }
                when {
                    d == null && error.isEmpty() -> item { Loading(Modifier.fillMaxWidth().height(200.dp)) }
                    d != null && d.str("connected") != "true" -> item {
                        EmptyState(Icons.Rounded.Home, "Home Assistant не подключён", "Подключите его в панели на компьютере: «Система» → «Home Assistant».")
                    }
                    d != null -> {
                        item {
                            CardBox {
                                Column(Modifier.padding(16.dp)) {
                                    Markdown(d.str("summary"), MaterialTheme.colorScheme.onSurface)
                                    val lights = d.long("lights_on")
                                    if (lights > 0) {
                                        Spacer(Modifier.height(12.dp))
                                        FilledTonalButton(onClick = {
                                            scope.launch {
                                                runCatching { Api.homeLightsOff() }.onSuccess { snack.showSnackbar("Свет выключен") }
                                                    .onFailure { snack.showSnackbar(it.message ?: "") }
                                                load()
                                            }
                                        }) { Icon(Icons.Rounded.LightMode, null); Spacer(Modifier.width(8.dp)); Text("Выключить весь свет ($lights)") }
                                    }
                                }
                            }
                        }
                        val groups = d.obj("devices").groupBy { it.str("area").ifEmpty { "Без комнаты" } }
                        groups.forEach { (area, devs) ->
                            item(key = "h-$area") { SectionTitle(area, Modifier.padding(start = 0.dp)) }
                            items(devs, key = { it.str("entity_id") }) { dev ->
                                val id = dev.str("entity_id")
                                val on = over[id] ?: (dev.str("on") == "true")
                                DeviceRow(dev, on, busy[id] == true) {
                                    busy[id] = true
                                    scope.launch {
                                        runCatching { Api.homeToggle(id) }
                                            .onSuccess { over[id] = it.str("on") == "true" }
                                            .onFailure { snack.showSnackbar(it.message ?: "") }
                                        busy[id] = false
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

private fun JsonElement.obj(key: String): List<JsonElement> =
    (this as? kotlinx.serialization.json.JsonObject)?.get(key).arr()

@Composable
private fun DeviceRow(dev: JsonElement, on: Boolean, busy: Boolean, onToggle: () -> Unit) {
    val s = MaterialTheme.colorScheme
    val icon = when (dev.str("domain")) {
        "light" -> Icons.Rounded.Lightbulb
        "fan" -> Icons.Rounded.Air
        "humidifier" -> Icons.Rounded.WaterDrop
        "cover" -> Icons.Rounded.Blinds
        "scene" -> Icons.Rounded.Palette
        else -> Icons.Rounded.Power
    }
    val tint = if (on) LocalExtra.current.warn else s.onSurfaceVariant
    CardBox(Modifier.clickable(enabled = !busy, onClick = onToggle)) {
        Row(Modifier.padding(horizontal = 14.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            IconBadge(icon, tint, 40.dp)
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f)) {
                Text(dev.str("name"), style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium, maxLines = 1,
                    overflow = TextOverflow.Ellipsis)
                Text(if (dev.str("domain") == "scene") "сцена" else if (on) "включено" else dev.str("state"),
                    style = MaterialTheme.typography.bodySmall, color = s.onSurfaceVariant)
            }
            if (dev.str("domain") == "scene") TextButton(onClick = onToggle, enabled = !busy) { Text("Запустить") }
            else Switch(on, { onToggle() }, enabled = !busy)
        }
    }
}
