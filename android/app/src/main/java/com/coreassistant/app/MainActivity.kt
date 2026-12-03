package com.coreassistant.app

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.ChatBubbleOutline
import androidx.compose.material.icons.outlined.Dns
import androidx.compose.material.icons.outlined.Home
import androidx.compose.material.icons.outlined.Inbox
import androidx.compose.material.icons.outlined.Key
import androidx.compose.material.icons.outlined.TaskAlt
import androidx.compose.material.icons.rounded.ChatBubble
import androidx.compose.material.icons.rounded.Home
import androidx.compose.material.icons.rounded.Inbox
import androidx.compose.material.icons.rounded.MoreHoriz
import androidx.compose.material.icons.rounded.TaskAlt
import androidx.compose.material3.Badge
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.coreassistant.app.ui.AlarmsScreen
import com.coreassistant.app.ui.AppTheme
import com.coreassistant.app.ui.AssistantAvatar
import com.coreassistant.app.ui.ChatScreen
import com.coreassistant.app.ui.ChatsTab
import com.coreassistant.app.ui.HealthScreen
import com.coreassistant.app.ui.HomeTab
import com.coreassistant.app.ui.InboxTab
import com.coreassistant.app.ui.MemoryScreen
import com.coreassistant.app.ui.MoreTab
import com.coreassistant.app.ui.NotificationsScreen
import com.coreassistant.app.ui.ReportScreen
import com.coreassistant.app.ui.ResearchScreen
import com.coreassistant.app.ui.SettingsScreen
import com.coreassistant.app.ui.TasksTab
import com.coreassistant.app.ui.UsageScreen
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    private val openChat = mutableStateOf<String?>(null)

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge(statusBarStyle = SystemBarStyle.auto(0, 0), navigationBarStyle = SystemBarStyle.auto(0, 0))
        super.onCreate(savedInstanceState)
        openChat.value = intent?.getStringExtra("chat_id") ?: intent?.getStringExtra("open")?.let { "@$it" }
        setContent { AppTheme { Root(openChat) } }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        (intent.getStringExtra("chat_id") ?: intent.getStringExtra("open")?.let { "@$it" })?.let { openChat.value = it }
    }

    override fun onStart() {
        super.onStart()
        if (Prefs.paired) {
            LiveService.start(this)
            if (!Live.connected.value) Live.kick()
        }
    }
}

fun granted(c: Context, perm: String) =
    ContextCompat.checkSelfPermission(c, perm) == PackageManager.PERMISSION_GRANTED

// ---------------------------------------------------------------- navigation

enum class Tab(val label: String) { Chats("Чаты"), Inbox("Входящие"), Tasks("Задачи"), Home("Дом"), More("Ещё") }

sealed interface Route {
    data class Chat(val id: String) : Route
    data object Memory : Route
    data object Research : Route
    data class Report(val id: String) : Route
    data object Notifications : Route
    data object Usage : Route
    data object Settings : Route
    data object Health : Route
    data object Alarms : Route
}

class Nav {
    var tab by mutableStateOf(Tab.Chats)
    val stack = mutableStateListOf<Route>()
    fun go(r: Route) { stack.add(r) }
    fun back(): Boolean = if (stack.isNotEmpty()) { stack.removeAt(stack.lastIndex); true } else false
    fun openChat(id: String) { stack.removeAll { it is Route.Chat }; stack.add(Route.Chat(id)) }
}

/** Counts shown on the tabs; refreshed on live events. */
object Badges {
    var inbox by mutableIntStateOf(0)
    var tasks by mutableIntStateOf(0)
    suspend fun refresh() {
        runCatching {
            inbox = Api.pendingApprovals().size + Api.intents().size
        }
    }
}

@Composable
fun Root(openChat: MutableState<String?>) {
    val ctx = LocalContext.current
    var paired by remember { mutableStateOf(Prefs.paired) }
    val unauthorized by Live.unauthorized.collectAsState()
    if (!paired || unauthorized) {
        PairScreen(unauthorized) {
            paired = true
            Live.unauthorized.value = false
            LiveService.start(ctx)
        }
        return
    }
    val nav = remember { Nav() }
    val scope = rememberCoroutineScope()
    val askNotify = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }
    LaunchedEffect(Unit) {
        if (Build.VERSION.SDK_INT >= 33 && !granted(ctx, Manifest.permission.POST_NOTIFICATIONS)) {
            askNotify.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }
    LaunchedEffect(openChat.value) {
        openChat.value?.let {
            if (it == "@alarms") { nav.stack.removeAll { r -> r == Route.Alarms }; nav.go(Route.Alarms) }
            else if (!it.startsWith("@")) nav.openChat(it)
            openChat.value = null
        }
    }
    val online by Live.connected.collectAsState()
    LaunchedEffect(online) { if (online) Badges.refresh() }
    LaunchedEffect(Unit) {
        Live.events.collect {
            when (it.str("type")) { "approval_required", "approval_resolved", "run_finished" -> Badges.refresh() }
        }
    }
    BackHandler(enabled = nav.stack.isNotEmpty() || nav.tab != Tab.Chats) {
        if (!nav.back()) nav.tab = Tab.Chats
    }
    val unpair = {
        Prefs.forget(); LiveService.stop(ctx); Live.stop(); paired = false
    }
    val top = nav.stack.lastOrNull()
    AnimatedContent(top, label = "nav", transitionSpec = {
        val forward = targetState != null && (initialState == null || nav.stack.size > 1)
        (slideInHorizontally { if (forward) it / 5 else -it / 5 } + fadeIn()) togetherWith
            (slideOutHorizontally { if (forward) -it / 5 else it / 5 } + fadeOut())
    }) { route ->
        when (route) {
            null -> Tabs(nav)
            is Route.Chat -> ChatScreen(route.id, onBack = { nav.back() })
            Route.Memory -> MemoryScreen { nav.back() }
            Route.Research -> ResearchScreen(onBack = { nav.back() }, onOpen = { nav.go(Route.Report(it)) })
            is Route.Report -> ReportScreen(route.id, onBack = { nav.back() }, onChat = { nav.openChat(it) })
            Route.Notifications -> NotificationsScreen(onBack = { nav.back() }, onChat = { nav.openChat(it) })
            Route.Usage -> UsageScreen { nav.back() }
            Route.Settings -> SettingsScreen(onBack = { nav.back() }, onUnpair = unpair)
            Route.Alarms -> AlarmsScreen { nav.back() }
            Route.Health -> HealthScreen(onBack = { nav.back() }, onAsk = { text ->
                scope.launch {
                    runCatching {
                        val id = Api.createChat("Здоровье").str("id")
                        Api.send(id, text)
                        nav.openChat(id)
                    }
                }
            })
        }
    }
}

@Composable
private fun Tabs(nav: Nav) {
    Column(Modifier.fillMaxSize()) {
        Box(Modifier.weight(1f)) {
            when (nav.tab) {
                Tab.Chats -> ChatsTab(onOpen = { nav.openChat(it) })
                Tab.Inbox -> InboxTab(onChat = { nav.openChat(it) })
                Tab.Tasks -> TasksTab()
                Tab.Home -> HomeTab()
                Tab.More -> MoreTab(onGo = { nav.go(it) })
            }
        }
        NavigationBar(containerColor = MaterialTheme.colorScheme.surfaceContainerLow) {
            Tab.entries.forEach { t ->
                val selected = nav.tab == t
                NavigationBarItem(selected = selected, onClick = { nav.tab = t }, label = { Text(t.label) }, icon = {
                    val icon = when (t) {
                        Tab.Chats -> if (selected) Icons.Rounded.ChatBubble else Icons.Outlined.ChatBubbleOutline
                        Tab.Inbox -> if (selected) Icons.Rounded.Inbox else Icons.Outlined.Inbox
                        Tab.Tasks -> if (selected) Icons.Rounded.TaskAlt else Icons.Outlined.TaskAlt
                        Tab.Home -> if (selected) Icons.Rounded.Home else Icons.Outlined.Home
                        Tab.More -> Icons.Rounded.MoreHoriz
                    }
                    if (t == Tab.Inbox && Badges.inbox > 0) {
                        BadgedBox(badge = { Badge { Text(Badges.inbox.toString()) } }) { Icon(icon, t.label) }
                    } else Icon(icon, t.label)
                })
            }
        }
    }
}

// ---------------------------------------------------------------- pairing

@Composable
fun PairScreen(expired: Boolean, onPaired: () -> Unit) {
    var url by remember { mutableStateOf(Prefs.baseUrl.removePrefix("http://").removeSuffix(":8100").ifEmpty { "192.168.1." }) }
    var code by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf(if (expired) "Сервер больше не принимает этот телефон — подключите заново." else "") }
    val scope = rememberCoroutineScope()
    val s = MaterialTheme.colorScheme
    Box(Modifier.fillMaxSize().background(Brush.verticalGradient(listOf(s.primaryContainer.copy(alpha = 0.55f), s.background, s.background)))) {
        Column(Modifier.fillMaxSize().systemBarsPadding().imePadding().padding(28.dp),
            verticalArrangement = androidx.compose.foundation.layout.Arrangement.Center,
            horizontalAlignment = Alignment.CenterHorizontally) {
            AssistantAvatar(72.dp)
            Spacer(Modifier.height(20.dp))
            Text("CoreAssistant", style = MaterialTheme.typography.headlineMedium)
            Spacer(Modifier.height(8.dp))
            Text("Личный ассистент на вашем сервере. Откройте панель на компьютере → «Устройства» → «Подключить телефон».",
                style = MaterialTheme.typography.bodyMedium, textAlign = TextAlign.Center, color = s.onSurfaceVariant)
            Spacer(Modifier.height(28.dp))
            OutlinedTextField(url, { url = it.trim() }, label = { Text("Адрес сервера") }, singleLine = true,
                leadingIcon = { Icon(Icons.Outlined.Dns, null) },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri), modifier = Modifier.fillMaxWidth(),
                shape = MaterialTheme.shapes.medium)
            Spacer(Modifier.height(12.dp))
            OutlinedTextField(code, { code = it.filter(Char::isDigit).take(6) }, label = { Text("Код из панели") },
                leadingIcon = { Icon(Icons.Outlined.Key, null) }, singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.NumberPassword),
                modifier = Modifier.fillMaxWidth(), shape = MaterialTheme.shapes.medium)
            if (error.isNotEmpty()) {
                Spacer(Modifier.height(10.dp))
                Text(error, color = s.error, style = MaterialTheme.typography.bodyMedium, textAlign = TextAlign.Center)
            }
            Spacer(Modifier.height(22.dp))
            Button(enabled = !busy && code.length == 6 && url.isNotBlank(), modifier = Modifier.fillMaxWidth().height(52.dp),
                shape = MaterialTheme.shapes.medium, onClick = {
                    busy = true; error = ""
                    var base = url.trim().trimEnd('/')
                    if (!base.startsWith("http")) base = "http://$base"
                    if (!Regex(":\\d+$").containsMatchIn(base)) base += ":8100"
                    scope.launch {
                        try {
                            val name = "Телефон ${Build.MANUFACTURER} ${Build.MODEL}".take(100)
                            val r = Api.pair(base, code, name)
                            Prefs.baseUrl = base
                            Prefs.token = r.str("token")
                            Prefs.deviceName = r.str("name")
                            Prefs.lastSeq = 0
                            onPaired()
                        } catch (e: Exception) {
                            error = e.message ?: "ошибка"
                        } finally { busy = false }
                    }
                }) {
                if (busy) CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp, color = s.onPrimary)
                else Text("Подключить")
            }
        }
    }
}
