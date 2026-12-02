# Инвентаризация донорского кода (CrewAI Hub → CoreAssistant)

Источник: `D:\agent\androidapp` (заморожен, ADR-001). Пути Python — относительно
`app/src/main/python/`, Kotlin — `app/src/main/java/com/crewai/hub/`.

Решения:

- **как есть** — копировать почти без изменений (адаптировать импорты/конфиг);
- **доработать** — переносить алгоритм, переписывать окружение;
- **референс** — читать при написании своего, код не копировать;
- **не переносить**.

Колонка «Этап» — когда модуль понадобится (ARCHITECTURE.md, часть F).

## Агентный движок и LLM

| Донор | Решение | Куда | Этап | Что именно / что менять |
|---|---|---|---|---|
| `services/llm_client.py`: `_content_to_text`, `_part_to_tool_call`, `_parse_invoke_markup`, `_normalize_tool_calls`, `_normalize_message`, `_chunk_to_events` | **как есть** | `llm/normalize.py` | 1 | Чистые функции, переносятся с тестами. Покрыть юнит-тестами на реальных «кривых» ответах |
| `services/llm_client.py`: класс `LLM` (`generate`, `generate_stream`, `_payload`) | **доработать** | `llm/providers/openai_compatible.py`, `llm/gateway.py` | 1 | async (`httpx.AsyncClient`), таймауты вместо `timeout=None`, чтение `usage`/`cost`, fallback до первого токена, роли вместо одной модели, убрать захардкоженные `HTTP-Referer`/`X-Title` «CrewAI Hub» |
| `services/llm_client.py`: `_resolve_free_model`, `_DEAD_FREE_IDS` | **не переносить** | — | — | Псевдомодель `openrouter/free` с выбором «первой попавшейся» заменяется реестром моделей и ролями |
| `routers/chat.py`: `_call_llm_tool_loop` | **доработать** | `agent/runtime.py` | 1 | Сохранить: накопление `tool_call_part` по `index`, порядок tool-сообщений, событие `tool_call started/done` с `run_id`. Добавить: бюджет хода, `Policy.evaluate`, `ToolHub.invoke` вместо if/elif, async, persisted steps, отмену |
| `routers/chat.py`: `_run_worker` + очередь событий `run_agent` | **референс** | `agent/runtime.py` (делегирование Research) | 6 | Паттерн мультиплексирования событий субагентов с `parent_tool`/`run_id` → `asyncio.Queue` + `TaskGroup` |
| `routers/chat.py`: диспетчер инструментов (if/elif, стр. ~1633–1748) | **не переносить** | — | — | Заменяется реестром ToolSpec |
| `routers/chat.py`: `_handle_loop_event` | **доработать** | `agent/runtime.py` / `agent/events.py` | 1 | Защита от зацикливания токенов (повтор хвоста ×3 в окне 600 символов) — сохранить. Сбор `agent_runs` — переписать под Run/Step |
| `routers/chat.py`: `_build_plan`, `_build_agent_team`, `_execute_agent_team`, `_should_plan` | **референс** | `agent/research/` | 6 | Идея планирования шагов полезна для Research; эвристика `_should_plan` и «команды агентов» не переносятся |
| `routers/chat.py`: события `plan`/`step_start`/`step_done`/`token`/`reasoning`/`error`/`done` | **как есть** (семантика) | `agent/events.py`, протокол `/ws/session` | 1 | Формализовать Pydantic-схемами, добавить `seq`, `run_id` |
| `routers/chat.py`: `SYSTEM_PROMPT` | **доработать** | `agent/prompts/*.md` | 1 | Разбить на файлы по блокам; убрать список инструментов (схемы и так передаются), убрать «защиту от инъекций» как текст-гарантию (её заменяет Policy); сохранить правила про память в 3-м лице и «не говори „сделал“, не вызвав инструмент» |
| `routers/chat.py`: `_is_save_refusal`, `_is_explicit_save_request`, `_sanitize_user_text`, `_build_tech_brief`, `_attach_tech_brief` | **не переносить** | — | — | Костыли под слабые модели (ADR-002). Вернуть точечно по результатам evals |
| `routers/chat.py`: `_expand_skill_command` (`/skill-name args`) | **как есть** | `agent/context.py` | 2 | Слэш-команды skills |
| `services/crew_service.py`: `run_agent_turn` | **референс** | `agent/research/` | 6 | Нестриминговый цикл с `max_iter` и принудительным финальным ответом — образец для субагента |
| `services/crew_service.py`: `BaseTool.to_function_schema` | **референс** | `tools/spec.py` | 2 | → ToolSpec |
| `services/crew_service.py`: `Agent`, `Task`, `Crew`, иерархический процесс | **не переносить** | — | — | Экипажи → workflows (этап 7) |
| `services/tool_executor.py` (эфемерные агенты) | **не переносить** | — | — | Заменяется субагентом Research |
| `database.py`: `build_datetime_context` | **как есть** | `agent/context.py` | 1 | Русская дата/время для промпта; таймзона — из настроек пользователя, а не сервера |

## Инструменты

| Донор | Решение | Куда | Этап | Что менять |
|---|---|---|---|---|
| `services/file_tools.py`: `_resolve_safe`, `_is_text_file`, лимиты, `_read_pdf_text`, `_read_docx_text` | **как есть** | `tools/builtin/files.py` | 1 | Корень workspace — из конфига, без Flask `current_app` и списка путей Android |
| `services/file_tools.py`: 11 классов инструментов | **доработать** | `tools/builtin/files.py` | 1–2 | → ToolSpec с риском: list/read/info/search — L0; write/append/create_dir/copy/rename — L1–L2; delete_file/delete_directory — L3 (через `.trash/`) |
| `services/web_search.py` | **доработать** | `tools/builtin/web.py` | 1 | Async. **Баг:** регулярка валидации запроса `^[\w\s\.\-:\(\)\%\"\/']+$` отбрасывает запросы с `,` `?` `!` `«»` `+` `&` — такой поиск молча возвращает `[]`. Скрейпинг DDG/Bing/News оставить fallback-ом; основной — SearXNG/API (этап 6) |
| `services/crew_service.py`: `_extract_text_from_url`, `ExtractTextFromUrlTool`, `ScrapeWebsiteTool` | **доработать** | `tools/builtin/web.py` | 1 | Объединить в один `web.fetch`; результат `untrusted` (taint) |
| `services/mcp_service.py` (ручной MCP-клиент, протокол 2025-06-18) | **референс** | `tools/providers/mcp.py` | 2 | Заменить официальным `mcp` SDK; stdio-серверы — в Docker |
| `mcp_adapter.py` | **не переносить** | — | — | |
| `services/skill_service.py`: `_parse_skill_md`, `install_skill`, `list_skills` | **доработать** | `tools/skills.py` | 2 | Async-загрузка, версии, проверка содержимого при установке из GitHub |
| `services/custom_tools.py` (`exec` LLM-кода в процессе) | **не переносить** | — | — | Уязвимость S2. Концепция → `python.run` в sandbox-контейнере (этап 2) |
| `services/app_builder_service.py`, `jsx_compiler.py`, `react_runtime.js` | **не переносить** | — | — | Не функция ассистента |
| `routers/chat.py`: `_calendar_tool_read/_create` + `CalendarSync.kt` | **доработать** | `tools/providers/device.py` + клиент | 8 (до этого — Google Calendar на этапе 7) | Device Node RPC; Kotlin-логику `CalendarContract` перенести в новый клиент |
| `routers/chat.py`: `_bash_tool_run` + `TermuxBridge.kt` | **доработать** | `tools/providers/device.py` + клиент | 8 | Всегда L3 (approval). Константы Termux `RUN_COMMAND` перенести как есть |

## Память, сводки, планировщик

| Донор | Решение | Куда | Этап | Что менять |
|---|---|---|---|---|
| `services/memory_service.py`: `_is_reflection_noise`, `_NOISE_RE_LIST`, `_SYSTEM_PROMPT_FRAGMENTS` | **доработать** | `memory/policy.py` | 3 | Фильтр «шума» и утечек промпта. Фрагменты привязаны к старому промпту — пересобрать под новые |
| `services/memory_service.py`: `to_third_person`, `_third_person_fallback` | **референс** | `memory/extract.py` | 3 | Нормализацию в 3-е лицо делает extract-вызов сам (в схеме ответа) |
| `services/memory_service.py`: `kind = fact/behavior`, `build_behavior_block` | **референс** | `memory/` | 3 | Идея `behavior`-правил сохраняется как `kind=behavior` |
| `services/memory_service.py`: `embed_text`, поиск, `_conflict_plan`, `find_duplicate` | **не переносить** | — | — | Хэш-«эмбеддинги», полный перебор, хардкод конфликтов (M1–M3) → Memory v2 |
| `services/memory_service.py`: `STOPWORDS` | **как есть** (при необходимости) | `memory/` | 3 | Только если понадобится вне Postgres FTS |
| `services/summary_service.py`: `_summarize_llm` (промпт), инкрементальность | **доработать** | `agent/context.py` | 1 | Async job вместо потока; роль `summarize` |
| `services/scheduler.py`: `compute_next_run`, `_local_to_utc_iso` | **референс** | `scheduler/` | 4 | Новый планировщик: Postgres, ретраи, восстановление (A7) |
| `services/encryption.py` | **не переносить** | — | — | Уязвимость S5 |
| `seed_data.py`, `routers/backup.py` | **не переносить** | — | — | |

## Android

| Донор | Решение | Куда | Этап |
|---|---|---|---|
| `ui/components/MarkdownText.kt` | **как есть** (кандидат) | новый клиент | 8 |
| `ui/theme/Theme.kt` | референс | новый клиент | 8 |
| `ui/screens/ChatScreen.kt` (карточки tool-вызовов, агентов, плана) | референс | новый клиент (идея карточек уже в веб-панели) | 8 |
| `CalendarSync.kt`, `TermuxBridge.kt` | доработать | Device Node в клиенте | 8 |
| `data/api/BackendApi.kt`, `service/*` (Chaquopy, foreground-сервер) | не переносить | — | — |

## Чек-лист «не повторить» (уязвимости прототипа)

- [ ] S1 — открытый CORS и API без аутентификации → auth устройств, сервер только в tailnet.
- [ ] S2 — `exec` LLM-кода в процессе → только sandbox-контейнер без сети и секретов.
- [ ] S3 — shell без подтверждения → `termux.run` всегда L3.
- [ ] S4 — защита от инъекций только промптом → Policy + taint + approvals.
- [ ] S5 — ключ шифрования рядом с шифротекстом → мастер-ключ в файле вне БД.
- [ ] S6 — цикл без лимитов → бюджет хода в runtime с первого коммита.
