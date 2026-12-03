// CoreAssistant panel: client (chats, own usage) + administration.
// Plain JS, no build step, no third-party code (strict CSP: script-src 'self').
"use strict";

const TOKEN_KEY = "coreassistant.token";
const TOOL_NAMES = {
  "files.list": "Список файлов", "files.read": "Чтение файла", "files.write": "Запись файла",
  "files.append": "Дописать в файл", "files.mkdir": "Создать папку",
  "files.search": "Поиск по файлам", "files.info": "Информация о файле",
  "web.search": "Поиск в интернете", "web.fetch": "Чтение страницы",
  "files.delete": "Удалить в корзину", "files.move": "Переместить", "files.copy": "Копировать файл",
  "python.run": "Выполнить Python",
  "memory.search": "Поиск в памяти", "memory.remember": "Запомнить", "memory.forget": "Забыть",
  "tasks.create": "Создать задачу", "tasks.list": "Список задач", "tasks.update": "Изменить задачу",
  "automations.create": "Создать автоматизацию", "automations.list": "Список автоматизаций",
  "calendar.events": "Календарь: события", "calendar.create": "Календарь: новое событие",
  "calendar.update": "Календарь: изменить событие", "calendar.delete": "Календарь: удалить событие",
  "research.start": "Исследование",
  "mail.search": "Почта: поиск", "mail.read": "Почта: письмо", "mail.draft": "Почта: черновик",
  "mail.send": "Почта: отправить письмо", "mail.attachment": "Почта: вложение", "files.write_docx": "Документ Word",
  "monitors.create": "Создать слежение", "monitors.list": "Список слежений", "monitors.delete": "Удалить слежение",
};
const toolName = (id) => TOOL_NAMES[id] || (id?.startsWith("mcp.") ? `MCP · ${id.split(".").slice(1).join(" › ")}` : id);
const TOOL_STATUS = {
  started: "выполняется…", done: "готово", failed: "ошибка", denied: "запрещено",
  needs_approval: "нужно подтверждение", allowed: "разрешено", running: "выполняется",
  succeeded: "готово", awaiting_approval: "ждёт вашего решения", rejected: "отклонено",
  expired: "не подтверждено вовремя", approved: "разрешено", pending: "ждёт решения",
  cancelled: "отменено",
};
const RUN_STATUS = {
  queued: "в очереди", running: "выполняется", succeeded: "готово", failed: "ошибка",
  cancelled: "остановлен", awaiting_approval: "ждёт подтверждения",
};
const RUN_PILL = { succeeded: "ok", failed: "err", cancelled: "warn", running: "info", queued: "info", awaiting_approval: "warn" };
const RISK = ["L0 · чтение", "L1 · черновики", "L2 · обратимые", "L3 · подтверждение", "L4 · запрещено автономно"];
const PRINCIPALS = { secretary: "Секретарь (чат)", research: "Исследования" };
const ACCESS = { auto: ["авто", "ok"], approval: ["с подтверждением", "warn"], none: ["нет доступа", ""], disabled: ["выключен", "err"] };

const S = {
  token: null, me: null, chats: [], chatId: null, view: "chat", ws: null, wsSeq: 0, retry: 0,
  runs: new Map(), activeByChat: new Map(), config: null, defaults: null, catalog: null,
  rolesDraft: null, grantsDraft: null, runsOffset: 0, chatFilter: "",
};

const $ = (id) => document.getElementById(id);
const store = {
  get() { try { return localStorage.getItem(TOKEN_KEY); } catch { return null; } },
  set(v) { try { localStorage.setItem(TOKEN_KEY, v); } catch { /* private mode */ } },
  del() { try { localStorage.removeItem(TOKEN_KEY); } catch { /* ignore */ } },
};

// ---------------------------------------------------------------- helpers
function el(tag, attrs = {}, ...children) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") n.className = v;
    else if (k === "value") n.value = v;
    else if (k === "checked") n.checked = !!v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) n.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c !== null && c !== undefined && c !== false) n.append(c);
  return n;
}
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// ---------------------------------------------------------------- markdown
// Small, safe Markdown renderer: everything is escaped first, only known constructs become
// tags. Handles text that is still streaming in (an unfinished table stays a paragraph).
function mdInline(text) {
  const codes = [];
  let h = esc(text).replace(/`([^`\n]+)`/g, (_, c) => { codes.push(c); return `\u0000${codes.length - 1}\u0000`; });
  const link = (href, label) => `<a href="${href}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  const links = [];
  h = h.replace(/!\[([^\]\n]*)\]\(#file:([^\s)"'<>]+)\)/g, (_, l, p) => {
    links.push(`<img class="file-img" data-file="${p}" alt="${l}" title="${l} — нажмите, чтобы скачать">`);
    return `\u0001${links.length - 1}\u0001`;
  });
  h = h.replace(/\[([^\]\n]+)\]\(#file:([^\s)"'<>]+)\)/g, (_, l, p) => {
    links.push(`<a href="#" class="file-link" data-file="${p}" title="скачать">📄 ${l}</a>`);
    return `\u0001${links.length - 1}\u0001`;
  });
  h = h.replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, l, u) => { links.push(link(u, l)); return `\u0001${links.length - 1}\u0001`; });
  h = h.replace(/(^|[\s(])(https?:\/\/[^\s<)]+[^\s<).,;:!?])/g, (_, p, u) => { links.push(link(u, u)); return `${p}\u0001${links.length - 1}\u0001`; });
  h = h.replace(/\*\*(?=\S)([^*\n]+?)\*\*/g, "<strong>$1</strong>")
    .replace(/__(?=\S)([^_\n]+?)__/g, "<strong>$1</strong>")
    .replace(/(^|[^*\w])\*(?=\S)([^*\n]+?)\*(?!\w)/g, "$1<em>$2</em>")
    .replace(/(^|[^_\wА-Яа-яЁё])_(?=\S)([^_\n]+?)_(?![\wА-Яа-яЁё])/g, "$1<em>$2</em>")
    .replace(/~~(?=\S)([^~\n]+?)~~/g, "<del>$1</del>");
  return h.replace(/\u0001(\d+)\u0001/g, (_, i) => links[+i])
    .replace(/\u0000(\d+)\u0000/g, (_, i) => `<code>${codes[+i]}</code>`);
}

const MD_LIST = /^(\s*)([-*+•]|\d{1,3}[.)])\s+(.*)$/;
const MD_TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
const mdCells = (line) => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());

function renderMarkdown(src) {
  const lines = String(src ?? "").replace(/\r/g, "").split("\n");
  const out = [];
  let para = [];
  const flush = () => { if (para.length) { out.push(`<p>${para.map(mdInline).join("<br>")}</p>`); para = []; } };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const fence = line.match(/^\s*```/);
    if (fence) {
      flush();
      const body = [];
      while (++i < lines.length && !/^\s*```/.test(lines[i])) body.push(lines[i]);
      out.push(`<pre><code>${esc(body.join("\n"))}</code></pre>`);
      continue;
    }
    if (!line.trim()) { flush(); continue; }
    const hd = line.match(/^(#{1,6})\s+(.+?)\s*#*\s*$/);
    if (hd) { flush(); const n = Math.min(6, hd[1].length + 2); out.push(`<h${n} class="md-h">${mdInline(hd[2])}</h${n}>`); continue; }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { flush(); out.push("<hr>"); continue; }
    if (line.includes("|") && i + 1 < lines.length && MD_TABLE_SEP.test(lines[i + 1])) {
      flush();
      const head = mdCells(line);
      const align = mdCells(lines[i + 1]).map((c) => (c.startsWith(":") && c.endsWith(":") ? "center" : c.endsWith(":") ? "right" : ""));
      const td = (tag, c, k) => { const cls = [align[k] ? `al-${align[k]}` : "", c.length <= 16 ? "nw" : ""].filter(Boolean).join(" "); return `<${tag}${cls ? ` class="${cls}"` : ""}>${mdInline(c)}</${tag}>`; };
      const rows = [];
      i += 1;
      while (i + 1 < lines.length && lines[i + 1].includes("|") && lines[i + 1].trim()) {
        const cells = mdCells(lines[++i]);
        rows.push(`<tr>${head.map((_, k) => td("td", cells[k] ?? "", k)).join("")}</tr>`);
      }
      out.push(`<div class="md-table"><table><thead><tr>${head.map((c, k) => td("th", c, k)).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`);
      continue;
    }
    if (/^\s*>/.test(line)) {
      flush();
      const quote = [];
      for (; i < lines.length && /^\s*>/.test(lines[i]); i++) quote.push(lines[i].replace(/^\s*>\s?/, ""));
      i--;
      out.push(`<blockquote>${renderMarkdown(quote.join("\n"))}</blockquote>`);
      continue;
    }
    if (MD_LIST.test(line)) {
      flush();
      // nested lists by indentation; a stack of [indent, tag]
      const stack = [];
      let html = "";
      for (; i < lines.length; i++) {
        const m = lines[i].match(MD_LIST);
        if (!m) {
          if (lines[i].trim() && /^\s{2,}/.test(lines[i])) { html += `<br>${mdInline(lines[i].trim())}`; continue; }
          break;
        }
        const indent = m[1].replace(/\t/g, "    ").length;
        const tag = /\d/.test(m[2]) ? "ol" : "ul";
        while (stack.length && indent < stack[stack.length - 1][0]) html += `</li></${stack.pop()[1]}>`;
        const top = stack[stack.length - 1];
        if (!top || indent > top[0]) {
          const start = tag === "ol" && parseInt(m[2], 10) !== 1 ? ` start="${parseInt(m[2], 10)}"` : "";
          html += `<${tag}${start}>`;
          stack.push([indent, tag]);
        } else html += "</li>";
        html += `<li>${mdInline(m[3])}`;
      }
      i--;
      while (stack.length) html += `</li></${stack.pop()[1]}>`;
      out.push(html);
      continue;
    }
    para.push(line);
  }
  flush();
  return out.join("");
}

function fmtTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return d.toDateString() === new Date().toDateString()
    ? d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" })
    : d.toLocaleDateString("ru-RU", { day: "numeric", month: "short" });
}
const fmtDT = (iso) => (iso ? new Date(iso).toLocaleString("ru-RU", {
  day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "—");
const money = (v, d = 4) => `$${Number(v || 0).toFixed(d)}`;
const num = (v) => Number(v || 0).toLocaleString("ru-RU");
const fmtMs = (v) => (v == null ? "—" : v < 1000 ? `${v} мс` : `${(v / 1000).toFixed(1)} с`);
const bytes = (v) => (v < 1024 ? `${v} Б` : v < 1048576 ? `${(v / 1024).toFixed(1)} КБ`
  : v < 1073741824 ? `${(v / 1048576).toFixed(1)} МБ` : `${(v / 1073741824).toFixed(2)} ГБ`);
const uuid = () => (crypto.randomUUID ? crypto.randomUUID()
  : Date.now().toString(36) + Math.random().toString(36).slice(2));
const clone = (o) => JSON.parse(JSON.stringify(o));
const pill = (text, kind = "") => el("span", { class: `pill ${kind}` }, text);

function toast(message, isError = false) {
  const t = el("div", { class: `toast ${isError ? "err" : ""}` }, message);
  $("toasts").append(t);
  setTimeout(() => t.remove(), isError ? 7000 : 3500);
}

async function api(path, opts = {}) {
  let resp;
  try {
    resp = await fetch(path, {
      ...opts,
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${S.token}`,
        ...(opts.headers || {}) },
    });
  } catch {
    // fetch() rejects only on network failure: the server is down or unreachable.
    throw new Error(`Нет связи с сервером ${location.host}: он не запущен, перезапускается или недоступен по сети. Ничего не сохранено.`);
  }
  if (resp.status === 401) { logout("Токен недействителен или отозван."); throw new Error("401"); }
  if (!resp.ok) {
    let detail = await resp.text();
    try { detail = JSON.parse(detail).detail ?? detail; } catch { /* plain text */ }
    const err = new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    err.status = resp.status;
    throw err;
  }
  return resp.status === 204 ? null : resp.json();
}
const post = (path, body) => api(path, { method: "POST", body: JSON.stringify(body ?? {}) });
const put = (path, body) => api(path, { method: "PUT", body: JSON.stringify(body ?? {}) });

async function copyText(text) {
  try { await navigator.clipboard.writeText(text); toast("Скопировано"); }
  catch { toast("Не удалось скопировать — выделите текст вручную", true); }
}

// ---------------------------------------------------------------- auth
async function login(token) {
  S.token = token;
  await loadMe();
  store.set(token);
  $("login").hidden = true;
  $("app").hidden = false;
  connectWs();
  await loadChats();
  let fromHash = location.hash.slice(1);
  const rm = fromHash.match(/^research\/(.+)$/);
  if (rm) { S.researchId = rm[1]; fromHash = "research"; }
  const view = VIEWS[fromHash] && (!VIEWS[fromHash].admin || S.me.role === "admin") ? fromHash : "chat";
  setView(view);
  if (view === "chat" && S.chats.length) openChat(S.chats[0].id);
}

async function loadMe() {
  S.me = await api("/api/v1/me");
  document.body.classList.toggle("is-admin", S.me.role === "admin");
  $("whoami").textContent = `${S.me.name} · ${S.me.role === "admin" ? "администратор" : "пользователь"}`;
  $("kill-banner").hidden = !S.me.kill_switch;
  refreshInboxBadge();
}

async function refreshMemoryBadge() {
  try {
    const n = (await api("/api/v1/memory/stats")).by_status.candidate || 0;
    $("memory-badge").hidden = !n;
    $("memory-badge").textContent = String(n);
  } catch { /* best-effort */ }
}

async function refreshInboxBadge() {
  refreshMemoryBadge();
  refreshTasksBadge();
  refreshNotifBadge();
  try {
    const n = (await api("/api/v1/approvals?status=pending")).length;
    $("inbox-badge").hidden = !n;
    $("inbox-badge").textContent = String(n);
    if (S.view === "inbox") loadInbox();
  } catch { /* badge is best-effort */ }
}

function logout(message) {
  store.del();
  S.token = null;
  if (S.ws) { S.ws.onclose = null; S.ws.close(); S.ws = null; }
  $("app").hidden = true;
  $("login").hidden = false;
  $("login-error").hidden = !message;
  $("login-error").textContent = message || "";
}

// ---------------------------------------------------------------- views / routing
const VIEWS = {
  chat: { title: "Чаты", load: () => {} },
  inbox: { title: "Входящие — подтверждения", load: () => loadInbox() },
  memory: { title: "Память", load: () => loadMemory() },
  tasks: { title: "Задачи", load: () => loadTasks() },
  notifications: { title: "Уведомления", load: () => loadNotifications() },
  research: { title: "Исследования", load: () => loadResearch() },
  automations: { title: "Автоматизации", admin: true, load: () => loadAutomations() },
  monitors: { title: "Слежение", admin: true, load: () => loadMonitors() },
  usage: { title: "Мои расходы", load: () => loadUsage() },
  mcp: { title: "Расширения (MCP)", admin: true, load: () => loadMcp() },
  audit: { title: "Журнал действий", admin: true, load: () => { S.auditBefore = null; loadAudit(); } },
  dashboard: { title: "Обзор", admin: true, load: () => loadDashboard() },
  runs: { title: "Ходы выполнения", admin: true, load: () => { S.runsOffset = 0; loadRuns(); } },
  models: { title: "Модели и ключи", admin: true, load: () => loadModels() },
  tools: { title: "Инструменты и права", admin: true, load: () => loadTools() },
  behavior: { title: "Поведение и лимиты", admin: true, load: () => loadBehavior() },
  devices: { title: "Устройства", admin: true, load: () => loadDevices() },
  system: { title: "Система", admin: true, load: () => loadSystem() },
};

function setView(view) {
  S.view = view;
  for (const name of Object.keys(VIEWS)) $(`view-${name}`).hidden = name !== view;
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  if (location.hash.slice(1) !== view) history.replaceState(null, "", `#${view}`);
  $("topbar-actions").replaceChildren();
  if (view === "chat") chatHeader();
  else $("title").textContent = VIEWS[view].title;
  Promise.resolve(VIEWS[view].load()).catch((e) => { if (e.message !== "401") toast(e.message, true); });
  $("nav").classList.remove("open");
}

function topAction(label, onclick, cls = "ghost") {
  $("topbar-actions").append(el("button", { class: `${cls} small`, onclick }, label));
}

// ---------------------------------------------------------------- chats (client)
async function loadChats() {
  S.chats = await api("/api/v1/chats?limit=200");
  renderChatList();
  if (S.view === "chat") chatHeader();
}

function renderChatList() {
  const q = S.chatFilter.toLowerCase();
  $("chat-list").replaceChildren(...S.chats.filter((c) => !q || c.title.toLowerCase().includes(q))
    .map((c) => el("li", { class: c.id === S.chatId ? "active" : "", title: c.title,
      onclick: () => openChat(c.id) }, c.title,
    el("span", { class: "when" }, fmtTime(c.updated_at) + (S.activeByChat.has(c.id) ? " · отвечает…" : "")))));
}

function chatHeader() {
  const chat = S.chats.find((c) => c.id === S.chatId);
  $("title").textContent = chat ? chat.title : "Чаты";
  $("topbar-actions").replaceChildren();
  if (!chat) return;
  topAction("Переименовать", renameChat);
  topAction("Удалить", deleteChat);
}

async function renameChat() {
  const chat = S.chats.find((c) => c.id === S.chatId);
  const title = prompt("Новое название чата", chat?.title || "");
  if (!title || !title.trim()) return;
  await api(`/api/v1/chats/${S.chatId}`, { method: "PATCH", body: JSON.stringify({ title: title.trim() }) });
  await loadChats();
}

async function deleteChat() {
  if (!confirm("Удалить чат со всей историей? Расходы останутся в статистике.")) return;
  await api(`/api/v1/chats/${S.chatId}`, { method: "DELETE" });
  S.chatId = null;
  $("messages").replaceChildren(el("div", { class: "empty" }, "Чат удалён."));
  await loadChats();
  toast("Чат удалён");
}

async function newChat() {
  const chat = await post("/api/v1/chats", {});
  S.chats.unshift(chat);
  if (S.view !== "chat") setView("chat");
  await openChat(chat.id);
  $("input").focus();
}

async function openChat(chatId) {
  S.chatId = chatId;
  renderChatList();
  chatHeader();
  const box = $("messages");
  box.replaceChildren(el("div", { class: "empty" }, "Загрузка…"));
  const msgs = await api(`/api/v1/chats/${chatId}/messages?limit=200`);
  if (S.chatId !== chatId) return;
  box.replaceChildren();
  if (!msgs.length) box.append(el("div", { class: "empty" }, "Напишите первое сообщение."));
  for (const m of msgs) box.append(m.role === "user" ? userBubble(m.content) : savedAssistant(m));
  const runId = S.activeByChat.get(chatId);
  if (runId) {
    S.runs.delete(runId);
    for (const ev of await api(`/api/v1/runs/${runId}/events`)) handleEvent(ev);
  }
  updateComposer();
  scrollDown(true);
}

const userBubble = (text) => el("div", { class: "msg user" }, el("div", { class: "body" }, text));

function savedAssistant(m) {
  const chips = (m.meta?.tool_calls || []).map((t) => el("span", { class: "pill" },
    `${toolName(t.tool)}: ${TOOL_STATUS[t.status] || t.status}`));
  const body = el("div", { class: "body md" });
  body.innerHTML = renderMarkdown(m.content);
  return el("div", { class: "msg assistant" },
    chips.length ? el("div", { class: "chips" }, chips) : null, body,
    el("div", { class: "foot" }, el("span", {}, fmtTime(m.created_at)),
      m.meta?.interrupted ? el("span", {}, `[${RUN_STATUS[m.meta.interrupted] || m.meta.interrupted}]`) : null,
      m.run_id ? el("button", { class: "ghost", onclick: () => openRun(m.run_id) }, "детали") : null,
      m.content ? speakButton(() => m.content) : null));
}

async function send(ev, opts = {}) {
  ev?.preventDefault?.();
  const input = $("input");
  const text = input.value.trim();
  if (!text || !S.chatId || S.activeByChat.has(S.chatId)) return;
  input.value = "";
  autoGrow();
  const box = $("messages");
  box.querySelector(".empty")?.remove();
  box.append(userBubble(text));
  scrollDown(true);
  $("send").disabled = true;
  try {
    const acc = await post(`/api/v1/chats/${S.chatId}/messages`, { text, client_msg_id: uuid() });
    S.activeByChat.set(S.chatId, acc.run_id);
    if (opts.voice) VOICE.runs.add(acc.run_id);
    if (opts.dialog) DLG.runs.set(acc.run_id, { buf: "", code: false, table: false, said: false });
    runView(acc.run_id, S.chatId);
  } catch (e) {
    box.append(el("div", { class: "msg assistant" }, el("div", { class: "err" }, `Не отправлено: ${e.message}`)));
    if (e.status === 423) loadMe();
  }
  updateComposer();
}

async function cancelRun(runId = S.activeByChat.get(S.chatId)) {
  if (runId) await post(`/api/v1/runs/${runId}/cancel`);
}

function updateComposer() {
  const busy = S.activeByChat.has(S.chatId);
  $("send").disabled = busy || !S.chatId;
  $("cancel").hidden = !busy;
}

function runView(runId, chatId) {
  let r = S.runs.get(runId);
  if (r) return r;
  const body = el("div", { class: "body typing" });
  const tools = el("div", { class: "tools" });
  const foot = el("div", { class: "foot" });
  const node = el("div", { class: "msg assistant" }, tools, body, foot);
  r = { chatId, node, body, tools, foot, text: "", toolEls: new Map(), lastSeq: 0 };
  S.runs.set(runId, r);
  if (chatId === S.chatId) {
    $("messages").querySelector(".empty")?.remove();
    $("messages").append(node);
  }
  return r;
}

function handleEvent(ev) {
  if (!ev || !ev.run_id) return;
  S.wsSeq = Math.max(S.wsSeq, ev.seq || 0);
  if (ev.type === "notification") { onNotification(ev.data || {}); return; }
  const chatId = ev.chat_id;
  if (ev.type === "run_started") S.activeByChat.set(chatId, ev.run_id);
  if (ev.type === "run_finished") S.activeByChat.delete(chatId);
  if (ev.type === "approval_required" && !ev.replay) {
    refreshInboxBadge();
    if (chatId !== S.chatId || S.view !== "chat") toast(`Нужно подтверждение: ${toolName(ev.data.tool)} — откройте «Входящие»`);
  }
  if (ev.type === "approval_resolved") refreshInboxBadge();
  // dialogue mode speaks its answers wherever the user is in the panel
  if (DLG.runs.has(ev.run_id) && !ev.replay) {
    if (ev.type === "token") dlgFeed(ev.run_id, (ev.data || {}).text || "");
    if (ev.type === "approval_required") dlgSay("Нужно ваше подтверждение — оно на экране.");
    if (ev.type === "run_finished") dlgFlush(ev.run_id, (ev.data || {}).status);
  }
  if (chatId !== S.chatId || S.view !== "chat") {
    if (ev.type === "run_started" || ev.type === "run_finished") loadChats();
    return;
  }
  const r = runView(ev.run_id, chatId);
  if (ev.seq && ev.seq <= r.lastSeq) return;
  r.lastSeq = ev.seq || r.lastSeq;
  const d = ev.data || {};
  const near = isNearBottom();
  switch (ev.type) {
    case "token": r.text += d.text; r.body.innerHTML = renderMarkdown(r.text); break;
    case "tool_call": toolCard(r, d); break;
    case "error": r.node.append(el("div", { class: "err" }, d.message)); break;
    case "run_finished": {
      r.body.classList.remove("typing");
      const u = d.usage || {};
      r.foot.replaceChildren(el("span", {}, RUN_STATUS[d.status] || d.status),
        el("span", {}, `${u.llm_calls || 0} вызов(а) LLM · ${money(u.cost_usd)}`),
        el("button", { class: "ghost", onclick: () => openRun(ev.run_id) }, "детали"),
        r.text ? speakButton(() => r.text) : null);
      if (!r.text && d.status !== "succeeded") r.body.textContent = "—";
      if (VOICE.runs.delete(ev.run_id) && r.text && VOICE.autospeak && !ev.replay) speak(r.text);
      loadChats();
      break;
    }
    default: break;
  }
  updateComposer();
  if (near) scrollDown();
}

function toolCard(r, d) {
  let t = r.toolEls.get(d.call_id);
  if (!t) {
    const st = el("span", { class: "st" });
    const pre = el("pre");
    const actions = el("div", { class: "actions", hidden: true });
    const details = el("details", { class: "tool" },
      el("summary", {}, el("span", {}, toolName(d.tool)), st), actions, pre);
    t = { st, pre, actions, details, args: d.args || "" };
    r.toolEls.set(d.call_id, t);
    r.tools.append(details);
  }
  if (d.args) t.args = d.args;
  t.st.className = `st ${d.status === "awaiting_approval" ? "needs_approval" : d.status}`;
  t.st.textContent = TOOL_STATUS[d.status] || d.status;
  t.pre.textContent = [t.args && `Аргументы: ${t.args}`, d.reason && `Причина: ${d.reason}`,
    d.result && `Результат:\n${d.result}`].filter(Boolean).join("\n\n");
  if (d.status === "awaiting_approval" && d.approval_id) {
    t.details.open = true;
    const decide = async (approve) => {
      try {
        await post(`/api/v1/approvals/${d.approval_id}`, { decision: approve ? "approve" : "reject" });
        t.actions.hidden = true;
      } catch (e) { toast(e.message, true); }
    };
    t.actions.replaceChildren(
      el("span", { class: "small" }, `Требуется ваше решение: ${(d.reason || "").split("\n")[0]}${(d.reason || "").includes("\n") ? " (подробности ниже)" : ""}`),
      el("button", { class: "primary small", onclick: () => decide(true) }, "Разрешить"),
      el("button", { class: "ghost small", onclick: () => decide(false) }, "Отклонить"),
      el("button", { class: "ghost small", onclick: () => setView("inbox") }, "Изменить аргументы…"));
    t.actions.hidden = false;
  } else {
    t.actions.hidden = true;
  }
}

// ---------------------------------------------------------------- client usage
async function loadUsage() {
  const u = await api(`/api/v1/usage?days=${$("usage-days").value}`);
  const pct = u.daily_limit_usd ? Math.min(100, (u.today_cost_usd / u.daily_limit_usd) * 100) : 0;
  const fill = el("div");
  fill.style.width = `${pct}%`;
  $("usage-today").replaceChildren(
    el("div", {}, el("strong", {}, `Сегодня: ${money(u.today_cost_usd)}`),
      el("span", { class: "muted" }, ` из дневного лимита ${money(u.daily_limit_usd, 2)}`)),
    el("div", { class: `bar ${pct >= 100 ? "over" : ""}` }, fill),
    el("div", { class: "muted period" }, `За период: ${money(u.total_cost_usd)}`));
  const rows = u.items.map((i) => el("tr", {}, el("td", {}, i.role), el("td", { class: "mono" }, i.model),
    el("td", { class: "num" }, num(i.calls)),
    el("td", { class: "num" }, `${num(i.prompt_tokens)} / ${num(i.completion_tokens)}`),
    el("td", { class: "num" }, money(i.cost_usd))));
  $("usage-rows").replaceChildren(...(rows.length ? rows
    : [el("tr", {}, el("td", { colspan: "5", class: "muted" }, "Вызовов не было."))]));
}

// ---------------------------------------------------------------- dashboard
function barChart(series, key, { money: isMoney = false } = {}) {
  const NS = "http://www.w3.org/2000/svg";
  const W = 760, H = 190, padL = 46, padB = 22, padT = 8;
  const max = Math.max(...series.map((s) => s[key]), isMoney ? 0.0001 : 1);
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("class", "chart");
  svg.setAttribute("preserveAspectRatio", "none");
  const mk = (tag, attrs, text) => {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    if (text !== undefined) n.textContent = text;
    svg.append(n);
    return n;
  };
  const plotW = W - padL - 6, plotH = H - padB - padT;
  for (const f of [0, 0.5, 1]) {
    const y = padT + plotH * (1 - f);
    mk("line", { x1: padL, x2: W - 6, y1: y, y2: y, class: "axis" });
    mk("text", { x: padL - 6, y: y + 3, "text-anchor": "end" },
      isMoney ? `$${(max * f).toFixed(max * f >= 1 ? 2 : 3)}` : Math.round(max * f));
  }
  const step = plotW / series.length;
  const bw = Math.max(2, Math.min(40, step * 0.7));
  const every = Math.ceil(series.length / 10);
  series.forEach((s, i) => {
    const h = (s[key] / max) * plotH;
    const x = padL + i * step + (step - bw) / 2;
    const rect = mk("rect", { x, y: padT + plotH - h, width: bw, height: Math.max(h, 0), class: "b", rx: 2 });
    const label = new Date(`${s.date}T00:00:00`).toLocaleDateString("ru-RU", { day: "numeric", month: "short" });
    const t = document.createElementNS(NS, "title");
    t.textContent = `${label}: ${isMoney ? money(s[key]) : num(s[key])}` +
      ` · вызовов ${s.llm_calls}, ходов ${s.runs}, ошибок ${s.errors}`;
    rect.append(t);
    if (s.errors) mk("rect", { x, y: padT + plotH + 2, width: bw, height: 3, class: "e" });
    if (i % every === 0) mk("text", { x: x + bw / 2, y: H - 6, "text-anchor": "middle" }, label);
  });
  return svg;
}

async function loadDashboard() {
  const root = $("dashboard");
  const days = S.dashDays || 7;
  const sel = el("select", { class: "input inline", onchange: (e) => { S.dashDays = +e.target.value; loadDashboard(); } },
    [1, 7, 30, 90].map((d) => el("option", { value: d, selected: d === days }, d === 1 ? "сегодня" : `${d} дней`)));
  topActionOnce("Обновить", loadDashboard);
  const st = await api(`/api/v1/admin/stats?days=${days}`);
  const t = st.totals;
  const kpi = (l, v, s) => el("div", { class: "kpi" }, el("div", { class: "l" }, l), el("div", { class: "v" }, v), s ? el("div", { class: "s" }, s) : null);
  const metric = S.dashMetric || "cost_usd";
  const metricSel = el("select", { class: "input", onchange: (e) => { S.dashMetric = e.target.value; loadDashboard(); } },
    [["cost_usd", "Стоимость"], ["llm_calls", "Вызовы LLM"], ["runs", "Ходы"]].map(([v, l]) => el("option", { value: v, selected: v === metric }, l)));

  const statusChips = Object.entries(st.runs_by_status).map(([k, v]) => pill(`${RUN_STATUS[k] || k}: ${v}`, RUN_PILL[k] || ""));
  const modelRows = st.by_model.map((m) => el("tr", {},
    el("td", {}, m.role), el("td", { class: "mono" }, m.model), el("td", { class: "num" }, num(m.calls)),
    el("td", { class: "num" }, m.errors ? pill(String(m.errors), "err") : "0"),
    el("td", { class: "num" }, `${num(m.prompt_tokens)} / ${num(m.completion_tokens)}`),
    el("td", { class: "num" }, fmtMs(m.ttft_p50_ms)), el("td", { class: "num" }, money(m.cost_usd))));
  const toolRows = st.tools.map((x) => el("tr", {}, el("td", {}, toolName(x.tool), " ", el("span", { class: "muted mono" }, x.tool)),
    el("td", { class: "num" }, num(x.total)), el("td", { class: "num" }, num(x.done || 0)),
    el("td", { class: "num" }, num(x.failed || 0)), el("td", { class: "num" }, num((x.needs_approval || 0) + (x.denied || 0)))));
  const errors = st.recent_errors.map((e) => el("div", { class: "item" },
    el("div", { class: "muted small" }, `${fmtDT(e.at)} · ${e.source}`), e.message,
    e.run_id ? el("div", {}, el("button", { class: "ghost small", onclick: () => openRun(e.run_id) }, "детали хода")) : null));

  root.replaceChildren(
    el("div", { class: "row" }, el("label", {}, "Период", sel)),
    el("div", { class: "kpis" },
      kpi("Потрачено", money(t.cost_usd), `в среднем ${money(t.avg_run_cost_usd)} за ход`),
      kpi("Ходы", num(t.runs), t.runs_tainted ? `${t.runs_tainted} с недоверенным контентом` : "без недоверенного контента"),
      kpi("Вызовы LLM", num(t.llm_calls), t.llm_errors ? `ошибок: ${t.llm_errors}` : "без ошибок"),
      kpi("Токены", num(t.prompt_tokens + t.completion_tokens), `вход ${num(t.prompt_tokens)} · выход ${num(t.completion_tokens)}`),
      kpi("Первый токен", fmtMs(t.ttft_p50_ms), `p95: ${fmtMs(t.ttft_p95_ms)}`),
      kpi("Длительность хода", fmtMs(t.run_duration_p50_ms), "медиана"),
      kpi("Сообщения", num(t.messages), `всего чатов: ${num(t.chats_total)}`)),
    el("div", { class: "card" },
      el("div", { class: "card-head" }, el("h3", {}, "По дням"), metricSel),
      barChart(st.series, metric, { money: metric === "cost_usd" }),
      el("div", { class: "legend" }, el("span", {}, el("i"), "значение (наведите на столбец)"), el("span", {}, el("i", { class: "e" }), "были ошибки"))),
    el("div", { class: "card" }, el("h3", {}, "Ходы по статусам"),
      el("div", { class: "chips" }, statusChips.length ? statusChips : el("span", { class: "muted" }, "Ходов не было."))),
    el("div", { class: "grid2" },
      el("div", { class: "card" }, el("h3", {}, "Модели"),
        el("table", { class: "table" }, el("thead", {}, el("tr", {}, el("th", {}, "Роль"), el("th", {}, "Модель"), el("th", { class: "num" }, "Вызовы"),
          el("th", { class: "num" }, "Ошибки"), el("th", { class: "num" }, "Токены"), el("th", { class: "num" }, "Первый токен"), el("th", { class: "num" }, "$"))),
        el("tbody", {}, modelRows.length ? modelRows : el("tr", {}, el("td", { colspan: 7, class: "muted" }, "Нет данных."))))),
      el("div", { class: "card" }, el("h3", {}, "Инструменты"),
        el("table", { class: "table" }, el("thead", {}, el("tr", {}, el("th", {}, "Инструмент"), el("th", { class: "num" }, "Всего"),
          el("th", { class: "num" }, "Успешно"), el("th", { class: "num" }, "Ошибки"), el("th", { class: "num" }, "Заблокировано"))),
        el("tbody", {}, toolRows.length ? toolRows : el("tr", {}, el("td", { colspan: 5, class: "muted" }, "Инструменты не вызывались.")))))),
    el("div", { class: "card" }, el("h3", {}, "Последние ошибки"),
      el("div", { class: "errors-list" }, errors.length ? errors : el("div", { class: "muted" }, "Ошибок нет."))));
}

function topActionOnce(label, fn) {
  if (![...$("topbar-actions").children].some((b) => b.textContent === label)) topAction(label, fn);
}

// ---------------------------------------------------------------- runs
async function loadRuns(append = false) {
  const root = $("runs");
  const status = S.runsStatus || "";
  topActionOnce("Обновить", () => { S.runsOffset = 0; loadRuns(); });
  const items = await api(`/api/v1/admin/runs?limit=50&offset=${S.runsOffset}${status ? `&status=${status}` : ""}`);
  const rows = items.map((r) => el("tr", { class: "clickable", onclick: () => openRun(r.id) },
    el("td", { class: "nowrap" }, fmtDT(r.created_at)),
    el("td", {}, r.chat_title || el("span", { class: "muted" }, r.principal)),
    el("td", {}, pill(RUN_STATUS[r.status] || r.status, RUN_PILL[r.status] || ""), r.tainted ? " " : null,
      r.tainted ? pill("недоверенный контент", "warn") : null),
    el("td", { class: "num" }, fmtMs(r.duration_ms)),
    el("td", { class: "num" }, num(r.usage?.llm_calls)),
    el("td", { class: "num" }, money(r.usage?.cost_usd)),
    el("td", {}, r.error ? el("span", { class: "error small" }, r.error.slice(0, 120)) : ""),
    el("td", {}, r.active ? el("button", { class: "danger small", onclick: async (e) => {
      e.stopPropagation(); await cancelRun(r.id); toast("Ход остановлен"); setTimeout(() => { S.runsOffset = 0; loadRuns(); }, 300);
    } }, "Остановить") : null)));
  if (!append) {
    const sel = el("select", { class: "input inline", onchange: (e) => { S.runsStatus = e.target.value; S.runsOffset = 0; loadRuns(); } },
      [["", "все"], ...Object.entries(RUN_STATUS)].map(([v, l]) => el("option", { value: v, selected: v === status }, l)));
    S.runsBody = el("tbody");
    S.runsMore = el("button", { class: "ghost", onclick: () => { S.runsOffset += 50; loadRuns(true); } }, "Показать ещё");
    root.replaceChildren(
      el("div", { class: "row" }, el("label", {}, "Статус", sel)),
      el("div", { class: "card" }, el("table", { class: "table" },
        el("thead", {}, el("tr", {}, ["Время", "Чат", "Статус", "Длительность", "LLM", "$", "Ошибка", ""].map((h, i) =>
          el("th", { class: i >= 3 && i <= 5 ? "num" : "" }, h)))), S.runsBody)),
      el("div", { class: "row" }, S.runsMore));
  }
  S.runsBody.append(...rows);
  if (!append && !rows.length) S.runsBody.append(el("tr", {}, el("td", { colspan: 8, class: "muted" }, "Ходов нет.")));
  S.runsMore.hidden = items.length < 50;
}

// ---------------------------------------------------------------- config helpers
async function loadConfig() {
  const c = await api("/api/v1/admin/config");
  S.config = c.config;
  S.defaults = c.defaults;
  return c;
}

async function saveConfig(patch, okMessage = "Сохранено") {
  try {
    const c = await put("/api/v1/admin/config", patch);
    S.config = c.config;
    toast(okMessage);
    return true;
  } catch (e) {
    toast(`Не сохранено: ${e.message}`, true);
    return false;
  }
}

function field(label, input, hint) {
  return el("label", { class: "field" }, el("span", {}, label), input, hint ? el("span", { class: "hint" }, hint) : null);
}

// ---------------------------------------------------------------- models & keys
async function loadCatalog(refresh = false) {
  try {
    const c = await api(`/api/v1/admin/llm/catalog${refresh ? "?refresh=true" : ""}`);
    S.catalog = new Map(c.items.map((m) => [m.id, m]));
    S.catalogList = c.items;
  } catch (e) {
    S.catalog = new Map();
    S.catalogList = [];
    S.catalogError = e.message;
  }
}

async function loadModels() {
  const [_, key] = await Promise.all([loadConfig(), api("/api/v1/admin/llm/key")]);
  S.rolesDraft = clone(S.config.llm_roles);
  if (!S.catalog) await loadCatalog();
  renderModels(key);
}

function keyCard(key) {
  const sourceText = { panel: `задан в панели (…${key.panel.hint || "????"})`, env: "задан через переменную окружения CA_OPENROUTER_API_KEY", none: "не задан" }[key.source];
  const input = el("input", { type: "password", placeholder: "sk-or-…", autocomplete: "off" });
  const out = el("div", { class: "test-out", hidden: true });
  return el("div", { class: "card" },
    el("div", { class: "card-head" }, el("h3", {}, "Ключ OpenRouter"),
      pill(key.source === "none" ? "нет ключа" : "ключ есть", key.source === "none" ? "err" : "ok")),
    el("p", { class: "small" }, "Источник: ", el("strong", {}, sourceText),
      key.panel.set && !key.panel.readable ? el("span", { class: "error" }, " — не расшифровывается (сменился мастер-ключ), введите заново") : null),
    el("div", { class: "row" }, input,
      el("button", { class: "primary", onclick: async () => {
        if (!input.value.trim()) return;
        try { await put("/api/v1/admin/llm/key", { api_key: input.value.trim() }); input.value = ""; toast("Ключ сохранён (зашифрован)"); loadModels(); }
        catch (e) { toast(e.message, true); }
      } }, "Сохранить ключ"),
      el("button", { onclick: async () => {
        out.hidden = false; out.textContent = "Проверяю…";
        const r = await post("/api/v1/admin/llm/key/check");
        out.className = `test-out ${r.ok ? "ok-text" : "error"}`;
        out.textContent = r.ok ? `Ключ работает${r.label ? ` (${r.label})` : ""}. Потрачено по ключу: ${money(r.usage, 2)}` +
          (r.limit != null ? `, лимит ключа: ${money(r.limit, 2)}, осталось: ${money(r.limit_remaining, 2)}` : ", лимит ключа не установлен")
          : `Ошибка: ${r.error}`;
      } }, "Проверить ключ"),
      key.panel.set ? el("button", { class: "ghost", onclick: async () => {
        if (!confirm("Удалить ключ, сохранённый в панели?")) return;
        await api("/api/v1/admin/llm/key", { method: "DELETE" }); toast("Ключ удалён"); loadModels();
      } }, "Удалить из панели") : null),
    out,
    el("p", { class: "muted small" }, "Ключ хранится в базе в зашифрованном виде; мастер-ключ шифрования лежит в файле ",
      el("code", {}, key.master_key_file), " — без него ключ не расшифровать. Ключ из панели имеет приоритет над переменной окружения."));
}

function modelInfo(id) {
  const m = S.catalog?.get(id);
  if (!S.catalog?.size) return el("span", { class: "muted small" }, "");
  if (!m) return pill("нет в каталоге", "warn");
  return el("span", { class: "small muted" }, `$${m.price_in}/$${m.price_out} за 1M · ${num(m.context)} ток.`, " ",
    m.tools ? pill("tools", "ok") : pill("без tools", "err"));
}

function roleCard(name) {
  const r = S.rolesDraft[name];
  const list = el("div", { class: "role-models" });
  const out = el("div", { class: "test-out", hidden: true });
  const redraw = () => list.replaceChildren(...r.models.map((m, i) => {
    const info = el("span", {}, modelInfo(m));
    return el("div", { class: "role-model" },
      el("span", { class: "muted small" }, i === 0 ? "1" : `↳${i + 1}`),
      el("input", { value: m, list: "model-ids", oninput: (e) => { r.models[i] = e.target.value.trim(); info.replaceChildren(modelInfo(r.models[i])); } }),
      info,
      el("button", { class: "ghost small", disabled: r.models.length <= 1, onclick: () => { r.models.splice(i, 1); redraw(); } }, "✕"));
  }));
  redraw();
  const numIn = (key, step, min, max) => el("input", { type: "number", step, min, max, value: r[key],
    oninput: (e) => { r[key] = e.target.value === "" ? r[key] : Number(e.target.value); } });
  return el("div", { class: "role" },
    el("div", { class: "row" }, el("strong", {}, name), name === "chat" ? pill("основной диалог", "info") : null,
      el("span", { class: "spacer" }),
      el("button", { class: "small", onclick: async () => {
        out.hidden = false; out.className = "test-out"; out.textContent = "Отправляю тестовый запрос…";
        const res = await post("/api/v1/admin/llm/test", { role: name });
        out.className = `test-out ${res.ok ? "" : "error"}`;
        out.textContent = res.ok ? `✓ ${res.model} за ${fmtMs(res.ms)} · ${money(res.cost_usd)}\n${res.content}` : `✗ ${res.error}`;
      } }, "Проверить"),
      name !== "chat" ? el("button", { class: "ghost small", onclick: () => { delete S.rolesDraft[name]; renderModels(); } }, "Удалить роль") : null),
    el("div", { class: "muted small" }, "Модели по порядку: если первая не ответила до первого токена — запрос уходит следующей."),
    list,
    el("div", { class: "row" }, el("button", { class: "ghost small", disabled: r.models.length >= 5, onclick: () => { r.models.push(""); redraw(); } }, "+ запасная модель")),
    el("div", { class: "form" },
      field("Температура", numIn("temperature", "0.05", 0, 2), "0 — строго, 1+ — творчески"),
      field("Макс. токенов ответа", numIn("max_tokens", "100", 64, 200000)),
      field("Таймаут первого токена, с", numIn("ttft_s", "1", 1, 300), "после него — запасная модель"),
      field("Общий таймаут, с", numIn("total_s", "10", 10, 3600)),
      field("Рассуждения (для «думающих» моделей)", el("select", { onchange: (e) => { r.reasoning_effort = e.target.value; } },
        [["", "как у модели"], ["low", "мало"], ["medium", "средне"], ["high", "много"]]
          .map(([v, l]) => el("option", { value: v, selected: (r.reasoning_effort || "") === v }, l))),
        "«мало» — модель не тратит весь лимит токенов на размышления")),
    out);
}

function renderModels(key) {
  const root = $("models");
  if (key) S.keyStatus = key;
  const roles = Object.keys(S.rolesDraft);
  const newRole = el("input", { placeholder: "имя роли, напр. summarize" });
  const addTo = el("select", { class: "input" }, roles.map((r) => el("option", { value: r }, r)));
  const search = el("input", { placeholder: "поиск: claude, gpt, qwen…", value: S.catalogQuery || "" });
  const toolsOnly = el("input", { type: "checkbox", checked: S.catalogToolsOnly ?? true });
  const tbody = el("tbody");
  const drawCatalog = () => {
    const q = search.value.toLowerCase();
    S.catalogQuery = search.value;
    S.catalogToolsOnly = toolsOnly.checked;
    const items = (S.catalogList || []).filter((m) => (!toolsOnly.checked || m.tools) &&
      (!q || m.id.toLowerCase().includes(q) || (m.name || "").toLowerCase().includes(q))).slice(0, 60);
    tbody.replaceChildren(...items.map((m) => el("tr", {},
      el("td", { class: "mono" }, m.id), el("td", { class: "num" }, num(m.context)),
      el("td", { class: "num" }, m.price_in == null ? "—" : `$${m.price_in}`),
      el("td", { class: "num" }, m.price_out == null ? "—" : `$${m.price_out}`),
      el("td", {}, m.tools ? pill("да", "ok") : pill("нет")),
      el("td", {}, el("button", { class: "small", onclick: () => {
        const role = S.rolesDraft[addTo.value];
        if (role.models.includes(m.id)) return toast("Уже есть в роли");
        if (role.models.length >= 5) return toast("Не больше 5 моделей в роли", true);
        role.models.push(m.id); renderModels(); toast(`Добавлено в «${addTo.value}» — не забудьте сохранить`);
      } }, "+ в роль")))));
  };
  search.addEventListener("input", drawCatalog);
  toolsOnly.addEventListener("change", drawCatalog);
  drawCatalog();
  const datalist = el("datalist", { id: "model-ids" }, (S.catalogList || []).slice(0, 400).map((m) => el("option", { value: m.id })));
  const dc = el("select", { class: "input", onchange: async (e) => { await saveConfig({ data_collection: e.target.value }); } },
    el("option", { value: "deny", selected: S.config.data_collection === "deny" }, "запрещать (рекомендуется)"),
    el("option", { value: "allow", selected: S.config.data_collection === "allow" }, "разрешать"));

  root.replaceChildren(datalist,
    keyCard(S.keyStatus),
    el("div", { class: "card" }, el("h3", {}, "Приватность"),
      el("div", { class: "form" }, field("Провайдеры, которые хранят или обучаются на запросах", dc,
        "Параметр provider.data_collection в OpenRouter. При «запрещать» часть моделей (особенно бесплатных) может стать недоступной."))),
    el("div", { class: "card" },
      el("div", { class: "card-head" }, el("h3", {}, "Роли моделей"),
        el("button", { class: "ghost small", onclick: () => { S.rolesDraft = clone(S.defaults.llm_roles); renderModels(); toast("Подставлены значения по умолчанию — сохраните, чтобы применить"); } }, "По умолчанию"),
        el("button", { class: "primary", onclick: async () => {
          for (const r of Object.values(S.rolesDraft)) r.models = r.models.filter(Boolean);
          if (await saveConfig({ llm_roles: S.rolesDraft }, "Роли сохранены и применены")) loadModels();
        } }, "Сохранить роли")),
      el("p", { class: "muted small" }, "Роль — это задача (диалог, сводка, извлечение фактов…), под которую выбирается модель. Кнопка «Проверить» отправляет тестовый запрос по сохранённой конфигурации."),
      el("div", { class: "role-models" }, roles.map(roleCard)),
      el("div", { class: "row" }, newRole, el("button", { onclick: () => {
        const n = newRole.value.trim().toLowerCase();
        if (!/^[a-z][a-z0-9_]{1,30}$/.test(n)) return toast("Имя роли: латиница, цифры, _", true);
        if (S.rolesDraft[n]) return toast("Такая роль уже есть", true);
        S.rolesDraft[n] = { ...clone(S.rolesDraft.chat), models: [...S.rolesDraft.chat.models] };
        renderModels();
      } }, "+ роль"))),
    el("div", { class: "card" },
      el("div", { class: "card-head" }, el("h3", {}, "Каталог OpenRouter"),
        el("button", { class: "ghost small", onclick: async () => { await loadCatalog(true); renderModels(); toast("Каталог обновлён"); } }, "Обновить каталог")),
      S.catalogError ? el("p", { class: "error small" }, S.catalogError) : null,
      el("div", { class: "row" }, search, el("label", { class: "switch" }, toolsOnly, "только с поддержкой инструментов"),
        el("span", { class: "spacer" }), el("label", { class: "small" }, "добавлять в роль ", addTo)),
      el("table", { class: "table" }, el("thead", {}, el("tr", {}, el("th", {}, "Модель"), el("th", { class: "num" }, "Контекст"),
        el("th", { class: "num" }, "Вход $/1M"), el("th", { class: "num" }, "Выход $/1M"), el("th", {}, "Инструменты"), el("th", {}, ""))), tbody)));
}

// ---------------------------------------------------------------- tools & grants
async function loadTools() {
  const [data] = await Promise.all([api("/api/v1/admin/tools"), loadConfig()]);
  S.grantsDraft = clone(S.config.grants);
  const root = $("tools");
  const principals = data.principals;
  const rows = data.tools.map((t) => el("tr", {},
    el("td", {}, el("input", { type: "checkbox", checked: t.enabled, title: "Включён", onchange: async (e) => {
      const disabled = new Set(S.config.disabled_tools);
      if (e.target.checked) disabled.delete(t.id); else disabled.add(t.id);
      if (await saveConfig({ disabled_tools: [...disabled] }, e.target.checked ? "Инструмент включён" : "Инструмент выключен")) loadTools();
    } })),
    el("td", {}, el("strong", {}, t.title), " ", el("span", { class: "mono muted" }, t.id),
      el("div", { class: "muted small" }, t.description)),
    el("td", {}, pill(RISK[t.risk], t.risk >= 3 ? "err" : t.risk === 2 ? "warn" : "ok")),
    el("td", {}, t.trust === "untrusted" ? pill("внешний контент", "warn") : pill("доверенный")),
    ...principals.map((p) => { const [txt, cls] = ACCESS[t.access[p]] || [t.access[p], ""]; return el("td", {}, pill(txt, cls)); })));

  const grantsBox = el("div", { class: "role-models" });
  const drawGrants = () => grantsBox.replaceChildren(...Object.entries(S.grantsDraft).map(([p, list]) => el("div", { class: "role" },
    el("div", { class: "row" }, el("strong", {}, PRINCIPALS[p] || p), el("span", { class: "mono muted" }, p), el("span", { class: "spacer" }),
      el("button", { class: "ghost small", onclick: () => { delete S.grantsDraft[p]; drawGrants(); } }, "Удалить")),
    ...list.map((g, i) => el("div", { class: "row" },
      el("input", { value: g.pattern, placeholder: "files.* или web.search", oninput: (e) => { g.pattern = e.target.value.trim(); } }),
      el("select", { class: "input", onchange: (e) => { g.max_auto_risk = +e.target.value; } },
        RISK.map((r, lvl) => el("option", { value: lvl, selected: lvl === g.max_auto_risk }, `авто до ${r}`))),
      el("input", { value: (g.paths || []).join(", "), placeholder: "папки: notes/*, docs/*", title: "Для files.*: без подтверждения только эти пути (шаблоны через запятую). Пусто — любые.",
        oninput: (e) => { g.paths = e.target.value.split(",").map((x) => x.trim()).filter(Boolean); } }),
      el("input", { value: (g.domains || []).join(", "), placeholder: "сайты: *.wikipedia.org", title: "Для web.fetch: без подтверждения только эти сайты. Пусто — любые.",
        oninput: (e) => { g.domains = e.target.value.split(",").map((x) => x.trim()).filter(Boolean); } }),
      el("button", { class: "ghost small", onclick: () => { list.splice(i, 1); drawGrants(); } }, "✕"))),
    el("div", {}, el("button", { class: "ghost small", onclick: () => { list.push({ pattern: "", max_auto_risk: 0, paths: [], domains: [] }); drawGrants(); } }, "+ правило")))));
  drawGrants();
  const newP = el("input", { placeholder: "субъект, напр. research или automation:daily" });

  root.replaceChildren(
    el("div", { class: "card" }, el("h3", {}, "Инструменты"),
      el("p", { class: "muted small" }, "Выключенный инструмент не виден модели совсем. Доступ показан для каждого субъекта по текущим правилам ниже."),
      el("table", { class: "table" }, el("thead", {}, el("tr", {}, el("th", {}, "Вкл"), el("th", {}, "Инструмент"), el("th", {}, "Риск"), el("th", {}, "Результат"),
        ...principals.map((p) => el("th", {}, PRINCIPALS[p] || p)))), el("tbody", {}, rows))),
    el("div", { class: "card" },
      el("div", { class: "card-head" }, el("h3", {}, "Права (гранты)"),
        el("button", { class: "ghost small", onclick: () => { S.grantsDraft = clone(S.defaults.grants); drawGrants(); } }, "По умолчанию"),
        el("button", { class: "primary", onclick: async () => {
          for (const list of Object.values(S.grantsDraft)) for (let i = list.length - 1; i >= 0; i--) if (!list[i].pattern) list.splice(i, 1);
          if (await saveConfig({ grants: S.grantsDraft }, "Права сохранены и применены")) loadTools();
        } }, "Сохранить права")),
      el("p", { class: "muted small" }, "Правило: шаблон инструментов и максимальный уровень риска, который выполняется без подтверждения. Выше уровня — нужно подтверждение (появится на этапе 2, пока такие действия не выполняются). Нет правила — инструмента нет. После чтения внешнего контента (веб, документы) любые действия от L2 требуют подтверждения независимо от правил."),
      grantsBox,
      el("div", { class: "row" }, newP, el("button", { onclick: () => {
        const p = newP.value.trim();
        if (!p) return;
        S.grantsDraft[p] = S.grantsDraft[p] || [];
        drawGrants();
      } }, "+ субъект"))),
    el("div", { class: "card" }, el("h3", {}, "Уровни риска"),
      el("table", { class: "table" }, el("tbody", {}, [
        ["L0", "Чтение", "поиск, чтение файлов и страниц"], ["L1", "Черновики", "создать папку, черновик, заметку"],
        ["L2", "Обратимые", "записать или дописать файл"], ["L3", "Подтверждение", "удалить, отправить письмо, выполнить команду"],
        ["L4", "Запрещено автономно", "платежи, смена паролей"]].map(([a, b, c]) => el("tr", {}, el("td", {}, pill(a)), el("td", {}, b), el("td", { class: "muted" }, c)))))));
}

// ---------------------------------------------------------------- behavior & limits
async function loadBehavior() {
  await loadConfig();
  const c = S.config, d = S.defaults;
  const f = {};
  const numIn = (key, step, min, max) => (f[key] = el("input", { type: "number", step, min, max, value: c[key] }));
  const tzs = ["Europe/Moscow", "Europe/Samara", "Asia/Yekaterinburg", "Asia/Novosibirsk", "Asia/Krasnoyarsk",
    "Asia/Irkutsk", "Asia/Vladivostok", "Europe/Kaliningrad", "Europe/Minsk", "Europe/Kyiv", "Asia/Almaty", "UTC"];
  f.timezone = el("input", { value: c.timezone, list: "tz-list" });
  f.custom_instructions = el("textarea", { rows: 6, maxlength: 4000, placeholder: "Например: обращайся ко мне на «ты»; отвечай кратко; я живу в Казани." }, c.custom_instructions);
  const hint = (key, unit = "") => `по умолчанию: ${d[key]}${unit}`;
  $("behavior").replaceChildren(
    el("datalist", { id: "tz-list" }, tzs.map((t) => el("option", { value: t }))),
    el("div", { class: "card" }, el("h3", {}, "Лимиты расходов"),
      el("div", { class: "form" },
        field("Дневной лимит, $", numIn("daily_budget_usd", "0.5", 0, 1000), `${hint("daily_budget_usd")} · при достижении модель не вызывается до конца дня`),
        field("Лимит на один запрос, $", numIn("run_budget_usd", "0.05", 0, 100), hint("run_budget_usd")))),
    el("div", { class: "card" }, el("h3", {}, "Выполнение запроса"),
      el("div", { class: "form" },
        field("Максимум шагов (вызовов модели)", numIn("run_max_iterations", "1", 1, 50), `${hint("run_max_iterations")} · после — модель обязана дать итоговый ответ`),
        field("Таймаут запроса, с", numIn("run_deadline_s", "10", 10, 3600), hint("run_deadline_s")),
        field("Сообщений истории в контексте", numIn("history_messages", "1", 2, 200), hint("history_messages")),
        field("Ждать подтверждения, с", numIn("approval_timeout_s", "60", 30, 86400), `${hint("approval_timeout_s")} · потом действие считается отклонённым; время ожидания не входит в таймаут запроса`),
        field("Часовой пояс", f.timezone, `${hint("timezone")} · дата и время в ответах и границы «дня» для лимита`))),
    el("div", { class: "card" }, el("h3", {}, "Инструкции ассистенту"),
      field("Добавляются в системный промпт каждого запроса", f.custom_instructions, "До 4000 символов. Это ваши постоянные пожелания к стилю и поведению.")),
    el("div", { class: "card" }, el("h3", {}, "Память"),
      el("div", { class: "form" },
        el("label", { class: "switch field" }, (f.memory_enabled = el("input", { type: "checkbox", checked: c.memory_enabled })),
          "Запоминать важное из разговоров автоматически"),
        field("Разбирать разговор после простоя, с", numIn("memory_extract_delay_s", "60", 0, 86400), `${hint("memory_extract_delay_s")} · извлечение идёт по сегментам, а не после каждой реплики`),
        field("Модель эмбеддингов (поиск по смыслу)", (f.embedding_model = el("input", { value: c.embedding_model, placeholder: "пусто — только поиск по словам" })),
          `${hint("embedding_model")} · при смене модели старые записи перевекторизуются кнопкой «Обслуживание»`))),
    el("div", { class: "card" }, el("h3", {}, "Утренний дайджест"),
      el("div", { class: "form" },
        el("label", { class: "switch field" }, (f.digest_enabled = el("input", { type: "checkbox", checked: c.digest_enabled })),
          "Каждый день присылать сводку: задачи на сегодня, просроченное, что ждёт решения"),
        field("Время (часовой пояс выше)", (f.digest_time = el("input", { type: "time", value: c.digest_time })), hint("digest_time")))),
    el("div", { class: "row" },
      el("button", { class: "ghost", onclick: async () => {
        if (!confirm("Сбросить ВСЕ настройки панели (роли, права, лимиты, инструкции) к значениям по умолчанию?")) return;
        const r = await post("/api/v1/admin/config/reset"); S.config = r.config; toast("Настройки сброшены"); loadBehavior();
      } }, "Сбросить все настройки"),
      el("span", { class: "spacer" }),
      el("button", { class: "primary", onclick: async () => {
        const patch = { timezone: f.timezone.value.trim(), custom_instructions: f.custom_instructions.value,
          memory_enabled: f.memory_enabled.checked, embedding_model: f.embedding_model.value.trim(),
          digest_enabled: f.digest_enabled.checked, digest_time: f.digest_time.value };
        for (const k of ["daily_budget_usd", "run_budget_usd", "run_max_iterations", "run_deadline_s", "history_messages", "approval_timeout_s", "memory_extract_delay_s"]) patch[k] = Number(f[k].value);
        if (await saveConfig(patch, "Настройки сохранены и применены")) loadBehavior();
      } }, "Сохранить")));
}

// ---------------------------------------------------------------- devices
async function loadDevices() {
  const list = await api("/api/v1/admin/devices");
  const name = el("input", { placeholder: "Название, напр. Телефон" });
  const role = el("select", { class: "input" }, el("option", { value: "user" }, "пользователь (только чат)"), el("option", { value: "admin" }, "администратор"));
  const created = el("div");
  const rows = list.map((d) => el("tr", {},
    el("td", {}, d.name, d.id === S.me.id ? el("span", { class: "muted small" }, " (это вы)") : null),
    el("td", {}, pill(d.role === "admin" ? "администратор" : "пользователь", d.role === "admin" ? "info" : "")),
    el("td", { class: "nowrap" }, fmtDT(d.created_at)), el("td", { class: "nowrap" }, fmtDT(d.last_seen_at)),
    el("td", {}, d.revoked_at ? pill("отозван", "err") : pill("активен", "ok")),
    el("td", {}, d.revoked_at ? null : el("button", { class: "ghost small", onclick: async () => {
      if (!confirm(`Отозвать токен «${d.name}»? Устройство потеряет доступ сразу.`)) return;
      try {
        const r = await post(`/api/v1/admin/devices/${d.id}/revoke`);
        toast("Токен отозван");
        if (r.self) logout("Вы отозвали собственный токен."); else loadDevices();
      } catch (e) { toast(e.message, true); }
    } }, "Отозвать"))));
  const pairOut = el("div");
  const pairBtn = el("button", { class: "primary", onclick: async () => {
    try {
      const r = await post("/api/v1/admin/pairing", { name: "Телефон" });
      const addr = r.urls[0] || "(адрес этого компьютера в домашней сети не найден)";
      pairOut.replaceChildren(el("div", { class: "secret-box" },
        el("div", {}, "В приложении CoreAssistant на телефоне введите:"),
        el("div", {}, "Адрес сервера: ", el("code", {}, addr)),
        r.urls.length > 1 ? el("div", { class: "muted small" }, `другие адреса: ${r.urls.slice(1).join(", ")}`) : null,
        el("div", {}, "Код: ", el("code", { style: "font-size: 22px; letter-spacing: 4px" }, r.code)),
        el("div", { class: "muted small" }, "Код действует 10 минут и один раз. Телефон должен быть в той же Wi-Fi сети, а сервер — запущен с --host 0.0.0.0 (см. README).")));
      setTimeout(() => { if (pairOut.isConnected) loadDevices(); }, r.expires_in * 1000);
    } catch (e) { toast(e.message, true); }
  } }, "📱 Подключить телефон");
  $("devices").replaceChildren(
    el("div", { class: "card" }, el("h3", {}, "Телефон"),
      el("p", { class: "small" }, "Приложение для Android подключается по коду: нажмите кнопку и введите код в приложении."),
      el("div", { class: "row" }, pairBtn), pairOut),
    el("div", { class: "card" }, el("h3", {}, "Новое устройство"),
      el("div", { class: "row" }, name, role, el("button", { class: "primary", onclick: async () => {
        if (!name.value.trim()) return toast("Укажите название", true);
        try {
          const r = await post("/api/v1/admin/devices", { name: name.value.trim(), role: role.value });
          created.replaceChildren(el("div", { class: "secret-box" },
            el("span", {}, "Токен для «", r.device.name, "» — показывается один раз:"), el("code", {}, r.token),
            el("button", { class: "small", onclick: () => copyText(r.token) }, "Копировать")));
          name.value = "";
          const keep = created;
          await loadDevices();
          $("devices").querySelector(".card").append(keep);
        } catch (e) { toast(e.message, true); }
      } }, "Выдать токен")), created,
      el("p", { class: "muted small" }, "Пользователь видит только чаты и свои расходы. Администратор — всю панель.")),
    el("div", { class: "card" }, el("h3", {}, "Устройства"),
      el("table", { class: "table" }, el("thead", {}, el("tr", {}, ["Название", "Роль", "Создано", "Последняя активность", "Статус", ""].map((h) => el("th", {}, h)))),
        el("tbody", {}, rows))));
}

// ---------------------------------------------------------------- system
async function loadSystem() {
  topActionOnce("Обновить", loadSystem);
  const s = await api("/api/v1/admin/system");
  const kv = (k, v) => [el("div", { class: "k" }, k), el("div", {}, v)];
  const up = s.uptime_s;
  const uptime = up < 3600 ? `${Math.floor(up / 60)} мин` : up < 86400 ? `${Math.floor(up / 3600)} ч ${Math.floor((up % 3600) / 60)} мин` : `${Math.floor(up / 86400)} д ${Math.floor((up % 86400) / 3600)} ч`;
  const active = s.active_runs.map((r) => el("tr", {}, el("td", {}, r.chat_title || "—"), el("td", {}, fmtDT(r.created_at)),
    el("td", {}, pill(RUN_STATUS[r.status] || r.status, "info")),
    el("td", {}, el("button", { class: "ghost small", onclick: () => openRun(r.id) }, "детали"), " ",
      el("button", { class: "danger small", onclick: async () => { await cancelRun(r.id); toast("Ход остановлен"); setTimeout(loadSystem, 300); } }, "Остановить"))));
  $("system").replaceChildren(
    el("div", { class: "card" },
      el("div", { class: "card-head" }, el("h3", {}, "Стоп-кран"), s.kill_switch ? pill("включён", "err") : pill("выключен", "ok")),
      el("div", { class: "big-switch" },
        s.kill_switch
          ? el("button", { class: "primary", onclick: () => setKill(false) }, "Снять стоп-кран")
          : el("button", { class: "danger", onclick: () => setKill(true) }, "Остановить всё"),
        el("span", { class: "muted small" }, "Останавливает все выполняющиеся ходы и запрещает новые запросы, пока стоп-кран не снят."))),
    el("div", { class: "grid2" },
      el("div", { class: "card" }, el("h3", {}, "Сервер"), el("div", { class: "kv" },
        kv("Версия", s.version), kv("Работает", `${uptime} (с ${fmtDT(s.started_at)})`), kv("Python", s.python), kv("Платформа", s.platform),
        kv("Ключ LLM", s.llm_key.set ? `есть (${s.llm_key.source === "panel" ? "из панели" : "из окружения"})` : el("span", { class: "error" }, "не задан")),
        kv("Мастер-ключ", el("span", { class: "mono small" }, s.master_key_file)))),
      el("div", { class: "card" }, el("h3", {}, "База данных"), el("div", { class: "kv" },
        kv("Состояние", s.db.ok ? pill(`работает · ${s.db.ping_ms} мс`, "ok") : pill(s.db.error || "ошибка", "err")),
        kv("Тип", s.db.dialect), kv("Адрес", el("span", { class: "mono small" }, s.db.url)),
        ...Object.entries(s.db.counts).map(([k, v]) => kv(k, num(v))))),
      el("div", { class: "card" }, el("h3", {}, "Рабочая папка"), el("div", { class: "kv" },
        kv("Путь", el("span", { class: "mono small" }, s.workspace.path)),
        kv("Файлов", `${num(s.workspace.files)}${s.workspace.truncated ? "+" : ""}`), kv("Размер", bytes(s.workspace.bytes)))),
      el("div", { class: "card" }, el("h3", {}, "Песочница Python"), el("div", { class: "kv" },
        kv("Docker", s.sandbox.docker ? pill("работает", "ok") : pill("недоступен", "err")),
        kv("Образ", s.sandbox.image ? pill(s.sandbox.image_name || "есть", "ok") : pill("не собран", "err")),
        s.sandbox.error ? kv("Подробности", el("span", { class: "error small" }, s.sandbox.error)) : [])),
      el("div", { class: "card" }, el("h3", {}, "Распознавание текста (OCR)"), el("div", { class: "kv" },
        kv("Состояние", s.ocr.available ? pill("работает", "ok") : pill("недоступно", "err")),
        s.ocr.version ? kv("Программа", s.ocr.version) : [],
        s.ocr.languages ? kv("Языки", `${s.ocr.languages} · модель ${s.ocr.model}`) : [],
        s.ocr.error ? kv("Подробности", el("span", { class: "error small" }, s.ocr.error)) : [])),
      el("div", { class: "card" }, el("h3", {}, "Подтверждения и расширения"), el("div", { class: "kv" },
        kv("Ждут решения", s.approvals_pending ? el("button", { class: "small", onclick: () => setView("inbox") }, `${s.approvals_pending} — открыть`) : "0"),
        kv("MCP", Object.keys(s.mcp).length ? Object.entries(s.mcp).map(([k, v]) => pill(`${k}: ${v}`, v === "connected" ? "ok" : v === "error" ? "err" : "")) : "не подключены")))),
    el("div", { id: "tg-slot" }),
    el("div", { id: "google-slot" }),
    el("div", { id: "ha-slot" }),
    el("div", { id: "voice-slot" }),
    el("div", { class: "card" }, el("h3", {}, "Выполняются сейчас"),
      active.length ? el("table", { class: "table" }, el("thead", {}, el("tr", {}, ["Чат", "Начат", "Статус", ""].map((h) => el("th", {}, h)))), el("tbody", {}, active))
        : el("div", { class: "muted" }, "Ничего не выполняется.")));
  $("tg-slot").replaceWith(await telegramCard());
  $("google-slot").replaceWith(await googleCard());
  $("ha-slot").replaceWith(await homeCard());
  $("voice-slot").replaceWith(await voiceCard());
}

const VOICE_ABOUT = { dmitri: "мужской, высокий", ruslan: "мужской, ниже и спокойнее",
  denis: "мужской", irina: "женский" };
const VOICE_SAMPLE = "Добрый вечер! В спальне двадцать два градуса, окна закрыты. Завтра в десять утра — встреча с Ольгой.";

async function voiceCard() {
  let s;
  try { s = await api("/api/v1/voice"); } catch (e) { return el("div", { class: "card error" }, e.message); }
  const card = el("div", { class: "card" });
  const head = el("div", { class: "card-head" }, el("h3", {}, "Голос ассистента"),
    s.available ? pill(s.voice || "—", "ok") : pill("не настроен"));
  if (!s.available) { card.append(head, el("div", { class: "small muted" }, s.problems.join("; "))); return card; }
  const speed = el("input", { type: "range", min: "0.7", max: "1.4", step: "0.05", value: String(1 / (s.speed || 1)) });
  const speedLbl = el("span", { class: "small muted" });
  const showSpeed = () => { speedLbl.textContent = `темп ×${Number(speed.value).toFixed(2)}`; };
  showSpeed();
  speed.oninput = showSpeed;
  // Piper "speed" is a length scale: 1/tempo. The slider shows tempo, which reads naturally.
  speed.onchange = async () => {
    try { await put("/api/v1/voice", { speed: Number((1 / Number(speed.value)).toFixed(3)) }); toast("Темп сохранён"); }
    catch (e) { toast(e.message, true); }
  };
  const rows = s.voices.map((v) => {
    const pick = el("input", { type: "radio", name: "tts-voice", checked: v === s.voice });
    pick.onchange = async () => {
      try { await put("/api/v1/voice", { voice: v }); head.querySelector(".pill").textContent = v; toast(`Голос: ${v}`); }
      catch (e) { toast(e.message, true); }
    };
    const listen = el("button", { class: "ghost small", title: "Послушать этим голосом" }, "▶ послушать");
    listen.onclick = async () => {
      try { if (!pick.checked) { pick.checked = true; await pick.onchange(); } } catch { /* shown */ }
      speak(VOICE_SAMPLE, listen);
    };
    return el("div", { class: "row" }, el("label", {}, pick, ` ${v}`),
      el("span", { class: "small muted" }, VOICE_ABOUT[v] || ""), el("span", { class: "spacer" }), listen);
  });
  card.append(head,
    el("p", { class: "small muted" }, "Озвучка ответов, голосовых в Telegram и разговора 🎧. Всё работает на этом компьютере. Выбор применяется сразу."),
    ...rows,
    el("div", { class: "row" }, el("span", { class: "small" }, "Медленнее"), speed, el("span", { class: "small" }, "Быстрее"), speedLbl));
  return card;
}

async function setKill(engaged) {
  if (engaged && !confirm("Остановить все выполняющиеся ходы и запретить новые запросы?")) return;
  const r = await post("/api/v1/admin/kill-switch", { engaged });
  toast(engaged ? `Стоп-кран включён${r.cancelled_runs ? `, остановлено ходов: ${r.cancelled_runs}` : ""}` : "Стоп-кран снят");
  await loadMe();
  if (S.view === "system") loadSystem();
}

// ---------------------------------------------------------------- inbox (approvals)
async function loadInbox() {
  const filter = S.inboxFilter || "pending";
  const items = await api(`/api/v1/approvals?limit=100${filter === "all" ? "" : `&status=${filter}`}`);
  const sel = el("select", { class: "input inline", onchange: (e) => { S.inboxFilter = e.target.value; loadInbox(); } },
    [["pending", "ждут решения"], ["all", "все"], ["approved", "разрешённые"], ["rejected", "отклонённые"], ["expired", "просроченные"]]
      .map(([v, l]) => el("option", { value: v, selected: v === filter }, l)));
  const cards = items.map((a) => {
    const pending = a.status === "pending";
    const argsBox = el("textarea", { class: "args", spellcheck: "false", disabled: !pending },
      JSON.stringify(a.decided_args ?? a.args, null, 2));
    const comment = el("input", { placeholder: "комментарий (необязательно, увидит ассистент при отказе)", disabled: !pending });
    const decide = async (approve) => {
      let args;
      if (approve) {
        try { args = JSON.parse(argsBox.value); } catch { return toast("Аргументы — некорректный JSON", true); }
        if (JSON.stringify(args) === JSON.stringify(a.args)) args = undefined;
      }
      try {
        await post(`/api/v1/approvals/${a.id}`, { decision: approve ? "approve" : "reject", args, comment: comment.value || undefined });
        toast(approve ? "Разрешено — ассистент продолжает" : "Отклонено");
        refreshInboxBadge();
      } catch (e) { toast(e.message, true); loadInbox(); }
    };
    const left = Math.max(0, Math.round((new Date(a.expires_at) - Date.now()) / 60000));
    return el("div", { class: "approval" },
      el("div", { class: "row" }, el("strong", {}, a.title || toolName(a.tool_id)), el("span", { class: "mono muted" }, a.tool_id),
        pill(RISK[a.risk] || `L${a.risk}`, a.risk >= 3 ? "err" : "warn"), el("span", { class: "spacer" }),
        pill(TOOL_STATUS[a.status] || a.status, { approved: "ok", rejected: "err", pending: "warn" }[a.status] || ""),
        el("span", { class: "muted small" }, pending ? `осталось ~${left} мин` : fmtDT(a.decided_at))),
      el("div", { class: "small pre-wrap" }, el("strong", {}, "Почему спрашиваем: "), a.reason),
      a.explanation ? el("div", { class: "expl" }, `Ассистент: ${a.explanation}`) : null,
      el("label", { class: "field" }, el("span", { class: "small muted" }, pending ? "Аргументы (можно исправить перед разрешением)" : "Аргументы"), argsBox),
      pending ? el("div", { class: "row" }, comment, el("span", { class: "spacer" }),
        el("button", { class: "ghost", onclick: () => decide(false) }, "Отклонить"),
        el("button", { class: "primary", onclick: () => decide(true) }, "Разрешить")) : (a.comment ? el("div", { class: "muted small" }, `Комментарий: ${a.comment}`) : null),
      el("div", { class: "row small" }, el("button", { class: "ghost small", onclick: () => openRun(a.run_id) }, "ход выполнения"),
        a.chat_id ? el("button", { class: "ghost small", onclick: () => { setView("chat"); openChat(a.chat_id); } }, "открыть чат") : null));
  });
  $("inbox").replaceChildren(
    el("div", { class: "row" }, el("label", {}, "Показать", sel)),
    el("p", { class: "muted small" }, "Здесь появляются действия, которые ассистент не может выполнить без вас: удаление, запись после чтения внешних страниц, действия вне разрешённых папок и сайтов, расширения с побочными эффектами. Пока вы не решили, ход стоит на паузе."),
    ...(cards.length ? cards : [el("div", { class: "card muted" }, filter === "pending" ? "Ничего не ждёт вашего решения." : "Пусто.")]));
}

// ---------------------------------------------------------------- memory
const MEM_KIND = { profile: "профиль", preference: "предпочтение", behavior: "правило для ассистента",
  fact: "факт", project_note: "проект", decision: "решение", commitment: "обязательство", context: "сейчас (временно)", episode: "эпизод" };
const MEM_STATUS = { confirmed: ["подтверждено", "ok"], candidate: ["ждёт подтверждения", "warn"],
  retracted: ["отозвано", "err"], superseded: ["устарело", ""], expired: ["истекло", ""] };
const MEM_EPI = { user_stated: "сказано вами", user_confirmed: "подтверждено вами", inferred: "догадка ассистента",
  observed_tool: "из инструмента", external_source: "внешний источник" };
const MEM_TABS = [["candidate", "Входящие"], ["confirmed", "Подтверждённое"], ["", "Всё"], ["retracted", "Отозванное"], ["superseded", "Устаревшее"]];

async function loadMemory() {
  topActionOnce("Обновить", loadMemory);
  const tab = S.memTab ?? "candidate";
  const q = S.memQuery || "";
  const kind = S.memKind || "";
  const params = new URLSearchParams({ limit: "200" });
  if (q) params.set("q", q);
  if (tab) params.set("status", tab);
  if (kind) params.set("kind", kind);
  const [items, stats] = await Promise.all([api(`/api/v1/memory?${params}`), api("/api/v1/memory/stats")]);
  refreshMemoryBadge();
  const byStatus = stats.by_status || {};
  const search = el("input", { placeholder: "поиск по смыслу: «где я живу», «машина»…", value: q });
  search.addEventListener("keydown", (e) => { if (e.key === "Enter") { S.memQuery = search.value.trim(); loadMemory(); } });
  const kindSel = el("select", { class: "input", onchange: (e) => { S.memKind = e.target.value; loadMemory(); } },
    el("option", { value: "" }, "все типы"), Object.entries(MEM_KIND).map(([k, l]) => el("option", { value: k, selected: k === kind }, l)));
  const tabs = el("div", { class: "mem-tabs" }, MEM_TABS.map(([st, label]) => el("button", {
    class: `small ${st === tab ? "active" : ""}`, onclick: () => { S.memTab = st; loadMemory(); } },
    label + (st && byStatus[st] ? ` (${byStatus[st]})` : ""))));

  const newText = el("input", { placeholder: "Например: Пользователь предпочитает созвоны после 15:00" });
  const newKind = el("select", { class: "input" }, Object.entries(MEM_KIND).filter(([k]) => k !== "episode").map(([k, l]) => el("option", { value: k, selected: k === "fact" }, l)));
  const newSens = el("select", { class: "input" }, [["normal", "обычное"], ["personal", "личное"], ["sensitive", "чувствительное"]].map(([v, l]) => el("option", { value: v }, l)));
  const reportBox = el("div", { class: "small muted" });

  const cards = items.map((m) => memCard(m));
  $("memory").replaceChildren(
    el("div", { class: "card" },
      el("div", { class: "row" }, el("strong", {}, `Записей: ${num(Object.values(byStatus).reduce((a, b) => a + b, 0))}`),
        pill(`подтверждено ${byStatus.confirmed || 0}`, "ok"), pill(`ждёт ${byStatus.candidate || 0}`, byStatus.candidate ? "warn" : ""),
        el("span", { class: "spacer" }),
        stats.enabled ? null : pill("автоматическое запоминание выключено", "err"),
        el("button", { class: "small", onclick: async () => {
          reportBox.textContent = "Разбираю разговоры…";
          try {
            const reps = await post("/api/v1/memory/extract", {});
            const sum = (k) => reps.reduce((a, r) => a + (r[k] || 0), 0);
            const errs = reps.filter((r) => r.error);
            reportBox.textContent = reps.length
              ? `Чатов: ${reps.length}. Новых подтверждённых: ${sum("added_confirmed")}, на проверку: ${sum("added_candidates") + sum("conflicts")}, обновлено: ${sum("updated") + sum("superseded")}, повторов: ${sum("duplicates")}${errs.length ? `. Ошибок: ${errs.length} — ${errs[0].error}` : ""}`
              : "Новых разговоров нет.";
            loadMemoryKeepReport(reportBox.textContent);
          } catch (e) { reportBox.textContent = e.message; }
        } }, "Разобрать разговоры сейчас"),
        S.me.role === "admin" ? el("button", { class: "ghost small", onclick: async () => {
          const r = await post("/api/v1/memory/maintenance"); toast(`Обслуживание: истекло ${r.expired}, векторов добавлено ${r.embedded}`); loadMemory();
        } }, "Обслуживание") : null),
      el("div", { class: "muted small" }, `Важное из разговоров запоминается автоматически, когда чат простаивает ${Math.round(stats.extract_delay_s / 60)} мин. Ваши прямые слова сохраняются сразу как подтверждённые; догадки ассистента и противоречия попадают во «Входящие». Поиск по смыслу: ${stats.embedding_model || "выключен (только по словам)"}.`),
      reportBox),
    el("div", { class: "card" }, el("h3", {}, "Добавить вручную"),
      el("div", { class: "row" }, newText, newKind, newSens, el("button", { class: "primary", onclick: async () => {
        if (newText.value.trim().length < 3) return;
        try { await post("/api/v1/memory", { content: newText.value.trim(), kind: newKind.value, sensitivity: newSens.value }); toast("Добавлено"); S.memTab = "confirmed"; loadMemory(); }
        catch (e) { toast(e.message, true); }
      } }, "Добавить"))),
    el("div", { class: "row" }, tabs, el("span", { class: "spacer" }), kindSel, search,
      el("button", { class: "small", onclick: () => { S.memQuery = search.value.trim(); loadMemory(); } }, "Найти"),
      q ? el("button", { class: "ghost small", onclick: () => { S.memQuery = ""; loadMemory(); } }, "сбросить") : null),
    ...(cards.length ? cards : [el("div", { class: "card muted" }, tab === "candidate" ? "Ничего не ждёт подтверждения." : "Пусто.")]));
  if (S.memReport) { reportBox.textContent = S.memReport; S.memReport = null; }
}

function loadMemoryKeepReport(text) { S.memReport = text; loadMemory(); }

function memCard(m) {
  const [stText, stCls] = MEM_STATUS[m.status] || [m.status, ""];
  const textBox = el("div", { class: "text" }, m.content);
  const details = el("details", {}, el("summary", { class: "small" }, "источник и история"));
  details.addEventListener("toggle", async () => {
    if (!details.open || details.dataset.loaded) return;
    details.dataset.loaded = "1";
    const d = await api(`/api/v1/memory/${m.id}`);
    details.append(
      ...d.sources.map((s) => el("div", { class: "small" }, `• ${s.type === "message" ? "из разговора" : s.type === "manual" ? "добавлено вручную" : "инструмент"} · ${fmtDT(s.at)}`,
        s.quote ? el("span", { class: "muted" }, ` — «${s.quote}»`) : null,
        s.type === "message" && s.ref ? el("button", { class: "ghost small", onclick: () => { setView("chat"); openChat(s.ref); } }, "открыть чат") : null)),
      el("div", { class: "small muted" }, "История:"),
      ...d.history.map((h) => el("div", { class: "small" }, `${fmtDT(h.at)} · ${h.op} · ${h.actor}${h.reason ? ` · ${h.reason}` : ""}`,
        h.before && h.after && h.before.content !== h.after.content ? el("div", { class: "muted" }, `было: ${h.before.content}`) : null)));
  });
  const act = (label, fn, cls = "ghost small") => el("button", { class: cls, onclick: async () => { try { await fn(); } catch (e) { toast(e.message, true); } } }, label);
  const patch = (body) => api(`/api/v1/memory/${m.id}`, { method: "PATCH", body: JSON.stringify(body) });
  const conflict = m.attributes?.conflict_with ? el("div", { class: "conflict" }, "Противоречит записи: ", el("span", { class: "muted" }, "загрузка…")) : null;
  if (conflict) api(`/api/v1/memory/${m.attributes.conflict_with}`).then((d) => {
    conflict.replaceChildren(`Противоречит записи «${d.item.content}» (${(MEM_STATUS[d.item.status] || [d.item.status])[0]}). Подтвердите новую — старая останется; отзовите ненужную.`);
  }).catch(() => conflict.remove());
  const active = m.status === "confirmed" || m.status === "candidate";
  return el("div", { class: `mem ${m.status}` },
    textBox,
    el("div", { class: "meta" }, pill(MEM_KIND[m.kind] || m.kind, "info"), pill(stText, stCls),
      el("span", { class: "muted" }, MEM_EPI[m.epistemic] || m.epistemic),
      m.status === "candidate" ? el("span", { class: "muted" }, `уверенность ${Math.round(m.confidence * 100)}%`) : null,
      m.sensitivity !== "normal" ? pill(m.sensitivity === "sensitive" ? "чувствительное" : "личное", "warn") : null,
      m.expires_at ? el("span", { class: "muted" }, `до ${fmtDT(m.expires_at)}`) : null,
      m.score != null ? el("span", { class: "muted" }, `релевантность ${m.score}`) : null,
      el("span", { class: "spacer" }), el("span", { class: "muted" }, fmtDT(m.updated_at))),
    conflict,
    el("div", { class: "row" },
      m.status === "candidate" ? act("Подтвердить", async () => { await patch({ status: "confirmed" }); toast("Подтверждено"); loadMemory(); }, "primary small") : null,
      active ? act("Изменить", async () => {
        const input = el("input", { value: m.content });
        textBox.replaceChildren(el("div", { class: "row" }, input,
          act("Сохранить", async () => { await patch({ content: input.value.trim() }); toast("Сохранено"); loadMemory(); }, "primary small"),
          act("Отмена", async () => loadMemory())));
        input.focus();
      }) : null,
      m.status === "retracted" ? act("Вернуть", async () => { await patch({ status: "confirmed" }); loadMemory(); }) : null,
      active ? act(m.status === "candidate" ? "Отклонить" : "Забыть", async () => {
        await api(`/api/v1/memory/${m.id}`, { method: "DELETE" }); toast("Отозвано (можно вернуть во вкладке «Отозванное»)"); loadMemory();
      }) : null,
      act("Удалить навсегда", async () => {
        if (!confirm("Удалить запись навсегда? Текст, источники и вектор будут стёрты без возможности восстановления.")) return;
        await api(`/api/v1/memory/${m.id}?hard=true`, { method: "DELETE" }); toast("Удалено навсегда"); loadMemory();
      }),
      el("span", { class: "spacer" }), details));
}

// ---------------------------------------------------------------- MCP extensions
function parseEnv(text) {
  const env = {};
  for (const line of text.split("\n")) {
    const m = line.match(/^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$/);
    if (m) env[m[1]] = m[2];
  }
  return env;
}

async function loadMcp() {
  topActionOnce("Обновить", loadMcp);
  const servers = await api("/api/v1/admin/mcp");
  const statusPill = (s) => pill({ connected: "подключён", connecting: "подключается", error: "ошибка", stopped: "остановлен" }[s.status] || s.status,
    { connected: "ok", error: "err", connecting: "info" }[s.status] || "");
  const cards = servers.map((s) => {
    const overrides = clone(s.tool_overrides || {});
    const toolRows = s.tools.map((t) => {
      const ov = overrides[t.name] || {};
      const riskSel = el("select", { class: "input", onchange: (e) => {
        overrides[t.name] = { ...(overrides[t.name] || {}) };
        if (e.target.value === "") delete overrides[t.name].risk; else overrides[t.name].risk = +e.target.value;
      } }, el("option", { value: "" }, `авто (${t.read_only ? "чтение → L0" : `L${s.default_risk}`})`),
        RISK.map((r, i) => el("option", { value: i, selected: ov.risk === i }, r)));
      return el("tr", {},
        el("td", {}, el("input", { type: "checkbox", checked: ov.enabled !== false, onchange: (e) => {
          overrides[t.name] = { ...(overrides[t.name] || {}), enabled: e.target.checked };
        } })),
        el("td", {}, el("strong", {}, t.name), t.read_only ? " " : null, t.read_only ? pill("только чтение", "ok") : null,
          el("div", { class: "muted small" }, t.description)),
        el("td", {}, t.risk == null ? "—" : pill(RISK[t.risk], t.risk >= 3 ? "err" : t.risk === 2 ? "warn" : "ok")),
        el("td", {}, riskSel));
    });
    const envBox = el("textarea", { rows: 3, placeholder: "KEY=значение — по одной на строку. Пусто — не менять.", spellcheck: "false" });
    const act = (label, fn, cls = "ghost small") => el("button", { class: cls, onclick: async () => { try { await fn(); } catch (e) { toast(e.message, true); } } }, label);
    return el("div", { class: "card" },
      el("div", { class: "card-head" }, el("h3", {}, s.name), el("span", { class: "mono muted" }, `mcp.${s.slug}.*`), statusPill(s),
        act("Переподключить", async () => { await post(`/api/v1/admin/mcp/${s.id}/reconnect`); toast("Переподключено"); loadMcp(); }),
        act(s.enabled ? "Выключить" : "Включить", async () => {
          await api(`/api/v1/admin/mcp/${s.id}`, { method: "PATCH", body: JSON.stringify({ enabled: !s.enabled }) }); loadMcp(); }),
        act("Удалить", async () => {
          if (!confirm(`Удалить расширение «${s.name}» и его права?`)) return;
          await api(`/api/v1/admin/mcp/${s.id}`, { method: "DELETE" }); toast("Удалено"); loadMcp(); })),
      el("div", { class: "kv" },
        el("div", { class: "k" }, "Запуск"), el("div", { class: "mono small" }, s.transport === "stdio" ? [s.command, ...s.args].join(" ") : s.url),
        el("div", { class: "k" }, "Сервер"), el("div", {}, s.server_info || "—"),
        el("div", { class: "k" }, "Переменные"), el("div", {}, s.env_keys.length ? s.env_keys.join(", ") + " (значения скрыты)" : "—"),
        s.error ? el("div", { class: "k" }, "Ошибка") : null, s.error ? el("div", { class: "error small" }, s.error) : null),
      s.tools.length ? el("table", { class: "table" }, el("thead", {}, el("tr", {}, el("th", {}, "Вкл"), el("th", {}, "Инструмент"), el("th", {}, "Риск сейчас"), el("th", {}, "Переопределить риск"))),
        el("tbody", {}, toolRows)) : null,
      el("div", { class: "row" },
        s.tools.length ? act("Сохранить настройки инструментов", async () => {
          await api(`/api/v1/admin/mcp/${s.id}`, { method: "PATCH", body: JSON.stringify({ tool_overrides: overrides }) });
          toast("Сохранено"); loadMcp(); }, "primary small") : null,
        el("span", { class: "spacer" })),
      el("details", {}, el("summary", { class: "small" }, "Заменить переменные окружения (ключи API)"),
        envBox, act("Сохранить переменные", async () => {
          const env = parseEnv(envBox.value);
          if (!Object.keys(env).length && !confirm("Очистить все переменные?")) return;
          await api(`/api/v1/admin/mcp/${s.id}`, { method: "PATCH", body: JSON.stringify({ env }) }); toast("Переменные сохранены, сервер переподключён"); loadMcp();
        }, "small")));
  });

  const f = {
    name: el("input", { placeholder: "Например: GitHub" }), slug: el("input", { placeholder: "github" }),
    transport: el("select", { class: "input" }, el("option", { value: "stdio" }, "stdio — запуск программы"), el("option", { value: "http" }, "http — удалённый сервер")),
    command: el("input", { placeholder: "docker  или  npx  или  python" }),
    args: el("textarea", { rows: 3, placeholder: "аргументы, по одному на строку" , spellcheck: "false" }),
    url: el("input", { placeholder: "https://…/mcp" }),
    env: el("textarea", { rows: 2, placeholder: "GITHUB_TOKEN=…", spellcheck: "false" }),
    risk: el("select", { class: "input" }, RISK.map((r, i) => el("option", { value: i, selected: i === 2 }, r))),
    grant: el("input", { type: "checkbox", checked: true }),
  };
  $("mcp").replaceChildren(
    el("div", { class: "card" }, el("h3", {}, "Подключить расширение"),
      el("p", { class: "muted small" }, "MCP-сервер добавляет ассистенту новые инструменты (GitHub, Notion, браузер и т.д.). Сторонние программы безопаснее запускать в Docker: команда ", el("code", {}, "docker"), ", аргументы ", el("code", {}, "run -i --rm <образ>"), ". Всё, что возвращает расширение, считается недоверенным контентом."),
      el("div", { class: "form" },
        field("Название", f.name), field("Код (латиница)", f.slug, "инструменты будут называться mcp.<код>.*"),
        field("Транспорт", f.transport), field("Риск по умолчанию", f.risk, "для инструментов без пометки «только чтение»"),
        field("Команда (stdio)", f.command), field("Адрес (http)", f.url),
        el("label", { class: "field full" }, el("span", {}, "Аргументы (stdio)"), f.args),
        el("label", { class: "field full" }, el("span", {}, "Переменные окружения (хранятся зашифрованными)"), f.env),
        el("label", { class: "switch field full" }, f.grant, "Дать секретарю доступ: чтение — сразу, остальное — через подтверждение")),
      el("div", { class: "row end" }, el("button", { class: "primary", onclick: async () => {
        const body = { name: f.name.value.trim(), slug: f.slug.value.trim(), transport: f.transport.value,
          command: f.command.value.trim(), args: f.args.value.split("\n").map((x) => x.trim()).filter(Boolean),
          url: f.url.value.trim(), env: parseEnv(f.env.value), default_risk: +f.risk.value, grant_secretary: f.grant.checked };
        try {
          const s = await post("/api/v1/admin/mcp", body);
          toast(s.status === "connected" ? `Подключено: ${s.tools.length} инструментов` : `Добавлено, но не подключилось: ${s.error || s.status}`, s.status !== "connected");
          loadMcp();
        } catch (e) { toast(e.message, true); }
      } }, "Подключить"))),
    ...(cards.length ? cards : [el("div", { class: "card muted" }, "Расширений пока нет.")]));
}

// ---------------------------------------------------------------- audit log
const AUDIT_KINDS = { tool_call: "вызов инструмента", approval: "решение по подтверждению", config: "настройки",
  secret: "ключи", device: "устройства", kill_switch: "стоп-кран", mcp: "расширения", chat_delete: "удаление чата", server_start: "запуск сервера" };

async function loadAudit(append = false) {
  const kind = S.auditKind || "";
  const items = await api(`/api/v1/admin/audit?limit=100${kind ? `&kind=${kind}` : ""}${append && S.auditBefore ? `&before_id=${S.auditBefore}` : ""}`);
  const rows = items.map((i) => el("tr", { class: "audit-row" },
    el("td", { class: "nowrap" }, fmtDT(i.at)), el("td", { class: "mono" }, i.actor),
    el("td", {}, AUDIT_KINDS[i.kind] || i.kind), el("td", { class: "mono" }, i.target ? toolName(i.target) : ""),
    el("td", {}, i.status ? pill(TOOL_STATUS[i.status] || i.status, { done: "ok", approved: "ok", failed: "err", denied: "err", rejected: "err", needs_approval: "warn", awaiting_approval: "warn", engaged: "err" }[i.status] || "") : ""),
    el("td", {}, i.risk == null ? "" : `L${i.risk}`),
    el("td", {}, Object.keys(i.details || {}).length ? el("details", {}, el("summary", { class: "small" }, "подробнее"),
      el("pre", { class: "small" }, JSON.stringify(i.details, null, 2)), el("div", { class: "hash" }, `#${i.id} · ${i.hash.slice(0, 16)}…`)) : el("span", { class: "hash" }, `#${i.id}`))));
  if (items.length) S.auditBefore = items[items.length - 1].id;
  if (!append) {
    const sel = el("select", { class: "input inline", onchange: (e) => { S.auditKind = e.target.value; S.auditBefore = null; loadAudit(); } },
      el("option", { value: "" }, "все"), Object.entries(AUDIT_KINDS).map(([v, l]) => el("option", { value: v, selected: v === kind }, l)));
    const verifyOut = el("span", { class: "small" });
    S.auditBody = el("tbody");
    S.auditMore = el("button", { class: "ghost", onclick: () => loadAudit(true) }, "Показать ещё");
    $("audit").replaceChildren(
      el("div", { class: "row" }, el("label", {}, "Тип", sel), el("span", { class: "spacer" }), verifyOut,
        el("button", { onclick: async () => {
          verifyOut.textContent = "Проверяю…";
          const v = await api("/api/v1/admin/audit/verify");
          verifyOut.replaceChildren(v.ok ? pill(`цепочка цела · проверено записей: ${v.checked}`, "ok")
            : pill(`НАРУШЕНА на записи #${v.broken_at} (проверено ${v.checked})`, "err"));
        } }, "Проверить целостность")),
      el("p", { class: "muted small" }, "Журнал только дополняется. Каждая запись содержит хэш предыдущей: если кто-то изменит или удалит запись в базе, проверка целостности это покажет."),
      el("div", { class: "card" }, el("table", { class: "table" }, el("thead", {}, el("tr", {},
        ["Время", "Кто", "Что", "Объект", "Итог", "Риск", ""].map((h) => el("th", {}, h)))), S.auditBody)),
      el("div", { class: "row" }, S.auditMore));
  }
  S.auditBody.append(...rows);
  if (!append && !rows.length) S.auditBody.append(el("tr", {}, el("td", { colspan: 7, class: "muted" }, "Записей нет.")));
  S.auditMore.hidden = items.length < 100;
}

// ---------------------------------------------------------------- WebSocket
function connectWs() {
  if (!S.token) return;
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/session`);
  S.ws = ws;
  ws.onopen = () => ws.send(JSON.stringify({ type: "auth", token: S.token }));
  ws.onmessage = (m) => {
    let ev;
    try { ev = JSON.parse(m.data); } catch { return; }
    if (ev.type === "ready") {
      S.retry = 0;
      $("conn").classList.add("on");
      const after = S.wsSeq || ev.last_seq;
      S.wsSeq = after;
      ws.send(JSON.stringify({ type: "subscribe", after_seq: after }));
    } else if (ev.seq) handleEvent(ev);
  };
  ws.onclose = (e) => {
    $("conn").classList.remove("on");
    if (e.code === 4401) { logout("Токен недействителен."); return; }
    if (!S.token) return;
    setTimeout(connectWs, Math.min(15000, 500 * 2 ** S.retry++));
  };
}

// ---------------------------------------------------------------- tasks (client)
const TASK_STATUS = { planned: ["запланирована", ""], in_progress: ["в работе", "info"], waiting: ["ждёт", "warn"],
  done: ["сделана", "ok"], cancelled: ["отменена", ""] };
const TASK_ORIGIN = { user: "вручную", chat: "из чата", intent: "из предложения", automation: "автоматизация" };
const PRIORITY = { 1: ["высокий", "err"], 2: ["обычный", ""], 3: ["низкий", ""] };
const toLocalInput = (iso) => {
  if (!iso) return "";
  const d = new Date(iso);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};
const fromLocalInput = (v) => (v ? new Date(v).toISOString() : null);

async function refreshTasksBadge() {
  try {
    const c = await api("/api/v1/tasks/summary");
    const n = (c.overdue || 0) + (c.suggested || 0);
    $("tasks-badge").hidden = !n;
    $("tasks-badge").textContent = String(n);
  } catch { /* best-effort */ }
}

function taskForm(t, onSaved) {
  const f = {
    title: el("input", { value: t?.title || "", placeholder: "Что сделать", maxlength: 300 }),
    due: el("input", { type: "datetime-local", value: toLocalInput(t?.due_at) }),
    remind: el("input", { type: "datetime-local", value: toLocalInput(t?.remind_at) }),
    project: el("input", { value: t?.project || "", placeholder: "без проекта", list: "project-list" }),
    priority: el("select", { class: "input" }, [1, 2, 3].map((p) => el("option", { value: p, selected: (t?.priority || 2) === p }, PRIORITY[p][0]))),
    notes: el("textarea", { rows: 3, placeholder: "Заметки" }, t?.notes || ""),
  };
  const save = async () => {
    const title = f.title.value.trim();
    if (!title) return toast("Укажите, что сделать", true);
    const body = { title, notes: f.notes.value, project: f.project.value.trim() || undefined, priority: Number(f.priority.value) };
    const due = fromLocalInput(f.due.value), remind = fromLocalInput(f.remind.value);
    try {
      if (t) {
        Object.assign(body, { due_at: due, remind_at: remind, clear_due: !due, clear_remind: !remind });
        await api(`/api/v1/tasks/${t.id}`, { method: "PATCH", body: JSON.stringify(body) });
        toast("Задача сохранена");
      } else {
        Object.assign(body, { due_at: due, remind_at: remind });
        await post("/api/v1/tasks", body);
        toast(remind ? "Задача создана, напоминание запланировано" : "Задача создана");
      }
      onSaved();
    } catch (e) { toast(e.message, true); }
  };
  f.title.addEventListener("keydown", (e) => { if (e.key === "Enter") save(); });
  const full = (n) => { n.classList.add("full"); return n; };
  return el("div", { class: "form" },
    full(field("Задача", f.title)),
    field("Срок", f.due), field("Напомнить", f.remind, "придёт уведомление в панель и Telegram"),
    field("Проект", f.project), field("Приоритет", f.priority),
    t ? full(field("Заметки", f.notes)) : null,
    el("div", { class: "row full" }, el("span", { class: "spacer" }), el("button", { class: "primary", onclick: save }, t ? "Сохранить" : "Добавить")));
}

function editTask(t) {
  $("drawer-body").replaceChildren(el("h3", {}, "Задача"),
    taskForm(t, () => { $("drawer").hidden = true; loadTasks(); }),
    el("div", { class: "kv" },
      el("div", { class: "k" }, "Создана"), el("div", {}, `${fmtDT(t.created_at)} · ${TASK_ORIGIN[t.origin] || t.origin}`),
      t.reminded_at ? [el("div", { class: "k" }, "Напоминание отправлено"), el("div", {}, fmtDT(t.reminded_at))] : [],
      t.source_chat_id ? [el("div", { class: "k" }, "Источник"), el("div", {}, el("button", { class: "ghost small", onclick: () => { $("drawer").hidden = true; setView("chat"); openChat(t.source_chat_id); } }, "открыть чат"))] : []));
  $("drawer").hidden = false;
}

async function setTaskStatus(t, status) {
  try {
    await api(`/api/v1/tasks/${t.id}`, { method: "PATCH", body: JSON.stringify({ status }) });
    toast(status === "done" ? "Готово ✓" : "Статус изменён");
    loadTasks();
  } catch (e) { toast(e.message, true); }
}

async function decideIntent(i, action, extra = {}) {
  try {
    await post(`/api/v1/intents/${i.id}`, { action, ...extra });
    toast({ accept: "Добавлено в задачи", dismiss: "Скрыто", snooze: "Отложено на неделю" }[action]);
    loadTasks();
  } catch (e) { toast(e.message, true); }
}

async function loadTasks() {
  const filter = S.taskFilter || "open";
  const [items, summary, intents] = await Promise.all([
    api(`/api/v1/tasks?status=${filter}${S.taskProject ? `&project_id=${S.taskProject}` : ""}`),
    api("/api/v1/tasks/summary"), api("/api/v1/intents")]);
  refreshTasksBadge();
  const now = Date.now();
  const sel = el("select", { class: "input inline", onchange: (e) => { S.taskFilter = e.target.value; loadTasks(); } },
    [["open", "открытые"], ["done", "сделанные"], ["cancelled", "отменённые"], ["all", "все"]]
      .map(([v, l]) => el("option", { value: v, selected: v === filter }, l)));
  const proj = el("select", { class: "input inline", onchange: (e) => { S.taskProject = e.target.value; loadTasks(); } },
    el("option", { value: "" }, "все проекты"),
    summary.projects.map((p) => el("option", { value: p.id, selected: p.id === S.taskProject }, `${p.name} (${p.open_tasks})`)));

  const intentCards = intents.map((i) => {
    const title = el("input", { value: i.title, maxlength: 300 });
    const due = el("input", { type: "datetime-local", value: toLocalInput(i.due_at) });
    return el("div", { class: "approval" },
      el("div", { class: "row" }, el("strong", {}, "Похоже на задачу"), i.due_hint ? pill(i.due_hint, "info") : null,
        i.project ? pill(i.project) : null, el("span", { class: "spacer" }),
        el("span", { class: "muted small" }, `уверенность ${Math.round((i.confidence || 0) * 100)}% · ${fmtDT(i.created_at)}`)),
      i.quote ? el("div", { class: "expl" }, `«${i.quote}»`) : null,
      el("div", { class: "form" }, field("Название", title), field("Срок", due)),
      el("div", { class: "row" },
        i.source_chat_id ? el("button", { class: "ghost small", onclick: () => { setView("chat"); openChat(i.source_chat_id); } }, "из чата") : null,
        el("span", { class: "spacer" }),
        el("button", { class: "ghost", onclick: () => decideIntent(i, "dismiss") }, "Не нужно"),
        el("button", { class: "ghost", onclick: () => decideIntent(i, "snooze", { snooze_days: 7 }) }, "Позже"),
        el("button", { class: "primary", onclick: () => decideIntent(i, "accept", { title: title.value.trim() || undefined, due_at: fromLocalInput(due.value) }) }, "В задачи")));
  });

  const rows = items.map((t) => {
    const open = ["planned", "in_progress", "waiting"].includes(t.status);
    const overdue = open && t.due_at && new Date(t.due_at).getTime() < now;
    const [stText, stKind] = TASK_STATUS[t.status] || [t.status, ""];
    return el("div", { class: `task ${open ? "" : "closed"}` },
      el("input", { type: "checkbox", checked: t.status === "done", title: open ? "Отметить сделанной" : "Вернуть в работу",
        onchange: (e) => setTaskStatus(t, e.target.checked ? "done" : "planned") }),
      el("div", { class: "task-main" },
        el("div", { class: "task-title", onclick: () => editTask(t) }, t.title),
        el("div", { class: "row small muted" },
          t.project ? pill(t.project) : null,
          t.priority !== 2 ? pill(PRIORITY[t.priority][0], PRIORITY[t.priority][1]) : null,
          t.status !== "planned" ? pill(stText, stKind) : null,
          t.due_at ? el("span", { class: overdue ? "error" : "" }, `${overdue ? "просрочено · " : "срок "}${fmtDT(t.due_at)}`) : null,
          t.remind_at && open && !t.reminded_at ? el("span", {}, `🔔 ${fmtDT(t.remind_at)}`) : null,
          t.origin !== "user" ? el("span", {}, TASK_ORIGIN[t.origin] || t.origin) : null,
          t.notes ? el("span", { title: t.notes }, "📝") : null)),
      open ? el("div", { class: "task-actions" },
        t.status !== "in_progress" ? el("button", { class: "ghost small", onclick: () => setTaskStatus(t, "in_progress") }, "в работу") : null,
        el("button", { class: "ghost small", onclick: () => editTask(t) }, "изменить"),
        el("button", { class: "ghost small", onclick: () => setTaskStatus(t, "cancelled") }, "отменить")) : null);
  });

  const stat = (label, v, kind = "") => el("div", { class: `kpi ${kind}` }, el("div", { class: "l" }, label), el("div", { class: "v" }, String(v ?? 0)));
  $("tasks").replaceChildren(
    el("datalist", { id: "project-list" }, summary.projects.map((p) => el("option", { value: p.name }))),
    el("div", { class: "kpis" }, stat("открыто", summary.open), stat("на сегодня", summary.today),
      stat("просрочено", summary.overdue, summary.overdue ? "err" : ""), stat("предложено", summary.suggested, summary.suggested ? "warn" : "")),
    el("div", { class: "card" }, el("h3", {}, "Новая задача"), taskForm(null, loadTasks),
      el("p", { class: "muted small" }, "Можно и словами в чате: «напомни завтра в 10 позвонить в банк» — ассистент сам создаст задачу.")),
    intentCards.length ? el("div", { class: "card" }, el("h3", {}, `Предложено из разговоров · ${intentCards.length}`),
      el("p", { class: "muted small" }, "Ассистент заметил в чатах намерения, но не уверен, что это задачи. Решите сами — без вашего «да» они в список не попадут."),
      ...intentCards) : "",
    el("div", { class: "card" },
      el("div", { class: "row" }, el("h3", {}, "Задачи"), el("span", { class: "spacer" }), proj, sel),
      rows.length ? el("div", { class: "task-list" }, rows) : el("div", { class: "muted" }, filter === "open" ? "Открытых задач нет." : "Пусто.")));
}

// ---------------------------------------------------------------- research (client)
const RESEARCH_STATUS = { queued: ["в очереди", "info"], running: ["идёт", "info"], done: ["готово", "ok"],
  failed: ["ошибка", "err"], cancelled: ["остановлено", ""] };
const DEPTH_RU = { quick: "быстро", standard: "стандартно", deep: "глубоко" };
const DEPTH_HINT = { quick: "~6 страниц, 2–3 мин", standard: "~12 страниц, 4–7 мин", deep: "~24 страницы, до 15 мин" };
const SOURCE_STATUS = { read: ["прочитан", "ok"], failed: ["не загрузился", "err"], found: ["не читали", ""], skipped: ["пропущен", ""] };

async function refreshResearchBadge() {
  try {
    const r = await api("/api/v1/research?limit=1");
    $("research-badge").hidden = !r.running;
    $("research-badge").textContent = String(r.running);
  } catch { /* best-effort */ }
}

function researchPoll() {
  clearTimeout(S.researchTimer);
  S.researchTimer = setTimeout(() => { if (S.view === "research") loadResearch(); }, 2500);
}

async function loadResearch() {
  return S.researchId ? openResearch(S.researchId) : researchList();
}

async function researchList() {
  history.replaceState(null, "", "#research");
  $("title").textContent = "Исследования";
  $("topbar-actions").replaceChildren();
  const r = await api("/api/v1/research?limit=100");
  $("research-badge").hidden = !r.running;
  $("research-badge").textContent = String(r.running);

  const q = el("textarea", { rows: 3, maxlength: 2000, placeholder: "Например: какие есть бесплатные модели для распознавания русской речи и чем они отличаются?" });
  const depth = el("select", {}, Object.entries(DEPTH_RU).map(([v, l]) =>
    el("option", { value: v, selected: v === "standard" }, `${l} — ${DEPTH_HINT[v]}`)));
  const start = el("button", { class: "primary", onclick: async () => {
    const question = q.value.trim();
    if (question.length < 3) { toast("Напишите вопрос", true); return; }
    start.disabled = true;
    try {
      const rep = await post("/api/v1/research", { question, depth: depth.value });
      S.researchId = rep.id;
      loadResearch();
    } catch (e) { toast(e.message, true); start.disabled = false; }
  } }, "Начать исследование");

  const rows = r.items.map((x) => {
    const [st, kind] = RESEARCH_STATUS[x.status] || [x.status, ""];
    const s = x.stats || {};
    return el("div", { class: "research-row", onclick: () => { S.researchId = x.id; loadResearch(); } },
      el("div", { class: "research-q" }, x.question),
      el("div", { class: "row small muted" }, pill(st, kind), pill(DEPTH_RU[x.depth] || x.depth),
        x.origin === "chat" ? el("span", {}, "из чата") : null,
        ["queued", "running"].includes(x.status) && x.progress?.message ? el("span", {}, x.progress.message) : null,
        x.status === "done" ? el("span", {}, `источников ${s.sources_read ?? 0} · фактов проверено ${s.verified ?? 0} из ${s.claims ?? 0}`) : null,
        x.status === "failed" && x.error ? el("span", { class: "error" }, x.error.slice(0, 120)) : null,
        el("span", { class: "spacer" }), el("span", {}, fmtDT(x.created_at))));
  });
  $("research").replaceChildren(
    el("div", { class: "card" }, el("h3", {}, "Новое исследование"),
      el("div", { class: "form" }, el("div", { class: "full" }, field("Вопрос", q)), field("Глубина", depth),
        el("div", { class: "row full" }, el("span", { class: "spacer" }), start)),
      el("p", { class: "muted small" }, "Ассистент составит план, найдёт и прочитает источники, выпишет факты с дословными цитатами, проверит цитаты по тексту страниц и напишет отчёт со ссылками [n]. Можно и словами в чате: «исследуй…». Результат придёт уведомлением.")),
    el("div", { class: "card" }, el("h3", {}, "Все исследования"),
      rows.length ? el("div", { class: "research-list" }, rows) : el("div", { class: "muted" }, "Исследований пока нет.")));
  if (r.running) researchPoll();
}

function citeLinks(html) {
  return html.replace(/\[(\d{1,3})\]/g, '<a href="#" class="cite" data-n="$1">[$1]</a>');
}

async function openResearch(id) {
  let r;
  try { r = await api(`/api/v1/research/${id}`); } catch (e) {
    if (e.status === 404) { S.researchId = null; toast("Исследование не найдено", true); return researchList(); }
    throw e;
  }
  if (S.view !== "research" || S.researchId !== id) return;
  history.replaceState(null, "", `#research/${id}`);
  $("title").textContent = "Исследование";
  $("topbar-actions").replaceChildren();
  topAction("← Все исследования", () => { S.researchId = null; loadResearch(); });
  const running = ["queued", "running"].includes(r.status);
  if (r.status === "done") {
    topAction("Word (.docx)", () => downloadResearch(r, "docx"));
    topAction("PDF / печать", () => printResearch(r));
    topAction(".md", () => downloadResearch(r, "md"));
  }
  if (running) topAction("Остановить", async () => { await post(`/api/v1/research/${id}/cancel`); loadResearch(); });
  topAction("Удалить", async () => {
    if (!confirm("Удалить исследование вместе с источниками?")) return;
    await api(`/api/v1/research/${id}`, { method: "DELETE" });
    S.researchId = null; loadResearch();
  });

  const [st, kind] = RESEARCH_STATUS[r.status] || [r.status, ""];
  const s = r.stats || {};
  const stat = (label, v, k = "") => el("div", { class: `kpi ${k}` }, el("div", { class: "l" }, label), el("div", { class: "v" }, String(v ?? "—")));
  const header = el("div", { class: "card" },
    el("h3", {}, r.question),
    el("div", { class: "row small muted" }, pill(st, kind), pill(DEPTH_RU[r.depth] || r.depth),
      r.chat_id ? el("button", { class: "ghost small", onclick: () => { setView("chat"); openChat(r.chat_id); } }, "открыть чат") : null,
      el("span", { class: "spacer" }), el("span", {}, `начато ${fmtDT(r.created_at)}`),
      r.finished_at ? el("span", {}, ` · закончено ${fmtDT(r.finished_at)}`) : null),
    running ? el("div", { class: "research-progress" }, el("span", { class: "spinner" }),
      r.progress?.message || "Ждёт очереди…",
      r.progress?.total ? ` (${r.progress.done || 0} из ${r.progress.total})` : "") : null,
    r.error && r.status !== "cancelled" ? el("div", { class: "error" }, r.error) : null,
    r.status === "done" ? el("div", { class: "kpis" }, stat("найдено ссылок", s.sources_found),
      stat("прочитано", s.sources_read), stat("фактов проверено", `${s.verified ?? 0} / ${s.claims ?? 0}`),
      stat("цитаты подтверждены", s.claims ? `${Math.round((s.verified_ratio || 0) * 100)}%` : "—", (s.verified_ratio ?? 1) < 0.7 ? "warn" : ""),
      stat("время", s.seconds != null ? fmtMs(s.seconds * 1000) : "—")) : null);

  const plan = r.plan?.subquestions || [];
  const planCard = plan.length ? el("details", { class: "card" }, el("summary", {}, `План: подвопросов ${plan.length}`),
    el("ol", {}, plan.map((p) => el("li", {}, p.question, el("div", { class: "muted small" }, (p.queries || []).join(" · ")))))) : null;

  let reportCard = null;
  if (r.report) {
    const body = el("div", { class: "research-report msg-body md" });
    body.innerHTML = citeLinks(renderMarkdown(r.report));
    body.addEventListener("click", (e) => {
      const a = e.target.closest("a.cite");
      if (!a) return;
      e.preventDefault();
      const row = document.getElementById(`src-${a.dataset.n}`);
      if (row) {
        row.scrollIntoView({ behavior: "smooth", block: "center" });
        row.classList.add("flash");
        setTimeout(() => row.classList.remove("flash"), 1500);
      }
    });
    reportCard = el("div", { class: "card" }, el("h3", {}, "Отчёт"), body);
  }

  const claimsBy = {};
  for (const c of r.claims || []) (claimsBy[c.source_n] ||= []).push(c);
  const srcRows = (r.sources || []).filter((x) => x.status !== "found").map((x) => {
    const [sst, sk] = SOURCE_STATUS[x.status] || [x.status, ""];
    const cl = claimsBy[x.n] || [];
    return el("div", { class: "research-src", id: `src-${x.n}` },
      el("div", { class: "row" }, el("strong", {}, `[${x.n}]`),
        el("a", { href: x.url, target: "_blank", rel: "noopener noreferrer" }, x.title || x.url),
        el("span", { class: "spacer" }), pill(sst, sk),
        cl.length ? pill(`фактов ${x.verified}/${x.claims}`, x.verified ? "ok" : "warn") : null),
      el("div", { class: "muted small src-url" }, x.url),
      x.error ? el("div", { class: "muted small" }, x.error) : null,
      cl.length ? el("details", {}, el("summary", { class: "small" }, "факты и цитаты"),
        el("ul", { class: "claims" }, cl.map((c) => el("li", { class: c.verified ? "ok" : "bad" },
          el("span", { title: c.verified ? "цитата найдена в тексте страницы" : `цитата не найдена (совпадение ${Math.round(c.score * 100)}%)` }, c.verified ? "✓ " : "✗ "),
          c.claim, c.quote ? el("div", { class: "quote" }, `«${c.quote}»`) : null)))) : null);
  });
  const notRead = (r.sources || []).filter((x) => x.status === "found").length;
  const srcCard = srcRows.length || notRead ? el("div", { class: "card" }, el("h3", {}, "Источники"),
    srcRows, notRead ? el("p", { class: "muted small" }, `Ещё найденных ссылок, которые не понадобились: ${notRead}.`) : null) : null;

  $("research").replaceChildren(...[header, planCard, reportCard, srcCard].filter(Boolean));
  if (running) researchPoll();
  refreshResearchBadge();
}

async function downloadUrl(path, filename) {
  try {
    const resp = await fetch(path, { headers: { Authorization: `Bearer ${S.token}` } });
    if (!resp.ok) {
      let d = await resp.text();
      try { d = JSON.parse(d).detail ?? d; } catch { /* plain text */ }
      throw new Error(d);
    }
    const url = URL.createObjectURL(await resp.blob());
    const a = el("a", { href: url, download: filename.replace(/[\\/:*?"<>|]+/g, "_") });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
  } catch (e) { toast(`Не скачано: ${e.message}`, true); }
}

function downloadResearch(r, fmt = "md") {
  return downloadUrl(`/api/v1/research/${r.id}/download?format=${fmt}`, `${r.question.slice(0, 60)}.${fmt}`);
}

function downloadWorkspaceFile(path) {
  return downloadUrl(`/api/v1/files/download?path=${encodeURIComponent(path)}`, path.split("/").pop());
}

// Browser print → "Save as PDF": only the report, on white paper, no extra libraries.
function printResearch(r) {
  const body = el("div", { class: "md" });
  body.innerHTML = renderMarkdown(r.report);
  const area = el("div", { class: "print-area" }, el("h1", {}, r.question),
    el("div", { class: "print-meta" }, `CoreAssistant · ${fmtDT(r.finished_at || r.created_at)}`), body);
  document.body.append(area);
  document.body.classList.add("printing");
  const done = () => { area.remove(); document.body.classList.remove("printing"); window.removeEventListener("afterprint", done); };
  window.addEventListener("afterprint", done);
  window.print();
}

// Workspace images (charts) need the auth header: fetch once, show as blob: URLs.
const FILE_IMAGES = new Map();
function filePath(raw) {
  try { return decodeURIComponent(raw); } catch { return raw; }
}
async function hydrateFileImage(img) {
  if (img.dataset.loading) return;
  img.dataset.loading = "1";
  const path = filePath(img.dataset.file);
  try {
    let url = FILE_IMAGES.get(path);
    if (!url) {
      const resp = await fetch(`/api/v1/files/download?path=${encodeURIComponent(path)}`, { headers: { Authorization: `Bearer ${S.token}` } });
      if (!resp.ok) throw new Error(String(resp.status));
      const blob = await resp.blob();
      if (!/^image\/(png|jpeg)$/.test(blob.type)) throw new Error(blob.type);
      url = URL.createObjectURL(blob);
      FILE_IMAGES.set(path, url);
    }
    img.src = url;
  } catch { img.replaceWith(el("span", { class: "muted small" }, `🖼 ${path} — не удалось показать`)); }
}
new MutationObserver((muts) => {
  for (const m of muts) for (const n of m.addedNodes) {
    if (n.nodeType !== 1) continue;
    if (n.matches?.("img.file-img")) hydrateFileImage(n);
    n.querySelectorAll?.("img.file-img").forEach(hydrateFileImage);
  }
}).observe(document.body, { childList: true, subtree: true });

document.addEventListener("click", (e) => {
  const img = e.target.closest?.("img.file-img");
  if (img) { e.preventDefault(); downloadWorkspaceFile(filePath(img.dataset.file)); return; }
  const a = e.target.closest?.("a.file-link");
  if (!a) return;
  e.preventDefault();
  let path = a.dataset.file;
  try { path = decodeURIComponent(path); } catch { /* already plain */ }
  downloadWorkspaceFile(path);
});

// ---------------------------------------------------------------- voice (chat composer)
// Push-to-talk: record in the browser, recognise on the server (local model), send as text.
// Replies to voice messages are read aloud (toggle 🔊/🔇, remembered in this browser).
const VOICE = { rec: null, chunks: [], stream: null, cancelled: false, runs: new Set(),
  audio: null, audioUrl: null, playingBtn: null, autospeak: true };
try { VOICE.autospeak = localStorage.getItem("ca.autospeak") !== "0"; } catch { /* storage off */ }

async function voiceFetch(path, opts) {
  const resp = await fetch(path, { ...opts, headers: { Authorization: `Bearer ${S.token}`, ...(opts.headers || {}) } });
  if (!resp.ok) {
    let d = await resp.text();
    try { d = JSON.parse(d).detail ?? d; } catch { /* plain text */ }
    throw new Error(d || `HTTP ${resp.status}`);
  }
  return resp;
}

function setMic(state) {
  const b = $("mic");
  b.classList.toggle("recording", state === "rec");
  b.classList.toggle("busy", state === "busy");
  b.textContent = state === "rec" ? "⏺" : state === "busy" ? "…" : "🎤";
  b.disabled = state === "busy";
}

async function toggleMic() {
  if (VOICE.rec) { VOICE.rec.stop(); return; }
  if (DLG.on) { toast("Сейчас идёт разговор голосом (🎧) — просто говорите"); return; }
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    toast("Микрофон доступен только по https или на 127.0.0.1", true);
    return;
  }
  if (!S.chatId) { toast("Сначала выберите или создайте чат", true); return; }
  try {
    VOICE.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  } catch (e) { toast(`Нет доступа к микрофону: ${e.message}`, true); return; }
  stopSpeaking();
  VOICE.chunks = [];
  VOICE.cancelled = false;
  const rec = new MediaRecorder(VOICE.stream);
  VOICE.rec = rec;
  rec.ondataavailable = (e) => { if (e.data.size) VOICE.chunks.push(e.data); };
  rec.onstop = async () => {
    VOICE.stream.getTracks().forEach((t) => t.stop());
    VOICE.rec = null;
    if (VOICE.cancelled || !VOICE.chunks.length) { setMic("idle"); return; }
    setMic("busy");
    try {
      const blob = new Blob(VOICE.chunks, { type: rec.mimeType || "audio/webm" });
      const r = await (await voiceFetch("/api/v1/voice/transcribe", { method: "POST", body: blob,
        headers: { "Content-Type": "application/octet-stream" } })).json();
      if (!r.text) { toast("Ничего не расслышал — попробуйте ещё раз"); return; }
      const input = $("input");
      input.value = input.value.trim() ? `${input.value.trimEnd()} ${r.text}` : r.text;
      autoGrow();
      if (S.activeByChat.has(S.chatId)) { toast("Ассистент ещё отвечает — текст оставлен в поле ввода"); return; }
      await send(null, { voice: true });
    } catch (e) { toast(`Не распознано: ${e.message}`, true); } finally { setMic("idle"); }
  };
  rec.start();
  setMic("rec");
}

function cancelMic() {
  if (!VOICE.rec) return false;
  VOICE.cancelled = true;
  VOICE.rec.stop();
  return true;
}

function stopSpeaking() {
  if (VOICE.audio) { VOICE.audio.pause(); VOICE.audio = null; }
  if (VOICE.audioUrl) { URL.revokeObjectURL(VOICE.audioUrl); VOICE.audioUrl = null; }
  if (VOICE.playingBtn) { VOICE.playingBtn.textContent = "🔊"; VOICE.playingBtn = null; }
}

async function speak(text, btn = null) {
  stopSpeaking();
  if (btn) { btn.textContent = "…"; VOICE.playingBtn = btn; }
  try {
    const blob = await (await voiceFetch("/api/v1/voice/speak", { method: "POST",
      body: JSON.stringify({ text }), headers: { "Content-Type": "application/json" } })).blob();
    if (btn && VOICE.playingBtn !== btn) return; // stopped or replaced meanwhile
    VOICE.audioUrl = URL.createObjectURL(blob);
    VOICE.audio = new Audio(VOICE.audioUrl);
    VOICE.audio.onended = stopSpeaking;
    if (btn) btn.textContent = "⏹";
    await VOICE.audio.play();
  } catch (e) { stopSpeaking(); toast(`Озвучка: ${e.message}`, true); }
}

function speakButton(getText) {
  const b = el("button", { class: "ghost speak", title: "Прочитать вслух" }, "🔊");
  b.onclick = () => (VOICE.playingBtn === b ? stopSpeaking() : speak(getText(), b));
  return b;
}

function renderAutospeak() {
  const b = $("autospeak");
  b.textContent = VOICE.autospeak ? "🔊" : "🔇";
  b.title = VOICE.autospeak ? "Ответы на голосовые сообщения читаются вслух (нажмите, чтобы выключить)"
    : "Ответы на голосовые сообщения не озвучиваются (нажмите, чтобы включить)";
}

// ---------------------------------------------------------------- voice dialogue (🎧)
// Hands-free conversation: the microphone stays open, a simple energy VAD cuts phrases,
// the server recognises them (local GigaAM) and the reply is spoken sentence by sentence
// while the model is still writing it. Speaking over the assistant interrupts it.
// No streaming ASR is needed: a phrase is recognised in a fraction of a second.
const DLG = {
  on: false, stream: null, ctx: null, src: null, proc: null, rate: 48000, state: "idle",
  noise: 0.004, echo: 0.0, loud: 0, preroll: [], frames: [], inSpeech: false, silence: 0,
  queue: [], playing: null, audio: null, synth: Promise.resolve(), epoch: 0,
  runs: new Map(), spoken: "", stopping: false,
  wake: (() => { try { return localStorage.getItem("ca.wake") === "1"; } catch { return false; } })(),
  awakeUntil: 0, followUp: false,
};
// Wake word: in this mode phrases are recognised locally as usual, but only those starting
// with the name go to the assistant; after an answer it keeps listening a few seconds.
const DLG_WAKE = /^[\s,.!?-]*(?:(?:эй|слушай|окей|ок|о)[\s,]+)?(?:а+с+и+с+т+е+н+т\S*|ассистен\S*|помощни\S*)[\s,.!?-]*/i;
const DLG_FOLLOW_MS = 8000;

function dlgAwake() { return !DLG.wake || Date.now() < DLG.awakeUntil; }

function dlgListenLabel() { return dlgAwake() ? "🟢 Слушаю" : "💤 Скажите «Ассистент…»"; }
const DLG_FRAME = 2048;           // samples per frame (~43 ms at 48 kHz)
const DLG_PREROLL = 12;           // frames kept before speech start (~0.5 s)
const DLG_END_SILENCE_S = 0.8;    // a pause this long ends the phrase
const DLG_MAX_S = 30;
const DLG_QUIT = /^(хватит|стоп|выход|закончим|заканчиваем|пока|отбой)[\s.!,]*$/i;

function dlgSetState(state, note) {
  if (state === "listen" && DLG.followUp) { DLG.followUp = false; DLG.awakeUntil = Date.now() + DLG_FOLLOW_MS; }
  DLG.state = state;
  const label = { listen: dlgListenLabel(), hear: "🔴 Говорите…", think: "⏳ Думаю…",
    speak: "🔊 Отвечаю — можно перебить", load: "⏳ Загружаю голос…" }[state] || "";
  const box = $("dialog-state");
  box.hidden = !DLG.on;
  box.textContent = note || label;
  box.className = `dialog-state ${state}`;
  $("dialog").classList.toggle("on", DLG.on);
}

async function toggleDialog() {
  if (DLG.on) return stopDialog();
  if (!navigator.mediaDevices?.getUserMedia) { toast("Микрофон доступен только по https или на 127.0.0.1", true); return; }
  if (!S.chatId) { toast("Сначала выберите или создайте чат", true); return; }
  cancelMic();
  stopSpeaking();
  // The audio context must be created and resumed inside the click itself: created after an
  // await, the browser may keep it suspended and the microphone silently delivers nothing.
  const ctx = new (window.AudioContext || window.webkitAudioContext)();
  ctx.resume().catch(() => {});
  try {
    DLG.stream = await navigator.mediaDevices.getUserMedia({ audio: {
      echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
  } catch (e) { ctx.close().catch(() => {}); toast(`Нет доступа к микрофону: ${e.message}`, true); return; }
  DLG.on = true;
  Object.assign(DLG, { noise: 0.004, echo: 0, loud: 0, preroll: [], frames: [], inSpeech: false,
    silence: 0, spoken: "", queue: [], playing: null, stopping: false, level: 0, ready: false,
    frameCount: 0, awakeUntil: 0, followUp: false });
  DLG.runs.clear();
  DLG.ctx = ctx;
  DLG.rate = ctx.sampleRate;
  DLG.src = ctx.createMediaStreamSource(DLG.stream);
  DLG.proc = ctx.createScriptProcessor(DLG_FRAME, 1, 1);
  DLG.proc.onaudioprocess = (e) => dlgFrame(new Float32Array(e.inputBuffer.getChannelData(0)));
  DLG.src.connect(DLG.proc);
  DLG.proc.connect(ctx.destination); // silent output; needed for processing to run
  dlgSetState("load");
  try { await voiceFetch("/api/v1/voice/warmup", { method: "POST" }); }
  catch (e) { toast(`Голос: ${e.message}`, true); return stopDialog(); }
  if (!DLG.on) return;
  if (ctx.state !== "running") await ctx.resume().catch(() => {});
  DLG.ready = true;
  dlgSetState("listen");
  dlgSay(DLG.wake ? "Я рядом. Скажите «Ассистент», когда понадоблюсь." : "Слушаю.");
  // Watchdog: if no audio frames arrive the user sees why instead of silence.
  setTimeout(() => {
    if (DLG.on && DLG.ctx === ctx && DLG.frameCount === 0) {
      toast(`Звук с микрофона не идёт (аудио: ${ctx.state}). Кликните по странице и включите 🎧 ещё раз`, true);
    }
  }, 2500);
}

function dlgLevel(rms) {
  // Smoothed mic level shown in the status pill, so the user sees that they are heard.
  DLG.level = Math.max(rms, DLG.level * 0.8);
  if (!DLG.ready || !["listen", "hear"].includes(DLG.state)) return;
  const n = Math.min(5, Math.round(Math.sqrt(DLG.level / 0.004)));
  const bars = "▮".repeat(n) + "▯".repeat(5 - n);
  const box = $("dialog-state");
  const label = DLG.state === "hear" ? "🔴 Говорите…" : dlgListenLabel();
  box.textContent = `${label} ${bars}`;
}

function renderWake() {
  const b = $("wake");
  b.classList.toggle("on", DLG.wake);
  b.title = DLG.wake
    ? "Слово-активатор включено: в разговоре 🎧 ассистент отвечает, только когда к нему обращаются «Ассистент, …». Нажмите, чтобы выключить"
    : "Слово-активатор выключено: в разговоре 🎧 ассистент отвечает на всё сказанное. Нажмите, чтобы отвечал только на «Ассистент, …»";
}

function toggleWake() {
  DLG.wake = !DLG.wake;
  try { localStorage.setItem("ca.wake", DLG.wake ? "1" : "0"); } catch { /* private mode */ }
  DLG.awakeUntil = 0;
  renderWake();
  toast(DLG.wake ? "👂 Теперь в разговоре 🎧 — только после слова «Ассистент»" : "👂 Слово-активатор выключено");
  if (DLG.on && DLG.state === "listen") dlgSetState("listen");
}

function stopDialog() {
  if (!DLG.on) return;
  DLG.on = false;
  dlgInterrupt();
  try { DLG.proc?.disconnect(); DLG.src?.disconnect(); } catch { /* already closed */ }
  DLG.ctx?.close().catch(() => {});
  DLG.stream?.getTracks().forEach((t) => t.stop());
  Object.assign(DLG, { ctx: null, src: null, proc: null, stream: null });
  dlgSetState("idle");
}

function dlgSpeaking() { return Boolean(DLG.playing || DLG.queue.length); }

function dlgFrame(x) {
  if (!DLG.on) return;
  let sum = 0;
  for (let i = 0; i < x.length; i++) sum += x[i] * x[i];
  const rms = Math.sqrt(sum / x.length);
  DLG.frameCount += 1;
  dlgLevel(rms);
  if (!DLG.ready) return;
  const frameS = x.length / DLG.rate;
  const speaking = dlgSpeaking();
  if (!DLG.inSpeech) {
    // Louder and longer while the assistant talks: its own voice leaks into the mic.
    const base = Math.max(DLG.noise * 2.5, 0.006);
    const thr = speaking ? Math.max(base, DLG.echo * 2.5, 0.03) : base;
    const need = Math.ceil((speaking ? 0.4 : 0.25) / frameS);
    DLG.preroll.push(x);
    if (DLG.preroll.length > DLG_PREROLL) DLG.preroll.shift();
    if (rms > thr) DLG.loud += 1;
    else {
      DLG.loud = 0;
      if (speaking) DLG.echo = DLG.echo * 0.95 + rms * 0.05;
      else DLG.noise = Math.min(0.05, DLG.noise * 0.98 + rms * 0.02);
    }
    if (DLG.loud >= need) {
      DLG.inSpeech = true;
      DLG.frames = DLG.preroll.slice();
      DLG.preroll = [];
      DLG.silence = 0;
      // barge-in: stop talking at once; the run is cancelled once words are heard
      if (dlgAwake() || speaking) dlgInterrupt();
      dlgSetState("hear");
    }
    return;
  }
  DLG.frames.push(x);
  DLG.silence = rms < Math.max(DLG.noise * 2, 0.005) ? DLG.silence + frameS : 0;
  if (DLG.silence >= DLG_END_SILENCE_S || DLG.frames.length * frameS > DLG_MAX_S) {
    DLG.inSpeech = false;
    DLG.loud = 0;
    const frames = DLG.frames;
    DLG.frames = [];
    dlgPhrase(frames);
  }
}

function dlgWav(frames) {
  const n = frames.reduce((a, f) => a + f.length, 0);
  const all = new Float32Array(n);
  let o = 0;
  for (const f of frames) { all.set(f, o); o += f.length; }
  const ratio = DLG.rate / 16000;
  const len = Math.floor(n / ratio);
  const pcm = new Int16Array(len);
  for (let i = 0; i < len; i++) {
    const a = Math.floor(i * ratio), b = Math.min(n, Math.floor((i + 1) * ratio));
    let s = 0;
    for (let j = a; j < b; j++) s += all[j];
    const v = s / Math.max(1, b - a);
    pcm[i] = Math.max(-32768, Math.min(32767, Math.round(v * 32767)));
  }
  const buf = new ArrayBuffer(44 + pcm.byteLength);
  const v = new DataView(buf);
  const str = (off, s) => { for (let i = 0; i < s.length; i++) v.setUint8(off + i, s.charCodeAt(i)); };
  str(0, "RIFF"); v.setUint32(4, 36 + pcm.byteLength, true); str(8, "WAVE"); str(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, 16000, true); v.setUint32(28, 32000, true); v.setUint16(32, 2, true);
  v.setUint16(34, 16, true); str(36, "data"); v.setUint32(40, pcm.byteLength, true);
  new Int16Array(buf, 44).set(pcm);
  return new Blob([buf], { type: "audio/wav" });
}

function dlgEchoLike(text) {
  // The assistant's own voice recognised as the user's: most words were just spoken by it.
  const words = text.toLowerCase().match(/[а-яёa-z0-9]{3,}/g) || [];
  if (words.length === 0) return true;
  const said = DLG.spoken.toLowerCase();
  return words.filter((w) => said.includes(w)).length / words.length >= 0.7;
}

async function dlgPhrase(frames) {
  const seconds = frames.reduce((a, f) => a + f.length, 0) / DLG.rate;
  if (seconds < 0.5) { dlgSetState(dlgSpeaking() ? "speak" : "listen"); return; }
  dlgSetState("think", "⏳ Распознаю…");
  let text = "";
  try {
    const r = await (await voiceFetch("/api/v1/voice/transcribe", { method: "POST",
      body: dlgWav(frames), headers: { "Content-Type": "application/octet-stream" } })).json();
    text = (r.text || "").trim();
  } catch (e) { toast(`Не распознано: ${e.message}`, true); }
  if (!DLG.on) return;
  if (!text || dlgEchoLike(text)) { dlgSetState(dlgActiveRun() ? "think" : "listen"); return; }
  if (!dlgAwake() && !dlgActiveRun()) {
    const m = text.match(DLG_WAKE);
    if (!m) { dlgSetState("listen"); return; } // talk not addressed to the assistant
    text = text.slice(m[0].length).trim();
    if (!/[а-яёa-z0-9]/i.test(text)) { DLG.followUp = true; dlgSay("Да?"); return; }
  }
  if (DLG_QUIT.test(text)) { await dlgCancelRuns(); dlgSay("Хорошо, заканчиваем."); setTimeout(stopDialog, 1500); return; }
  await dlgCancelRuns(); // a real phrase over a running answer: the user interrupted it
  for (let i = 0; i < 80 && S.activeByChat.has(S.chatId); i++) await new Promise((r) => setTimeout(r, 100));
  if (!DLG.on) return;
  const input = $("input");
  input.value = text;
  DLG.awakeUntil = Date.now() + 120000; // stays awake while answering
  DLG.followUp = true;
  dlgSetState("think");
  await send(null, { dialog: true });
}

function dlgActiveRun() {
  const id = S.activeByChat.get(S.chatId);
  return id && DLG.runs.has(id) ? id : null;
}

async function dlgCancelRuns() {
  const id = S.activeByChat.get(S.chatId);
  DLG.runs.clear(); // late tokens of the old answer are not spoken
  if (id) { try { await cancelRun(id); } catch { /* finished meanwhile */ } }
}

function dlgInterrupt() {
  DLG.epoch += 1;
  DLG.queue = [];
  DLG.synth = Promise.resolve();
  if (DLG.audio) { DLG.audio.pause(); DLG.audio = null; }
  if (DLG.playing?.url) URL.revokeObjectURL(DLG.playing.url);
  DLG.playing = null;
}

// Reply text arrives token by token: speak each finished sentence right away.
function dlgFeed(runId, text) {
  const st = DLG.runs.get(runId);
  if (!st) return;
  st.buf += text;
  for (;;) {
    const m = st.buf.match(/\n+|[.!?…]+["»)]*\s+/);
    if (!m) break;
    const end = m.index + m[0].length;
    dlgSegment(st, st.buf.slice(0, end));
    st.buf = st.buf.slice(end);
  }
  if (st.buf.length > 280 && !st.code) { // a very long sentence: cut at a comma
    const cut = Math.max(st.buf.lastIndexOf(", "), st.buf.lastIndexOf("; "));
    if (cut > 80) { dlgSegment(st, st.buf.slice(0, cut + 1)); st.buf = st.buf.slice(cut + 2); }
  }
}

function dlgFlush(runId, status) {
  const st = DLG.runs.get(runId);
  if (!st) return;
  dlgSegment(st, st.buf);
  DLG.runs.delete(runId);
  if (status !== "succeeded" && status !== "cancelled" && !st.said) dlgSay("Не получилось ответить — подробности в чате.");
  if (!dlgSpeaking()) dlgSetState("listen");
}

function dlgSegment(st, seg) {
  for (const line of seg.split("\n")) {
    const l = line.trim();
    if (!l) continue;
    if (l.startsWith("```")) { st.code = !st.code; if (st.code) dlgSay("Код — в чате."); continue; }
    if (st.code) continue;
    if (/^\|.*\|/.test(l)) { if (!st.table) dlgSay("Таблица — в чате."); st.table = true; continue; }
    st.table = false;
    if (/[а-яёa-z0-9]/i.test(l)) { st.said = true; dlgSay(l); }
  }
}

function dlgSay(text) {
  if (!DLG.on) return;
  const epoch = DLG.epoch;
  const p = DLG.synth = DLG.synth.then(async () => {
    if (epoch !== DLG.epoch) return null;
    try {
      return await (await voiceFetch("/api/v1/voice/speak", { method: "POST",
        body: JSON.stringify({ text }), headers: { "Content-Type": "application/json" } })).blob();
    } catch { return null; } // nothing speakable in this piece
  });
  DLG.queue.push({ text, p, epoch });
  dlgPlayNext();
}

async function dlgPlayNext() {
  if (DLG.playing || !DLG.on) return;
  const item = DLG.queue.shift();
  if (!item) { if (!DLG.inSpeech) dlgSetState(dlgActiveRun() ? "think" : "listen"); return; }
  DLG.playing = item;
  const blob = await item.p;
  if (item.epoch !== DLG.epoch || DLG.playing !== item) return;
  if (!blob) { DLG.playing = null; dlgPlayNext(); return; }
  item.url = URL.createObjectURL(blob);
  const audio = new Audio(item.url);
  DLG.audio = audio;
  DLG.spoken = `${DLG.spoken} ${item.text}`.slice(-1500);
  if (!DLG.inSpeech) dlgSetState("speak");
  const done = () => {
    if (DLG.playing !== item) return;
    URL.revokeObjectURL(item.url);
    DLG.audio = null;
    DLG.playing = null;
    dlgPlayNext();
  };
  audio.onended = done;
  audio.onerror = done;
  audio.play().catch(done);
}

// ---------------------------------------------------------------- uploads (chat composer)
async function uploadFiles(files) {
  const input = $("input");
  for (const f of files) {
    try {
      const resp = await fetch(`/api/v1/files?name=${encodeURIComponent(f.name)}`, {
        method: "POST", body: f,
        headers: { Authorization: `Bearer ${S.token}`, "Content-Type": "application/octet-stream" } });
      if (!resp.ok) {
        let d = await resp.text();
        try { d = JSON.parse(d).detail ?? d; } catch { /* plain text */ }
        throw new Error(d);
      }
      const r = await resp.json();
      input.value = `${input.value.trim() ? `${input.value.trimEnd()}\n` : ""}Файл: ${r.path}\n`;
      toast(`Загружено: ${r.path} (${bytes(r.size)})`);
    } catch (e) { toast(`${f.name}: не загружено — ${e.message}`, true); }
  }
  autoGrow();
  input.focus();
}

// ---------------------------------------------------------------- notifications (client)
async function refreshNotifBadge() {
  try {
    const r = await api("/api/v1/notifications?limit=1");
    $("notif-badge").hidden = !r.unread;
    $("notif-badge").textContent = String(r.unread);
  } catch { /* best-effort */ }
}

function followLink(link) {
  if (!link) return;
  const m = link.match(/^#chat\/(.+)$/);
  if (m) { setView("chat"); openChat(m[1]); return; }
  const r = link.match(/^#research\/(.+)$/);
  if (r) { S.researchId = r[1]; setView("research"); return; }
  const v = link.slice(1);
  if (VIEWS[v]) setView(v);
}

async function loadNotifications() {
  const r = await api("/api/v1/notifications?limit=100");
  topActionOnce("Прочитать все", async () => { await post("/api/v1/notifications/read", {}); loadNotifications(); });
  const KIND = { reminder: "⏰", automation: "🤖", digest: "☀", approval: "✋", research: "🔎", test: "🔔" };
  const items = r.items.map((n) => el("div", { class: `notif ${n.read_at ? "" : "unread"}` },
    el("div", { class: "row" }, el("span", {}, KIND[n.kind] || "🔔"), el("strong", {}, n.title), el("span", { class: "spacer" }),
      n.channels?.telegram && !n.channels.telegram.skipped ? pill(n.channels.telegram.ok ? "Telegram ✓" : "Telegram ✗", n.channels.telegram.ok ? "ok" : "err") : null,
      el("span", { class: "muted small" }, fmtDT(n.created_at))),
    n.body ? el("div", { class: "msg-body md" }) : null,
    el("div", { class: "row small" },
      n.link ? el("button", { class: "ghost small", onclick: () => followLink(n.link) }, "открыть") : null,
      n.read_at ? null : el("button", { class: "ghost small", onclick: async () => { await post("/api/v1/notifications/read", { ids: [n.id] }); loadNotifications(); } }, "прочитано"))));
  r.items.forEach((n, i) => { const b = items[i].querySelector(".msg-body"); if (b) b.innerHTML = renderMarkdown(n.body); });
  $("notifications").replaceChildren(
    el("p", { class: "muted small" }, "Напоминания, результаты автоматизаций, утренний дайджест и запросы подтверждений. Если подключён Telegram — они дублируются туда."),
    ...(items.length ? items : [el("div", { class: "card muted" }, "Уведомлений пока нет.")]));
  refreshNotifBadge();
}

function onNotification(d) {
  refreshNotifBadge();
  if (d.kind === "reminder" || d.kind === "digest") refreshTasksBadge();
  toast(`🔔 ${d.title}`);
  if (S.view === "notifications") loadNotifications();
  if (S.view === "tasks") loadTasks();
  if (S.view === "automations") loadAutomations();
  if (d.kind === "research") { refreshResearchBadge(); if (S.view === "research") loadResearch(); }
  try {
    if ("Notification" in window && Notification.permission === "granted" && document.hidden) {
      const n = new Notification(d.title, { body: (d.body || "").slice(0, 300), tag: d.id });
      n.onclick = () => { window.focus(); followLink(d.link); };
    }
  } catch { /* not supported */ }
}

// ---------------------------------------------------------------- monitors (admin)
const MON_STATUS = { new: ["ждёт первой проверки", "info"], baseline: ["запомнено исходное", "info"], unchanged: ["без изменений", ""],
  changed: ["изменилось", "warn"], notified: ["сообщено", "ok"], error: ["ошибка", "err"] };

function monitorForm(m, onSaved) {
  const kind = el("select", { class: "input", disabled: !!m }, [["page", "веб-страница"], ["mail", "новые письма (Gmail)"]]
    .map(([v, l]) => el("option", { value: v, selected: v === (m?.kind || "page") }, l)));
  const title = el("input", { value: m?.title || "", maxlength: 200, placeholder: "Например: Матрас Lonax — цена" });
  const url = el("input", { value: m?.config?.url || "", placeholder: "https://…" });
  const condition = el("input", { value: m?.config?.condition || "", maxlength: 500, placeholder: "Например: цена ниже 10 000 ₽ (пусто — любое изменение)" });
  const selector = el("input", { value: m?.config?.selector || "", placeholder: "необязательно, например .product-price" });
  const query = el("input", { value: m?.config?.query || "", placeholder: "Например: from:hr@chelny-holod.ru или Челны-Холод" });
  const interval = el("input", { type: "number", min: 15, step: 15, value: m?.interval_min || 60 });
  const full = (n) => { n.classList.add("full"); return n; };
  const pageBox = el("div", { class: "form full" }, full(field("Адрес страницы", url)),
    full(field("Условие", condition, "Словами. Проверяет модель — только когда страница изменилась. Без условия придут изменившиеся строки.")),
    full(field("CSS-селектор блока", selector, "Если страница «шумная» (реклама, время), укажите блок с нужным текстом — меньше ложных изменений.")));
  const mailBox = el("div", { class: "form full" }, full(field("Запрос Gmail", query, "Как в поиске Gmail. Модель не нужна: приходит список новых писем.")));
  const render = () => { pageBox.hidden = kind.value !== "page"; mailBox.hidden = kind.value !== "mail"; };
  kind.addEventListener("change", render);
  render();
  const save = async () => {
    const config = kind.value === "page"
      ? { url: url.value.trim(), condition: condition.value.trim(), selector: selector.value.trim() }
      : { query: query.value.trim() };
    const body = { title: title.value.trim(), config, interval_min: Number(interval.value) };
    try {
      if (m) await api(`/api/v1/admin/monitors/${m.id}`, { method: "PATCH", body: JSON.stringify(body) });
      else await post("/api/v1/admin/monitors", { ...body, kind: kind.value });
      toast(m ? "Сохранено" : "Слежение создано — первая проверка запоминает исходное состояние");
      onSaved();
    } catch (e) { toast(e.message, true); }
  };
  return el("div", { class: "form" }, field("Что отслеживать", kind), field("Проверять каждые, мин", interval, "не чаще раза в 15 минут"),
    full(field("Название", title)), pageBox, mailBox,
    el("div", { class: "row full" }, el("span", { class: "spacer" }), el("button", { class: "primary", onclick: save }, m ? "Сохранить" : "Создать")));
}

function editMonitor(m) {
  $("drawer-body").replaceChildren(el("h3", {}, "Слежение"), monitorForm(m, () => { $("drawer").hidden = true; loadMonitors(); }));
  $("drawer").hidden = false;
}

async function loadMonitors() {
  topActionOnce("Обновить", loadMonitors);
  const items = await api("/api/v1/admin/monitors");
  const cards = items.map((m) => {
    const [st, cls] = MON_STATUS[m.last_status] || [m.last_status, ""];
    const target = m.kind === "page" ? el("a", { href: m.config.url, target: "_blank", rel: "noopener noreferrer" }, m.config.url) : el("code", {}, m.config.query);
    return el("div", { class: "approval" },
      el("div", { class: "row" }, el("strong", {}, m.title), pill(m.kind === "page" ? "страница" : "почта", "info"), pill(st, cls),
        m.met === true ? pill("условие выполнено", "ok") : null, el("span", { class: "spacer" }),
        el("label", { class: "switch" }, el("input", { type: "checkbox", checked: m.enabled, onchange: async (e) => {
          try { await api(`/api/v1/admin/monitors/${m.id}`, { method: "PATCH", body: JSON.stringify({ enabled: e.target.checked }) }); loadMonitors(); }
          catch (err) { toast(err.message, true); }
        } }), "включено")),
      el("div", { class: "small" }, target),
      m.config.condition ? el("div", { class: "small" }, `Условие: ${m.config.condition}`) : null,
      m.message ? el("div", { class: "small" }, `Сейчас: ${m.message}${m.value ? ` (${m.value})` : ""}`) : null,
      m.last_error ? el("div", { class: "small error" }, m.last_error) : null,
      el("div", { class: "row small muted" },
        el("span", {}, `каждые ${m.interval_min} мин`),
        el("span", {}, `проверено: ${fmtDT(m.last_checked_at)}`),
        el("span", {}, `изменилось: ${fmtDT(m.last_changed_at)}`),
        el("span", {}, `следующая: ${m.enabled ? fmtDT(m.next_check_at) : "—"}`),
        el("span", {}, `проверок ${m.checks}, вызовов модели ${m.llm_calls}`)),
      m.preview ? el("details", { class: "small" }, el("summary", {}, "что сейчас видно"), el("pre", {}, m.preview)) : null,
      el("div", { class: "row" }, el("span", { class: "spacer" }),
        el("button", { class: "ghost small", onclick: () => editMonitor(m) }, "изменить"),
        el("button", { class: "ghost small", onclick: async () => {
          if (!confirm(`Удалить слежение «${m.title}»?`)) return;
          await api(`/api/v1/admin/monitors/${m.id}`, { method: "DELETE" }); toast("Удалено"); loadMonitors();
        } }, "удалить"),
        el("button", { class: "small", onclick: async (e) => {
          e.target.disabled = true;
          try {
            const r = await post(`/api/v1/admin/monitors/${m.id}/check`);
            const res = r.result || {};
            toast(res.status === "error" ? `Ошибка: ${res.error}` : `Проверено: ${(MON_STATUS[res.status] || [res.status])[0]}${res.notified ? " — уведомление отправлено" : ""}`, res.status === "error");
            loadMonitors();
          } catch (err) { toast(err.message, true); e.target.disabled = false; }
        } }, "Проверить сейчас")));
  });
  $("monitors").replaceChildren(
    el("div", { class: "card" }, el("h3", {}, "Новое слежение"), monitorForm(null, loadMonitors),
      el("p", { class: "muted small" }, "Проще словами в чате: «сообщи, когда матрас Lonax Extra Hard подешевеет до 10 000 ₽» или «напиши, если ответят из Челны-Холод». Проверяет код; модель зовётся только при изменении страницы и только если задано условие.")),
    ...(cards.length ? cards : [el("div", { class: "card muted" }, "Слежений пока нет.")]));
}

// ---------------------------------------------------------------- automations (admin)
const DAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];
const NOTIFY = { always: "всегда присылать результат", on_change: "только если результат изменился", never: "не присылать (смотреть в чате)" };
const JOB_STATUS = { queued: ["в очереди", "info"], running: ["выполняется", "info"], done: ["готово", "ok"], failed: ["ошибка", "err"], dead: ["сдалась", "err"] };

function scheduleEditor(spec) {
  spec = spec || { type: "daily", time: "09:00" };
  const type = el("select", { class: "input" }, [["daily", "каждый день"], ["weekly", "по дням недели"], ["interval", "каждые N минут"], ["once", "один раз"]]
    .map(([v, l]) => el("option", { value: v, selected: v === spec.type }, l)));
  const time = el("input", { type: "time", value: spec.time || "09:00" });
  const minutes = el("input", { type: "number", min: 5, step: 5, value: spec.minutes || 60 });
  const at = el("input", { type: "datetime-local", value: spec.at ? spec.at.slice(0, 16) : "" });
  const days = DAYS.map((d, i) => el("label", { class: "chip" }, el("input", { type: "checkbox", checked: (spec.days || [0, 1, 2, 3, 4]).includes(i) }), d));
  const parts = { time: field("Время", time), minutes: field("Интервал, мин", minutes, "не чаще раза в 5 минут"),
    at: field("Когда", at, "местное время сервера"), days: el("div", { class: "row" }, days) };
  const box = el("div", { class: "form field full" });
  const render = () => {
    const t = type.value;
    box.replaceChildren(field("Расписание", type),
      t === "daily" ? parts.time : t === "interval" ? parts.minutes : t === "once" ? parts.at : el("div", {}, parts.time, parts.days));
  };
  type.addEventListener("change", render);
  render();
  return { node: box, value: () => {
    const t = type.value;
    if (t === "daily") return { type: t, time: time.value };
    if (t === "interval") return { type: t, minutes: Number(minutes.value) };
    if (t === "once") return { type: t, at: at.value };
    return { type: t, time: time.value, days: days.map((d, i) => (d.querySelector("input").checked ? i : -1)).filter((i) => i >= 0) };
  } };
}

function automationForm(a, onSaved) {
  const title = el("input", { value: a?.title || "", placeholder: "Например: Курс доллара", maxlength: 200 });
  const instruction = el("textarea", { rows: 4, placeholder: "Что сделать и что прислать. Например: «Найди курс USD/RUB ЦБ на сегодня и пришли одной строкой»." }, a?.instruction || "");
  const sched = scheduleEditor(a?.schedule);
  const notify = el("select", { class: "input" }, Object.entries(NOTIFY).map(([v, l]) => el("option", { value: v, selected: v === (a?.notify || "always") }, l)));
  const save = async () => {
    const body = { title: title.value.trim(), instruction: instruction.value.trim(), schedule: sched.value(), notify: notify.value };
    if (!body.title || body.instruction.length < 5) return toast("Заполните название и поручение", true);
    try {
      if (a) await api(`/api/v1/admin/automations/${a.id}`, { method: "PATCH", body: JSON.stringify(body) });
      else await post("/api/v1/admin/automations", body);
      toast(a ? "Автоматизация сохранена" : "Автоматизация создана");
      onSaved();
    } catch (e) { toast(e.message, true); }
  };
  const full = (n) => { n.classList.add("full"); return n; };
  return el("div", { class: "form" }, full(field("Название", title)), full(field("Поручение ассистенту", instruction,
    "Выполняется как обычный запрос, но без вас: с доступом только к чтению интернета и рабочей папки, без удаления и отправки. Всё, что требует подтверждения, придёт во «Входящие».")),
  sched.node, full(field("Уведомление", notify)),
  el("div", { class: "row full" }, el("span", { class: "spacer" }), el("button", { class: "primary", onclick: save }, a ? "Сохранить" : "Создать")));
}

function editAutomation(a) {
  $("drawer-body").replaceChildren(el("h3", {}, "Автоматизация"), automationForm(a, () => { $("drawer").hidden = true; loadAutomations(); }));
  $("drawer").hidden = false;
}

async function loadAutomations() {
  topActionOnce("Обновить", loadAutomations);
  const [items, jobs] = await Promise.all([api("/api/v1/admin/automations"), api("/api/v1/admin/jobs?limit=25")]);
  const cards = items.map((a) => el("div", { class: "approval" },
    el("div", { class: "row" }, el("strong", {}, a.title), pill(a.schedule_text, "info"), el("span", { class: "spacer" }),
      el("label", { class: "switch" }, el("input", { type: "checkbox", checked: a.enabled, onchange: async (e) => {
        try { await api(`/api/v1/admin/automations/${a.id}`, { method: "PATCH", body: JSON.stringify({ enabled: e.target.checked }) }); toast(e.target.checked ? "Включена" : "Выключена"); loadAutomations(); }
        catch (err) { toast(err.message, true); }
      } }), "включена")),
    el("div", { class: "small" }, a.instruction),
    el("div", { class: "row small muted" },
      el("span", {}, `следующий запуск: ${a.enabled ? fmtDT(a.next_run_at) : "—"}`),
      el("span", {}, `последний: ${fmtDT(a.last_run_at)}`),
      a.last_status ? pill(RUN_STATUS[a.last_status] || a.last_status, RUN_PILL[a.last_status] || "") : null,
      el("span", {}, NOTIFY[a.notify])),
    el("div", { class: "row" },
      a.chat_id ? el("button", { class: "ghost small", onclick: () => { setView("chat"); openChat(a.chat_id); } }, "история запусков") : null,
      el("span", { class: "spacer" }),
      el("button", { class: "ghost small", onclick: () => editAutomation(a) }, "изменить"),
      el("button", { class: "ghost small", onclick: async () => {
        if (!confirm(`Удалить автоматизацию «${a.title}»? Чат с историей останется.`)) return;
        await api(`/api/v1/admin/automations/${a.id}`, { method: "DELETE" }); toast("Удалено"); loadAutomations();
      } }, "удалить"),
      el("button", { class: "small", onclick: async () => {
        try { await post(`/api/v1/admin/automations/${a.id}/run`); toast("Запущено — результат придёт уведомлением"); setTimeout(loadAutomations, 1500); }
        catch (e) { toast(e.message, true); }
      } }, "Запустить сейчас"))));
  const JOB_KIND = { monitor: "слежение", automation: "автоматизация", reminder: "напоминание", digest: "дайджест", "memory.extract": "разбор памяти", "memory.maintenance": "обслуживание памяти" };
  const jobRows = jobs.map((j) => {
    const [t, k] = JOB_STATUS[j.status] || [j.status, ""];
    return el("tr", {}, el("td", { class: "nowrap" }, fmtDT(j.created_at)), el("td", {}, JOB_KIND[j.kind] || j.kind),
      el("td", {}, pill(t, k)), el("td", {}, `${j.attempts}/${j.max_attempts}`),
      el("td", { class: "small" }, j.error ? el("span", { class: "error" }, j.error.slice(0, 200))
        : j.result?.run_id ? el("button", { class: "ghost small", onclick: () => openRun(j.result.run_id) }, "ход") : j.status === "queued" ? `после ${fmtDT(j.run_after)}` : ""));
  });
  $("automations").replaceChildren(
    el("div", { class: "card" }, el("h3", {}, "Новая автоматизация"), automationForm(null, loadAutomations),
      el("p", { class: "muted small" }, "Можно и словами в чате: «каждое утро в 9 присылай погоду в Казани».")),
    ...(cards.length ? cards : [el("div", { class: "card muted" }, "Автоматизаций пока нет.")]),
    el("div", { class: "card" }, el("div", { class: "row" }, el("h3", {}, "Фоновая очередь"), el("span", { class: "spacer" }),
      el("button", { class: "ghost small", onclick: async () => { await post("/api/v1/admin/digest/send"); toast("Дайджест отправлен"); } }, "Прислать дайджест сейчас")),
    jobRows.length ? el("table", { class: "table" }, el("thead", {}, el("tr", {}, ["Создано", "Что", "Статус", "Попытки", ""].map((h) => el("th", {}, h)))), el("tbody", {}, jobRows))
      : el("div", { class: "muted" }, "Очередь пуста.")));
}

// ---------------------------------------------------------------- Telegram (admin, in «Система»)
async function telegramCard() {
  let s;
  try { s = await api("/api/v1/admin/telegram"); } catch (e) { return el("div", { class: "card error" }, e.message); }
  const card = el("div", { class: "card" });
  const token = el("input", { type: "password", placeholder: "123456789:AA… — токен от @BotFather", autocomplete: "off" });
  const codeBox = el("div");
  const refresh = async () => card.replaceWith(await telegramCard());
  const head = el("div", { class: "card-head" }, el("h3", {}, "Telegram"),
    !s.configured ? pill("не настроен") : s.linked ? pill(`привязан${s.linked_user ? ` · @${s.linked_user}` : ""}`, "ok") : pill("бот есть, не привязан", "warn"));
  const parts = [head];
  if (!s.configured) {
    parts.push(el("p", { class: "small" }, "1) В Telegram откройте @BotFather → /newbot → получите токен. 2) Вставьте его сюда. 3) Привяжите свой аккаунт кодом. После этого напоминания, дайджест и запросы подтверждений будут приходить в Telegram, а боту можно писать как в чат."),
      el("div", { class: "row" }, token, el("button", { class: "primary", onclick: async () => {
        if (!token.value.trim()) return toast("Вставьте токен", true);
        try { await put("/api/v1/admin/telegram/token", { token: token.value.trim() }); toast("Бот подключён"); refresh(); }
        catch (e) { toast(e.message, true); }
      } }, "Подключить")));
  } else {
    parts.push(el("div", { class: "kv" },
      el("div", { class: "k" }, "Бот"), el("div", {}, s.bot ? el("a", { href: `https://t.me/${s.bot}`, target: "_blank", rel: "noopener noreferrer" }, `@${s.bot}`) : "—"),
      el("div", { class: "k" }, "Опрос"), el("div", {}, s.running ? pill("работает", "ok") : pill("остановлен", "err")),
      s.linked_at ? [el("div", { class: "k" }, "Привязан"), el("div", {}, fmtDT(s.linked_at))] : [],
      s.last_error ? [el("div", { class: "k" }, "Ошибка"), el("div", { class: "error small" }, s.last_error)] : []));
    parts.push(codeBox, el("div", { class: "row" },
      el("button", { class: s.linked ? "ghost small" : "primary", onclick: async () => {
        try {
          const r = await post("/api/v1/admin/telegram/link-code");
          codeBox.replaceChildren(el("div", { class: "secret-box" },
            el("span", {}, "Отправьте боту (код действует 15 минут):"), el("code", {}, `/start ${r.code}`),
            r.bot ? el("a", { href: `https://t.me/${r.bot}?start=${r.code}`, target: "_blank", rel: "noopener noreferrer" }, "открыть бота") : null,
            el("button", { class: "small", onclick: refresh }, "Я отправил")));
        } catch (e) { toast(e.message, true); }
      } }, s.linked ? "Перепривязать" : "Привязать аккаунт"),
      s.linked ? el("button", { class: "small", onclick: async () => {
        const r = await post("/api/v1/admin/telegram/test");
        toast(r.channels?.telegram?.ok ? "Отправлено в Telegram" : `Не доставлено: ${r.channels?.telegram?.error || "нет канала"}`, !r.channels?.telegram?.ok);
      } }, "Проверить") : null,
      el("span", { class: "spacer" }),
      s.linked ? el("button", { class: "ghost small", onclick: async () => {
        if (!confirm("Отвязать Telegram? Уведомления перестанут туда приходить.")) return;
        await api("/api/v1/admin/telegram/link", { method: "DELETE" }); refresh();
      } }, "Отвязать") : null,
      el("button", { class: "ghost small", onclick: async () => {
        if (!confirm("Удалить токен бота? Бот перестанет работать.")) return;
        await api("/api/v1/admin/telegram/token", { method: "DELETE" }); refresh();
      } }, "Удалить токен")),
    el("p", { class: "muted small" }, "В боте: просто пишите — это чат с ассистентом; /stop — стоп-кран; кнопки «Разрешить/Отклонить» — подтверждения действий."));
  }
  card.append(...parts);
  return card;
}

// ---------------------------------------------------------------- Home Assistant (admin, in «Система»)
async function homeCard() {
  let s;
  try { s = await api("/api/v1/admin/homeassistant"); } catch (e) { return el("div", { class: "card error" }, e.message); }
  const card = el("div", { class: "card" });
  const refresh = async () => card.replaceWith(await homeCard());
  const head = el("div", { class: "card-head" }, el("h3", {}, "Home Assistant: умный дом"),
    s.connected ? pill(`подключён${s.location_name ? ` · ${s.location_name}` : ""}`, "ok") : pill("не подключён"));
  const parts = [head];
  const out = el("div", { class: "small" });
  if (!s.connected) {
    const url = el("input", { placeholder: "http://homeassistant.local:8123", autocomplete: "off", value: s.url || "" });
    const token = el("input", { type: "password", placeholder: "долгосрочный токен", autocomplete: "off" });
    const verify = el("input", { type: "checkbox", checked: true });
    parts.push(
      el("p", { class: "small" }, "Ассистент сможет смотреть датчики и состояние устройств, историю («какая была температура ночью»), включать свет и розетки, менять температуру, управлять шторами, медиа и пылесосом. Замки, охрана, ворота, гараж и скрипты — только с вашего подтверждения; перезапуск сервера, дополнения и бэкапы ему недоступны."),
      el("ol", { class: "small steps" },
        el("li", {}, "В Home Assistant откройте свой профиль (внизу слева) → вкладка «Безопасность»."),
        el("li", {}, "«Долгосрочные токены доступа» → «Создать токен», имя — например CoreAssistant. Скопируйте токен сразу: второй раз его не покажут."),
        el("li", {}, "Вставьте сюда адрес, по которому Home Assistant открывается с этого компьютера, и токен.")),
      el("div", { class: "form" }, field("Адрес", url), field("Токен", token, "хранится зашифрованным"),
        el("label", { class: "small" }, verify, " проверять сертификат HTTPS (снимите для самоподписанного)")),
      out,
      el("div", { class: "row" }, el("button", { class: "primary", onclick: async (e) => {
        e.target.disabled = true;
        try { await put("/api/v1/admin/homeassistant", { url: url.value.trim(), token: token.value.trim(), verify_tls: verify.checked }); toast("Home Assistant подключён"); refresh(); }
        catch (err) { toast(err.message, true); out.replaceChildren(el("div", { class: "error" }, err.message)); }
        finally { e.target.disabled = false; }
      } }, "Подключить")));
  } else {
    parts.push(el("div", { class: "kv" },
      el("div", { class: "k" }, "Адрес"), el("div", { class: "small" }, el("code", {}, s.url)),
      s.version ? [el("div", { class: "k" }, "Версия"), el("div", {}, s.version)] : [],
      s.entities != null ? [el("div", { class: "k" }, "Устройств"), el("div", {}, String(s.entities))] : [],
      s.connected_at ? [el("div", { class: "k" }, "Подключён"), el("div", {}, fmtDT(s.connected_at))] : [],
      s.last_error ? [el("div", { class: "k" }, "Ошибка"), el("div", { class: "error small" }, s.last_error)] : []),
      out,
      el("div", { class: "row" },
        el("button", { class: "small", onclick: async () => {
          try {
            const r = await post("/api/v1/admin/homeassistant/test");
            out.replaceChildren(el("div", {}, `Связь есть. Устройств: ${r.entities}.`),
              r.areas.length ? el("div", { class: "muted" }, `Комнаты: ${r.areas.join(", ")}`) : el("div", { class: "muted" }, "Комнаты не заданы (или токен не администратора) — искать устройства придётся по названиям."),
              el("div", { class: "muted" }, r.domains.join(" · ")));
          } catch (e) { toast(e.message, true); }
        } }, "Проверить"),
        el("span", { class: "spacer" }),
        el("button", { class: "ghost small", onclick: async () => {
          if (!confirm("Отключить Home Assistant? Токен будет удалён отсюда (в самом Home Assistant его можно удалить в профиле).")) return;
          await api("/api/v1/admin/homeassistant", { method: "DELETE" }); refresh();
        } }, "Отключить")));
  }
  card.append(...parts);
  return card;
}

// ---------------------------------------------------------------- Google (admin, in «Система»)
async function googleCard() {
  let s;
  try { s = await api("/api/v1/admin/google"); } catch (e) { return el("div", { class: "card error" }, e.message); }
  const card = el("div", { class: "card" });
  const refresh = async () => card.replaceWith(await googleCard());
  const redirect = `${location.origin}${s.redirect_path}`;
  const local = ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);
  const head = el("div", { class: "card-head" }, el("h3", {}, "Google: календарь и почта"),
    s.connected ? pill(`подключён${s.email ? ` · ${s.email}` : ""}`, "ok")
      : s.configured ? pill("ключи есть, вход не выполнен", "warn") : pill("не настроен"));
  const parts = [head];
  if (!s.configured) {
    const id = el("input", { placeholder: "Client ID — …apps.googleusercontent.com", autocomplete: "off" });
    const secret = el("input", { type: "password", placeholder: "Client secret", autocomplete: "off" });
    parts.push(
      el("p", { class: "small" }, "Ассистент сможет смотреть ваше расписание, добавлять и переносить события (удаление — только с вашего подтверждения), искать и пересказывать письма, готовить черновики ответов (отправка — только с вашего подтверждения); утренний дайджест покажет встречи и непрочитанные письма. Нужен свой бесплатный OAuth-клиент Google:"),
      el("ol", { class: "small steps" },
        el("li", {}, "Откройте ", el("a", { href: "https://console.cloud.google.com/projectcreate", target: "_blank", rel: "noopener noreferrer" }, "Google Cloud Console"), " и создайте проект (любое имя)."),
        el("li", {}, "APIs & Services → Library → ", el("a", { href: "https://console.cloud.google.com/apis/library/calendar-json.googleapis.com", target: "_blank", rel: "noopener noreferrer" }, "Google Calendar API"), " → Enable; так же ", el("a", { href: "https://console.cloud.google.com/apis/library/gmail.googleapis.com", target: "_blank", rel: "noopener noreferrer" }, "Gmail API"), " → Enable."),
        el("li", {}, "Google Auth Platform (OAuth consent screen) → Get started: имя приложения, ваш e-mail, Audience: External."),
        el("li", {}, "Audience → Publish app (In production). Иначе («Testing») доступ будет слетать каждые 7 дней. Проверка Google не нужна — для себя достаточно."),
        el("li", {}, "Clients → Create client → тип ", el("b", {}, "Desktop app"), ". Скопируйте Client ID и Client secret сюда.")),
      el("div", { class: "form" }, field("Client ID", id), field("Client secret", secret, "хранится зашифрованным")),
      el("div", { class: "row" }, el("button", { class: "primary", onclick: async () => {
        try { await put("/api/v1/admin/google/client", { client_id: id.value.trim(), client_secret: secret.value.trim() }); toast("Ключи сохранены"); refresh(); }
        catch (e) { toast(e.message, true); }
      } }, "Сохранить")));
  } else {
    const f = s.features || {};
    const missing = s.connected && (!f.calendar || !f.mail);
    parts.push(el("div", { class: "kv" },
      el("div", { class: "k" }, "Client ID"), el("div", { class: "small" }, el("code", {}, s.client_id || "—")),
      s.connected ? [el("div", { class: "k" }, "Доступ"), el("div", {},
        pill(f.calendar ? "календарь ✓" : "календарь — нет", f.calendar ? "ok" : "warn"), " ",
        pill(f.mail ? "почта ✓" : "почта — нет", f.mail ? "ok" : "warn"))] : [],
      s.connected_at ? [el("div", { class: "k" }, "Подключён"), el("div", {}, fmtDT(s.connected_at))] : [],
      s.last_error ? [el("div", { class: "k" }, "Ошибка"), el("div", { class: "error small" }, s.last_error)] : []));
    const out = el("div", { class: "small" });
    const signIn = el("button", { class: s.connected ? "ghost small" : "primary", onclick: async () => {
      try {
        const r = await post("/api/v1/admin/google/auth-url");
        window.open(r.url, "_blank", "noopener");
        out.replaceChildren(el("div", { class: "secret-box" },
          el("span", {}, "Войдите в Google в открывшейся вкладке и разрешите доступ к календарю. Если Google пишет «приложение не проверено» — это ваше собственное приложение: «Дополнительно» → «Перейти»."),
          el("button", { class: "small", onclick: refresh }, "Готово")));
      } catch (e) { toast(e.message, true); }
    } }, s.connected ? "Войти заново" : "Войти в Google");
    if (!local) {
      signIn.disabled = true;
      signIn.title = "Вход в Google работает только с этого компьютера: откройте панель по адресу http://127.0.0.1:8100/ui/";
    }
    if (missing) {
      parts.push(el("p", { class: "small warn-text" }, "Часть доступа не выдана. Если нужна почта: включите Gmail API в Google Cloud (APIs & Services → Library → Gmail API → Enable), затем нажмите «Войти заново» и на экране Google отметьте все галочки."));
    }
    parts.push(out, el("div", { class: "row" }, signIn,
      s.connected ? el("button", { class: "small", onclick: async () => {
        try {
          const r = await post("/api/v1/admin/google/test");
          out.replaceChildren(el("div", {}, [r.events_7d != null ? `Календарь: событий на 7 дней — ${r.events_7d}.` : "", r.mail ? `Почта: ${r.mail}` : ""].filter(Boolean).join(" ")),
            ...r.next.map((x) => el("div", { class: "muted" }, x)));
        } catch (e) { toast(e.message, true); }
      } }, "Проверить") : null,
      el("span", { class: "spacer" }),
      s.connected ? el("button", { class: "ghost small", onclick: async () => {
        if (!confirm("Отключить Google? Доступ будет отозван, ассистент перестанет видеть календарь.")) return;
        await api("/api/v1/admin/google/connection", { method: "DELETE" }); refresh();
      } }, "Отключить") : null,
      el("button", { class: "ghost small", onclick: async () => {
        if (!confirm("Удалить ключи OAuth-клиента? Подключение тоже будет снято.")) return;
        await api("/api/v1/admin/google/client", { method: "DELETE" }); refresh();
      } }, "Удалить ключи")),
    el("div", { class: "small" },
      el("div", {}, "Адрес возврата:"), el("code", {}, redirect),
      el("p", { class: "muted" }, "Для клиента типа «Desktop app» его регистрировать не нужно. Если Google пишет «Ошибка 400: redirect_uri_mismatch» — клиент создан как «Web application»: откройте его в Google Cloud → Clients и добавьте этот адрес в «Authorized redirect URIs» (точно так же, вместе с портом), сохраните и через минуту войдите снова. Открывайте панель всегда по одному адресу (127.0.0.1 и localhost для Google — разные).")));
  }
  card.append(...parts);
  return card;
}

// ---------------------------------------------------------------- run details
async function openRun(runId) {
  const run = await api(`/api/v1/runs/${runId}`);
  const u = run.usage || {};
  const kv = (k, v) => [el("div", { class: "k" }, k), el("div", {}, v)];
  const steps = run.steps.map((s) => {
    const d = s.data || {};
    const title = s.kind === "llm" ? `LLM · ${d.model || "—"}${d.tool_calls?.length ? ` → ${d.tool_calls.join(", ")}` : ""}`
      : `Инструмент · ${toolName(d.tool)}`;
    const detail = [d.args && `Аргументы: ${d.args}`, d.reason && `Причина: ${d.reason}`,
      d.result && `Результат:\n${d.result}`, d.error && `Ошибка: ${d.error}`].filter(Boolean).join("\n\n");
    return el("div", { class: "step" }, el("div", {}, el("strong", {}, `${s.idx + 1}. ${title}`), " ",
      pill(TOOL_STATUS[s.status] || RUN_STATUS[s.status] || s.status, s.status === "failed" ? "err" : s.status === "needs_approval" ? "warn" : ""),
      d.untrusted ? pill("недоверенный контент", "warn") : null), detail ? el("pre", {}, detail) : null);
  });
  $("drawer-body").replaceChildren(
    el("div", { class: "kv" }, kv("Статус", pill(RUN_STATUS[run.status] || run.status, RUN_PILL[run.status] || "")),
      kv("Начат", fmtDT(run.created_at)), kv("Завершён", fmtDT(run.finished_at)), kv("Субъект", run.principal),
      kv("Вызовов LLM", String(u.llm_calls ?? 0)), kv("Токены вх/вых", `${num(u.prompt_tokens)} / ${num(u.completion_tokens)}`),
      kv("Стоимость", money(u.cost_usd)), kv("Недоверенный контент", run.tainted ? "да" : "нет"),
      run.error ? kv("Ошибка", el("span", { class: "error" }, run.error)) : []),
    el("h4", {}, "Шаги"), ...(steps.length ? steps : [el("div", { class: "muted" }, "Шагов нет.")]));
  $("drawer").hidden = false;
}

// ---------------------------------------------------------------- layout helpers
const isNearBottom = () => { const b = $("messages"); return b.scrollHeight - b.scrollTop - b.clientHeight < 120; };
function scrollDown(force) { const b = $("messages"); if (force || isNearBottom()) b.scrollTop = b.scrollHeight; }
function autoGrow() { const t = $("input"); t.style.height = "auto"; t.style.height = `${Math.min(200, t.scrollHeight)}px`; }

// ---------------------------------------------------------------- wiring
$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try { await login($("login-token").value.trim()); $("login-token").value = ""; }
  catch (err) { if (err.message !== "401") logout(`Ошибка входа: ${err.message}`); }
});
$("logout").addEventListener("click", () => logout());
document.addEventListener("click", () => {
  try { if ("Notification" in window && Notification.permission === "default") Notification.requestPermission(); } catch { /* ignore */ }
}, { once: true });
$("new-chat").addEventListener("click", newChat);
$("composer").addEventListener("submit", send);
$("attach").addEventListener("click", () => $("attach-file").click());
$("mic").addEventListener("click", toggleMic);
$("dialog").addEventListener("click", toggleDialog);
$("wake").addEventListener("click", toggleWake);
renderWake();
$("autospeak").addEventListener("click", () => {
  VOICE.autospeak = !VOICE.autospeak;
  try { localStorage.setItem("ca.autospeak", VOICE.autospeak ? "1" : "0"); } catch { /* storage off */ }
  if (!VOICE.autospeak) stopSpeaking();
  renderAutospeak();
});
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  if (DLG.on) { stopDialog(); return; }
  if (cancelMic() || VOICE.audio) stopSpeaking();
});
renderAutospeak();
$("attach-file").addEventListener("change", (e) => uploadFiles([...e.target.files]).finally(() => { e.target.value = ""; }));
$("cancel").addEventListener("click", () => cancelRun());
$("input").addEventListener("input", autoGrow);
$("input").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) send(e); });
$("chat-filter").addEventListener("input", (e) => { S.chatFilter = e.target.value; renderChatList(); });
$("menu").addEventListener("click", () => $("nav").classList.toggle("open"));
$("drawer-close").addEventListener("click", () => { $("drawer").hidden = true; });
$("usage-days").addEventListener("change", loadUsage);
$("kill-release").addEventListener("click", () => setKill(false));
document.querySelectorAll(".nav-item").forEach((b) => b.addEventListener("click", () => {
  setView(b.dataset.view);
  if (b.dataset.view === "chat" && S.chatId) openChat(S.chatId);
}));
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("drawer").hidden = true; });
window.addEventListener("hashchange", () => {
  const v = location.hash.slice(1);
  if (S.token && VIEWS[v] && v !== S.view && (!VIEWS[v].admin || S.me?.role === "admin")) setView(v);
});

(async () => {
  const saved = store.get();
  if (!saved) { logout(); return; }
  try { await login(saved); } catch (err) { if (err.message !== "401") logout(`Сервер недоступен: ${err.message}`); }
})();
