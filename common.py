"""Конфиг и общие функции для остальных файлов бота."""
import html
import json
import logging
import os
import sys
import time
from pathlib import Path

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

import db

BASE = Path(__file__).parent
CONFIG_FILE = BASE / "config.json"


def load_config():
    if not CONFIG_FILE.exists():
        sys.exit("ОШИБКА: нет файла config.json. Скопируй config.example.json в config.json и заполни.")
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    token = os.getenv("BOT_TOKEN") or str(cfg.get("token", ""))
    if ":" not in token or "ВСТАВЬ" in token:
        sys.exit("ОШИБКА: не указан токен. Впиши его в config.json в поле token.")

    admin_ids = cfg.get("admin_ids", [])
    if not isinstance(admin_ids, list) or not admin_ids or not all(isinstance(i, int) and i > 0 for i in admin_ids):
        sys.exit(
            "ОШИБКА: впиши в config.json в admin_ids свой Telegram id числом, "
            "например [123456789]. Узнать его можно у бота @userinfobot."
        )

    raw_chat = str(cfg.get("admin_chat_id", "")).strip()
    try:
        admin_chat = int(raw_chat) if raw_chat else None
    except ValueError:
        sys.exit("ОШИБКА: admin_chat_id должен быть числом (например -1001234567890) или пустым.")

    shop_name = str(cfg.get("shop_name", "Магазин"))
    return {
        "token": token,
        "admin_ids": admin_ids,
        "admin_chat_id": admin_chat,
        "shop_name": shop_name,
        "currency": str(cfg.get("currency", "₽")),
        "welcome": str(cfg.get("welcome") or f"Добро пожаловать в «{shop_name}»! 👋\n\nВыберите товары в каталоге и оформите заказ прямо здесь."),
        "contacts": str(cfg.get("contacts", "")),
        "pickup_enabled": bool(cfg.get("pickup_enabled", True)),
    }


CFG = load_config()
ADMIN_IDS = set(CFG["admin_ids"])


def money(cents):
    return db.fmt_money(cents, CFG["currency"])


def esc(value):
    return html.escape(str(value if value is not None else ""))


def fmt_date(ts):
    return time.strftime("%d.%m.%Y %H:%M", time.localtime(ts))


def btn(text, data=None, url=None):
    return InlineKeyboardButton(text=text, callback_data=data, url=url)


def kb(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def show(c, text, markup=None, photo=None):
    """Показывает экран по нажатию кнопки: правит сообщение или заменяет его (если нужно фото)."""
    msg = c.message
    if photo is None and not msg.photo:
        try:
            await msg.edit_text(text, reply_markup=markup)
        except TelegramBadRequest as e:
            if "not modified" not in str(e).lower():
                logging.warning("Не получилось изменить сообщение: %s", e)
        return
    try:
        await msg.delete()
    except TelegramBadRequest:
        pass
    if photo:
        try:
            await msg.answer_photo(photo, caption=text[:1000], reply_markup=markup)
            return
        except TelegramBadRequest as e:
            logging.warning("Не получилось показать фото: %s", e)
            text += "\n\n(фото не удалось загрузить)"
    await msg.answer(text, reply_markup=markup)


async def send_card(message, text, markup=None, photo=None):
    """То же самое, но отправляет новое сообщение (после ответа в чате)."""
    if photo:
        try:
            await message.answer_photo(photo, caption=text[:1000], reply_markup=markup)
            return
        except TelegramBadRequest as e:
            logging.warning("Не получилось показать фото: %s", e)
            text += "\n\n(фото не удалось загрузить)"
    await message.answer(text, reply_markup=markup)


def order_card(order, items, admin=True):
    lines = [
        f"<b>Заказ #{order['id']}</b>   {db.STATUSES.get(order['status'], order['status'])}",
        f"🕒 {fmt_date(order['created_ts'])}",
        "",
    ]
    if admin:
        profile = f"<a href=\"tg://user?id={order['user_id']}\">профиль</a>"
        username = f", @{esc(order['username'])}" if order["username"] else ""
        lines.append(f"👤 {esc(order['name'])} ({profile}{username})")
    else:
        lines.append(f"👤 {esc(order['name'])}")
    lines.append(f"📞 {esc(order['phone'])}")
    lines.append(f"📍 {esc(order['address'])}")
    if order["comment"]:
        lines.append(f"💬 {esc(order['comment'])}")
    lines.append("")
    for i, it in enumerate(items, 1):
        lines.append(f"{i}. {esc(it['name'])} × {it['qty']} = {money(it['price'] * it['qty'])}")
    lines.append(f"\n<b>Итого: {money(order['total'])}</b>")
    return "\n".join(lines)


def order_rows(order):
    """Кнопки управления заказом для админа."""
    oid, status = order["id"], order["status"]
    rows = []
    if status == "new":
        rows.append([btn("⚙️ В работу", f"ao:{oid}:accepted"), btn("✅ Выполнен", f"ao:{oid}:done")])
    elif status == "accepted":
        rows.append([btn("✅ Выполнен", f"ao:{oid}:done")])
    if status in ("new", "accepted"):
        rows.append([btn("❌ Отменить", f"ao:{oid}:cancelled")])
    return rows


async def notify_admins(bot, text, markup=None):
    """Отправляет сообщение в группу админов, а если её нет, каждому админу в личку."""
    targets = [CFG["admin_chat_id"]] if CFG["admin_chat_id"] else list(ADMIN_IDS)
    for target in targets:
        try:
            await bot.send_message(target, text, reply_markup=markup)
        except Exception as e:
            logging.warning("Не получилось уведомить админа %s: %s", target, e)
