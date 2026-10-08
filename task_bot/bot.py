"""Telegram bot for Nata's requests, reminders, and deadline changes."""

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
    ForceReply,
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
        [InlineKeyboardButton("📋 Просьбы Наты", callback_data="menu:requests")],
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
    deadline = task["deadline_at"]
    deadline_line = (
        f"\n\n🗓 Хорошо бы до {fmt_deadline(deadline)}."
        if deadline
        else "\n\n🗓 Когда будет удобно — буду очень благодарна 💛"
    )
    if is_new:
        text = (
            "💌 Зай, Ната просит тебя о помощи:\n\n"
            f"{task['text']}{deadline_line}\n\nСпасибо тебе заранее 🥰"
        )
    else:
        text = (
            "💛 Маленькое напоминание от Наты:\n\n"
            f"{task['text']}{deadline_line}\n\nБуду очень благодарна, Зай 🥰"
        )
    return (
        text,
        InlineKeyboardMarkup(
            [[
                InlineKeyboardButton("✅ Сделано", callback_data=f"done:{task['id']}"),
                InlineKeyboardButton("⏰ Отложить", callback_data=f"snooze:{task['id']}"),
            ]]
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
        log.exception("Could not deliver request; it remains saved")
    return task_id


async def begin_task(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["request_flow"] = {"kind": "create", "step": "text"}
    await send_creation_text_prompt(context, update.effective_chat.id)


async def send_creation_text_prompt(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int
) -> None:
    # ForceReply and inline keyboards are separate Telegram reply-markup types,
    # so show the cancel button immediately before the focused text prompt.
    await context.bot.send_message(
        chat_id,
        "Если передумала, можно отменить создание кнопкой ниже.",
        reply_markup=FLOW_CANCEL_KEYBOARD,
    )
    await context.bot.send_message(
        chat_id,
        "Напиши, пожалуйста, о чём попросить Заю.",
        reply_markup=ForceReply(input_field_placeholder="Текст просьбы"),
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
            "Привет, Ната 💛 Кого сегодня попросим о помощи?\n\n"
            "Или используй команды: /add, /requests.",
            reply_markup=ADMIN_MENU,
        )
    elif uid == RECIPIENT_ID:
        await update.message.reply_text(
            "Привет, Зая! Здесь будут появляться просьбы Наты. "
            "Спасибо, что помогаешь 💛",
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
    if not can_admin(update):
        await update.message.reply_text("Эта команда доступна только Нате.")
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

    task_id = await create_task(context, raw, interval, None)
    await update.message.reply_text(
        f"💌 Просьба отправлена Зае. Напоминания будут приходить "
        f"каждые {fmt_interval(interval)}.",
        reply_markup=ADMIN_MENU,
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
            """SELECT id, text, interval_minutes, deadline_at FROM tasks
               WHERE completed_at IS NULL ORDER BY id"""
        ).fetchall()
    if not tasks:
        await context.bot.send_message(
            chat_id,
            "Сейчас активных просьб нет — можно немного отдохнуть 💛",
            reply_markup=ADMIN_MENU if viewer_id == ADMIN_ID else RECIPIENT_MENU,
        )
        return

    lines = ["Вот, что тебе нужно сделать:" if viewer_id == RECIPIENT_ID
             else "Вот, что ему осталось сделать:"]
    buttons = []
    for task in tasks:
        deadline = fmt_deadline(task["deadline_at"])
        short_text = task["text"][:16] + ("…" if len(task["text"]) > 16 else "")
        if viewer_id == RECIPIENT_ID:
            lines.append(f"• {task['text']}\n  🗓 Дедлайн: {deadline}")
            buttons.append([
                InlineKeyboardButton(f"✅ Сделано: {short_text}", callback_data=f"done:{task['id']}"),
                InlineKeyboardButton(f"⏰ Отложить: {short_text}", callback_data=f"snooze:{task['id']}"),
            ])
        else:
            lines.append(f"• {task['text']}\n  🗓 Дедлайн: {deadline}")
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
    if not is_recipient(update):
        await query.answer("Отметить выполнение может только Зая 💛", show_alert=True)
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
        await query.edit_message_text("Спасибо, Зай! Ты меня очень выручил 💛")
        try:
            await context.bot.send_message(
                ADMIN_ID,
                f"🥰 Зая выполнил твою просьбу:\n\n{task['text']}\n\nСпасибо ему! 💛",
            )
        except Exception:
            log.exception("Could not notify Nata that her request was completed")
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
        await context.bot.send_message(
            ADMIN_ID,
            f"💌 Зая перенёс твою просьбу:\n\n{request['text']}\n\n"
            f"🗓 Новый срок: {fmt_deadline(deadline_at)}. "
            "Следующее напоминание придёт в это время 💛",
        )
    except Exception:
        log.exception("Could not notify Nata about a postponed request")
    return request


async def begin_snooze(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    if not is_recipient(update):
        await query.answer("Отложить просьбу может только Зая 💛", show_alert=True)
        return
    try:
        request_id = int((query.data or "").split(":", 1)[1])
    except (ValueError, IndexError):
        await query.answer("Не получилось найти эту просьбу.", show_alert=True)
        return
    with connect() as db:
        request = db.execute(
            "SELECT id FROM tasks WHERE id = ? AND completed_at IS NULL",
            (request_id,),
        ).fetchone()
    if not request:
        await query.answer("Эта просьба уже не активна 💛", show_alert=True)
        return

    today = datetime.now(TIMEZONE).date()
    flow = {
        "kind": "snooze",
        "step": "calendar",
        "request_id": request_id,
        "calendar_month": today.replace(day=1),
    }
    context.user_data["request_flow"] = flow
    await query.answer()
    await query.edit_message_text(
        "Конечно, Зай 💛 Выбери, пожалуйста, когда напомнить об этой просьбе снова:",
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
            await context.bot.send_message(RECIPIENT_ID, message, reply_markup=markup)
        except Exception:
            log.exception("Could not send reminder for a request")


async def handle_admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.text:
        return
    value = update.message.text.strip()
    if is_recipient(update) or can_admin(update):
        message_flow = context.user_data.get("message_flow")
        if message_flow:
            target_id = ADMIN_ID if can_admin(update) else RECIPIENT_ID
            sender_name = "Наты" if can_admin(update) else "Заи"
            if value.casefold() in {"отмена", "❌ отмена", "cancel"}:
                context.user_data.pop("message_flow", None)
                await update.message.reply_text("Отправку сообщения отменила 💛")
                return
            context.user_data.pop("message_flow", None)
            await context.bot.send_message(
                target_id,
                f"💬 Сообщение от {sender_name}:\n\n{value}",
                reply_markup=RECIPIENT_MENU if can_admin(update) else ADMIN_MENU,
            )
            try:
                await update.message.delete()
            except Exception:
                log.exception("Could not remove the delivered message from the sender's chat")
            await context.bot.send_message(
                update.effective_chat.id,
                "Сообщение отправлено 💛",
                reply_markup=ADMIN_MENU if can_admin(update) else RECIPIENT_MENU,
            )
            return
    if not can_admin(update):
        return
    if value.casefold() in {"отмена", "❌ отмена", "cancel"}:
        context.user_data.pop("request_flow", None)
        await update.message.reply_text("Хорошо, отменила просьбу 💛", reply_markup=ADMIN_MENU)
        return

    flow = context.user_data.get("request_flow")
    if not flow or flow.get("kind") != "create":
        return

    if flow.get("step") == "text":
        if not value:
            await update.message.reply_text(
                "Напиши, пожалуйста, текст просьбы 💛",
                reply_markup=FLOW_CANCEL_KEYBOARD,
            )
            return
        flow["text"] = value
        flow["step"] = "interval"
        await update.message.reply_text(
            "Как часто мягко напоминать, если просьба ещё не выполнена?",
            reply_markup=interval_keyboard(),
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
        flow["step"] = "deadline"
        await update.message.reply_text(
            "Теперь выбери срок, к которому будет хорошо успеть, или оставь просьбу без срока.",
            reply_markup=deadline_choice_keyboard(),
        )


def move_calendar_month(current: date, delta: int) -> date:
    month_index = current.year * 12 + current.month - 1 + delta
    year, month_zero = divmod(month_index, 12)
    return date(year, month_zero + 1, 1)


def render_time_picker(draft: dict) -> str:
    selected = date.fromisoformat(draft["deadline_date"])
    label = "Новый срок" if draft.get("kind") == "snooze" else "Дедлайн"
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
        if selected == local_now.date():
            candidate = local_now + timedelta(minutes=5)
            rounded_minute = ((candidate.minute + 14) // 15) * 15
            if rounded_minute == 60:
                candidate = candidate.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            else:
                candidate = candidate.replace(minute=rounded_minute, second=0, microsecond=0)
            if candidate.date() != selected:
                candidate = datetime.combine(selected, time(23, 45), tzinfo=TIMEZONE)
            flow["hour"] = candidate.hour
            flow["minute"] = candidate.minute
        else:
            flow["hour"] = 12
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
                "Это время уже прошло, Зай. Выбери время попозже 💛",
                show_alert=True,
            )
            return
        deadline_at = deadline_local.astimezone(timezone.utc).isoformat()
        await query.answer()
        if flow.get("kind") == "snooze":
            request = await snooze_request(context, flow["request_id"], deadline_at)
            context.user_data.pop("request_flow", None)
            if not request:
                await query.edit_message_text(
                    "Эта просьба уже не активна 💛",
                    reply_markup=RECIPIENT_MENU,
                )
                return
            await query.edit_message_text(
                f"Хорошо, Зай 💛 Напомню об этой просьбе "
                f"{fmt_deadline(deadline_at)}. Спасибо, что предупредил 🥰",
                reply_markup=RECIPIENT_MENU,
            )
        else:
            flow["deadline_at"] = deadline_at
            await finish_draft(context, flow)
            await query.edit_message_text(
                f"💌 Просьба отправлена Зае.\n"
                f"Срок: {fmt_deadline(deadline_at)}.\n"
                f"Напоминания — каждые {fmt_interval(flow['interval'])} 💛",
                reply_markup=ADMIN_MENU,
            )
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
        if data == "message:recipient" and not can_admin(update):
            await query.answer("Эта кнопка доступна только Нате.", show_alert=True)
            return
        if data == "message:admin" and not is_recipient(update):
            await query.answer("Эта кнопка доступна только Зае.", show_alert=True)
            return
        context.user_data["message_flow"] = True
        await query.answer()
        await context.bot.send_message(
            query.message.chat_id,
            "Напиши сообщение:",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("❌ Отмена", callback_data="message:cancel")]]
            ),
        )
        return

    if data == "message:cancel":
        if not (can_admin(update) or is_recipient(update)):
            await query.answer("Эта кнопка доступна только участникам бота.", show_alert=True)
            return
        if not context.user_data.get("message_flow"):
            await query.answer("Отправка сообщения уже завершена.", show_alert=True)
            return
        context.user_data.pop("message_flow", None)
        await query.answer()
        await query.edit_message_text(
            "Отправку сообщения отменили 💛",
            reply_markup=ADMIN_MENU if can_admin(update) else RECIPIENT_MENU,
        )
        return

    if data.startswith("done:"):
        await mark_done(update, context)
        return
    if data.startswith("snooze:"):
        await begin_snooze(update, context)
        return
    if data.startswith("cancel:"):
        if not can_admin(update):
            await query.answer("Эту просьбу может снять только Ната.", show_alert=True)
            return
        request_id = int(data.split(":", 1)[1])
        with connect() as db:
            cursor = db.execute(
                "DELETE FROM tasks WHERE id = ? AND completed_at IS NULL",
                (request_id,),
            )
        await query.answer("Убрала 💛" if cursor.rowcount else "Просьба уже не активна.")
        await query.edit_message_text("Ната убрала просьбу из списка 💛")
        await send_active_requests(context, query.message.chat_id, ADMIN_ID)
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
                (flow.get("kind") == "create" and can_admin(update))
                or (flow.get("kind") == "snooze" and is_recipient(update))
            )
        )
        if not allowed:
            await query.answer("Эту операцию нельзя отменить из этого аккаунта.", show_alert=True)
            return
        context.user_data.pop("request_flow", None)
        await query.answer()
        await query.edit_message_text(
            "Хорошо, отменила 💛",
            reply_markup=ADMIN_MENU if can_admin(update) else RECIPIENT_MENU,
        )
        return

    if data.startswith(("calendar:", "time:")):
        flow = context.user_data.get("request_flow")
        allowed = bool(
            flow
            and (
                (flow.get("kind") == "create" and can_admin(update))
                or (flow.get("kind") == "snooze" and is_recipient(update))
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

    if not can_admin(update):
        await query.answer("Это меню доступно только Нате 💛", show_alert=True)
        return
    if data == "menu:new":
        context.user_data["request_flow"] = {"kind": "create", "step": "text"}
        await query.answer()
        await send_creation_text_prompt(context, query.message.chat_id)
    elif data == "flow:interval:custom":
        flow = context.user_data.get("request_flow")
        if not flow or flow.get("kind") != "create":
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
        if not flow or flow.get("kind") != "create":
            await query.answer("Начни создание просьбы заново 💛", show_alert=True)
            return
        flow["interval"] = int(data.split(":")[2])
        flow["step"] = "deadline"
        await query.answer()
        await prompt_deadline_choice(query)
    elif data == "flow:deadline:none":
        flow = context.user_data.get("request_flow")
        if not flow or flow.get("kind") != "create" or "text" not in flow or "interval" not in flow:
            await query.answer("Начни создание просьбы заново 💛", show_alert=True)
            return
        await query.answer()
        await finish_draft(context, flow)
        await query.edit_message_text(
            f"💌 Просьба отправлена Зае.\n"
            f"Напоминания — каждые {fmt_interval(flow['interval'])} 💛",
            reply_markup=ADMIN_MENU,
        )
    elif data == "flow:deadline:choose":
        flow = context.user_data.get("request_flow")
        if not flow or flow.get("kind") != "create":
            await query.answer("Начни создание просьбы заново 💛", show_alert=True)
            return
        flow["calendar_month"] = datetime.now(TIMEZONE).date().replace(day=1)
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
            (flow.get("kind") == "create" and can_admin(update))
            or (flow.get("kind") == "snooze" and is_recipient(update))
        )
    )
    if not allowed:
        await update.message.reply_text("Сейчас нечего отменять 💛")
        return
    context.user_data.pop("request_flow", None)
    await update.message.reply_text(
        "Хорошо, отменила 💛",
        reply_markup=ADMIN_MENU if can_admin(update) else RECIPIENT_MENU,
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
    application.add_error_handler(on_error)
    if application.job_queue is None:
        raise RuntimeError("Install python-telegram-bot with the job-queue extra")
    application.job_queue.run_repeating(reminders, interval=60, first=10, name="reminders")
    application.run_polling(drop_pending_updates=False)


if __name__ == "__main__":
    main()
