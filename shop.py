"""Часть для покупателей: каталог, корзина, оформление заказа, история заказов."""
import re

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

import db
from common import ADMIN_IDS, CFG, btn, esc, fmt_date, kb, money, notify_admins, order_card, order_rows, show

PER_PAGE = 8
BTN_CATALOG = "🛍 Каталог"
BTN_CART = "🛒 Корзина"
BTN_ORDERS = "📦 Мои заказы"
BTN_ABOUT = "ℹ️ О магазине"
BTN_CANCEL = "❌ Отмена"
BTN_PICKUP = "🏪 Самовывоз"
BTN_NO_COMMENT = "Без комментария"

router = Router()
router.message.filter(F.chat.type == "private")


class Checkout(StatesGroup):
    name = State()
    phone = State()
    address = State()
    comment = State()
    confirm = State()


def main_menu():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_CATALOG), KeyboardButton(text=BTN_CART)],
            [KeyboardButton(text=BTN_ORDERS), KeyboardButton(text=BTN_ABOUT)],
        ],
        resize_keyboard=True,
    )


def reply_kb(options=(), contact=False):
    rows = []
    if contact:
        rows.append([KeyboardButton(text="📱 Отправить мой номер", request_contact=True)])
    for option in options:
        rows.append([KeyboardButton(text=option)])
    rows.append([KeyboardButton(text=BTN_CANCEL)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, one_time_keyboard=True)


# ---------- старт, отмена ----------


@router.message(CommandStart())
async def start(m: Message, state: FSMContext):
    await state.clear()
    text = CFG["welcome"]
    if m.from_user.id in ADMIN_IDS:
        text += "\n\n🛠 Вы администратор, панель управления: /admin"
    await m.answer(text, reply_markup=main_menu())


@router.message(Command("cancel"))
@router.message(StateFilter(Checkout), F.text == BTN_CANCEL)
async def cancel(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Отменено.", reply_markup=main_menu())


# ---------- оформление заказа (шаги) ----------


def clean_phone(text):
    cleaned = re.sub(r"[^\d+\-() ]", "", text).strip()
    digits = re.sub(r"\D", "", cleaned)
    return cleaned if 10 <= len(digits) <= 15 else None


@router.message(Checkout.name, F.text)
async def co_name(m: Message, state: FSMContext):
    name = " ".join(m.text.split())[:80]
    if len(name) < 2:
        await m.answer("Напишите, как к вам обращаться (хотя бы 2 буквы).")
        return
    await state.update_data(name=name)
    await state.set_state(Checkout.phone)
    customer = db.get_customer(m.from_user.id)
    options = [customer["phone"]] if customer and customer["phone"] else []
    await m.answer(
        "Ваш номер телефона? Можно нажать кнопку или написать вручную.",
        reply_markup=reply_kb(options, contact=True),
    )


async def ask_address(m: Message, state: FSMContext, phone):
    await state.update_data(phone=phone)
    await state.set_state(Checkout.address)
    customer = db.get_customer(m.from_user.id)
    options = []
    if CFG["pickup_enabled"]:
        options.append(BTN_PICKUP)
    if customer and customer["address"] and customer["address"] != "Самовывоз" and len(customer["address"]) <= 100:
        options.append(customer["address"])
    prompt = "Адрес доставки (город, улица, дом, квартира)"
    prompt += " или выберите самовывоз:" if CFG["pickup_enabled"] else ":"
    await m.answer(prompt, reply_markup=reply_kb(options))


@router.message(Checkout.phone, F.contact)
async def co_phone_contact(m: Message, state: FSMContext):
    await ask_address(m, state, m.contact.phone_number)


@router.message(Checkout.phone, F.text)
async def co_phone_text(m: Message, state: FSMContext):
    phone = clean_phone(m.text)
    if not phone:
        await m.answer("Не похоже на номер телефона. Напишите в формате +7 999 123-45-67 или нажмите кнопку.")
        return
    await ask_address(m, state, phone)


@router.message(Checkout.address, F.text)
async def co_address(m: Message, state: FSMContext):
    text = " ".join(m.text.split())
    if text == BTN_PICKUP:
        text = "Самовывоз"
    elif len(text) < 5:
        await m.answer("Напишите адрес подробнее: город, улица, дом.")
        return
    await state.update_data(address=text[:300])
    await state.set_state(Checkout.comment)
    await m.answer("Комментарий к заказу? (пожелания, удобное время)", reply_markup=reply_kb([BTN_NO_COMMENT]))


@router.message(Checkout.comment, F.text)
async def co_comment(m: Message, state: FSMContext):
    comment = "" if m.text == BTN_NO_COMMENT else m.text.strip()[:500]
    await state.update_data(comment=comment)
    await state.set_state(Checkout.confirm)

    data = await state.get_data()
    items = db.cart_items(m.from_user.id)
    lines = ["<b>Проверьте заказ</b>\n"]
    for i, it in enumerate(items, 1):
        lines.append(f"{i}. {esc(it['name'])} × {it['qty']} = {money(it['price'] * it['qty'])}")
    lines.append(f"\n<b>Итого: {money(db.cart_total(items))}</b>\n")
    lines.append(f"👤 {esc(data['name'])}")
    lines.append(f"📞 {esc(data['phone'])}")
    lines.append(f"📍 {esc(data['address'])}")
    if comment:
        lines.append(f"💬 {esc(comment)}")
    await m.answer("Почти готово!", reply_markup=ReplyKeyboardRemove())
    await m.answer(
        "\n".join(lines),
        reply_markup=kb([[btn("✅ Подтвердить заказ", "co:confirm")], [btn("❌ Отмена", "co:cancel")]]),
    )


@router.message(StateFilter(Checkout.name, Checkout.phone, Checkout.address, Checkout.comment))
async def co_wrong_input(m: Message):
    await m.answer("Нужен текстовый ответ. Для отмены нажмите «Отмена» или напишите /cancel")


@router.callback_query(Checkout.confirm, F.data == "co:confirm")
async def co_confirm(c: CallbackQuery, state: FSMContext, bot: Bot):
    data = await state.get_data()
    user = c.from_user
    order_id, problems = db.create_order(
        user.id, user.username, user.full_name,
        data["name"], data["phone"], data["address"], data.get("comment", ""),
    )
    await state.clear()
    if order_id is None:
        text = "Не получилось оформить заказ:\n" + "\n".join(f"• {esc(p)}" for p in problems)
        text += "\n\nПроверьте корзину и попробуйте ещё раз."
        await c.message.edit_text(text, reply_markup=kb([[btn("🛒 В корзину", "cart:show")]]))
        await c.answer()
        return

    db.save_customer(user.id, data["name"], data["phone"], data["address"])
    await c.message.edit_text(
        f"✅ <b>Заказ #{order_id} принят!</b>\n\n"
        f"Мы свяжемся с вами по номеру {esc(data['phone'])}.\n"
        "Статус заказа можно посмотреть в разделе «📦 Мои заказы»."
    )
    await c.message.answer("Спасибо за заказ! 🙌", reply_markup=main_menu())
    await c.answer()

    order = db.get_order(order_id)
    await notify_admins(
        bot,
        "🆕 <b>Новый заказ!</b>\n\n" + order_card(order, db.order_items(order_id)),
        kb(order_rows(order)),
    )


@router.callback_query(F.data == "co:cancel")
async def co_cancel(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.message.edit_text("Оформление отменено. Корзина осталась как была.")
    await c.message.answer("Чем ещё помочь?", reply_markup=main_menu())
    await c.answer()


# ---------- каталог ----------


def catalog_view():
    cats = [c for c in db.categories() if c["n"] > 0]
    if not cats:
        return "Каталог пока пуст. Загляните позже 🙂", None
    rows = [[btn(f"{c['name']} ({c['n']})", f"cat:{c['id']}:0")] for c in cats]
    return "<b>Каталог</b>\nВыберите категорию:", kb(rows)


@router.message(Command("catalog"))
@router.message(F.text == BTN_CATALOG)
async def open_catalog(m: Message):
    text, markup = catalog_view()
    await m.answer(text, reply_markup=markup)


@router.callback_query(F.data == "catalog")
async def catalog_cb(c: CallbackQuery):
    text, markup = catalog_view()
    await show(c, text, markup)
    await c.answer()


@router.callback_query(F.data.startswith("cat:"))
async def open_category(c: CallbackQuery):
    parts = c.data.split(":")
    cid = int(parts[1])
    page = int(parts[2]) if len(parts) > 2 else 0
    cat = db.get_category(cid)
    if not cat:
        await c.answer("Категория не найдена", show_alert=True)
        return
    total = db.count_products(cid, True)
    prods = db.products(cid, True, PER_PAGE, page * PER_PAGE)
    rows = [[btn(f"{p['name'][:40]}, {money(p['price'])}", f"prd:{p['id']}")] for p in prods]
    nav = []
    if page > 0:
        nav.append(btn("◀", f"cat:{cid}:{page - 1}"))
    if (page + 1) * PER_PAGE < total:
        nav.append(btn("▶", f"cat:{cid}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([btn("◀ Категории", "catalog")])
    await show(c, f"<b>{esc(cat['name'])}</b>", kb(rows))
    await c.answer()


def product_text(p):
    text = f"<b>{esc(p['name'])}</b>"
    if p["description"]:
        text += "\n\n" + esc(p["description"][:600])
    text += f"\n\n💰 <b>{money(p['price'])}</b>"
    if p["stock"] is not None:
        if p["stock"] > 0:
            text += f"\n✅ В наличии: {p['stock']} шт."
        else:
            text += "\n⛔ Нет в наличии"
    return text


@router.callback_query(F.data.startswith("prd:"))
async def open_product(c: CallbackQuery):
    p = db.get_product(int(c.data.split(":")[1]))
    if not p or not p["active"]:
        await c.answer("Товар недоступен", show_alert=True)
        return
    rows = []
    if p["stock"] is None or p["stock"] > 0:
        rows.append([btn("➕ В корзину", f"add:{p['id']}")])
    n = db.cart_count(c.from_user.id)
    rows.append([btn(f"🛒 Корзина ({n})" if n else "🛒 Корзина", "cart:show"), btn("◀ Назад", f"cat:{p['category_id']}:0")])
    await show(c, product_text(p), kb(rows), photo=p["photo"])
    await c.answer()


@router.callback_query(F.data.startswith("add:"))
async def add_to_cart(c: CallbackQuery):
    result, qty = db.cart_add(c.from_user.id, int(c.data.split(":")[1]))
    if result == "ok":
        await c.answer(f"Добавлено ✅ В корзине: {qty} шт.")
    elif result == "limit":
        await c.answer(f"Больше нет в наличии. В корзине уже {qty} шт.", show_alert=True)
    elif result == "nostock":
        await c.answer("Товара нет в наличии", show_alert=True)
    else:
        await c.answer("Товар недоступен", show_alert=True)


# ---------- корзина ----------


def cart_view(user_id):
    notes = db.clean_cart(user_id)
    items = db.cart_items(user_id)
    if not items:
        text = "🛒 Корзина пуста"
        markup = kb([[btn("🛍 В каталог", "catalog")]])
    else:
        lines = ["<b>🛒 Корзина</b>\n"]
        rows = []
        for i, it in enumerate(items, 1):
            lines.append(f"{i}. {esc(it['name'])}\n    {it['qty']} × {money(it['price'])} = {money(it['price'] * it['qty'])}")
            rows.append([
                btn("➖", f"cart:-:{it['product_id']}"),
                btn(f"{it['name'][:20]} · {it['qty']}", "cart:noop"),
                btn("➕", f"cart:+:{it['product_id']}"),
            ])
        lines.append(f"\n<b>Итого: {money(db.cart_total(items))}</b>")
        rows.append([btn("✅ Оформить заказ", "cart:checkout")])
        rows.append([btn("🗑 Очистить", "cart:clear"), btn("🛍 В каталог", "catalog")])
        text, markup = "\n".join(lines), kb(rows)
    if notes:
        text = "\n".join(f"⚠️ {esc(n)}" for n in notes) + "\n\n" + text
    return text, markup


@router.message(Command("cart"))
@router.message(F.text == BTN_CART)
async def open_cart(m: Message):
    text, markup = cart_view(m.from_user.id)
    await m.answer(text, reply_markup=markup)


@router.callback_query(F.data.startswith("cart:"))
async def cart_actions(c: CallbackQuery, state: FSMContext):
    parts = c.data.split(":")
    action = parts[1]
    uid = c.from_user.id

    if action == "noop":
        await c.answer()
        return
    if action in ("+", "-"):
        result, _ = db.cart_add(uid, int(parts[2]), 1 if action == "+" else -1)
        if result == "limit":
            await c.answer("Больше нет в наличии", show_alert=True)
            return
    elif action == "clear":
        db.cart_clear(uid)
    elif action == "checkout":
        notes = db.clean_cart(uid)
        if not db.cart_items(uid):
            await c.answer("Корзина пуста", show_alert=True)
            return
        if notes:
            await c.message.answer("\n".join(f"⚠️ {esc(n)}" for n in notes))
        await state.clear()
        await state.set_state(Checkout.name)
        customer = db.get_customer(uid)
        options = [customer["name"] if customer and customer["name"] else c.from_user.full_name]
        await c.message.answer("Оформляем заказ 📝\n\nКак к вам обращаться?", reply_markup=reply_kb(options))
        await c.answer()
        return

    text, markup = cart_view(uid)
    await show(c, text, markup)
    await c.answer()


# ---------- мои заказы, о магазине ----------


def my_orders_view(user_id):
    orders = db.list_orders(user_id=user_id, limit=10)
    if not orders:
        return "У вас пока нет заказов.", None
    rows = [[btn(f"#{o['id']} · {db.STATUSES.get(o['status'], o['status'])} · {money(o['total'])}", f"mo:{o['id']}")] for o in orders]
    return "<b>Ваши заказы</b> (последние 10):", kb(rows)


@router.message(Command("orders"))
@router.message(F.text == BTN_ORDERS)
async def my_orders(m: Message):
    text, markup = my_orders_view(m.from_user.id)
    await m.answer(text, reply_markup=markup)


@router.callback_query(F.data.startswith("mo:"))
async def my_order(c: CallbackQuery):
    arg = c.data.split(":")[1]
    if arg == "list":
        text, markup = my_orders_view(c.from_user.id)
        await show(c, text, markup)
        await c.answer()
        return
    order = db.get_order(int(arg))
    if not order or order["user_id"] != c.from_user.id:
        await c.answer("Заказ не найден", show_alert=True)
        return
    await show(c, order_card(order, db.order_items(order["id"]), admin=False), kb([[btn("◀ К заказам", "mo:list")]]))
    await c.answer()


@router.message(F.text == BTN_ABOUT)
async def about(m: Message):
    text = f"<b>{esc(CFG['shop_name'])}</b>"
    if CFG["contacts"]:
        text += "\n\n" + esc(CFG["contacts"])
    await m.answer(text)


# ---------- запасные обработчики ----------


@router.callback_query(F.data.startswith(("a:", "ao:", "ac:", "ap:")))
async def not_admin(c: CallbackQuery):
    await c.answer("Это доступно только администраторам", show_alert=True)


@router.callback_query(F.data.startswith("co:"))
async def stale_checkout(c: CallbackQuery):
    await c.answer("Оформление уже закончено. Откройте корзину и начните заново.", show_alert=True)


@router.message()
async def unknown(m: Message):
    await m.answer("Выберите действие в меню ниже 👇", reply_markup=main_menu())
