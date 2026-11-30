"""Админка внутри бота: заказы, категории, товары, импорт и экспорт."""
import io
import re

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, Message

import db
from common import ADMIN_IDS, CFG, btn, esc, kb, money, order_card, order_rows, send_card, show

PER_PAGE = 8

router = Router()
router.message.filter(F.chat.type == "private", F.from_user.id.in_(ADMIN_IDS))
router.callback_query.filter(F.from_user.id.in_(ADMIN_IDS))


class CatAdd(StatesGroup):
    name = State()


class CatRename(StatesGroup):
    name = State()


class ProdAdd(StatesGroup):
    name = State()
    price = State()
    description = State()
    photo = State()


class ProdEdit(StatesGroup):
    value = State()


SAMPLE_CSV = (
    "категория;название;цена;описание;фото;остаток\r\n"
    "Кружки;Белая кружка;500;Керамика, 350 мл;;10\r\n"
    "Кружки;Чёрная кружка;550;Матовая;https://example.com/black-mug.jpg;5\r\n"
    "Футболки;Футболка базовая;1200;Хлопок 100%;;\r\n"
)

IMPORT_HELP = (
    "<b>Как загрузить много товаров сразу</b>\n\n"
    "1. Сделай таблицу в Excel или Google Таблицах с колонками:\n"
    "<code>категория; название; цена; описание; фото; остаток</code>\n"
    "Обязательны первые три, остальные по желанию.\n"
    "2. Сохрани как CSV (UTF-8).\n"
    "3. Просто отправь файл мне в этот чат.\n\n"
    "Категории создадутся сами. Если товар с таким названием в этой категории уже есть, "
    "он обновится (цена, описание, фото, остаток). В колонке «фото» можно указать ссылку на картинку, "
    "«остаток» пустой значит без ограничения.\n\n"
    "Нажми «Пример файла», чтобы получить шаблон."
)


# ---------- главное меню ----------


def menu_view():
    new = db.count_orders("new")
    text = f"<b>🛠 Панель администратора</b>\n\n🆕 Новых заказов: <b>{new}</b>"
    rows = [
        [btn(f"🆕 Новые заказы ({new})", "a:orders:new"), btn("📋 Все заказы", "a:orders:all")],
        [btn("🗂 Категории", "a:cats"), btn("🛍 Товары", "a:prods")],
        [btn("📥 Загрузка товаров списком", "a:import")],
        [btn("📤 Экспорт в CSV", "a:export"), btn("📊 Статистика", "a:stats")],
    ]
    return text, kb(rows)


@router.message(Command("admin"))
async def admin_cmd(m: Message, state: FSMContext):
    await state.clear()
    text, markup = menu_view()
    await m.answer(text, reply_markup=markup)


@router.callback_query(F.data == "a:menu")
async def admin_menu(c: CallbackQuery):
    text, markup = menu_view()
    await show(c, text, markup)
    await c.answer()


# ---------- заказы ----------


@router.callback_query(F.data.startswith("a:orders:"))
async def orders_list(c: CallbackQuery):
    flt = c.data.split(":")[2]
    status = None if flt == "all" else flt
    orders = db.list_orders(status=status, limit=15)
    title = {"new": "Новые заказы", "accepted": "Заказы в работе", "all": "Все заказы"}.get(flt, "Заказы")
    if not orders:
        text, rows = f"<b>{title}</b>\n\nПока пусто.", []
    else:
        text = f"<b>{title}</b> (последние {len(orders)}):"
        rows = [
            [btn(f"#{o['id']} · {db.STATUSES[o['status']].split()[0]} · {o['name'][:16]} · {money(o['total'])}", f"ao:view:{o['id']}")]
            for o in orders
        ]
    rows.append([btn("◀ Назад", "a:menu")])
    await show(c, text, kb(rows))
    await c.answer()


STATUS_TEXT = {
    "accepted": "⚙️ Ваш заказ #{id} принят в работу.",
    "done": "✅ Ваш заказ #{id} выполнен. Спасибо за покупку!",
    "cancelled": "❌ Ваш заказ #{id} отменён.",
}


@router.callback_query(F.data.startswith("ao:"))
async def order_action(c: CallbackQuery, bot: Bot):
    parts = c.data.split(":")
    if parts[1] == "view":
        order = db.get_order(int(parts[2]))
        if not order:
            await c.answer("Заказ не найден", show_alert=True)
            return
        rows = order_rows(order) + [[btn("◀ К заказам", "a:orders:all")]]
        await show(c, order_card(order, db.order_items(order["id"])), kb(rows))
        await c.answer()
        return

    order_id, status = int(parts[1]), parts[2]
    order = db.get_order(order_id)
    if not order:
        await c.answer("Заказ не найден", show_alert=True)
        return
    if order["status"] == "cancelled":
        await c.answer("Отменённый заказ изменить нельзя", show_alert=True)
        return
    if not db.set_status(order_id, status):
        await c.answer("Заказ уже в этом статусе")
        return

    order = db.get_order(order_id)
    text = order_card(order, db.order_items(order_id))
    try:
        await c.message.edit_text(text, reply_markup=kb(order_rows(order)))
    except Exception:
        pass
    await c.answer("Статус обновлён")

    note = STATUS_TEXT[status].format(id=order_id)
    if status == "cancelled" and CFG["contacts"]:
        note += f"\n\nЕсли остались вопросы: {esc(CFG['contacts'])}"
    try:
        await bot.send_message(order["user_id"], note)
    except Exception:
        await c.message.answer(f"⚠️ Не получилось написать покупателю заказа #{order_id}. Свяжись с ним сам.")


# ---------- категории ----------


def cats_view():
    cats = db.categories()
    rows = [[btn(f"🗂 {c['name']} ({c['total']})", f"ac:{c['id']}")] for c in cats]
    rows.append([btn("➕ Добавить категории", "ac:add")])
    rows.append([btn("◀ Назад", "a:menu")])
    text = "<b>Категории</b>"
    if not cats:
        text += "\n\nПока пусто. Добавь первую категорию."
    return text, kb(rows)


@router.callback_query(F.data == "a:cats")
async def cats_cb(c: CallbackQuery):
    text, markup = cats_view()
    await show(c, text, markup)
    await c.answer()


@router.callback_query(F.data.startswith("ac:"))
async def cat_action(c: CallbackQuery, state: FSMContext):
    parts = c.data.split(":")
    arg = parts[1]

    if arg == "add":
        await state.set_state(CatAdd.name)
        await c.message.answer(
            "Напиши название категории. Можно сразу несколько: каждую с новой строки.\nОтмена: /cancel"
        )
        await c.answer()
        return

    cid = int(parts[2]) if arg in ("ren", "del", "delyes") else int(arg)
    cat = db.get_category(cid)
    if not cat:
        await c.answer("Категория не найдена", show_alert=True)
        return

    if arg == "ren":
        await state.set_state(CatRename.name)
        await state.update_data(cid=cid)
        await c.message.answer(f"Новое название для «{esc(cat['name'])}»?\nОтмена: /cancel")
        await c.answer()
    elif arg == "del":
        n = db.count_products(cid, False)
        if n:
            await c.answer(f"В категории {n} товар(ов). Сначала удали их или перенеси в другую категорию.", show_alert=True)
            return
        await show(
            c,
            f"Удалить категорию «{esc(cat['name'])}»?",
            kb([[btn("Да, удалить", f"ac:delyes:{cid}"), btn("Нет", f"ac:{cid}")]]),
        )
        await c.answer()
    elif arg == "delyes":
        ok = db.delete_category(cid)
        text, markup = cats_view()
        await show(c, text, markup)
        await c.answer("Удалено" if ok else "В категории есть товары")
    else:
        total = db.count_products(cid, False)
        rows = [
            [btn("✏️ Переименовать", f"ac:ren:{cid}"), btn("🗑 Удалить", f"ac:del:{cid}")],
            [btn("🛍 Товары", f"ap:cat:{cid}:0")],
            [btn("◀ К категориям", "a:cats")],
        ]
        await show(c, f"<b>{esc(cat['name'])}</b>\nТоваров: {total}", kb(rows))
        await c.answer()


@router.message(CatAdd.name, F.text)
async def cat_add_name(m: Message, state: FSMContext):
    names = [line.strip() for line in m.text.splitlines() if line.strip()]
    ids = [db.add_category(n) for n in names]
    await state.clear()
    added = [db.get_category(i)["name"] for i in ids if i]
    await m.answer(
        "Готово ✅ Категории: " + ", ".join(esc(n) for n in added),
        reply_markup=kb([[btn("🗂 К категориям", "a:cats")], [btn("🛍 Добавить товары", "a:prods")]]),
    )


@router.message(CatRename.name, F.text)
async def cat_rename(m: Message, state: FSMContext):
    data = await state.get_data()
    ok = db.rename_category(data["cid"], m.text)
    await state.clear()
    await m.answer(
        "Переименовано ✅" if ok else "Название не может быть пустым.",
        reply_markup=kb([[btn("🗂 К категориям", "a:cats")]]),
    )


# ---------- товары: списки ----------


@router.callback_query(F.data == "a:prods")
async def prods_pick_category(c: CallbackQuery):
    cats = db.categories()
    if not cats:
        await show(c, "Сначала добавь категорию.", kb([[btn("➕ Добавить категории", "ac:add")], [btn("◀ Назад", "a:menu")]]))
        await c.answer()
        return
    rows = [[btn(f"🗂 {x['name']} ({x['total']})", f"ap:cat:{x['id']}:0")] for x in cats]
    rows.append([btn("◀ Назад", "a:menu")])
    await show(c, "<b>Товары</b>\nВыбери категорию:", kb(rows))
    await c.answer()


def product_admin_text(p):
    cat = db.get_category(p["category_id"])
    text = f"<b>{esc(p['name'])}</b>\n"
    text += f"🗂 {esc(cat['name'] if cat else '?')}\n"
    text += f"💰 {money(p['price'])}\n"
    text += "📦 Остаток: " + ("без ограничения" if p["stock"] is None else f"{p['stock']} шт.") + "\n"
    text += "👁 Показывается покупателям\n" if p["active"] else "🙈 Скрыт от покупателей\n"
    text += "🖼 Фото: " + ("есть" if p["photo"] else "нет")
    if p["description"]:
        text += "\n\n" + esc(p["description"][:400])
    return text


def product_admin_kb(p):
    pid = p["id"]
    return kb([
        [btn("✏️ Название", f"ap:e:{pid}:name"), btn("💰 Цена", f"ap:e:{pid}:price")],
        [btn("📝 Описание", f"ap:e:{pid}:description"), btn("🖼 Фото", f"ap:e:{pid}:photo")],
        [btn("📦 Остаток", f"ap:e:{pid}:stock"), btn("🗂 В другую категорию", f"ap:mv:{pid}")],
        [btn("🙈 Скрыть" if p["active"] else "👁 Показать", f"ap:vis:{pid}"), btn("🗑 Удалить", f"ap:del:{pid}")],
        [btn("◀ К товарам", f"ap:cat:{p['category_id']}:0")],
    ])


@router.callback_query(F.data.startswith("ap:"))
async def product_action(c: CallbackQuery, state: FSMContext):
    parts = c.data.split(":")
    arg = parts[1]

    if arg == "cat":
        cid, page = int(parts[2]), int(parts[3]) if len(parts) > 3 else 0
        cat = db.get_category(cid)
        if not cat:
            await c.answer("Категория не найдена", show_alert=True)
            return
        total = db.count_products(cid, False)
        prods = db.products(cid, False, PER_PAGE, page * PER_PAGE)
        rows = [
            [btn(f"{'👁' if p['active'] else '🙈'} {p['name'][:30]}, {money(p['price'])}", f"ap:{p['id']}")]
            for p in prods
        ]
        nav = []
        if page > 0:
            nav.append(btn("◀", f"ap:cat:{cid}:{page - 1}"))
        if (page + 1) * PER_PAGE < total:
            nav.append(btn("▶", f"ap:cat:{cid}:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([btn("➕ Добавить товар", f"ap:add:{cid}")])
        rows.append([btn("◀ К категориям", "a:prods")])
        text = f"<b>{esc(cat['name'])}</b>, товаров: {total}"
        if not prods:
            text += "\n\nПока пусто."
        await show(c, text, kb(rows))
        await c.answer()
        return

    if arg == "add":
        cid = int(parts[2])
        await state.clear()
        await state.set_state(ProdAdd.name)
        await state.update_data(cid=cid)
        await c.message.answer("Название товара?\nОтмена: /cancel")
        await c.answer()
        return

    if arg in ("e", "vis", "del", "delyes", "mv", "setcat"):
        pid = int(parts[2])
    else:
        pid = int(arg)
    p = db.get_product(pid)
    if not p:
        await c.answer("Товар не найден", show_alert=True)
        return

    if arg == "e":
        field = parts[3]
        prompts = {
            "name": "Новое название?",
            "price": "Новая цена? Например 1499 или 1499.50",
            "description": "Новое описание? (или - чтобы очистить)",
            "photo": "Пришли фото или ссылку на картинку (или - чтобы убрать фото)",
            "stock": "Остаток числом? (или - чтобы без ограничения)",
        }
        if field not in prompts:
            await c.answer()
            return
        await state.clear()
        await state.set_state(ProdEdit.value)
        await state.update_data(pid=pid, field=field)
        await c.message.answer(prompts[field] + "\nОтмена: /cancel")
        await c.answer()
    elif arg == "vis":
        db.toggle_product(pid)
        p = db.get_product(pid)
        await show(c, product_admin_text(p), product_admin_kb(p), photo=p["photo"])
        await c.answer("Готово")
    elif arg == "del":
        await show(
            c,
            f"Удалить товар «{esc(p['name'])}»? Это нельзя отменить.",
            kb([[btn("Да, удалить", f"ap:delyes:{pid}"), btn("Нет", f"ap:{pid}")]]),
        )
        await c.answer()
    elif arg == "delyes":
        db.delete_product(pid)
        await show(c, "Товар удалён ✅", kb([[btn("◀ К товарам", f"ap:cat:{p['category_id']}:0")]]))
        await c.answer()
    elif arg == "mv":
        rows = [
            [btn(x["name"], f"ap:setcat:{pid}:{x['id']}")]
            for x in db.categories()
            if x["id"] != p["category_id"]
        ]
        rows.append([btn("◀ Отмена", f"ap:{pid}")])
        await show(c, f"Куда перенести «{esc(p['name'])}»?", kb(rows))
        await c.answer()
    elif arg == "setcat":
        db.update_product(pid, category_id=int(parts[3]))
        p = db.get_product(pid)
        await show(c, product_admin_text(p), product_admin_kb(p), photo=p["photo"])
        await c.answer("Перенесено")
    else:
        await show(c, product_admin_text(p), product_admin_kb(p), photo=p["photo"])
        await c.answer()


# ---------- товары: добавление по шагам ----------


@router.message(ProdAdd.name, F.text)
async def add_name(m: Message, state: FSMContext):
    name = " ".join(m.text.split())
    if len(name) < 2:
        await m.answer("Название слишком короткое.")
        return
    await state.update_data(name=name[:100])
    await state.set_state(ProdAdd.price)
    await m.answer("Цена? Например 1499 или 1499.50")


@router.message(ProdAdd.price, F.text)
async def add_price(m: Message, state: FSMContext):
    price = db.parse_price(m.text)
    if price is None:
        await m.answer("Не понял цену. Напиши число, например 1499 или 1499.50")
        return
    await state.update_data(price=price)
    await state.set_state(ProdAdd.description)
    await m.answer("Описание? (или - чтобы пропустить)")


@router.message(ProdAdd.description, F.text)
async def add_description(m: Message, state: FSMContext):
    await state.update_data(description="" if m.text.strip() == "-" else m.text.strip()[:1000])
    await state.set_state(ProdAdd.photo)
    await m.answer("Пришли фото товара или ссылку на картинку (или - чтобы пропустить)")


async def finish_add(m: Message, state: FSMContext, photo):
    data = await state.get_data()
    await state.clear()
    pid = db.add_product(data["cid"], data["name"], data["price"], data.get("description", ""), photo)
    p = db.get_product(pid)
    await send_card(m, product_admin_text(p), product_admin_kb(p), photo=p["photo"])
    await m.answer(
        "Товар добавлен ✅",
        reply_markup=kb([[btn("➕ Добавить ещё", f"ap:add:{data['cid']}")], [btn("◀ К товарам", f"ap:cat:{data['cid']}:0")]]),
    )


@router.message(ProdAdd.photo, F.photo)
async def add_photo(m: Message, state: FSMContext):
    await finish_add(m, state, m.photo[-1].file_id)


@router.message(ProdAdd.photo, F.text)
async def add_photo_text(m: Message, state: FSMContext):
    text = m.text.strip()
    if text == "-":
        await finish_add(m, state, None)
    elif text.startswith(("http://", "https://")):
        await finish_add(m, state, text)
    else:
        await m.answer("Пришли фото, ссылку на картинку или - чтобы пропустить.")


# ---------- товары: редактирование ----------


@router.message(ProdEdit.value)
async def edit_value(m: Message, state: FSMContext):
    data = await state.get_data()
    pid, field = data["pid"], data["field"]
    p = db.get_product(pid)
    if not p:
        await state.clear()
        await m.answer("Товар не найден.")
        return
    raw = (m.text or m.caption or "").strip()

    if field == "photo":
        if m.photo:
            value = m.photo[-1].file_id
        elif raw == "-":
            value = None
        elif raw.startswith(("http://", "https://")):
            value = raw
        else:
            await m.answer("Пришли фото, ссылку на картинку или - чтобы убрать фото.")
            return
        db.update_product(pid, photo=value)
    elif field == "price":
        price = db.parse_price(raw)
        if price is None:
            await m.answer("Не понял цену. Напиши число, например 1499 или 1499.50")
            return
        db.update_product(pid, price=price)
    elif field == "name":
        if len(raw) < 2:
            await m.answer("Название слишком короткое.")
            return
        db.update_product(pid, name=" ".join(raw.split())[:100])
    elif field == "description":
        db.update_product(pid, description="" if raw == "-" else raw[:1000])
    elif field == "stock":
        if raw == "-":
            db.update_product(pid, stock=None)
        elif raw.isdigit():
            db.update_product(pid, stock=int(raw))
        else:
            await m.answer("Напиши целое число или - (без ограничения).")
            return

    await state.clear()
    p = db.get_product(pid)
    await send_card(m, product_admin_text(p), product_admin_kb(p), photo=p["photo"])


# ---------- быстрое добавление командой ----------

QUICK_HELP = (
    "<b>Быстрое добавление товара одним сообщением</b>\n\n"
    "<code>/add Категория | Название | Цена | Описание</code>\n\n"
    "Описание можно не писать. Если категории ещё нет, она создастся. "
    "Чтобы сразу добавить фото, отправь картинку и в подписи напиши эту же команду.\n\n"
    "Пример:\n<code>/add Кружки | Белая кружка | 500 | Керамика 350 мл</code>"
)


def parse_quick(args):
    parts = [x.strip() for x in args.split("|")]
    if len(parts) < 3 or not parts[0] or not parts[1]:
        return None, QUICK_HELP
    price = db.parse_price(parts[2])
    if price is None:
        return None, "Не понял цену. Пример: <code>/add Кружки | Белая кружка | 500</code>"
    return (parts[0], parts[1], price, parts[3] if len(parts) > 3 else ""), None


async def quick_add(m: Message, args, photo):
    parsed, error = parse_quick(args)
    if error:
        await m.answer(error)
        return
    category, name, price, description = parsed
    cid = db.add_category(category)
    existing = db.find_product(cid, name)
    if existing:
        fields = {"price": price}
        if description:
            fields["description"] = description
        if photo:
            fields["photo"] = photo
        db.update_product(existing["id"], **fields)
        pid, note = existing["id"], "Товар уже был, обновил ✅"
    else:
        pid, note = db.add_product(cid, name, price, description, photo), "Товар добавлен ✅"
    p = db.get_product(pid)
    await send_card(m, product_admin_text(p), product_admin_kb(p), photo=p["photo"])
    await m.answer(note)


@router.message(Command("add"))
async def add_command(m: Message, command: CommandObject):
    await quick_add(m, command.args or "", None)


@router.message(F.photo, F.caption.startswith("/add"))
async def add_with_photo(m: Message):
    args = re.sub(r"^/add(@\w+)?\s*", "", m.caption.strip())
    await quick_add(m, args, m.photo[-1].file_id)


# ---------- импорт, экспорт, статистика ----------


@router.callback_query(F.data == "a:import")
async def import_info(c: CallbackQuery):
    await show(c, IMPORT_HELP, kb([[btn("📄 Пример файла", "a:sample")], [btn("◀ Назад", "a:menu")]]))
    await c.answer()


@router.callback_query(F.data == "a:sample")
async def send_sample(c: CallbackQuery):
    await c.message.answer_document(
        BufferedInputFile(SAMPLE_CSV.encode("utf-8-sig"), filename="products_example.csv"),
        caption="Пример файла. Измени под себя и отправь мне обратно.\n\n" + QUICK_HELP,
    )
    await c.answer()


@router.callback_query(F.data == "a:export")
async def export_files(c: CallbackQuery):
    await c.message.answer_document(
        BufferedInputFile(db.export_products_csv().encode("utf-8-sig"), filename="products.csv"),
        caption="Все товары. Файл можно изменить в Excel и отправить обратно, цены и описания обновятся.",
    )
    await c.message.answer_document(
        BufferedInputFile(db.export_orders_csv().encode("utf-8-sig"), filename="orders.csv"),
        caption="Все заказы.",
    )
    await c.answer()


@router.callback_query(F.data == "a:stats")
async def stats_view(c: CallbackQuery):
    s = db.stats()
    by = s["by_status"]
    lines = ["<b>📊 Статистика</b>\n"]
    for key, label in db.STATUSES.items():
        lines.append(f"{label}: {by.get(key, 0)}")
    lines.append(f"\n💰 Выручка по выполненным: <b>{money(s['revenue'])}</b>")
    lines.append(f"За последние 7 дней: <b>{money(s['revenue_week'])}</b>")
    lines.append(f"🛍 Товаров в каталоге: {s['products']}")
    await show(c, "\n".join(lines), kb([[btn("◀ Назад", "a:menu")]]))
    await c.answer()


@router.message(F.document)
async def import_file(m: Message, bot: Bot):
    doc = m.document
    name = (doc.file_name or "").lower()
    if not name.endswith((".csv", ".txt")):
        await m.answer("Для загрузки товаров пришли файл в формате .csv. Подсказка: /admin, затем «Загрузка товаров списком».")
        return
    if doc.file_size and doc.file_size > 2_000_000:
        await m.answer("Файл слишком большой (больше 2 МБ).")
        return
    buf = io.BytesIO()
    await bot.download(doc, destination=buf)
    raw = buf.getvalue()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1251", errors="replace")
    try:
        added, updated, errors = db.import_csv(text)
    except ValueError as e:
        await m.answer(f"❌ {esc(e)}")
        return

    reply = f"✅ Готово. Добавлено: <b>{added}</b>, обновлено: <b>{updated}</b>."
    if errors:
        reply += f"\n\n⚠️ Пропущено строк: {len(errors)}\n" + "\n".join(esc(e) for e in errors[:10])
        if len(errors) > 10:
            reply += f"\n…и ещё {len(errors) - 10}"
    await m.answer(reply, reply_markup=kb([[btn("🛍 Товары", "a:prods")]]))
