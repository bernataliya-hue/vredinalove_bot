"""Telegram task reminder bot with an admin menu and interactive deadline picker."""

from __future__ import annotations

import calendar
import logging
import os
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardRemove,
    Update,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO
)
log = logging.getLogger("task_bot")

TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = int(os.environ["ADMIN_ID"])
RECIPIENT_ID = int(os.environ["RECIPIENT_ID"])
DB_PATH = Path(os.environ.get("DATABASE_PATH", "data/tasks.sqlite3"))
DEFAULT_INTERVAL_MINUTES = int(os.environ.get("DEFAULT_INTERVAL_MINUTES", "1440"))
TIMEZONE = ZoneInfo(os.environ.get("TIMEZONE", "Europe/Moscow"))
MAX_INTERVAL_MINUTES = 525600

MONTH_NAMES = (
    "январь", "февраль", "март", "апрель", "май", "июнь",
    "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь",
)
WEEKDAY_NAMES = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
ADMIN_MENU = InlineKeyboardMarkup(
    [
        [InlineKeyboardButton("📝 Новое задание", callback_data="menu:new")],
        [InlineKeyboardButton("📋 Активные задания", callback_data="menu:tasks")],
    ]
)
CANCEL_KEYBOARD = InlineKeyboardMarkup(
    [[InlineKeyboardButton("❌ Отмена", callback_data="flow:cancel")]]
)


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=30)
    db.row_factory = sqlite3.Row
    return db


def init_db() -> None:
    with connect() as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT NOT NULL,
                interval_minutes INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                next_reminder_at TEXT NOT NULL,
                completed_at TEXT,
                deadline_at TEXT
            )"""
        )
        columns = {row["name"] for row in db.execute("PRAGMA table_info(tasks)")}
        if "deadline_at" not in columns:
            db.execute("ALTER TABLE tasks ADD COLUMN deadline_at TEXT")


def now() -> datetime:
    return datetime.now(timezone.utc)


def can_admin(update: Update) -> bool:
    return bool(update.effective_user and update.effective_user.id == ADMIN_ID)


def is_recipient(update: Update) -> bool:
    return bool(update.effective_user and update.effective_user.id == RECIPIENT_ID)


def fmt_interval(minutes: int) -> str:
    if minutes % (24 * 60) == 0:
        return f"{minutes // (24 * 60)} дн."
    if minutes % 60 == 0:
        return f"{minutes // 60} ч."
    return f"{minutes} мин."


def fmt_deadline(value: str | None) -> str:
    if not value:
        return "без дедлайна"
    dt = datetime.fromisoformat(value).astimezone(TIMEZONE)
    return dt.strftime("%d.%m.%Y в %H:%M")


def task_message(task: sqlite3.Row, *, is_new: bool = False) -> tuple[str, InlineKeyboardMarkup]:
    title = "🆕 Новое задание" if is_new else f"🔔 Напоминание о задании №{task['id']}"
    deadline = task["deadline_at"]
    deadline_line = f"\n\n⏰ Дедлайн: {fmt_deadline(deadline)}" if deadline else ""
    return (
        f"{title} №{task['id']}\n\n{task['text']}{deadline_line}",
        InlineKeyboardMarkup(
            [[InlineKeyboardButton("✅ Выполнено", callback_data=f"done:{task['id']}")]]
        ),
    )


def parse_interval(value: str) -> int:
    unit = value[-1:].lower()
    number = int(value[:-1])
    factor = {"m": 1, "h": 60, "d": 1440}.get(unit)
    if factor is None or number < 1:
        raise ValueError
    result = number * factor
    if result > MAX_INTERVAL_MINUTES:
        raise ValueError
    return result


def interval_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("30 минут", callback_data="flow:interval:30"),
                InlineKeyboardButton("1 час", callback_data="flow:interval:60"),
            ],
            [
                InlineKeyboardButton("3 часа", callback_data="flow:interval:180"),
                InlineKeyboardButton("6 часов", callback_data="flow:interval:360"),
            ],
            [
                InlineKeyboardButton("12 часов", callback_data="flow:interval:720"),
                InlineKeyboardButton("1 день", callback_data="flow:interval:1440"),
            ],
            [InlineKeyboardButton("Другой интервал", callback_data="flow:interval:custom")],
            [InlineKeyboardButton("❌ Отмена", callback_data="flow:cancel")],
        ]
    )


def deadline_choice_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📅 Выбрать дедлайн", callback_data="flow:deadline:choose")],
            [InlineKeyboardButton("Без дедлайна", callback_data="flow:deadline:none")],
            [InlineKeyboardButton("❌ Отмена", callback_data="flow:cancel")],
        ]
    )


def calendar_keyboard(draft: dict) -> InlineKeyboardMarkup:
    month = draft["calendar_month"]
    selected = draft.get("deadline_date")
    today = datetime.now(TIMEZONE).date()
    rows = [
        [
            InlineKeyboardButton("◀️", callback_data="calendar:prev"),
            InlineKeyboardButton(
                f"{MONTH_NAMES[month.month - 1].capitalize()} {month.year}",
                callback_data="calendar:noop",
            ),
            InlineKeyboardButton("▶️", callback_data="calendar:next"),
        ],
        [
            InlineKeyboardButton(day, callback_data="calendar:noop")
            for day in WEEKDAY_NAMES
        ],
    ]
    for week in calendar.monthcalendar(month.year, month.month):
        row = []
        for day_number in week:
            if day_number == 0:
                row.append(InlineKeyboardButton("·", callback_data="calendar:noop"))
                continue
            chosen = date(month.year, month.month, day_number)
            if chosen < today:
                label = f"·{day_number}"
                callback = "calendar:noop"
            else:
                label = f"✓{day_number}" if selected == chosen.isoformat() else str(day_number)
                callback = f"calendar:day:{chosen.isoformat()}"
            row.append(InlineKeyboardButton(label, callback_data=callback))
        rows.append(row)
    rows.append([InlineKeyboardButton("❌ Отмена", callback_data="flow:cancel")])
    return InlineKeyboardMarkup(rows)


def time_keyboard(draft: dict) -> InlineKeyboardMarkup:
    hour = int(draft["hour"])
    minute = int(draft["minute"])
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("◀️", callback_data="time:hour:-1"),
                InlineKeyboardButton(f"ЧАС  {hour:02d}", callback_data="calendar:noop"),
                InlineKeyboardButton("▶️", callback_data="time:hour:+1"),
            ],
            [
                InlineKeyboardButton("◀️", callback_data="time:minute:-5"),
                InlineKeyboardButton(f"МИН  {minute:02d}", callback_data="calendar:noop"),
                InlineKeyboardButton("▶️", callback_data="time:minute:+5"),
            ],
            [InlineKeyboardButton("✅ Подтвердить время", callback_data="time:confirm")],
            [
                InlineKeyboardButton("📅 Другая дата", callback_data="time:date"),
                InlineKeyboardButton("❌ Отмена", callback_data="flow:cancel"),
            ],
        ]
    )


async def prompt_deadline_choice(query) -> None:
    await query.edit_message_text(
        "Какой дедлайн установить?",
        reply_markup=deadline_choice_keyboard(),
    )


async def create_task(
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    interval: int,
    deadline_at: str | None,
) -> int:
    current = now()
    with connect() as db:
        cursor = db.execute(
            """INSERT INTO tasks
                (text, interval_minutes, created_at, next_reminder_at, deadline_at)
                VALUES (?, ?, ?, ?, ?)""",
            (
                text,
                interval,
                current.isoformat(),
                (current + timedelta(minutes=interval)).isoformat(),
                deadline_at,
            ),
        )
        task_id = cursor.lastrowid
        task = db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()

    try:
        message, markup = task_message(task, is_new=True)
        await context.bot.send_message(
            chat_id=RECIPIENT_ID,
            text=message,
            reply_markup=markup,
        )
    except Exception:
        log.exception("Could not deliver task %s; it remains saved", task_id)
    return task_id


async def begin_task(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["task_draft"] = {"step": "text"}
    await update.effective_message.reply_text(
        "Напиши текст задания. Чтобы прервать создание, нажми «Отмена» "
        "или отправь /cancel.",
        reply_markup=CANCEL_KEYBOARD,
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    uid = update.effective_user.id
    if uid == ADMIN_ID:
        # Remove the old persistent reply keyboard used by earlier bot versions.
        await update.message.reply_text(
            "Меню теперь находится под сообщением.",
            reply_markup=ReplyKeyboardRemove(),
        )
        await update.message.reply_text(
            "Привет! Выбери действие в меню ниже.\n\n"
            "Или используй команды: /add, /tasks, /delete ID.",
            reply_markup=ADMIN_MENU,
        )
    elif uid == RECIPIENT_ID:
        await update.message.reply_text(
            "Привет! Здесь будут появляться задания. Нажимай «Выполнено», "
            "когда закончишь — напоминания прекратятся."
        )
    else:
        await update.message.reply_text("Этот бот доступен только его участникам.")


async def my_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message and update.effective_user:
        await update.message.reply_text(f"Твой Telegram ID: {update.effective_user.id}")


async def add_task(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not can_admin(update):
        await update.message.reply_text("Добавлять задания может только администратор.")
        return
    raw = update.message.text.partition(" ")[2].strip()
    if not raw:
        await begin_task(update, context)
        return

    interval = DEFAULT_INTERVAL_MINUTES
    if "|" in raw:
        raw, interval_text = (part.strip() for part in raw.rsplit("|", 1))
        try:
            interval = parse_interval(interval_text)
        except (ValueError, IndexError):
            await update.message.reply_text("Период задаётся как 30m, 6h или 1d.")
            return
    if not raw:
        await update.message.reply_text("Напиши текст задания после /add.")
        return

    task_id = await create_task(context, raw, interval, None)
    await update.message.reply_text(
        f"Задание №{task_id} добавлено. Напоминание каждые {fmt_interval(interval)}.",
        reply_markup=ADMIN_MENU,
    )


async def list_tasks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not can_admin(update):
        await update.message.reply_text("Список заданий доступен только администратору.")
        return
    await send_active_tasks(context, update.effective_chat.id)


async def send_active_tasks(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> None:
    with connect() as db:
        tasks = db.execute(
            """SELECT id, text, interval_minutes, deadline_at FROM tasks
               WHERE completed_at IS NULL ORDER BY id"""
        ).fetchall()
    if not tasks:
        await context.bot.send_message(
            chat_id,
            "Активных заданий пока нет.",
            reply_markup=ADMIN_MENU,
        )
        return

    lines = []
    buttons = []
    for task in tasks:
        lines.append(
            f"№{task['id']} · каждые {fmt_interval(task['interval_minutes'])}"
            f" · дедлайн: {fmt_deadline(task['deadline_at'])}\n{task['text']}"
        )
        buttons.append(
            [InlineKeyboardButton(f"🗑 Удалить №{task['id']}", callback_data=f"delete:{task['id']}")]
        )
    await context.bot.send_message(
        chat_id,
        "Активные задания:\n\n" + "\n\n".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons),
    )


async def delete_task(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not can_admin(update):
        await update.message.reply_text("Удалять задания может только администратор.")
        return
    if len(context.args) != 1 or not context.args[0].isdigit():
        await update.message.reply_text("Формат: /delete ID")
        return
    with connect() as db:
        cursor = db.execute(
            "DELETE FROM tasks WHERE id = ? AND completed_at IS NULL",
            (int(context.args[0]),),
        )
    await update.message.reply_text(
        "Задание удалено." if cursor.rowcount else "Активное задание с таким ID не найдено.",
        reply_markup=ADMIN_MENU,
    )


async def mark_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    if not is_recipient(update):
        await query.answer("Отметить задание может только адресат.", show_alert=True)
        return
    await query.answer()
    try:
        task_id = int((query.data or "").split(":", 1)[1])
    except (ValueError, IndexError):
        return
    with connect() as db:
        cursor = db.execute(
            "UPDATE tasks SET completed_at = ? WHERE id = ? AND completed_at IS NULL",
            (now().isoformat(), task_id),
        )
        task = db.execute("SELECT text FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if cursor.rowcount:
        await query.edit_message_text(f"✅ Выполнено\n\n{task['text']}")
        try:
            await context.bot.send_message(ADMIN_ID, f"Задание №{task_id} отмечено выполненным.")
        except Exception:
            log.exception("Could not notify admin about completed task %s", task_id)
    else:
        await query.edit_message_text("Это задание уже закрыто или удалено.")


async def reminders(context: ContextTypes.DEFAULT_TYPE) -> None:
    current = now()
    with connect() as db:
        due = db.execute(
            "SELECT * FROM tasks WHERE completed_at IS NULL AND next_reminder_at <= ?",
            (current.isoformat(),),
        ).fetchall()
        for task in due:
            next_time = current + timedelta(minutes=task["interval_minutes"])
            db.execute(
                "UPDATE tasks SET next_reminder_at = ? WHERE id = ? AND completed_at IS NULL",
                (next_time.isoformat(), task["id"]),
            )
    for task in due:
        try:
            message, markup = task_message(task)
            await context.bot.send_message(RECIPIENT_ID, message, reply_markup=markup)
        except Exception:
            log.exception("Could not send reminder for task %s", task["id"])


async def handle_admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.text or not can_admin(update):
        return
    value = update.message.text.strip()
    if value.casefold() in {"отмена", "❌ отмена", "cancel"}:
        context.user_data.pop("task_draft", None)
        await update.message.reply_text("Создание задания отменено.", reply_markup=ADMIN_MENU)
        return

    draft = context.user_data.get("task_draft")
    if not draft:
        return

    if draft.get("step") == "text":
        if not value:
            await update.message.reply_text("Текст задания не должен быть пустым.")
            return
        draft["text"] = value
        draft["step"] = "interval"
        await update.message.reply_text(
            "Как часто напоминать, пока задание не выполнено?",
            reply_markup=interval_keyboard(),
        )
    elif draft.get("step") == "custom_interval":
        try:
            draft["interval"] = parse_interval(value)
        except (ValueError, IndexError):
            await update.message.reply_text(
                "Не распознал интервал. Напиши, например, 30m, 6h или 1d."
            )
            return
        draft["step"] = "deadline"
        await update.message.reply_text(
            "Теперь выбери дедлайн или создай задание без него.",
            reply_markup=deadline_choice_keyboard(),
        )


def move_calendar_month(current: date, delta: int) -> date:
    month_index = current.year * 12 + current.month - 1 + delta
    year, month_zero = divmod(month_index, 12)
    return date(year, month_zero + 1, 1)


def render_time_picker(draft: dict) -> str:
    selected = date.fromisoformat(draft["deadline_date"])
    return (
        f"📅 Дедлайн: {selected.strftime('%d.%m.%Y')}\n\n"
        f"Прокручивай часы и минуты стрелками:\n"
        f"       {draft['hour']:02d}:{draft['minute']:02d}"
    )


async def finish_draft(context: ContextTypes.DEFAULT_TYPE, draft: dict) -> int:
    task_id = await create_task(
        context,
        draft["text"],
        draft["interval"],
        draft.get("deadline_at"),
    )
    context.user_data.pop("task_draft", None)
    return task_id


async def handle_calendar_callback(query, context: ContextTypes.DEFAULT_TYPE, data: str) -> None:
    draft = context.user_data.get("task_draft")
    if not draft:
        await query.answer("Создание задания уже завершено.", show_alert=True)
        return
    if data in {"calendar:prev", "calendar:next"}:
        direction = -1 if data.endswith("prev") else 1
        draft["calendar_month"] = move_calendar_month(draft["calendar_month"], direction)
        await query.answer()
        await query.edit_message_reply_markup(reply_markup=calendar_keyboard(draft))
    elif data.startswith("calendar:day:"):
        selected = date.fromisoformat(data.split(":", 2)[2])
        if selected < datetime.now(TIMEZONE).date():
            await query.answer("Нельзя выбрать дату в прошлом.", show_alert=True)
            return
        draft["deadline_date"] = selected.isoformat()
        local_now = datetime.now(TIMEZONE)
        if selected == local_now.date():
            candidate = local_now + timedelta(minutes=5)
            if candidate.date() != selected:
                candidate = datetime.combine(selected, time(23, 59), tzinfo=TIMEZONE)
            draft["hour"] = candidate.hour
            draft["minute"] = candidate.minute
        else:
            draft["hour"] = 12
            draft["minute"] = 0
        await query.answer()
        await query.edit_message_text(
            render_time_picker(draft),
            reply_markup=time_keyboard(draft),
        )
    else:
        await query.answer()


async def handle_time_callback(query, context: ContextTypes.DEFAULT_TYPE, data: str) -> None:
    draft = context.user_data.get("task_draft")
    if not draft:
        await query.answer("Создание задания уже завершено.", show_alert=True)
        return
    if data == "time:date":
        draft["step"] = "deadline"
        selected = date.fromisoformat(draft["deadline_date"])
        draft["calendar_month"] = selected.replace(day=1)
        await query.answer()
        await query.edit_message_text(
            "Выбери дату дедлайна:",
            reply_markup=calendar_keyboard(draft),
        )
        return
    if data == "time:confirm":
        selected = date.fromisoformat(draft["deadline_date"])
        selected_time = time(draft["hour"], draft["minute"])
        deadline_local = datetime.combine(selected, selected_time, tzinfo=TIMEZONE)
        if deadline_local <= datetime.now(TIMEZONE):
            await query.answer(
                "Это время уже прошло. Прокрути часы или минуты вперёд.",
                show_alert=True,
            )
            return
        draft["deadline_at"] = deadline_local.astimezone(timezone.utc).isoformat()
        await query.answer()
        task_id = await finish_draft(context, draft)
        await query.edit_message_text(
            f"✅ Задание №{task_id} создано.\n"
            f"Дедлайн: {fmt_deadline(draft['deadline_at'])}\n"
            f"Напоминание каждые {fmt_interval(draft['interval'])}.",
            reply_markup=ADMIN_MENU,
        )
        return

    parts = data.split(":")
    if len(parts) == 3 and parts[1] == "hour":
        draft["hour"] = (int(draft["hour"]) + int(parts[2])) % 24
    elif len(parts) == 3 and parts[1] == "minute":
        draft["minute"] = (int(draft["minute"]) + int(parts[2])) % 60
    await query.answer()
    await query.edit_message_text(
        render_time_picker(draft),
        reply_markup=time_keyboard(draft),
    )


async def callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    data = query.data

    if data.startswith("done:"):
        await mark_done(update, context)
        return
    if data.startswith("delete:"):
        if not can_admin(update):
            await query.answer("Удалять задания может только администратор.", show_alert=True)
            return
        task_id = int(data.split(":", 1)[1])
        with connect() as db:
            cursor = db.execute(
                "DELETE FROM tasks WHERE id = ? AND completed_at IS NULL",
                (task_id,),
            )
        await query.answer("Удалено." if cursor.rowcount else "Задание уже закрыто.")
        await query.edit_message_reply_markup(reply_markup=None)
        return

    if not can_admin(update):
        await query.answer("Это меню доступно только администратору.", show_alert=True)
        return
    if data == "menu:new":
        context.user_data["task_draft"] = {"step": "text"}
        await query.answer()
        await context.bot.send_message(
            query.message.chat_id,
            "Напиши текст задания. Чтобы прервать создание, нажми «Отмена» "
            "или отправь /cancel.",
            reply_markup=CANCEL_KEYBOARD,
        )
    elif data == "menu:tasks":
        await query.answer()
        await send_active_tasks(context, query.message.chat_id)
    elif data == "flow:cancel":
        context.user_data.pop("task_draft", None)
        await query.answer()
        await query.edit_message_text(
            "Создание задания отменено.",
            reply_markup=ADMIN_MENU,
        )
    elif data == "flow:interval:custom":
        draft = context.user_data.get("task_draft")
        if not draft:
            await query.answer("Начни создание задания заново.", show_alert=True)
            return
        draft["step"] = "custom_interval"
        await query.answer()
        await query.edit_message_text(
            "Напиши интервал в формате 30m, 6h или 1d. "
            "Максимум — 365 дней.\n\nДля отмены отправь /cancel."
        )
    elif data.startswith("flow:interval:"):
        draft = context.user_data.get("task_draft")
        if not draft:
            await query.answer("Начни создание задания заново.", show_alert=True)
            return
        draft["interval"] = int(data.split(":")[2])
        draft["step"] = "deadline"
        await query.answer()
        await prompt_deadline_choice(query)
    elif data == "flow:deadline:none":
        draft = context.user_data.get("task_draft")
        if not draft or "text" not in draft or "interval" not in draft:
            await query.answer("Начни создание задания заново.", show_alert=True)
            return
        await query.answer()
        task_id = await finish_draft(context, draft)
        await query.edit_message_text(
            f"✅ Задание №{task_id} создано без дедлайна.\n"
            f"Напоминание каждые {fmt_interval(draft['interval'])}.",
            reply_markup=ADMIN_MENU,
        )
    elif data == "flow:deadline:choose":
        draft = context.user_data.get("task_draft")
        if not draft:
            await query.answer("Начни создание задания заново.", show_alert=True)
            return
        draft["calendar_month"] = datetime.now(TIMEZONE).date().replace(day=1)
        draft["step"] = "calendar"
        await query.answer()
        await query.edit_message_text(
            "Выбери дату дедлайна:",
            reply_markup=calendar_keyboard(draft),
        )
    elif data.startswith("calendar:"):
        await handle_calendar_callback(query, context, data)
    elif data.startswith("time:"):
        await handle_time_callback(query, context, data)
    else:
        await query.answer()


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("task_draft", None)
    if update.message:
        await update.message.reply_text("Создание задания отменено.", reply_markup=ADMIN_MENU)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Unhandled Telegram update error", exc_info=context.error)


async def register_bot_commands(application: Application) -> None:
    await application.bot.set_my_commands(
        [
            BotCommand("start", "Открыть меню"),
            BotCommand("add", "Создать задание"),
            BotCommand("tasks", "Активные задания"),
            BotCommand("delete", "Удалить задание по ID"),
            BotCommand("cancel", "Отменить создание задания"),
            BotCommand("id", "Показать Telegram ID"),
        ]
    )


def main() -> None:
    init_db()
    application = (
        Application.builder()
        .token(TOKEN)
        .post_init(register_bot_commands)
        .build()
    )
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("id", my_id))
    application.add_handler(CommandHandler("add", add_task))
    application.add_handler(CommandHandler("tasks", list_tasks))
    application.add_handler(CommandHandler("delete", delete_task))
    application.add_handler(CommandHandler("cancel", cancel_command))
    application.add_handler(CallbackQueryHandler(callback_router))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_admin_text))
    application.add_error_handler(on_error)
    if application.job_queue is None:
        raise RuntimeError("Install python-telegram-bot with the job-queue extra")
    application.job_queue.run_repeating(reminders, interval=60, first=10, name="reminders")
    application.run_polling(drop_pending_updates=False)


if __name__ == "__main__":
    main()
