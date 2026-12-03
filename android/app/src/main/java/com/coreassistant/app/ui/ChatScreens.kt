package com.coreassistant.app.ui

import android.Manifest
import android.content.ClipData
import android.content.ClipboardManager
import android.net.Uri
import android.provider.OpenableColumns
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.ArrowBack
import androidx.compose.material.icons.automirrored.rounded.Send
import androidx.compose.material.icons.outlined.ChatBubbleOutline
import androidx.compose.material.icons.outlined.ContentCopy
import androidx.compose.material.icons.outlined.DeleteOutline
import androidx.compose.material.icons.outlined.Edit
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material.icons.rounded.Add
import androidx.compose.material.icons.rounded.AttachFile
import androidx.compose.material.icons.rounded.Build
import androidx.compose.material.icons.rounded.Close
import androidx.compose.material.icons.rounded.Headset
import androidx.compose.material.icons.rounded.HourglassTop
import androidx.compose.material.icons.rounded.Mic
import androidx.compose.material.icons.rounded.MoreVert
import androidx.compose.material.icons.rounded.Stop
import androidx.compose.material.icons.rounded.VolumeOff
import androidx.compose.material.icons.rounded.VolumeUp
import androidx.compose.material.icons.rounded.Hearing
import androidx.compose.material.icons.rounded.Shield
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.FilledTonalIconButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.LargeTopAppBar
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TextField
import androidx.compose.material3.TextFieldDefaults
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.coreassistant.app.Api
import com.coreassistant.app.Dialogue
import com.coreassistant.app.Live
import com.coreassistant.app.MyRuns
import com.coreassistant.app.Notes
import com.coreassistant.app.Prefs
import com.coreassistant.app.Voice
import com.coreassistant.app.granted
import com.coreassistant.app.obj
import com.coreassistant.app.plainText
import com.coreassistant.app.str
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonElement
import java.text.SimpleDateFormat
import java.util.Date

// ---------------------------------------------------------------- chats list

@OptIn(ExperimentalMaterial3Api::class, ExperimentalFoundationApi::class)
@Composable
fun ChatsTab(onOpen: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    val chats = remember { mutableStateListOf<JsonElement>() }
    var error by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(true) }
    var refreshing by remember { mutableStateOf(false) }
    var query by remember { mutableStateOf("") }
    var menuFor by remember { mutableStateOf<JsonElement?>(null) }
    var renaming by remember { mutableStateOf<JsonElement?>(null) }
    var deleting by remember { mutableStateOf<JsonElement?>(null) }
    val online by Live.connected.collectAsState()
    val scroll = TopAppBarDefaults.exitUntilCollapsedScrollBehavior()

    suspend fun load() {
        try { val l = Api.chats(); chats.clear(); chats.addAll(l); error = "" }
        catch (e: Exception) { error = e.message ?: "" }
        loading = false
    }
    LaunchedEffect(Unit) { load() }
    LaunchedEffect(online) { if (online) load() }
    LaunchedEffect(Unit) {
        Live.events.collect { if (it.str("type") in setOf("run_finished", "run_started")) load() }
    }
    val shown = chats.filter { query.isBlank() || it.str("title").contains(query, ignoreCase = true) }

    Scaffold(
        modifier = Modifier.nestedScroll(scroll.nestedScrollConnection),
        topBar = {
            LargeTopAppBar(scrollBehavior = scroll, title = {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Чаты")
                    Spacer(Modifier.width(10.dp))
                    StatusDot(online)
                }
            })
        },
        floatingActionButton = {
            ExtendedFloatingActionButton(
                icon = { Icon(Icons.Rounded.Add, null) }, text = { Text("Новый чат") },
                onClick = {
                    scope.launch {
                        try {
                            val title = "Телефон " + SimpleDateFormat("dd.MM HH:mm", RU).format(Date())
                            onOpen(Api.createChat(title).str("id"))
                        } catch (e: Exception) { error = e.message ?: "" }
                    }
                })
        },
    ) { pad ->
        PullToRefreshBox(refreshing, { scope.launch { refreshing = true; load(); refreshing = false } },
            Modifier.padding(pad).fillMaxSize()) {
            LazyColumn(contentPadding = PaddingValues(bottom = 96.dp)) {
                item {
                    SearchField(query, { query = it }, "Поиск по чатам")
                }
                if (error.isNotEmpty()) item { ErrorBanner(error) { scope.launch { load() } } }
                if (loading) item { Loading(Modifier.fillMaxWidth().height(200.dp)) }
                else if (shown.isEmpty()) item {
                    EmptyState(Icons.Outlined.ChatBubbleOutline, if (query.isBlank()) "Чатов пока нет" else "Ничего не найдено",
                        if (query.isBlank()) "Начните новый разговор — можно голосом" else "")
                }
                items(shown, key = { it.str("id") }) { c ->
                    Box {
                        Row(Modifier.fillMaxWidth()
                            .combinedClickable(onClick = { onOpen(c.str("id")) }, onLongClick = { menuFor = c })
                            .padding(horizontal = 20.dp, vertical = 12.dp),
                            verticalAlignment = Alignment.CenterVertically) {
                            IconBadge(chatIcon(c.str("title")), MaterialTheme.colorScheme.primary, 44.dp)
                            Spacer(Modifier.width(14.dp))
                            Column(Modifier.weight(1f)) {
                                Text(c.str("title"), style = MaterialTheme.typography.bodyLarge, maxLines = 1,
                                    overflow = TextOverflow.Ellipsis, fontWeight = FontWeight.Medium)
                                Text(whenText(c.str("updated_at"), withTime = true), style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                        DropdownMenu(menuFor == c, { menuFor = null }) {
                            DropdownMenuItem(text = { Text("Переименовать") }, leadingIcon = { Icon(Icons.Outlined.Edit, null) },
                                onClick = { renaming = c; menuFor = null })
                            DropdownMenuItem(text = { Text("Удалить") }, leadingIcon = { Icon(Icons.Outlined.DeleteOutline, null) },
                                onClick = { deleting = c; menuFor = null })
                        }
                    }
                }
            }
        }
    }
    renaming?.let { c ->
        TextPrompt("Название чата", c.str("title"), onDismiss = { renaming = null }) { t ->
            renaming = null
            scope.launch { runCatching { Api.renameChat(c.str("id"), t) }; load() }
        }
    }
    deleting?.let { c ->
        AlertDialog(onDismissRequest = { deleting = null },
            title = { Text("Удалить чат?") },
            text = { Text("«${c.str("title")}» и вся переписка будут удалены навсегда.") },
            confirmButton = {
                TextButton(onClick = {
                    deleting = null
                    scope.launch { runCatching { Api.deleteChat(c.str("id")) }.onFailure { error = it.message ?: "" }; load() }
                }) { Text("Удалить", color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = { TextButton(onClick = { deleting = null }) { Text("Отмена") } })
    }
}

private fun chatIcon(title: String) = when {
    title.startsWith("Telegram") -> Icons.AutoMirrored.Rounded.Send
    title.startsWith("Автоматизация") -> Icons.Rounded.HourglassTop
    title.startsWith("Телефон") -> Icons.Rounded.Mic
    else -> Icons.Outlined.ChatBubbleOutline
}

@Composable
fun StatusDot(online: Boolean) {
    val c = if (online) LocalExtra.current.ok else MaterialTheme.colorScheme.error
    Pill(if (online) "на связи" else "нет связи", c)
}

@Composable
fun SearchField(value: String, onChange: (String) -> Unit, hint: String) {
    TextField(value, onChange, Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 6.dp),
        placeholder = { Text(hint) }, singleLine = true,
        leadingIcon = { Icon(Icons.Outlined.Search, null) },
        trailingIcon = { if (value.isNotEmpty()) IconButton(onClick = { onChange("") }) { Icon(Icons.Rounded.Close, "Очистить") } },
        shape = RoundedCornerShape(28.dp),
        colors = TextFieldDefaults.colors(focusedIndicatorColor = Color.Transparent, unfocusedIndicatorColor = Color.Transparent,
            unfocusedContainerColor = MaterialTheme.colorScheme.surfaceContainerHigh,
            focusedContainerColor = MaterialTheme.colorScheme.surfaceContainerHigh))
}

@Composable
fun TextPrompt(title: String, initial: String, onDismiss: () -> Unit, onOk: (String) -> Unit) {
    var v by remember { mutableStateOf(initial) }
    AlertDialog(onDismissRequest = onDismiss, title = { Text(title) },
        text = { OutlinedTextField(v, { v = it }, singleLine = true, modifier = Modifier.fillMaxWidth()) },
        confirmButton = { TextButton(enabled = v.isNotBlank(), onClick = { onOk(v.trim()) }) { Text("Сохранить") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Отмена") } })
}

// ---------------------------------------------------------------- chat

data class Msg(val id: String, val role: String, val text: String)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ChatScreen(chatId: String, onBack: () -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val voice = remember { Voice(ctx) }
    val messages = remember { mutableStateListOf<Msg>() }
    val streaming = remember { mutableStateMapOf<String, String>() }
    val approvals = remember { mutableStateListOf<JsonElement>() }
    val myRuns = remember { mutableSetOf<String>() }
    var title by remember { mutableStateOf("") }
    var input by remember { mutableStateOf("") }
    var activeRun by remember { mutableStateOf<String?>(null) }
    var status by remember { mutableStateOf("") }
    var recording by remember { mutableStateOf(false) }
    var transcribing by remember { mutableStateOf(false) }
    var uploading by remember { mutableStateOf(false) }
    var speakingId by remember { mutableStateOf<String?>(null) }
    var autospeak by remember { mutableStateOf(Prefs.autospeak) }
    var menu by remember { mutableStateOf(false) }
    var renaming by remember { mutableStateOf(false) }
    var loaded by remember { mutableStateOf(false) }
    val snack = remember { SnackbarHostState() }
    val list = rememberLazyListState()
    val online by Live.connected.collectAsState()

    fun toast(t: String) { scope.launch { snack.showSnackbar(t) } }

    suspend fun loadMessages() {
        runCatching { Api.messages(chatId) }.onSuccess { l ->
            messages.clear()
            l.filter { it.str("role") == "user" || it.str("role") == "assistant" }
                .forEach { messages.add(Msg(it.str("id"), it.str("role"), it.str("content"))) }
            loaded = true
        }.onFailure { toast(it.message ?: "ошибка") }
    }
    suspend fun loadApprovals() {
        runCatching { Api.pendingApprovals() }.onSuccess { l ->
            approvals.clear(); approvals.addAll(l.filter { it.str("chat_id") == chatId })
        }
    }

    fun say(id: String, text: String) {
        val plain = plainText(text)
        if (plain.isBlank()) return
        scope.launch {
            try {
                speakingId = id
                voice.play(Api.speak(plain)) { if (speakingId == id) speakingId = null }
            } catch (e: Exception) { speakingId = null; toast("Озвучка: ${e.message}") }
        }
    }

    // hands-free dialogue (🎧)
    lateinit var dialogue: Dialogue
    suspend fun sendNow(t: String, fromDialogue: Boolean = false): String? {
        messages.add(Msg("local-${System.nanoTime()}", "user", t))
        return try {
            val run = Api.send(chatId, t)
            myRuns.add(run); MyRuns.ids.add(run)
            if (fromDialogue) dialogue.track(run)
            activeRun = run; status = "Думаю…"
            run
        } catch (e: Exception) { toast(e.message ?: "не отправилось"); if (!fromDialogue) input = t; null }
    }
    dialogue = remember {
        Dialogue(ctx, scope, onPhrase = { text ->
            dialogue.forgetRuns()
            activeRun?.let { runCatching { Api.cancel(it) } }
            sendNow(text, fromDialogue = true)
        }, onQuit = { dialogue.stop() })
    }
    val dlgState by dialogue.state.collectAsState()

    fun send() {
        val t = input.trim()
        if (t.isEmpty()) return
        input = ""
        scope.launch { sendNow(t) }
    }

    val askMic = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok ->
        if (!ok) toast("Без доступа к микрофону голосом не получится")
    }
    fun mic() {
        if (recording) {
            recording = false
            val audio = voice.stopRecording() ?: return toast("Слишком коротко — скажите ещё раз")
            transcribing = true
            scope.launch {
                try {
                    val text = Api.transcribe(audio, "audio/mp4")
                    if (text.isBlank()) toast("Не расслышал") else { input = ""; sendNow(text) }
                } catch (e: Exception) { toast("Распознавание: ${e.message}") } finally { transcribing = false }
            }
            return
        }
        if (!granted(ctx, Manifest.permission.RECORD_AUDIO)) { askMic.launch(Manifest.permission.RECORD_AUDIO); return }
        runCatching { voice.startRecording(); recording = true; speakingId = null }
            .onFailure { toast("Микрофон: ${it.message}") }
    }
    fun toggleDialogue() {
        if (dialogue.on) { dialogue.stop(); return }
        if (!granted(ctx, Manifest.permission.RECORD_AUDIO)) { askMic.launch(Manifest.permission.RECORD_AUDIO); return }
        voice.stopPlayback(); speakingId = null
        runCatching { dialogue.start() }.onFailure { toast("Микрофон: ${it.message}") }
    }

    val pickFile = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri: Uri? ->
        if (uri == null) return@rememberLauncherForActivityResult
        uploading = true
        scope.launch {
            try {
                val (name, bytes, mime) = withContext(Dispatchers.IO) {
                    val cr = ctx.contentResolver
                    val name = cr.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
                        if (it.moveToFirst()) it.getString(0) else null
                    } ?: "file"
                    val bytes = cr.openInputStream(uri)!!.use { it.readBytes() }
                    Triple(name, bytes, cr.getType(uri) ?: "application/octet-stream")
                }
                if (bytes.size > 25 * 1024 * 1024) { toast("Файл больше 25 МБ"); return@launch }
                val r = Api.upload(name, bytes, mime)
                input = (if (input.isBlank()) "" else input.trimEnd() + "\n") + "Файл: ${r.str("path")}\n"
                toast("Файл загружен — допишите вопрос")
            } catch (e: Exception) { toast("Загрузка: ${e.message}") } finally { uploading = false }
        }
    }

    DisposableEffect(Unit) { onDispose { voice.cancelRecording(); voice.stopPlayback(); dialogue.stop() } }
    LaunchedEffect(chatId) {
        title = runCatching { Api.chats().firstOrNull { it.str("id") == chatId }?.str("title") }.getOrNull().orEmpty()
        loadMessages(); loadApprovals()
    }
    LaunchedEffect(online) { if (online) { loadMessages(); loadApprovals() } }
    LaunchedEffect(chatId) {
        Live.events.collect { ev ->
            if (ev.str("chat_id") != chatId) return@collect
            val run = ev.str("run_id")
            val data = ev["data"].obj
            when (ev.str("type")) {
                "run_started" -> { activeRun = run; if (status.isEmpty()) status = "Думаю…" }
                "token" -> {
                    streaming[run] = (streaming[run] ?: "") + data.str("text")
                    if (!Live.isReplay(ev)) dialogue.feed(run, data.str("text"))
                }
                "tool_call" -> if (data.str("status") == "started") status = toolLabel(data.str("tool"))
                "approval_required" -> {
                    status = "Ждёт вашего подтверждения"; loadApprovals()
                    if (dialogue.tracks(run) && !Live.isReplay(ev)) dialogue.approvalNeeded()
                }
                "approval_resolved" -> { status = "Думаю…"; loadApprovals() }
                "run_finished" -> {
                    val final = streaming.remove(run).orEmpty()
                    if (activeRun == run) { activeRun = null; status = "" }
                    dialogue.finish(run, data.str("status"))
                    loadMessages()
                    if (autospeak && run in myRuns && !dialogue.on && !Live.isReplay(ev)) {
                        myRuns.remove(run)
                        val last = final.ifBlank { messages.lastOrNull { it.role == "assistant" }?.text.orEmpty() }
                        say("run-$run", last)
                    }
                }
            }
        }
    }
    val itemCount = messages.size + streaming.size + approvals.size
    LaunchedEffect(itemCount, streaming.values.sumOf { it.length } / 300) {
        if (itemCount > 0) list.animateScrollToItem(itemCount - 1)
    }

    Scaffold(
        snackbarHost = { SnackbarHost(snack) },
        topBar = {
            TopAppBar(
                navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Rounded.ArrowBack, "Назад") } },
                title = {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        AssistantAvatar(34.dp)
                        Spacer(Modifier.width(10.dp))
                        Column {
                            Text(title.ifEmpty { "Чат" }, maxLines = 1, overflow = TextOverflow.Ellipsis,
                                style = MaterialTheme.typography.titleMedium)
                            Text(when { activeRun != null -> status.ifEmpty { "печатает…" }; online -> "на связи"; else -> "нет связи" },
                                style = MaterialTheme.typography.labelSmall,
                                color = if (online) MaterialTheme.colorScheme.onSurfaceVariant else MaterialTheme.colorScheme.error,
                                maxLines = 1, overflow = TextOverflow.Ellipsis)
                        }
                    }
                },
                actions = {
                    IconButton(onClick = {
                        autospeak = !autospeak; Prefs.autospeak = autospeak
                        if (!autospeak) { voice.stopPlayback(); speakingId = null }
                        toast(if (autospeak) "Ответы на сообщения с телефона читаются вслух" else "Озвучка ответов выключена")
                    }) { Icon(if (autospeak) Icons.Rounded.VolumeUp else Icons.Rounded.VolumeOff, "Озвучка") }
                    Box {
                        IconButton(onClick = { menu = true }) { Icon(Icons.Rounded.MoreVert, "Ещё") }
                        DropdownMenu(menu, { menu = false }) {
                            DropdownMenuItem(text = { Text("Переименовать") }, leadingIcon = { Icon(Icons.Outlined.Edit, null) },
                                onClick = { menu = false; renaming = true })
                            DropdownMenuItem(text = { Text("Удалить чат") }, leadingIcon = { Icon(Icons.Outlined.DeleteOutline, null) },
                                onClick = {
                                    menu = false
                                    scope.launch { runCatching { Api.deleteChat(chatId) }.onSuccess { onBack() }.onFailure { toast(it.message ?: "") } }
                                })
                        }
                    }
                })
        },
    ) { pad ->
        Column(Modifier.padding(pad).fillMaxSize().imePadding()) {
            LazyColumn(Modifier.weight(1f).fillMaxWidth(), state = list,
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 12.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                if (loaded && messages.isEmpty() && streaming.isEmpty()) item {
                    EmptyState(Icons.Rounded.Mic, "О чём поговорим?",
                        "Напишите, скажите в 🎤 или включите разговор голосом — кнопка с наушниками.")
                }
                items(messages, key = { it.id }) { m ->
                    MessageBubble(m.role, m.text, speaking = speakingId == m.id,
                        onSpeak = { if (speakingId == m.id) { voice.stopPlayback(); speakingId = null } else say(m.id, m.text) },
                        onCopy = {
                            ctx.getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("text", m.text))
                            toast("Скопировано")
                        })
                }
                items(streaming.entries.toList(), key = { "s-" + it.key }) { MessageBubble("assistant", it.value, streaming = true) }
                if (activeRun != null && streaming[activeRun] == null) item(key = "typing") { TypingBubble(status) }
                items(approvals, key = { "a-" + it.str("id") }) { a ->
                    ApprovalCard(a) { approve ->
                        scope.launch {
                            try {
                                Api.decide(a.str("id"), approve)
                                Notes.approvalDone(ctx, a.str("id"))
                                loadApprovals()
                            } catch (e: Exception) { toast(e.message ?: "ошибка") }
                        }
                    }
                }
            }
            if (dlgState != Dialogue.St.Off) {
                DialoguePanel(dialogue, onStop = { dialogue.stop() })
            } else {
                Composer(input, { input = it }, recording = recording, transcribing = transcribing, uploading = uploading,
                    activeRun = activeRun != null,
                    onSend = { send() }, onMic = { mic() }, onAttach = { pickFile.launch(arrayOf("*/*")) },
                    onDialogue = { toggleDialogue() },
                    onStop = { activeRun?.let { r -> scope.launch { runCatching { Api.cancel(r) } } } })
            }
        }
    }
    if (renaming) TextPrompt("Название чата", title, { renaming = false }) { t ->
        renaming = false; title = t
        scope.launch { runCatching { Api.renameChat(chatId, t) } }
    }
}

fun toolLabel(tool: String): String {
    val ns = tool.substringBefore('.')
    return when (ns) {
        "web" -> "Ищу в интернете…"
        "files", "fs" -> "Работаю с файлами…"
        "python" -> "Считаю в песочнице…"
        "memory" -> "Вспоминаю…"
        "tasks" -> "Работаю с задачами…"
        "calendar" -> "Смотрю календарь…"
        "gmail" -> "Смотрю почту…"
        "ha" -> "Умный дом…"
        "research" -> "Исследую…"
        "docs", "documents" -> "Читаю документ…"
        else -> "Выполняю: $tool"
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
fun MessageBubble(role: String, text: String, streaming: Boolean = false, speaking: Boolean = false,
                  onSpeak: (() -> Unit)? = null, onCopy: (() -> Unit)? = null) {
    val mine = role == "user"
    val ex = LocalExtra.current
    val s = MaterialTheme.colorScheme
    var menu by remember { mutableStateOf(false) }
    Row(Modifier.fillMaxWidth(), horizontalArrangement = if (mine) Arrangement.End else Arrangement.Start,
        verticalAlignment = Alignment.Top) {
        if (!mine) { AssistantAvatar(28.dp); Spacer(Modifier.width(8.dp)) }
        Box {
            Surface(
                color = if (mine) ex.bubbleMine else s.surfaceContainerHigh,
                shape = RoundedCornerShape(topStart = 20.dp, topEnd = 20.dp,
                    bottomStart = if (mine) 20.dp else 6.dp, bottomEnd = if (mine) 6.dp else 20.dp),
                modifier = Modifier.widthIn(max = 320.dp)
                    .combinedClickable(onClick = {}, onLongClick = { if (!streaming) menu = true }),
            ) {
                Column(Modifier.padding(horizontal = 14.dp, vertical = 10.dp)) {
                    Markdown(if (streaming) "$text ▍" else text, if (mine) ex.onBubbleMine else s.onSurface)
                    if (!mine && !streaming && onSpeak != null) {
                        Row(Modifier.padding(top = 2.dp)) {
                            Icon(if (speaking) Icons.Rounded.Stop else Icons.Rounded.VolumeUp, "Прочитать вслух",
                                tint = s.onSurfaceVariant, modifier = Modifier.size(30.dp).clip(CircleShape)
                                    .combinedClickable(onClick = onSpeak).padding(6.dp))
                        }
                    }
                }
            }
            DropdownMenu(menu, { menu = false }) {
                if (onCopy != null) DropdownMenuItem(text = { Text("Копировать") }, leadingIcon = { Icon(Icons.Outlined.ContentCopy, null) },
                    onClick = { menu = false; onCopy() })
                if (onSpeak != null) DropdownMenuItem(text = { Text("Прочитать вслух") }, leadingIcon = { Icon(Icons.Rounded.VolumeUp, null) },
                    onClick = { menu = false; onSpeak() })
            }
        }
    }
}

@Composable
fun TypingBubble(status: String) {
    val t = rememberInfiniteTransition(label = "typing")
    Row(verticalAlignment = Alignment.CenterVertically) {
        AssistantAvatar(28.dp)
        Spacer(Modifier.width(8.dp))
        Surface(color = MaterialTheme.colorScheme.surfaceContainerHigh, shape = RoundedCornerShape(20.dp)) {
            Row(Modifier.padding(horizontal = 14.dp, vertical = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                repeat(3) { i ->
                    val a by t.animateFloat(0.25f, 1f, infiniteRepeatable(tween(500, delayMillis = i * 160), RepeatMode.Reverse), label = "d$i")
                    Box(Modifier.padding(horizontal = 2.dp).size(7.dp).clip(CircleShape)
                        .background(MaterialTheme.colorScheme.primary.copy(alpha = a)))
                }
                if (status.isNotEmpty()) {
                    Spacer(Modifier.width(10.dp))
                    Icon(Icons.Rounded.Build, null, Modifier.size(14.dp), tint = MaterialTheme.colorScheme.onSurfaceVariant)
                    Spacer(Modifier.width(4.dp))
                    Text(status, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
    }
}

@Composable
fun ApprovalCard(a: JsonElement, onDecide: (Boolean) -> Unit) {
    var full by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    val reason = a.str("reason").trim()
    val warn = LocalExtra.current.warn
    Surface(shape = MaterialTheme.shapes.large, color = MaterialTheme.colorScheme.tertiaryContainer.copy(alpha = 0.55f),
        modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                IconBadge(Icons.Rounded.Shield, warn, 36.dp)
                Spacer(Modifier.width(12.dp))
                Column(Modifier.weight(1f)) {
                    Text("Нужно подтверждение", style = MaterialTheme.typography.labelMedium, color = warn)
                    Text(a.str("title").ifEmpty { a.str("tool_id") }, style = MaterialTheme.typography.titleMedium)
                }
            }
            if (reason.isNotEmpty()) {
                Spacer(Modifier.height(10.dp))
                Text(if (full || reason.length < 500) reason else reason.take(500) + "…",
                    style = MaterialTheme.typography.bodyMedium)
                if (reason.length >= 500) TextButton(onClick = { full = !full }, contentPadding = PaddingValues(0.dp)) {
                    Text(if (full) "Свернуть" else "Показать полностью")
                }
            }
            Spacer(Modifier.height(12.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Button(enabled = !busy, onClick = { busy = true; onDecide(true) }, modifier = Modifier.weight(1f)) { Text("Разрешить") }
                OutlinedButton(enabled = !busy, onClick = { busy = true; onDecide(false) }, modifier = Modifier.weight(1f)) { Text("Отклонить") }
            }
        }
    }
}

@Composable
private fun Composer(
    value: String, onChange: (String) -> Unit, recording: Boolean, transcribing: Boolean, uploading: Boolean,
    activeRun: Boolean, onSend: () -> Unit, onMic: () -> Unit, onAttach: () -> Unit, onDialogue: () -> Unit, onStop: () -> Unit,
) {
    val s = MaterialTheme.colorScheme
    Surface(color = s.surfaceContainerLow, tonalElevation = 2.dp) {
        Column(Modifier.navigationBarsPadding().padding(horizontal = 8.dp, vertical = 8.dp)) {
            AnimatedVisibility(recording || transcribing || uploading) {
                Text(when {
                    recording -> "Говорите… нажмите микрофон ещё раз, чтобы отправить"
                    transcribing -> "Распознаю речь…"
                    else -> "Загружаю файл…"
                }, style = MaterialTheme.typography.labelMedium, color = if (recording) s.error else s.onSurfaceVariant,
                    modifier = Modifier.padding(start = 12.dp, bottom = 6.dp))
            }
            Row(verticalAlignment = Alignment.Bottom) {
                IconButton(onClick = onAttach, enabled = !uploading) { Icon(Icons.Rounded.AttachFile, "Прикрепить файл") }
                TextField(value, onChange, Modifier.weight(1f), placeholder = { Text("Сообщение") }, maxLines = 6,
                    shape = RoundedCornerShape(24.dp),
                    colors = TextFieldDefaults.colors(focusedIndicatorColor = Color.Transparent, unfocusedIndicatorColor = Color.Transparent,
                        focusedContainerColor = s.surfaceContainerHighest, unfocusedContainerColor = s.surfaceContainerHighest))
                Spacer(Modifier.width(6.dp))
                when {
                    activeRun && value.isBlank() -> FilledTonalIconButton(onClick = onStop, Modifier.size(52.dp)) {
                        Icon(Icons.Rounded.Stop, "Остановить")
                    }
                    value.isNotBlank() -> FilledIconButton(onClick = onSend, Modifier.size(52.dp)) {
                        Icon(Icons.AutoMirrored.Rounded.Send, "Отправить")
                    }
                    else -> {
                        val pulse by animateFloatAsState(if (recording) 1.12f else 1f, label = "mic")
                        FilledIconButton(onClick = onMic, enabled = !transcribing, modifier = Modifier.size(52.dp).scale(pulse),
                            colors = if (recording) IconButtonDefaults.filledIconButtonColors(containerColor = s.error)
                            else IconButtonDefaults.filledIconButtonColors()) {
                            Icon(if (recording) Icons.Rounded.Stop else Icons.Rounded.Mic, "Голосом")
                        }
                    }
                }
                Spacer(Modifier.width(4.dp))
                FilledTonalIconButton(onClick = onDialogue, Modifier.size(52.dp)) { Icon(Icons.Rounded.Headset, "Разговор голосом") }
            }
        }
    }
}

@Composable
private fun DialoguePanel(d: Dialogue, onStop: () -> Unit) {
    val st by d.state.collectAsState()
    val level by d.level.collectAsState()
    val asleep by d.asleep.collectAsState()
    val s = MaterialTheme.colorScheme
    val ex = LocalExtra.current
    val color = when (st) {
        Dialogue.St.Hear -> s.error
        Dialogue.St.Speak -> ex.ok
        Dialogue.St.Think, Dialogue.St.Loading -> s.tertiary
        else -> if (asleep) s.outline else s.primary
    }
    val label = when (st) {
        Dialogue.St.Loading -> "Загружаю голос…"
        Dialogue.St.Listen -> if (asleep) "Скажите «Ассистент, …»" else "Слушаю"
        Dialogue.St.Hear -> "Говорите…"
        Dialogue.St.Think -> "Думаю…"
        Dialogue.St.Speak -> "Отвечаю — можно перебить"
        Dialogue.St.Off -> ""
    }
    val boost = (kotlin.math.sqrt(level / 0.004f).coerceAtMost(6f) / 6f)
    val t = rememberInfiniteTransition(label = "orb")
    val breathe by t.animateFloat(0.96f, 1.04f, infiniteRepeatable(tween(1400), RepeatMode.Reverse), label = "b")
    val scale by animateFloatAsState(if (st == Dialogue.St.Hear || st == Dialogue.St.Listen) 1f + boost * 0.35f else breathe, label = "s")
    Surface(color = s.surfaceContainerLow, tonalElevation = 2.dp) {
        Row(Modifier.fillMaxWidth().navigationBarsPadding().padding(horizontal = 20.dp, vertical = 16.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(64.dp), contentAlignment = Alignment.Center) {
                Box(Modifier.size(56.dp).scale(scale).clip(CircleShape).background(color.copy(alpha = 0.22f)))
                Box(Modifier.size(40.dp).clip(CircleShape).background(Brush.linearGradient(listOf(color, color.copy(alpha = 0.7f)))),
                    contentAlignment = Alignment.Center) {
                    Icon(if (asleep && st == Dialogue.St.Listen) Icons.Rounded.Hearing else Icons.Rounded.Headset, null,
                        tint = Color.White, modifier = Modifier.size(22.dp))
                }
            }
            Spacer(Modifier.width(16.dp))
            Column(Modifier.weight(1f)) {
                Text(label, style = MaterialTheme.typography.titleMedium)
                Row(verticalAlignment = Alignment.CenterVertically) {
                    FilterChip(selected = Prefs.wakeWord, onClick = { Prefs.wakeWord = !Prefs.wakeWord },
                        label = { Text("По слову «Ассистент»") }, leadingIcon = { Icon(Icons.Rounded.Hearing, null, Modifier.size(16.dp)) })
                }
            }
            FilledTonalIconButton(onClick = onStop, Modifier.size(48.dp)) { Icon(Icons.Rounded.Close, "Закончить разговор") }
        }
    }
}
