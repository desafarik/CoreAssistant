package com.coreassistant.app.ui

import android.content.Intent
import android.net.Uri
import android.os.PowerManager
import android.provider.Settings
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
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.ArrowBack
import androidx.compose.material.icons.automirrored.rounded.KeyboardArrowRight
import androidx.compose.material.icons.automirrored.rounded.OpenInNew
import androidx.compose.material.icons.outlined.Alarm
import androidx.compose.material.icons.outlined.BatterySaver
import androidx.compose.material.icons.outlined.DarkMode
import androidx.compose.material.icons.outlined.DeleteOutline
import androidx.compose.material.icons.outlined.Dns
import androidx.compose.material.icons.outlined.Hearing
import androidx.compose.material.icons.outlined.LinkOff
import androidx.compose.material.icons.outlined.MonitorHeart
import androidx.compose.material.icons.outlined.Notifications
import androidx.compose.material.icons.outlined.Palette
import androidx.compose.material.icons.outlined.Payments
import androidx.compose.material.icons.outlined.Psychology
import androidx.compose.material.icons.outlined.RecordVoiceOver
import androidx.compose.material.icons.outlined.Science
import androidx.compose.material.icons.outlined.Settings
import androidx.compose.material.icons.outlined.Smartphone
import androidx.compose.material.icons.rounded.Add
import androidx.compose.material.icons.rounded.Check
import androidx.compose.material.icons.rounded.DoneAll
import androidx.compose.material.icons.rounded.Download
import androidx.compose.material.icons.rounded.Stop
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LargeTopAppBar
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.ListItem
import androidx.compose.material3.ListItemDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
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
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import com.coreassistant.app.Api
import com.coreassistant.app.Live
import com.coreassistant.app.Prefs
import com.coreassistant.app.Route
import com.coreassistant.app.arr
import com.coreassistant.app.obj
import com.coreassistant.app.str
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.put
import java.io.File
import java.util.Locale

// ---------------------------------------------------------------- "More" tab

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun MoreTab(onGo: (Route) -> Unit) {
    var unread by remember { mutableStateOf(0) }
    LaunchedEffect(Unit) { unread = runCatching { Api.notifications().str("unread").toIntOrNull() ?: 0 }.getOrDefault(0) }
    val scroll = TopAppBarDefaults.exitUntilCollapsedScrollBehavior()
    Scaffold(Modifier.nestedScroll(scroll.nestedScrollConnection),
        topBar = { LargeTopAppBar(title = { Text("Ещё") }, scrollBehavior = scroll) }) { pad ->
        LazyColumn(Modifier.padding(pad), contentPadding = PaddingValues(bottom = 24.dp)) {
            item { SectionTitle("Ассистент") }
            item { NavRow(Icons.Outlined.Notifications, "Уведомления", if (unread > 0) "непрочитанных: $unread" else "напоминания, дайджест, слежение") { onGo(Route.Notifications) } }
            item { NavRow(Icons.Outlined.Alarm, "Будильники", "звонят с телефона, ассистент может ставить и менять") { onGo(Route.Alarms) } }
            item { NavRow(Icons.Outlined.MonitorHeart, "Здоровье", "пульс, сон, шаги и напряжение по данным часов") { onGo(Route.Health) } }
            item { NavRow(Icons.Outlined.Psychology, "Память", "что ассистент знает о вас") { onGo(Route.Memory) } }
            item { NavRow(Icons.Outlined.Science, "Исследования", "отчёты по нескольким источникам со ссылками") { onGo(Route.Research) } }
            item { NavRow(Icons.Outlined.Payments, "Расходы", "сколько стоят ответы модели") { onGo(Route.Usage) } }
            item { SectionTitle("Приложение") }
            item { NavRow(Icons.Outlined.Settings, "Настройки", "голос, оформление, работа в фоне, сервер") { onGo(Route.Settings) } }
        }
    }
}

@Composable
fun NavRow(icon: ImageVector, title: String, subtitle: String = "", trailing: (@Composable () -> Unit)? = null, onClick: (() -> Unit)? = null) {
    ListItem(
        modifier = if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier,
        colors = ListItemDefaults.colors(containerColor = MaterialTheme.colorScheme.background),
        leadingContent = { IconBadge(icon, MaterialTheme.colorScheme.primary, 40.dp) },
        headlineContent = { Text(title, fontWeight = FontWeight.Medium) },
        supportingContent = if (subtitle.isNotEmpty()) ({ Text(subtitle) }) else null,
        trailingContent = trailing ?: if (onClick != null) ({ Icon(Icons.AutoMirrored.Rounded.KeyboardArrowRight, null) }) else null,
    )
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SubScreen(title: String, onBack: () -> Unit, snack: SnackbarHostState? = null,
              actions: @Composable () -> Unit = {}, fab: @Composable () -> Unit = {},
              content: @Composable (PaddingValues) -> Unit) {
    Scaffold(
        snackbarHost = { if (snack != null) SnackbarHost(snack) },
        floatingActionButton = fab,
        topBar = {
            TopAppBar(title = { Text(title) },
                navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Rounded.ArrowBack, "Назад") } },
                actions = { actions() })
        }, content = content)
}

// ---------------------------------------------------------------- notifications

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun NotificationsScreen(onBack: () -> Unit, onChat: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    val items = remember { mutableStateListOf<JsonElement>() }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf("") }
    suspend fun load() {
        try { val r = Api.notifications(); items.clear(); items.addAll(r.obj["items"].arr()); error = "" }
        catch (e: Exception) { error = e.message ?: "" }
        loading = false
    }
    LaunchedEffect(Unit) { load() }
    LaunchedEffect(Unit) { Live.events.collect { if (it.str("type") == "notification") load() } }
    SubScreen("Уведомления", onBack, actions = {
        IconButton(onClick = { scope.launch { runCatching { Api.readNotifications() }; load() } }) { Icon(Icons.Rounded.DoneAll, "Прочитать все") }
    }) { pad ->
        LazyColumn(Modifier.padding(pad), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            if (error.isNotEmpty()) item { ErrorBanner(error) { scope.launch { load() } } }
            if (loading) item { Loading(Modifier.fillMaxWidth().height(200.dp)) }
            else if (items.isEmpty()) item { EmptyState(Icons.Outlined.Notifications, "Уведомлений нет") }
            items(items, key = { it.str("id") }) { n ->
                val unread = n.str("read_at").isEmpty()
                val chat = n.obj["data"].str("chat_id")
                CardBox(if (chat.isNotEmpty()) Modifier.clickable { onChat(chat) } else Modifier) {
                    Column(Modifier.padding(16.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            if (unread) { Pill("новое", MaterialTheme.colorScheme.primary); Spacer(Modifier.width(8.dp)) }
                            Text(whenText(n.str("created_at"), true), style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        Spacer(Modifier.height(4.dp))
                        Text(n.str("title"), style = MaterialTheme.typography.titleMedium)
                        if (n.str("body").isNotBlank()) {
                            Spacer(Modifier.height(6.dp))
                            Markdown(n.str("body").take(1500), MaterialTheme.colorScheme.onSurface)
                        }
                    }
                }
            }
        }
    }
}

// ---------------------------------------------------------------- memory

private val KINDS = linkedMapOf(
    "profile" to "о вас", "preference" to "предпочтение", "behavior" to "привычка", "fact" to "факт",
    "project_note" to "проект", "decision" to "решение", "commitment" to "обещание", "context" to "контекст", "episode" to "событие")

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun MemoryScreen(onBack: () -> Unit) {
    val scope = rememberCoroutineScope()
    val items = remember { mutableStateListOf<JsonElement>() }
    var q by remember { mutableStateOf("") }
    var filter by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf("") }
    var adding by remember { mutableStateOf(false) }
    var menuFor by remember { mutableStateOf<String?>(null) }
    var editing by remember { mutableStateOf<JsonElement?>(null) }
    val snack = remember { SnackbarHostState() }
    suspend fun load() {
        try { val l = Api.memory(q, filter); items.clear(); items.addAll(l); error = "" } catch (e: Exception) { error = e.message ?: "" }
        loading = false
    }
    LaunchedEffect(q, filter) { delay(250); load() }
    SubScreen("Память", onBack, snack, fab = {
        ExtendedFloatingActionButton(icon = { Icon(Icons.Rounded.Add, null) }, text = { Text("Запомнить") }, onClick = { adding = true })
    }) { pad ->
        LazyColumn(Modifier.padding(pad), contentPadding = PaddingValues(bottom = 96.dp)) {
            item { SearchField(q, { q = it }, "Поиск по смыслу") }
            item {
                LazyRow(contentPadding = PaddingValues(horizontal = 16.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    val opts = listOf("" to "Всё", "candidate" to "Догадки", "confirmed" to "Подтверждено")
                    items(opts) { (k, v) -> FilterChip(filter == k, { filter = k }, label = { Text(v) }) }
                }
            }
            if (error.isNotEmpty()) item { ErrorBanner(error) { scope.launch { load() } } }
            if (loading) item { Loading(Modifier.fillMaxWidth().height(200.dp)) }
            else if (items.isEmpty()) item {
                EmptyState(Icons.Outlined.Psychology, "Пока ничего", "Ассистент запоминает важное из разговоров сам; можно и добавить вручную.")
            }
            items(items, key = { it.str("id") }) { m ->
                val candidate = m.str("status") == "candidate"
                Column(Modifier.fillMaxWidth().clickable { menuFor = m.str("id") }.padding(horizontal = 20.dp, vertical = 12.dp)) {
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        Pill(KINDS[m.str("kind")] ?: m.str("kind"), MaterialTheme.colorScheme.primary)
                        if (candidate) Pill("догадка — подтвердите", LocalExtra.current.warn)
                        if (m.str("sensitivity") == "sensitive") Pill("личное", MaterialTheme.colorScheme.error)
                    }
                    Spacer(Modifier.height(6.dp))
                    Text(m.str("content"), style = MaterialTheme.typography.bodyLarge,
                        maxLines = 5, overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis)
                    DropdownMenu(menuFor == m.str("id"), { menuFor = null }) {
                        if (candidate) DropdownMenuItem(text = { Text("Подтвердить") }, leadingIcon = { Icon(Icons.Rounded.Check, null) }, onClick = {
                            menuFor = null; scope.launch { runCatching { Api.memoryPatch(m.str("id"), buildJsonObject { put("status", "confirmed") }) }; load() }
                        })
                        DropdownMenuItem(text = { Text("Изменить") }, onClick = { menuFor = null; editing = m })
                        DropdownMenuItem(text = { Text("Забыть навсегда") }, leadingIcon = { Icon(Icons.Outlined.DeleteOutline, null) }, onClick = {
                            menuFor = null; scope.launch { runCatching { Api.memoryDelete(m.str("id")) }; load(); snack.showSnackbar("Удалено из памяти") }
                        })
                    }
                }
                HorizontalDivider(Modifier.padding(horizontal = 20.dp), color = MaterialTheme.colorScheme.outlineVariant)
            }
        }
    }
    if (adding) MemorySheet(null, { adding = false }) { text, kind ->
        adding = false
        scope.launch { runCatching { Api.memoryAdd(text, kind) }.onFailure { snack.showSnackbar(it.message ?: "") }; load() }
    }
    editing?.let { m ->
        MemorySheet(m, { editing = null }) { text, kind ->
            editing = null
            scope.launch {
                runCatching { Api.memoryPatch(m.str("id"), buildJsonObject { put("content", text); put("kind", kind) }) }
                    .onFailure { snack.showSnackbar(it.message ?: "") }
                load()
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun MemorySheet(item: JsonElement?, onDismiss: () -> Unit, onSave: (String, String) -> Unit) {
    var text by remember { mutableStateOf(item?.str("content").orEmpty()) }
    var kind by remember { mutableStateOf(item?.str("kind")?.ifEmpty { null } ?: "fact") }
    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
        Column(Modifier.padding(horizontal = 20.dp).padding(bottom = 28.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text(if (item == null) "Запомнить" else "Изменить запись", style = MaterialTheme.typography.titleLarge)
            OutlinedTextField(text, { text = it.take(400) }, label = { Text("Что запомнить") }, modifier = Modifier.fillMaxWidth(), minLines = 2)
            LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                items(KINDS.entries.toList()) { (k, v) -> FilterChip(kind == k, { kind = k }, label = { Text(v) }) }
            }
            Button(enabled = text.trim().length >= 3, onClick = { onSave(text.trim(), kind) }, modifier = Modifier.fillMaxWidth()) { Text("Сохранить") }
        }
    }
}

// ---------------------------------------------------------------- research

private val STAGES = mapOf("queued" to "в очереди", "planning" to "планирую", "searching" to "ищу источники",
    "reading" to "читаю", "extracting" to "выписываю факты", "writing" to "пишу отчёт", "verifying" to "проверяю цитаты")

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ResearchScreen(onBack: () -> Unit, onOpen: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    val items = remember { mutableStateListOf<JsonElement>() }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf("") }
    var asking by remember { mutableStateOf(false) }
    suspend fun load() {
        try { val r = Api.research(); items.clear(); items.addAll(r.obj["items"].arr()); error = "" } catch (e: Exception) { error = e.message ?: "" }
        loading = false
    }
    LaunchedEffect(Unit) { while (true) { load(); delay(if (items.any { it.str("status") in setOf("queued", "running") }) 4000 else 30000) } }
    SubScreen("Исследования", onBack, fab = {
        ExtendedFloatingActionButton(icon = { Icon(Icons.Outlined.Science, null) }, text = { Text("Исследовать") }, onClick = { asking = true })
    }) { pad ->
        LazyColumn(Modifier.padding(pad), contentPadding = PaddingValues(16.dp, 8.dp, 16.dp, 96.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            if (error.isNotEmpty()) item { ErrorBanner(error) { scope.launch { load() } } }
            if (loading) item { Loading(Modifier.fillMaxWidth().height(200.dp)) }
            else if (items.isEmpty()) item {
                EmptyState(Icons.Outlined.Science, "Исследований пока нет", "Задайте вопрос — ассистент найдёт источники, проверит цитаты и напишет отчёт со ссылками.")
            }
            items(items, key = { it.str("id") }) { r -> ResearchCard(r) { onOpen(r.str("id")) } }
        }
    }
    if (asking) {
        var q by remember { mutableStateOf("") }
        var depth by remember { mutableStateOf("standard") }
        ModalBottomSheet(onDismissRequest = { asking = false }, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
            Column(Modifier.padding(horizontal = 20.dp).padding(bottom = 28.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text("Новое исследование", style = MaterialTheme.typography.titleLarge)
                OutlinedTextField(q, { q = it }, label = { Text("Вопрос") }, modifier = Modifier.fillMaxWidth(), minLines = 3)
                SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
                    listOf("quick" to "Быстро", "standard" to "Обычно", "deep" to "Глубоко").forEachIndexed { i, (k, v) ->
                        SegmentedButton(depth == k, { depth = k }, SegmentedButtonDefaults.itemShape(i, 3)) { Text(v) }
                    }
                }
                Button(enabled = q.trim().length >= 3, modifier = Modifier.fillMaxWidth(), onClick = {
                    asking = false
                    scope.launch { runCatching { Api.researchStart(q.trim(), depth) }.onFailure { error = it.message ?: "" }; load() }
                }) { Text("Начать") }
            }
        }
    }
}

@Composable
private fun ResearchCard(r: JsonElement, onClick: () -> Unit) {
    val s = MaterialTheme.colorScheme
    val st = r.str("status")
    val running = st == "queued" || st == "running"
    CardBox(Modifier.clickable(onClick = onClick)) {
        Column(Modifier.padding(16.dp)) {
            Text(r.str("question"), style = MaterialTheme.typography.titleMedium, maxLines = 3, overflow = TextOverflow.Ellipsis)
            Spacer(Modifier.height(8.dp))
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                when (st) {
                    "done" -> Pill("готово", LocalExtra.current.ok)
                    "failed" -> Pill("ошибка", s.error)
                    "cancelled" -> Pill("остановлено", s.onSurfaceVariant)
                    else -> Pill(STAGES[r.str("stage")] ?: "идёт", s.primary)
                }
                Text(whenText(r.str("created_at"), true), style = MaterialTheme.typography.labelSmall, color = s.onSurfaceVariant)
            }
            if (running) { Spacer(Modifier.height(10.dp)); LinearProgressIndicator(Modifier.fillMaxWidth()) }
        }
    }
}

@Composable
fun ReportScreen(id: String, onBack: () -> Unit, onChat: (String) -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var r by remember { mutableStateOf<JsonElement?>(null) }
    var error by remember { mutableStateOf("") }
    val snack = remember { SnackbarHostState() }
    LaunchedEffect(id) {
        while (true) {
            try { r = Api.researchOne(id); error = "" } catch (e: Exception) { error = e.message ?: "" }
            if (r?.str("status") !in setOf("queued", "running")) break
            delay(4000)
        }
    }
    SubScreen("Отчёт", onBack, snack, actions = {
        val st = r?.str("status")
        if (st == "queued" || st == "running") IconButton(onClick = { scope.launch { runCatching { Api.researchCancel(id) } } }) {
            Icon(Icons.Rounded.Stop, "Остановить")
        }
        if (st == "done") IconButton(onClick = {
            scope.launch {
                try {
                    val bytes = Api.researchDocx(id)
                    val f = File(ctx.cacheDir, "reports").apply { mkdirs() }.resolve("report-${id.take(8)}.docx")
                    f.writeBytes(bytes)
                    val uri = FileProvider.getUriForFile(ctx, ctx.packageName + ".files", f)
                    ctx.startActivity(Intent.createChooser(Intent(Intent.ACTION_SEND).apply {
                        type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                        putExtra(Intent.EXTRA_STREAM, uri); addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    }, "Отчёт в Word"))
                } catch (e: Exception) { snack.showSnackbar(e.message ?: "") }
            }
        }) { Icon(Icons.Rounded.Download, "В Word") }
    }) { pad ->
        val d = r
        LazyColumn(Modifier.padding(pad), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            if (error.isNotEmpty()) item { ErrorBanner(error) }
            if (d == null) { item { Loading(Modifier.fillMaxWidth().height(240.dp)) }; return@LazyColumn }
            item { Text(d.str("question"), style = MaterialTheme.typography.headlineSmall) }
            val st = d.str("status")
            if (st == "queued" || st == "running") item {
                CardBox { Column(Modifier.padding(16.dp)) {
                    Text(STAGES[d.str("stage")] ?: "идёт работа", style = MaterialTheme.typography.titleMedium)
                    Spacer(Modifier.height(10.dp)); LinearProgressIndicator(Modifier.fillMaxWidth())
                    Spacer(Modifier.height(8.dp))
                    Text("Можно закрыть — придёт уведомление, когда отчёт будет готов.", style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                } }
            }
            if (d.str("error").isNotEmpty()) item { ErrorBanner(d.str("error")) }
            if (d.str("report").isNotBlank()) item { Markdown(d.str("report"), MaterialTheme.colorScheme.onSurface) }
            val sources = d.obj["sources"].arr()
            if (sources.isNotEmpty()) {
                item { SectionTitle("Источники", Modifier.padding(start = 0.dp)) }
                items(sources) { src ->
                    Row(Modifier.fillMaxWidth().clickable {
                        runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(src.str("url")))) }
                    }.padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                        Pill("[${src.str("n")}]", MaterialTheme.colorScheme.primary)
                        Spacer(Modifier.width(10.dp))
                        Column(Modifier.weight(1f)) {
                            Text(src.str("title").ifEmpty { src.str("url") }, maxLines = 2, overflow = TextOverflow.Ellipsis)
                            Text(Uri.parse(src.str("url")).host ?: "", style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        Icon(Icons.AutoMirrored.Rounded.OpenInNew, null, Modifier.size(18.dp), tint = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
            if (d.str("chat_id").isNotEmpty()) item { TextButton(onClick = { onChat(d.str("chat_id")) }) { Text("Обсудить в чате") } }
        }
    }
}

// ---------------------------------------------------------------- spending

@Composable
fun UsageScreen(onBack: () -> Unit) {
    var days by remember { mutableStateOf(30) }
    var data by remember { mutableStateOf<JsonElement?>(null) }
    var error by remember { mutableStateOf("") }
    LaunchedEffect(days) { try { data = Api.usage(days); error = "" } catch (e: Exception) { error = e.message ?: "" } }
    fun money(v: Double) = if (v == 0.0) "$0" else if (v < 0.01) "<$0.01" else "$" + String.format(Locale.US, "%.2f", v)
    fun num(e: JsonElement?, k: String) = ((e as? JsonObject)?.get(k) as? JsonPrimitive)?.doubleOrNull ?: 0.0
    SubScreen("Расходы", onBack) { pad ->
        val d = data
        LazyColumn(Modifier.padding(pad), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            item {
                SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
                    listOf(1 to "Сегодня", 7 to "Неделя", 30 to "Месяц").forEachIndexed { i, (k, v) ->
                        SegmentedButton(days == k, { days = k }, SegmentedButtonDefaults.itemShape(i, 3)) { Text(v) }
                    }
                }
            }
            if (error.isNotEmpty()) item { ErrorBanner(error) }
            if (d == null) { item { Loading(Modifier.fillMaxWidth().height(200.dp)) }; return@LazyColumn }
            item {
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    StatCard("За период", money(num(d, "total_cost_usd")), Modifier.weight(1f))
                    StatCard("Сегодня", money(num(d, "today_cost_usd")), Modifier.weight(1f),
                        sub = "лимит ${money(num(d, "daily_limit_usd"))}")
                }
            }
            val items = d.obj["items"].arr().sortedByDescending { num(it, "cost_usd") }
            if (items.isNotEmpty()) item { SectionTitle("По моделям", Modifier.padding(start = 0.dp)) }
            items(items) { it ->
                CardBox { Row(Modifier.padding(14.dp), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(it.str("model").substringAfter('/'), fontWeight = FontWeight.Medium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Text("${it.str("role")} · вызовов: ${it.str("calls")}", style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    Text(money(num(it, "cost_usd")), style = MaterialTheme.typography.titleMedium)
                } }
            }
        }
    }
}

@Composable
private fun StatCard(label: String, value: String, modifier: Modifier, sub: String = "") {
    CardBox(modifier) {
        Column(Modifier.padding(16.dp)) {
            Text(label, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            Text(value, style = MaterialTheme.typography.headlineMedium)
            if (sub.isNotEmpty()) Text(sub, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

// ---------------------------------------------------------------- settings

@Composable
fun SettingsScreen(onBack: () -> Unit, onUnpair: () -> Unit) {
    val ctx = LocalContext.current
    var autospeak by remember { mutableStateOf(Prefs.autospeak) }
    var voice by remember { mutableStateOf("") }
    var confirmUnpair by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) { voice = runCatching { Api.voiceStatus().str("voice") }.getOrDefault("") }
    val pm = ctx.getSystemService(PowerManager::class.java)
    var unrestricted by remember { mutableStateOf(pm.isIgnoringBatteryOptimizations(ctx.packageName)) }
    SubScreen("Настройки", onBack) { pad ->
        LazyColumn(Modifier.padding(pad).fillMaxSize(), contentPadding = PaddingValues(bottom = 24.dp)) {
            item { SectionTitle("Голос") }
            item { NavRow(Icons.Outlined.RecordVoiceOver, "Читать ответы вслух", "на сообщения, отправленные с телефона",
                trailing = { Switch(autospeak, { autospeak = it; Prefs.autospeak = it }) }) }
            item { NavRow(Icons.Outlined.Hearing, "Слово-активатор", "в разговоре голосом отвечать только на «Ассистент, …»",
                trailing = { Switch(Prefs.wakeWord, { Prefs.wakeWord = it }) }) }
            if (voice.isNotEmpty()) item { NavRow(Icons.Outlined.RecordVoiceOver, "Голос озвучки", "$voice — меняется в панели: «Система» → «Голос ассистента»") }
            item { SectionTitle("Оформление") }
            item {
                NavRow(Icons.Outlined.DarkMode, "Тема", "")
                SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth().padding(horizontal = 20.dp)) {
                    listOf("system" to "Как в системе", "dark" to "Тёмная", "light" to "Светлая").forEachIndexed { i, (k, v) ->
                        SegmentedButton(Prefs.theme == k, { Prefs.theme = k }, SegmentedButtonDefaults.itemShape(i, 3)) { Text(v) }
                    }
                }
            }
            item { NavRow(Icons.Outlined.Palette, "Цвета обоев", "подстроить цвета под обои телефона (Android 12+)",
                trailing = { Switch(Prefs.dynamicColor, { Prefs.dynamicColor = it }) }) }
            item { SectionTitle("Работа в фоне") }
            item { NavRow(Icons.Outlined.BatterySaver, "Без ограничений батареи",
                if (unrestricted) "включено — подтверждения приходят сразу" else "иначе телефон может усыпить связь с сервером",
                trailing = { Switch(unrestricted, {
                    val i = if (unrestricted) Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)
                    else Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:${ctx.packageName}"))
                    runCatching { ctx.startActivity(i) }
                    unrestricted = !unrestricted
                }) }) }
            item { NavRow(Icons.Outlined.Notifications, "Уведомления", "звук и важность каналов") {
                ctx.startActivity(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, ctx.packageName))
            } }
            item { SectionTitle("Сервер") }
            item { NavRow(Icons.Outlined.Dns, "Адрес", Prefs.baseUrl) }
            item { NavRow(Icons.Outlined.Smartphone, "Это устройство", Prefs.deviceName.ifEmpty { "телефон" }) }
            item { NavRow(Icons.Outlined.LinkOff, "Отвязать телефон", "токен останется в «Устройствах» — отзовите его там") { confirmUnpair = true } }
            item {
                Text("CoreAssistant ${runCatching { ctx.packageManager.getPackageInfo(ctx.packageName, 0).versionName }.getOrDefault("")}",
                    style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(20.dp))
            }
        }
    }
    if (confirmUnpair) AlertDialog(onDismissRequest = { confirmUnpair = false }, title = { Text("Отвязать телефон?") },
        text = { Text("Чтобы снова пользоваться приложением, понадобится новый код из панели.") },
        confirmButton = { TextButton(onClick = { confirmUnpair = false; onUnpair() }) { Text("Отвязать", color = MaterialTheme.colorScheme.error) } },
        dismissButton = { TextButton(onClick = { confirmUnpair = false }) { Text("Отмена") } })
}
