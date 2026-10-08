"""Telegram task reminder bot. Deploy as a separate Railway service."""

from __future__ import annotations

import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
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
MAX_INTERVAL_MINUTES = 525600


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=30)
    db.row_factory = sqlite3.Row
    return db


def init_db() -> None:
    with connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            text TEXT NOT NULL,
            interval_minutes INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            next_reminder_at TEXT NOT NULL,
            completed_at TEXT
        )""")


def now() -> datetime:
    return datetime.now(timezone.utc)


def can_admin(update: Update) -> bool:
    return bool(update.effective_user and update.effective_user.id == ADMIN_ID)


def is_recipient(update: Update) -> bool:
    return bool(update.effective_user and update.effective_user.id == RECIPIENT_ID)


def fmt_interval(minutes: int) -> str:
    if minutes % (24 * 60) == 0:
        days = minutes // (24 * 60)
        return f"{days} дн."
    if minutes % 60 == 0:
        return f"{minutes // 60} ч."
    return f"{minutes} мин."


def task_message(task: sqlite3.Row) -> tuple[str, InlineKeyboardMarkup]:
    return (
        f"🔔 Напоминание о задании №{task['id']}\n\n{task['text']}",
        InlineKeyboardMarkup([[InlineKeyboardButton(
            "✅ Выполнено", callback_data=f"done:{task['id']}"
        )]]),
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    uid = update.effective_user.id
    if uid == ADMIN_ID:
        await update.message.reply_text(
            "Привет! Я бот напоминаний о заданиях.\n\n"
            "Создать: /add текст задания | период\n"
            "Примеры периода: 30m, 6h, 1d (по умолчанию — "
            f"{fmt_interval(DEFAULT_INTERVAL_MINUTES)}).\n"
            "Список: /tasks\nУдалить задание: /delete ID"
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


async def add_task(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not can_admin(update):
        await update.message.reply_text("Добавлять задания может только администратор.")
        return
    raw = update.message.text.partition(" ")[2].strip()
    if not raw:
        await update.message.reply_text(
            "Формат: /add текст задания | период\nПример: /add Купить молоко | 6h"
        )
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

    current = now()
    with connect() as db:
        cursor = db.execute(
            "INSERT INTO tasks(text, interval_minutes, created_at, next_reminder_at) "
            "VALUES (?, ?, ?, ?)",
            (
                raw,
                interval,
                current.isoformat(),
                (current + timedelta(minutes=interval)).isoformat(),
            ),
        )
        task_id = cursor.lastrowid
    await update.message.reply_text(
        f"Задание №{task_id} добавлено. Напоминание каждые {fmt_interval(interval)}."
    )
    try:
        await context.bot.send_message(
            chat_id=RECIPIENT_ID,
            text=f"🆕 Новое задание №{task_id}\n\n{raw}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(
                "✅ Выполнено", callback_data=f"done:{task_id}"
            )]]),
        )
    except Exception:
        log.exception("Could not deliver task %s; it remains saved", task_id)


async def list_tasks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not can_admin(update):
        await update.message.reply_text("Список заданий доступен только администратору.")
        return
    with connect() as db:
        tasks = db.execute(
            "SELECT id, text, interval_minutes FROM tasks "
            "WHERE completed_at IS NULL ORDER BY id"
        ).fetchall()
    if not tasks:
        await update.message.reply_text("Активных заданий пока нет.")
        return
    lines = [
        f"№{t['id']} · каждые {fmt_interval(t['interval_minutes'])}\n{t['text']}"
        for t in tasks
    ]
    await update.message.reply_text("Активные задания:\n\n" + "\n\n".join(lines))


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
        "Задание удалено." if cursor.rowcount else "Активное задание с таким ID не найдено."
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


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Unhandled Telegram update error", exc_info=context.error)


def main() -> None:
    init_db()
    application = Application.builder().token(TOKEN).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("id", my_id))
    application.add_handler(CommandHandler("add", add_task))
    application.add_handler(CommandHandler("tasks", list_tasks))
    application.add_handler(CommandHandler("delete", delete_task))
    application.add_handler(CallbackQueryHandler(mark_done, pattern=r"^done:\d+$"))
    application.add_error_handler(on_error)
    if application.job_queue is None:
        raise RuntimeError("Install python-telegram-bot with the job-queue extra")
    application.job_queue.run_repeating(reminders, interval=60, first=10, name="reminders")
    application.run_polling(drop_pending_updates=False)


if __name__ == "__main__":
    main()
