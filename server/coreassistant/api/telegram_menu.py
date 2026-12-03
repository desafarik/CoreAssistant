"""Telegram menu commands that need other services (digest, tasks, smart home).

Answered by plain code — fast, free and predictable; the model is not involved.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from coreassistant.integrations.homeassistant import HAError, HANotConnected
from coreassistant.notify.telegram import Command, TelegramBot

MAX_TASKS = 20


def install(bot: TelegramBot, *, digest, tasks, home, tz, audit=None) -> None:
    async def today() -> str:
        title, body = await digest.build()
        return f"☀ {title}" + (f"\n\n{body}" if body else "")

    async def task_list() -> str:
        items = await tasks.list_items(status="open", limit=MAX_TASKS + 1)
        if not items:
            return "✅ Открытых задач нет."
        z = ZoneInfo(tz())
        now = datetime.now(z)
        lines = [f"📋 Открытые задачи{' (первые 20)' if len(items) > MAX_TASKS else ''}:"]
        for t in items[:MAX_TASKS]:
            due = ""
            if t.due_at:
                d = (t.due_at if t.due_at.tzinfo else t.due_at.replace(tzinfo=ZoneInfo("UTC"))
                     ).astimezone(z)
                due = f" — {'⚠ ' if d < now else ''}{d:%d.%m %H:%M}"
            lines.append(f"• {t.title}{due}")
        return "\n".join(lines)

    async def house():
        if not home.connected:
            return "🏠 Home Assistant не подключён (панель → Система → Home Assistant)."
        try:
            text, lights = await home.summary()
        except (HAError, HANotConnected) as e:
            return f"🏠 Home Assistant недоступен: {e}"
        buttons = [{"text": "🔄 Обновить", "data": "cmd:home_refresh"}]
        if lights:
            buttons.insert(0, {"text": f"💡 Выключить весь свет ({len(lights)})",
                               "data": "cmd:lights_off"})
        return text, buttons

    async def refresh() -> str:
        out = await house()
        text, buttons = out if isinstance(out, tuple) else (out, None)
        await bot.send_text(text, buttons)
        return "Обновлено"

    async def lights_off() -> str:
        _, lights = await home.summary()
        if not lights:
            return "Свет уже выключен"
        await home.call("light", "turn_off", lights)
        if audit:
            await audit.write("telegram", "tool_call", target="light.turn_off", status="done",
                              details={"entities": lights, "via": "telegram button"})
        return f"Выключено: {len(lights)}"

    bot.add_command("today", Command("☀ Дайджест: дела, встречи, почта", today, "☀ Сегодня"))
    bot.add_command("home", Command("🏠 Дом: температура, свет, двери", house, "🏠 Дом"))
    bot.add_command("tasks", Command("📋 Открытые задачи", task_list, "📋 Задачи"))
    bot.buttons.update({"lights_off": lights_off, "home_refresh": refresh})
