"""Telegram bot for Nata's requests, reminders, and deadline changes."""

from __future__ import annotations

import calendar
import json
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
        [InlineKeyboardButton("📝 Попросить о помощи", callback_data="menu:new")],
        [InlineKeyboardButton("📋 Список просьб", callback_data="menu:requests")],
        [InlineKeyboardButton("💬 Написать Зае", callback_data="message:recipient")],
    ]
)
RECIPIENT_MENU = InlineKeyboardMarkup(
    [
        [InlineKeyboardButton("📝 Попросить о помощи", callback_data="menu:new")],
        [InlineKeyboardButton("📋 Список заданий", callback_data="menu:requests")],
        [InlineKeyboardButton("💬 Написать Нате", callback_data="message:admin")],
    ]
)
FLOW_CANCEL_KEYBOARD = InlineKeyboardMarkup(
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
                deadline_at TEXT,
                start_at TEXT,
                photo_ids TEXT NOT NULL DEFAULT '[]'
            )"""
        )
        columns = {row["name"] for row in db.execute("PRAGMA table_info(tasks)")}
        if "deadline_at" not in columns:
            db.execute("ALTER TABLE tasks ADD COLUMN deadline_at TEXT")
        if "requester_id" not in columns:
            db.execute("ALTER TABLE tasks ADD COLUMN requester_id INTEGER")
        if "assignee_id" not in columns:
            db.execute("ALTER TABLE tasks ADD COLUMN assignee_id INTEGER")
        if "start_at" not in columns:
            db.execute("ALTER TABLE tasks ADD COLUMN start_at TEXT")
        if "photo_ids" not in columns:
            db.execute("ALTER TABLE tasks ADD COLUMN photo_ids TEXT NOT NULL DEFAULT '[]'")
        db.execute(
            "UPDATE tasks SET requester_id = ?, assignee_id = ? "
            "WHERE requester_id IS NULL OR assignee_id IS NULL",
            (ADMIN_ID, RECIPIENT_ID),
        )


def now() -> datetime:
    return datetime.now(timezone.utc)


def can_admin(update: Update) -> bool:
    return bool(update.effective_user and update.effective_user.id == ADMIN_ID)


def is_recipient(update: Update) -> bool:
    return bool(update.effective_user and update.effective_user.id == RECIPIENT_ID)


def is_member(update: Update) -> bool:
    return can_admin(update) or is_recipient(update)


def partner_id(user_id: int) -> int:
    return RECIPIENT_ID if user_id == ADMIN_ID else ADMIN_ID


def person_name(user_id: int) -> str:
    return "Ната" if user_id == ADMIN_ID else "Зая"


def person_accusative(user_id: int) -> str:
    return "Нату" if user_id == ADMIN_ID else "Заю"


def person_dative(user_id: int) -> str:
    return "Нате" if user_id == ADMIN_ID else "Зае"


def person_genitive(user_id: int) -> str:
    return "Наты" if user_id == ADMIN_ID else "Заи"


def person_address(user_id: int) -> str:
    return "Ната" if user_id == ADMIN_ID else "Зай"


def menu_for(user_id: int) -> InlineKeyboardMarkup:
    return ADMIN_MENU if user_id == ADMIN_ID else RECIPIENT_MENU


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
    deadline = task["deadline_at"]
    requester_name = person_name(task["requester_id"])
    requester_thanks = "благодарна" if task["requester_id"] == ADMIN_ID else "благодарен"
    deadline_line = (
        f"\n\n🗓 Хорошо бы до {fmt_deadline(deadline)}."
        if deadline
        else f"\n\n🗓 Когда будет удобно — буду очень {requester_thanks} 💛"
    )
    intro = (
        f"💌 {person_address(task['assignee_id'])}, {requester_name} просит тебя о помощи:"
        if is_new else f"💛 Напоминание от {requester_name}:"
    )
    thanks = "Спасибо тебе заранее 🥰" if is_new else f"Буду очень {requester_thanks} 🥰"
    text = f"{intro}\n\n{task['text']}{deadline_line}\n\n{thanks}"
    start_at = task["start_at"] if "start_at" in task.keys() else None
    if start_at:
        text = f"{text}\n\n▶️ Начать можно с {fmt_deadline(start_at)}."
    quick_snoozes = [60, 180, 360, 720, 1440]
    return (
        text,
        InlineKeyboardMarkup(
            [[
                InlineKeyboardButton("✅ Сделано", callback_data=f"done:{task['id']}"),
                InlineKeyboardButton("⏰ Отложить", callback_data=f"snooze:{task['id']}"),
            ]] + [[InlineKeyboardButton(
                f"⏳ +{fmt_interval(minutes)}", callback_data=f"snoozequick:{task['id']}:{minutes}"
            ) for minutes in quick_snoozes[:2]], [InlineKeyboardButton(
                f"⏳ +{fmt_interval(minutes)}", callback_data=f"snoozequick:{task['id']}:{minutes}"
            ) for minutes in quick_snoozes[2:4]], [InlineKeyboardButton(
                "⏳ +1 дн.", callback_data=f"snoozequick:{task['id']}:1440"
            )]]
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


def start_choice_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("▶️ Выбрать время начала", callback_data="flow:start:choose")],
        [InlineKeyboardButton("Начать можно сразу", callback_data="flow:start:none")],
        [InlineKeyboardButton("❌ Отмена", callback_data="flow:cancel")],
    ])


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
                InlineKeyboardButton("◀️", callback_data="time:minute:-15"),
                InlineKeyboardButton(f"МИН  {minute:02d}", callback_data="calendar:noop"),
                InlineKeyboardButton("▶️", callback_data="time:minute:+15"),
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


async def prompt_interval_choice(query) -> None:
    await query.edit_message_text(
        "Как часто напоминать, если задание ещё не выполнено?",
        reply_markup=interval_keyboard(),
    )


def task_created_text(requester_id: int, draft: dict) -> str:
    result = f"💌 Задание отправлено {person_dative(partner_id(requester_id))}."
    if draft.get("start_at"):
        result += f"\nНачать можно с {fmt_deadline(draft['start_at'])}."
    if draft.get("deadline_at"):
        result += f"\nДедлайн: {fmt_deadline(draft['deadline_at'])}."
    result += f"\nНапоминания — каждые {fmt_interval(draft['interval'])} 💛"
    return result


async def create_task(
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    interval: int,
    deadline_at: str | None,
    requester_id: int = ADMIN_ID,
    start_at: str | None = None,
    photo_ids: list[str] | None = None,
) -> int:
    current = now()
    assignee_id = partner_id(requester_id)
    with connect() as db:
        cursor = db.execute(
            """INSERT INTO tasks
                (text, interval_minutes, created_at, next_reminder_at, deadline_at,
                 requester_id, assignee_id, start_at, photo_ids)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                text,
                interval,
                current.isoformat(),
                max(current + timedelta(minutes=interval),
                    datetime.fromisoformat(start_at).astimezone(timezone.utc) if start_at else current).isoformat(),
                deadline_at,
                requester_id,
                assignee_id,
                start_at,
                json.dumps(photo_ids or []),
            ),
        )
        task_id = cursor.lastrowid
        task = db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()

    try:
        message, markup = task_message(task, is_new=True)
        await context.bot.send_message(
            chat_id=assignee_id,
            text=message,
            reply_markup=markup,
        )
        for photo_id in photo_ids or []:
            await context.bot.send_photo(chat_id=assignee_id, photo=photo_id)
    except Exception:
        log.exception("Could not deliver request; it remains saved")
    return task_id


async def begin_task(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["request_flow"] = {
        "kind": "create", "step": "text", "requester_id": update.effective_user.id
    }
    await send_creation_text_prompt(context, update.effective_chat.id)


async def send_creation_text_prompt(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int
) -> None:
    # Send a normal prompt: ForceReply makes Telegram show a quoted reply to
    # the previous message, which is confusing for this menu action.
    await context.bot.send_message(
        chat_id,
        f"Напиши, пожалуйста, о чём попросить {person_accusative(partner_id(chat_id))}. "
        "К заданию можно добавить до 10 фотографий.\n"
        "Если передумал(а), нажми кнопку отмены в следующем сообщении.",
    )
    await context.bot.send_message(
        chat_id, "Отменить создание задания:", reply_markup=FLOW_CANCEL_KEYBOARD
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
            "Привет, Ната 💛 Здесь можно попросить Заю о помощи или посмотреть задания.\n\n"
            "Или используй команды: /add, /requests.",
            reply_markup=ADMIN_MENU,
        )
    elif uid == RECIPIENT_ID:
        await update.message.reply_text(
            "Привет, Зая! Здесь будут появляться просьбы Наты. "
            "Ты тоже можешь попросить Нату о помощи 💛",
            reply_markup=RECIPIENT_MENU,
        )
    else:
        await update.message.reply_text("Этот бот доступен только его участникам.")


async def my_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message and update.effective_user:
        await update.message.reply_text(f"Твой Telegram ID: {update.effective_user.id}")


async def add_task(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not is_member(update):
        await update.message.reply_text("Эта команда доступна только Нате и Зае.")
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
        await update.message.reply_text("Напиши текст просьбы после /add.")
        return

    requester_id = update.effective_user.id
    task_id = await create_task(context, raw, interval, None, requester_id)
    assignee = person_dative(partner_id(requester_id))
    await update.message.reply_text(
        f"💌 Задание отправлено {assignee}. Напоминания будут приходить "
        f"каждые {fmt_interval(interval)}.",
        reply_markup=menu_for(requester_id),
    )


async def list_requests(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    uid = update.effective_user.id if update.effective_user else None
    if uid not in {ADMIN_ID, RECIPIENT_ID}:
        await update.message.reply_text("Этот список доступен только Нате и Зае.")
        return
    await send_active_requests(context, update.effective_chat.id, uid)


async def send_active_requests(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, viewer_id: int
) -> None:
    with connect() as db:
        tasks = db.execute(
            """SELECT id, text, interval_minutes, deadline_at, start_at, requester_id, assignee_id FROM tasks
               WHERE completed_at IS NULL AND (requester_id = ? OR assignee_id = ?)
               ORDER BY id""",
            (viewer_id, viewer_id),
        ).fetchall()
    if not tasks:
        await context.bot.send_message(
            chat_id,
            "Сейчас активных просьб нет — можно немного отдохнуть 💛",
            reply_markup=menu_for(viewer_id),
        )
        return

    lines = []
    seen_sections = set()
    buttons = []
    for task in tasks:
        deadline = fmt_deadline(task["deadline_at"])
        short_text = task["text"][:16] + ("…" if len(task["text"]) > 16 else "")
        assignee_name = person_name(task["assignee_id"])
        if task["assignee_id"] == viewer_id:
            section = "Вот, что тебе нужно сделать:"
        elif task["assignee_id"] == RECIPIENT_ID:
            section = "Вот, что ему осталось сделать:"
        else:
            section = "Вот, что ей осталось сделать:"
        if section not in seen_sections:
            lines.append(section)
            seen_sections.add(section)
        start_at = fmt_deadline(task["start_at"]) if task["start_at"] else "можно начинать сразу"
        lines.append(f"• Кто сделает: {assignee_name}\n  {task['text']}\n  ▶️ Начало: {start_at}\n  🗓 Дедлайн: {deadline}")
        if task["assignee_id"] == viewer_id:
            buttons.append([
                InlineKeyboardButton(f"✅ Сделано: {short_text}", callback_data=f"done:{task['id']}"),
                InlineKeyboardButton(f"⏰ Отложить: {short_text}", callback_data=f"snooze:{task['id']}"),
            ])
            buttons.append([
                InlineKeyboardButton("+1 ч", callback_data=f"snoozequick:{task['id']}:60"),
                InlineKeyboardButton("+3 ч", callback_data=f"snoozequick:{task['id']}:180"),
                InlineKeyboardButton("+6 ч", callback_data=f"snoozequick:{task['id']}:360"),
                InlineKeyboardButton("+12 ч", callback_data=f"snoozequick:{task['id']}:720"),
                InlineKeyboardButton("+1 д", callback_data=f"snoozequick:{task['id']}:1440"),
            ])
        elif task["requester_id"] == viewer_id:
            buttons.append([InlineKeyboardButton(f"🗑 Снять: {short_text}", callback_data=f"cancel:{task['id']}")])
    await context.bot.send_message(
        chat_id, "\n\n".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons + [[InlineKeyboardButton(
            "💬 Написать Зае" if viewer_id == ADMIN_ID else "💬 Написать Нате",
            callback_data="message:recipient" if viewer_id == ADMIN_ID else "message:admin",
        )]]),
    )


async def mark_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    try:
        task_id = int((query.data or "").split(":", 1)[1])
    except (ValueError, IndexError):
        return
    with connect() as db:
        task = db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not task or not update.effective_user or task["assignee_id"] != update.effective_user.id:
            await query.answer("Отметить выполнение может только исполнитель.", show_alert=True)
            return
        cursor = db.execute(
            "UPDATE tasks SET completed_at = ? WHERE id = ? AND completed_at IS NULL",
            (now().isoformat(), task_id),
        )
    await query.answer()
    if cursor.rowcount:
        executor = person_name(task["assignee_id"])
        await query.edit_message_text(f"Спасибо, {executor}! Задание выполнено 💛")
        try:
            completion_verb = "выполнила" if task["assignee_id"] == ADMIN_ID else "выполнил"
            await context.bot.send_message(
                task["requester_id"],
                f"🥰 {executor} {completion_verb} твоё задание:\n\n{task['text']}\n\nСпасибо! 💛",
            )
        except Exception:
            log.exception("Could not notify the requester that the task was completed")
    else:
        await query.edit_message_text("Эта просьба уже выполнена или больше не активна 💛")


async def snooze_request(
    context: ContextTypes.DEFAULT_TYPE, request_id: int, deadline_at: str
) -> sqlite3.Row | None:
    with connect() as db:
        request = db.execute(
            "SELECT * FROM tasks WHERE id = ? AND completed_at IS NULL",
            (request_id,),
        ).fetchone()
        if not request:
            return None
        db.execute(
            "UPDATE tasks SET deadline_at = ?, next_reminder_at = ? "
            "WHERE id = ? AND completed_at IS NULL",
            (deadline_at, deadline_at, request_id),
        )

    try:
        move_verb = "перенесла" if request["assignee_id"] == ADMIN_ID else "перенёс"
        await context.bot.send_message(
            request["requester_id"],
            f"💌 {person_name(request['assignee_id'])} {move_verb} твоё задание:\n\n{request['text']}\n\n"
            f"🗓 Новый срок: {fmt_deadline(deadline_at)}. "
            "Следующее напоминание придёт в это время 💛",
        )
    except Exception:
        log.exception("Could not notify the requester about a postponed task")
    return request


async def begin_snooze(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    try:
        request_id = int((query.data or "").split(":", 1)[1])
    except (ValueError, IndexError):
        await query.answer("Не получилось найти эту просьбу.", show_alert=True)
        return
    with connect() as db:
        request = db.execute(
            "SELECT id, assignee_id FROM tasks WHERE id = ? AND completed_at IS NULL",
            (request_id,),
        ).fetchone()
    if not request:
        await query.answer("Эта просьба уже не активна 💛", show_alert=True)
        return
    if not update.effective_user or request["assignee_id"] != update.effective_user.id:
        await query.answer("Отложить задание может только исполнитель.", show_alert=True)
        return

    today = datetime.now(TIMEZONE).date()
    flow = {
        "kind": "snooze",
        "step": "calendar",
        "request_id": request_id,
        "assignee_id": request["assignee_id"],
        "calendar_month": today.replace(day=1),
    }
    context.user_data["request_flow"] = flow
    await query.answer()
    await query.edit_message_text(
        f"Хорошо, {person_address(update.effective_user.id)} 💛 Выбери, когда напомнить об этом задании снова:",
        reply_markup=calendar_keyboard(flow),
    )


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
            await context.bot.send_message(task["assignee_id"], message, reply_markup=markup)
        except Exception:
            log.exception("Could not send reminder for a request")


async def handle_admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.text:
        return
    value = update.message.text.strip()
    if is_recipient(update) or can_admin(update):
        message_flow = context.user_data.get("message_flow")
        if message_flow:
            target_id = partner_id(update.effective_user.id)
            sender_name = person_name(update.effective_user.id)
            if value.casefold() in {"отмена", "❌ отмена", "cancel"}:
                context.user_data.pop("message_flow", None)
                await update.message.reply_text("Отправку сообщения отменила 💛")
                return
            context.user_data.pop("message_flow", None)
            await context.bot.send_message(
                target_id,
                f"💬 Сообщение от {sender_name}:\n\n{value}",
                reply_markup=menu_for(target_id),
            )
            try:
                await update.message.delete()
            except Exception:
                log.exception("Could not remove the delivered message from the sender's chat")
            await context.bot.send_message(
                update.effective_chat.id,
                "Сообщение отправлено 💛",
                reply_markup=menu_for(update.effective_user.id),
            )
            return
    if not is_member(update):
        return
    if value.casefold() in {"отмена", "❌ отмена", "cancel"}:
        context.user_data.pop("request_flow", None)
        await update.message.reply_text("Хорошо, отменил(а) задание 💛", reply_markup=menu_for(update.effective_user.id))
        return

    flow = context.user_data.get("request_flow")
    if (not flow or flow.get("kind") != "create"
            or flow.get("requester_id") != update.effective_user.id):
        return

    if flow.get("step") == "text":
        if not value:
            await update.message.reply_text(
                "Напиши, пожалуйста, текст просьбы 💛",
                reply_markup=FLOW_CANCEL_KEYBOARD,
            )
            return
        flow["text"] = value
        flow["step"] = "start"
        await update.message.reply_text(
            "Когда можно начать работу над заданием?",
            reply_markup=start_choice_keyboard(),
        )
    elif flow.get("step") == "custom_interval":
        try:
            flow["interval"] = parse_interval(value)
        except (ValueError, IndexError):
            await update.message.reply_text(
                "Не распознал интервал. Напиши, например, 30m, 6h или 1d.",
                reply_markup=FLOW_CANCEL_KEYBOARD,
            )
            return
        await finish_draft(context, flow)
        await update.message.reply_text(
            task_created_text(update.effective_user.id, flow),
            reply_markup=menu_for(update.effective_user.id),
        )


async def handle_admin_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.photo or not is_member(update):
        return
    flow = context.user_data.get("request_flow")
    if flow and flow.get("kind") == "create" and flow.get("requester_id") == update.effective_user.id:
        photo_ids = flow.setdefault("photo_ids", [])
        if len(photo_ids) >= 10:
            await update.message.reply_text("Можно добавить не больше 10 фотографий к заданию 💛")
            return
        photo_ids.append(update.message.photo[-1].file_id)
        caption = update.message.caption
        if caption and flow.get("step") == "text" and not flow.get("text"):
            flow["text"] = caption.strip()
            flow["step"] = "start"
            await update.message.reply_text(
                "Фото и описание добавлены 💛 Когда можно начать работу над заданием?",
                reply_markup=start_choice_keyboard(),
            )
        else:
            await update.message.reply_text(
                f"Фото добавлено ({len(photo_ids)}/10). Можешь прислать ещё или написать текст задания 💛",
                reply_markup=FLOW_CANCEL_KEYBOARD,
            )
        return
    if not context.user_data.get("message_flow"):
        return

    sender_id = update.effective_user.id
    target_id = partner_id(sender_id)
    sender_name = person_name(sender_id)
    caption = f"💬 Фото от {sender_name}"
    if update.message.caption:
        caption += f":\n\n{update.message.caption}"

    context.user_data.pop("message_flow", None)
    photo_id = update.message.photo[-1].file_id
    if len(caption) <= 1024:
        await context.bot.send_photo(
            chat_id=target_id,
            photo=photo_id,
            caption=caption,
            reply_markup=menu_for(target_id),
        )
    else:
        await context.bot.send_photo(
            chat_id=target_id,
            photo=photo_id,
            caption=f"💬 Фото от {sender_name}",
        )
        await context.bot.send_message(
            chat_id=target_id,
            text=update.message.caption,
            reply_markup=menu_for(target_id),
        )

    try:
        await update.message.delete()
    except Exception:
        log.exception("Could not remove the delivered photo from the sender's chat")
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text="Фото отправлено 💛",
        reply_markup=menu_for(sender_id),
    )


def move_calendar_month(current: date, delta: int) -> date:
    month_index = current.year * 12 + current.month - 1 + delta
    year, month_zero = divmod(month_index, 12)
    return date(year, month_zero + 1, 1)


def render_time_picker(draft: dict) -> str:
    selected = date.fromisoformat(draft["deadline_date"])
    label = ("Новый срок" if draft.get("kind") == "snooze" else
             "Время начала" if draft.get("calendar_field") == "start_at" else "Дедлайн")
    return (
        f"📅 {label}: {selected.strftime('%d.%m.%Y')}\n\n"
        f"Прокручивай часы и минуты стрелками:\n"
        f"       {draft['hour']:02d}:{draft['minute']:02d}"
    )


async def finish_draft(context: ContextTypes.DEFAULT_TYPE, draft: dict) -> int:
    task_id = await create_task(
        context,
        draft["text"],
        draft["interval"],
        draft.get("deadline_at"),
        draft.get("requester_id", ADMIN_ID),
        draft.get("start_at"),
        draft.get("photo_ids", []),
    )
    context.user_data.pop("request_flow", None)
    return task_id


async def handle_calendar_callback(query, context: ContextTypes.DEFAULT_TYPE, data: str) -> None:
    flow = context.user_data.get("request_flow")
    if not flow:
        await query.answer("Этот выбор уже завершён 💛", show_alert=True)
        return
    if data in {"calendar:prev", "calendar:next"}:
        direction = -1 if data.endswith("prev") else 1
        flow["calendar_month"] = move_calendar_month(flow["calendar_month"], direction)
        await query.answer()
        await query.edit_message_reply_markup(reply_markup=calendar_keyboard(flow))
    elif data.startswith("calendar:day:"):
        selected = date.fromisoformat(data.split(":", 2)[2])
        if selected < datetime.now(TIMEZONE).date():
            await query.answer("Нельзя выбрать дату в прошлом.", show_alert=True)
            return
        flow["deadline_date"] = selected.isoformat()
        local_now = datetime.now(TIMEZONE)
        if selected == local_now.date() and local_now.hour == 23:
            selected += timedelta(days=1)
            flow["deadline_date"] = selected.isoformat()
        flow["hour"] = (local_now.hour + 1) % 24
        flow["minute"] = 0
        flow["step"] = "time"
        await query.answer()
        await query.edit_message_text(
            render_time_picker(flow),
            reply_markup=time_keyboard(flow),
        )
    else:
        await query.answer()


async def handle_time_callback(query, context: ContextTypes.DEFAULT_TYPE, data: str) -> None:
    flow = context.user_data.get("request_flow")
    viewer_id = query.from_user.id
    if not flow:
        await query.answer("Этот выбор уже завершён 💛", show_alert=True)
        return
    if data == "time:date":
        flow["step"] = "calendar"
        selected = date.fromisoformat(flow["deadline_date"])
        flow["calendar_month"] = selected.replace(day=1)
        await query.answer()
        await query.edit_message_text(
            "Выбери дату нового срока:" if flow.get("kind") == "snooze"
            else "Выбери дату начала работы:" if flow.get("calendar_field") == "start_at"
            else "Выбери дату дедлайна:",
            reply_markup=calendar_keyboard(flow),
        )
        return
    if data == "time:confirm":
        selected = date.fromisoformat(flow["deadline_date"])
        selected_time = time(flow["hour"], flow["minute"])
        deadline_local = datetime.combine(selected, selected_time, tzinfo=TIMEZONE)
        if deadline_local <= datetime.now(TIMEZONE):
            await query.answer(
                "Это время уже прошло. Выбери время попозже 💛",
                show_alert=True,
            )
            return
        deadline_at = deadline_local.astimezone(timezone.utc).isoformat()
        if flow.get("kind") == "snooze":
            await query.answer()
            request = await snooze_request(context, flow["request_id"], deadline_at)
            context.user_data.pop("request_flow", None)
            if not request:
                await query.edit_message_text(
                    "Эта просьба уже не активна 💛",
                    reply_markup=menu_for(viewer_id),
                )
                return
            await query.edit_message_text(
                f"Хорошо, {person_address(viewer_id)} 💛 Напомню об этом задании "
                f"{fmt_deadline(deadline_at)}. Спасибо, что предупредил(а) 🥰",
                reply_markup=menu_for(viewer_id),
            )
        else:
            target_field = flow.get("calendar_field", "deadline_at")
            if (target_field == "start_at" and flow.get("deadline_at")
                    and datetime.fromisoformat(flow["deadline_at"]) <= datetime.fromisoformat(deadline_at)):
                await query.answer("Начало работы должно быть раньше дедлайна.", show_alert=True)
                return
            await query.answer()
            flow[target_field] = deadline_at
            if flow.get("calendar_field") == "start_at":
                flow["calendar_field"] = None
                flow["step"] = "deadline"
                await prompt_deadline_choice(query)
                return
            flow["step"] = "interval"
            await prompt_interval_choice(query)
            return
        return

    parts = data.split(":")
    if len(parts) == 3 and parts[1] == "hour":
        flow["hour"] = (int(flow["hour"]) + int(parts[2])) % 24
    elif len(parts) == 3 and parts[1] == "minute":
        current_quarter = (int(flow["minute"]) // 15) % 4
        flow["minute"] = ((current_quarter + int(parts[2]) // 15) % 4) * 15
    await query.answer()
    await query.edit_message_text(
        render_time_picker(flow),
        reply_markup=time_keyboard(flow),
    )


async def callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    data = query.data

    if data in {"message:admin", "message:recipient"}:
        if not is_member(update):
            await query.answer("Эта кнопка доступна только участникам бота.", show_alert=True)
            return
        context.user_data["message_flow"] = True
        await query.answer()
        await context.bot.send_message(
            query.message.chat_id,
            "Напиши сообщение или отправь фото:",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("❌ Отмена", callback_data="message:cancel")]]
            ),
        )
        return

    if data == "message:cancel":
        if not is_member(update):
            await query.answer("Эта кнопка доступна только участникам бота.", show_alert=True)
            return
        if not context.user_data.get("message_flow"):
            await query.answer("Отправка сообщения уже завершена.", show_alert=True)
            return
        context.user_data.pop("message_flow", None)
        await query.answer()
        await query.edit_message_text(
            "Отправку сообщения отменили 💛",
            reply_markup=menu_for(update.effective_user.id),
        )
        return

    if data.startswith("done:"):
        await mark_done(update, context)
        return
    if data.startswith("snooze:"):
        await begin_snooze(update, context)
        return
    if data.startswith("snoozequick:"):
        parts = data.split(":")
        try:
            task_id, minutes = int(parts[1]), int(parts[2])
        except (ValueError, IndexError):
            await query.answer("Не получилось отложить задание.", show_alert=True)
            return
        if minutes not in {60, 180, 360, 720, 1440}:
            await query.answer("Такой интервал недоступен.", show_alert=True)
            return
        with connect() as db:
            task = db.execute("SELECT * FROM tasks WHERE id = ? AND completed_at IS NULL", (task_id,)).fetchone()
            if not task or not update.effective_user or task["assignee_id"] != update.effective_user.id:
                await query.answer("Отложить задание может только исполнитель.", show_alert=True)
                return
            next_time = now() + timedelta(minutes=minutes)
            db.execute("UPDATE tasks SET next_reminder_at = ? WHERE id = ?", (next_time.isoformat(), task_id))
        await query.answer(f"Напомню через {fmt_interval(minutes)} 💛")
        try:
            await context.bot.send_message(
                task["requester_id"],
                f"💌 {person_name(task['assignee_id'])} отложил(а) задание:\n\n{task['text']}\n\n"
                f"Следующее напоминание — {fmt_deadline(next_time.isoformat())} 💛",
            )
        except Exception:
            log.exception("Could not notify requester about a postponed reminder")
        await query.edit_message_reply_markup(reply_markup=None)
        return
    if data.startswith("cancel:"):
        request_id = int(data.split(":", 1)[1])
        with connect() as db:
            task = db.execute(
                "SELECT requester_id, assignee_id FROM tasks WHERE id = ?",
                (request_id,),
            ).fetchone()
            if not task or not update.effective_user or task["requester_id"] != update.effective_user.id:
                await query.answer("Снять задание может только автор просьбы.", show_alert=True)
                return
            cursor = db.execute(
                "DELETE FROM tasks WHERE id = ? AND completed_at IS NULL",
                (request_id,),
            )
        if cursor.rowcount:
            await context.bot.send_message(
                chat_id=task["assignee_id"],
                text=f"Просьба от {person_genitive(task['requester_id'])} отменена 💛",
            )
        await query.answer("Убрала 💛" if cursor.rowcount else "Просьба уже не активна.")
        await query.edit_message_text(f"{person_name(update.effective_user.id)} убрал(а) задание из списка 💛")
        await send_active_requests(context, query.message.chat_id, update.effective_user.id)
        return

    if data == "menu:requests":
        viewer_id = update.effective_user.id if update.effective_user else None
        if viewer_id not in {ADMIN_ID, RECIPIENT_ID}:
            await query.answer("Этот список доступен только Нате и Зае.", show_alert=True)
            return
        await query.answer()
        await send_active_requests(context, query.message.chat_id, viewer_id)
        return

    if data == "flow:cancel":
        flow = context.user_data.get("request_flow")
        allowed = bool(
            flow
            and (
                (flow.get("kind") == "create" and update.effective_user
                 and flow.get("requester_id") == update.effective_user.id)
                or (flow.get("kind") == "snooze" and update.effective_user
                    and flow.get("assignee_id") == update.effective_user.id)
            )
        )
        if not allowed:
            await query.answer("Эту операцию нельзя отменить из этого аккаунта.", show_alert=True)
            return
        context.user_data.pop("request_flow", None)
        await query.answer()
        await query.edit_message_text(
            "Хорошо, отменила 💛",
            reply_markup=menu_for(update.effective_user.id),
        )
        return

    if data.startswith(("calendar:", "time:")):
        flow = context.user_data.get("request_flow")
        allowed = bool(
            flow
            and (
                (flow.get("kind") == "create" and update.effective_user
                 and flow.get("requester_id") == update.effective_user.id)
                or (flow.get("kind") == "snooze" and update.effective_user
                    and flow.get("assignee_id") == update.effective_user.id)
            )
        )
        if not allowed:
            await query.answer("Этот выбор доступен только участнику просьбы.", show_alert=True)
            return
        if data.startswith("calendar:"):
            await handle_calendar_callback(query, context, data)
        else:
            await handle_time_callback(query, context, data)
        return

    if not is_member(update):
        await query.answer("Это меню доступно только участникам 💛", show_alert=True)
        return
    if data == "menu:new":
        context.user_data["request_flow"] = {
            "kind": "create", "step": "text", "requester_id": update.effective_user.id
        }
        await query.answer()
        await send_creation_text_prompt(context, query.message.chat_id)
    elif data == "flow:interval:custom":
        flow = context.user_data.get("request_flow")
        if (not flow or flow.get("kind") != "create"
                or flow.get("requester_id") != update.effective_user.id):
            await query.answer("Начни создание просьбы заново 💛", show_alert=True)
            return
        flow["step"] = "custom_interval"
        await query.answer()
        await query.edit_message_text(
            "Напиши интервал в формате 30m, 6h или 1d. "
            "Максимум — 365 дней.",
            reply_markup=FLOW_CANCEL_KEYBOARD,
        )
    elif data.startswith("flow:interval:"):
        flow = context.user_data.get("request_flow")
        if (not flow or flow.get("kind") != "create"
                or flow.get("requester_id") != update.effective_user.id):
            await query.answer("Начни создание просьбы заново 💛", show_alert=True)
            return
        flow["interval"] = int(data.split(":")[2])
        await query.answer()
        await finish_draft(context, flow)
        await query.edit_message_text(
            task_created_text(update.effective_user.id, flow),
            reply_markup=menu_for(update.effective_user.id),
        )
    elif data == "flow:start:choose":
        flow = context.user_data.get("request_flow")
        if (not flow or flow.get("kind") != "create" or
                flow.get("requester_id") != update.effective_user.id):
            await query.answer("Начни создание задания заново 💛", show_alert=True)
            return
        flow["calendar_field"] = "start_at"
        flow["calendar_month"] = datetime.now(TIMEZONE).date().replace(day=1)
        flow["step"] = "calendar"
        await query.answer()
        await query.edit_message_text("Когда можно начать работу над заданием?", reply_markup=calendar_keyboard(flow))
    elif data == "flow:start:none":
        flow = context.user_data.get("request_flow")
        if (not flow or flow.get("kind") != "create" or
                flow.get("requester_id") != update.effective_user.id):
            await query.answer("Начни создание задания заново 💛", show_alert=True)
            return
        await query.answer()
        flow["step"] = "deadline"
        await prompt_deadline_choice(query)
    elif data == "flow:deadline:none":
        flow = context.user_data.get("request_flow")
        if (not flow or flow.get("kind") != "create"
                or flow.get("requester_id") != update.effective_user.id
                or "text" not in flow):
            await query.answer("Начни создание просьбы заново 💛", show_alert=True)
            return
        await query.answer()
        flow["step"] = "interval"
        await prompt_interval_choice(query)
    elif data == "flow:deadline:choose":
        flow = context.user_data.get("request_flow")
        if (not flow or flow.get("kind") != "create"
                or flow.get("requester_id") != update.effective_user.id):
            await query.answer("Начни создание просьбы заново 💛", show_alert=True)
            return
        flow["calendar_month"] = datetime.now(TIMEZONE).date().replace(day=1)
        flow["calendar_field"] = "deadline_at"
        flow["step"] = "calendar"
        await query.answer()
        await query.edit_message_text(
            "Выбери, пожалуйста, дату, к которой будет хорошо успеть:",
            reply_markup=calendar_keyboard(flow),
        )
    else:
        await query.answer()


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    flow = context.user_data.get("request_flow")
    allowed = bool(
        flow
        and (
            (flow.get("kind") == "create" and update.effective_user
             and flow.get("requester_id") == update.effective_user.id)
            or (flow.get("kind") == "snooze" and update.effective_user
                and flow.get("assignee_id") == update.effective_user.id)
        )
    )
    if not allowed:
        await update.message.reply_text("Сейчас нечего отменять 💛")
        return
    context.user_data.pop("request_flow", None)
    await update.message.reply_text(
        "Хорошо, отменила 💛",
        reply_markup=menu_for(update.effective_user.id),
    )


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Unhandled Telegram update error", exc_info=context.error)


async def register_bot_commands(application: Application) -> None:
    await application.bot.set_my_commands(
        [
            BotCommand("start", "Открыть меню"),
            BotCommand("add", "Создать просьбу"),
            BotCommand("requests", "Посмотреть активные просьбы"),
            BotCommand("cancel", "Отменить действие"),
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
    application.add_handler(CommandHandler("requests", list_requests))
    application.add_handler(CommandHandler("cancel", cancel_command))
    application.add_handler(CallbackQueryHandler(callback_router))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_admin_text))
    application.add_handler(MessageHandler(filters.PHOTO, handle_admin_photo))
    application.add_error_handler(on_error)
    if application.job_queue is None:
        raise RuntimeError("Install python-telegram-bot with the job-queue extra")
    application.job_queue.run_repeating(reminders, interval=60, first=10, name="reminders")
    application.run_polling(drop_pending_updates=False)


if __name__ == "__main__":
    main()
