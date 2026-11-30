"""Работа с базой данных магазина (SQLite). Здесь нет ничего про Telegram."""
import csv
import io
import sqlite3
import time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

DB_FILE = Path(__file__).parent / "shop.db"

STATUSES = {
    "new": "🆕 Новый",
    "accepted": "⚙️ В работе",
    "done": "✅ Выполнен",
    "cancelled": "❌ Отменён",
}

PRODUCT_FIELDS = {"category_id", "name", "price", "description", "photo", "stock", "active"}


def connect():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def q(sql, params=(), one=False, many=False):
    conn = connect()
    try:
        cur = conn.execute(sql, params)
        conn.commit()
        if one:
            return cur.fetchone()
        if many:
            return cur.fetchall()
        return cur.lastrowid
    finally:
        conn.close()


def init_db():
    conn = connect()
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                position INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                price INTEGER NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                photo TEXT,
                stock INTEGER,
                active INTEGER NOT NULL DEFAULT 1,
                created_ts INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_products_cat ON products (category_id);
            CREATE TABLE IF NOT EXISTS cart (
                user_id INTEGER NOT NULL,
                product_id INTEGER NOT NULL,
                qty INTEGER NOT NULL,
                PRIMARY KEY (user_id, product_id)
            );
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT,
                tg_name TEXT,
                name TEXT,
                phone TEXT,
                address TEXT,
                comment TEXT,
                total INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'new',
                created_ts INTEGER NOT NULL,
                updated_ts INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_orders_user ON orders (user_id);
            CREATE TABLE IF NOT EXISTS order_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL,
                product_id INTEGER,
                name TEXT NOT NULL,
                price INTEGER NOT NULL,
                qty INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_items_order ON order_items (order_id);
            CREATE TABLE IF NOT EXISTS customers (
                user_id INTEGER PRIMARY KEY,
                name TEXT,
                phone TEXT,
                address TEXT
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


# ---------- деньги ----------


def parse_price(text):
    """«1499», «1 499,50», «1499.5 руб» -> цена в копейках. None, если не число."""
    s = str(text).strip().lower().replace("\u00a0", "").replace(" ", "").replace(",", ".")
    for suffix in ("руб.", "руб", "rub", "₽", "р.", "р", "$", "€"):
        if s.endswith(suffix):
            s = s[: -len(suffix)]
            break
    try:
        value = Decimal(s)
    except InvalidOperation:
        return None
    if not value.is_finite() or value <= 0 or value > 10_000_000:
        return None
    return int((value * 100).to_integral_value(rounding=ROUND_HALF_UP))


def fmt_money(cents, currency="₽"):
    whole, frac = divmod(int(cents), 100)
    s = f"{whole:,}".replace(",", " ")
    if frac:
        s += f".{frac:02d}"
    return f"{s} {currency}"


# ---------- категории ----------


def add_category(name):
    name = " ".join(str(name).split())[:60]
    if not name:
        return None
    existing = find_category(name)
    if existing:
        return existing["id"]
    pos = q("SELECT COALESCE(MAX(position), 0) + 1 AS p FROM categories", one=True)["p"]
    return q("INSERT INTO categories (name, position) VALUES (?, ?)", (name, pos))


def find_category(name):
    key = " ".join(str(name).split()).lower()
    for c in q("SELECT * FROM categories", many=True):
        if c["name"].lower() == key:
            return c
    return None


def get_category(category_id):
    return q("SELECT * FROM categories WHERE id=?", (category_id,), one=True)


def categories():
    """Все категории с числом активных (n) и всех (total) товаров."""
    return q(
        "SELECT c.*, "
        "(SELECT COUNT(*) FROM products p WHERE p.category_id=c.id AND p.active=1) AS n, "
        "(SELECT COUNT(*) FROM products p WHERE p.category_id=c.id) AS total "
        "FROM categories c ORDER BY c.position, c.id",
        many=True,
    )


def rename_category(category_id, name):
    name = " ".join(str(name).split())[:60]
    if not name:
        return False
    q("UPDATE categories SET name=? WHERE id=?", (name, category_id))
    return True


def delete_category(category_id):
    """Удаляет пустую категорию. Если в ней есть товары, возвращает False."""
    if q("SELECT COUNT(*) AS n FROM products WHERE category_id=?", (category_id,), one=True)["n"]:
        return False
    q("DELETE FROM categories WHERE id=?", (category_id,))
    return True


# ---------- товары ----------


def add_product(category_id, name, price, description="", photo=None, stock=None):
    name = " ".join(str(name).split())[:100]
    return q(
        "INSERT INTO products (category_id, name, price, description, photo, stock, created_ts) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (category_id, name, int(price), str(description or "")[:2000], photo or None, stock, int(time.time())),
    )


def get_product(product_id):
    return q("SELECT * FROM products WHERE id=?", (product_id,), one=True)


def find_product(category_id, name):
    key = " ".join(str(name).split()).lower()
    for p in q("SELECT * FROM products WHERE category_id=?", (category_id,), many=True):
        if p["name"].lower() == key:
            return p
    return None


def products(category_id, only_active=True, limit=1000, offset=0):
    where = "category_id=?" + (" AND active=1" if only_active else "")
    return q(
        f"SELECT * FROM products WHERE {where} ORDER BY id LIMIT ? OFFSET ?",
        (category_id, limit, offset),
        many=True,
    )


def count_products(category_id, only_active=True):
    where = "category_id=?" + (" AND active=1" if only_active else "")
    return q(f"SELECT COUNT(*) AS n FROM products WHERE {where}", (category_id,), one=True)["n"]


def update_product(product_id, **fields):
    fields = {k: v for k, v in fields.items() if k in PRODUCT_FIELDS}
    if not fields:
        return
    sets = ", ".join(f"{k}=?" for k in fields)
    q(f"UPDATE products SET {sets} WHERE id=?", (*fields.values(), product_id))


def toggle_product(product_id):
    q("UPDATE products SET active = 1 - active WHERE id=?", (product_id,))


def delete_product(product_id):
    q("DELETE FROM cart WHERE product_id=?", (product_id,))
    q("DELETE FROM products WHERE id=?", (product_id,))


# ---------- корзина ----------


def cart_add(user_id, product_id, delta=1):
    """Меняет количество в корзине. Возвращает (результат, количество в корзине).

    Результаты: ok, gone (товара нет), nostock (нет в наличии), limit (больше нет на складе).
    """
    p = get_product(product_id)
    if not p or not p["active"]:
        return "gone", 0
    row = q("SELECT qty FROM cart WHERE user_id=? AND product_id=?", (user_id, product_id), one=True)
    current = row["qty"] if row else 0
    new = current + delta
    if new <= 0:
        q("DELETE FROM cart WHERE user_id=? AND product_id=?", (user_id, product_id))
        return "ok", 0
    if p["stock"] is not None and new > p["stock"]:
        if p["stock"] <= 0:
            return "nostock", current
        return "limit", current
    q(
        "INSERT INTO cart (user_id, product_id, qty) VALUES (?, ?, ?) "
        "ON CONFLICT(user_id, product_id) DO UPDATE SET qty=excluded.qty",
        (user_id, product_id, new),
    )
    return "ok", new


def cart_items(user_id):
    return q(
        "SELECT c.product_id AS product_id, c.qty AS qty, p.name AS name, p.price AS price, "
        "p.stock AS stock, p.active AS active FROM cart c JOIN products p ON p.id=c.product_id "
        "WHERE c.user_id=? ORDER BY p.name",
        (user_id,),
        many=True,
    )


def clean_cart(user_id):
    """Убирает из корзины снятые товары и подрезает количество до остатка. Возвращает заметки."""
    notes = []
    for it in cart_items(user_id):
        if not it["active"]:
            q("DELETE FROM cart WHERE user_id=? AND product_id=?", (user_id, it["product_id"]))
            notes.append(f"«{it['name']}» больше не продаётся, убрал из корзины")
        elif it["stock"] is not None and it["qty"] > it["stock"]:
            if it["stock"] <= 0:
                q("DELETE FROM cart WHERE user_id=? AND product_id=?", (user_id, it["product_id"]))
                notes.append(f"«{it['name']}» закончился, убрал из корзины")
            else:
                q(
                    "UPDATE cart SET qty=? WHERE user_id=? AND product_id=?",
                    (it["stock"], user_id, it["product_id"]),
                )
                notes.append(f"«{it['name']}»: осталось {it['stock']} шт., поправил количество")
    return notes


def cart_clear(user_id):
    q("DELETE FROM cart WHERE user_id=?", (user_id,))


def cart_total(items):
    return sum(it["price"] * it["qty"] for it in items)


def cart_count(user_id):
    return q("SELECT COALESCE(SUM(qty), 0) AS n FROM cart WHERE user_id=?", (user_id,), one=True)["n"]


# ---------- покупатели ----------


def get_customer(user_id):
    return q("SELECT * FROM customers WHERE user_id=?", (user_id,), one=True)


def save_customer(user_id, name, phone, address):
    q(
        "INSERT INTO customers (user_id, name, phone, address) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(user_id) DO UPDATE SET name=excluded.name, phone=excluded.phone, address=excluded.address",
        (user_id, name, phone, address),
    )


# ---------- заказы ----------


def create_order(user_id, username, tg_name, name, phone, address, comment):
    """Превращает корзину в заказ одной транзакцией. Возвращает (id заказа или None, проблемы)."""
    conn = connect()
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT c.product_id, c.qty, p.name, p.price, p.stock, p.active FROM cart c "
            "JOIN products p ON p.id=c.product_id WHERE c.user_id=?",
            (user_id,),
        ).fetchall()
        if not rows:
            conn.execute("ROLLBACK")
            return None, ["Корзина пуста"]
        problems = []
        for r in rows:
            if not r["active"]:
                problems.append(f"«{r['name']}» больше не продаётся")
            elif r["stock"] is not None and r["qty"] > r["stock"]:
                problems.append(f"«{r['name']}»: осталось {r['stock']} шт.")
        if problems:
            conn.execute("ROLLBACK")
            return None, problems

        now = int(time.time())
        total = sum(r["price"] * r["qty"] for r in rows)
        cur = conn.execute(
            "INSERT INTO orders (user_id, username, tg_name, name, phone, address, comment, total, "
            "status, created_ts, updated_ts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?)",
            (user_id, username, tg_name, name, phone, address, comment, total, now, now),
        )
        order_id = cur.lastrowid
        for r in rows:
            conn.execute(
                "INSERT INTO order_items (order_id, product_id, name, price, qty) VALUES (?, ?, ?, ?, ?)",
                (order_id, r["product_id"], r["name"], r["price"], r["qty"]),
            )
            if r["stock"] is not None:
                conn.execute("UPDATE products SET stock = stock - ? WHERE id=?", (r["qty"], r["product_id"]))
        conn.execute("DELETE FROM cart WHERE user_id=?", (user_id,))
        conn.execute("COMMIT")
        return order_id, []
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def get_order(order_id):
    return q("SELECT * FROM orders WHERE id=?", (order_id,), one=True)


def order_items(order_id):
    return q("SELECT * FROM order_items WHERE order_id=? ORDER BY id", (order_id,), many=True)


def list_orders(status=None, user_id=None, limit=10, offset=0):
    where, params = [], []
    if status:
        where.append("status=?")
        params.append(status)
    if user_id is not None:
        where.append("user_id=?")
        params.append(user_id)
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    return q(
        f"SELECT * FROM orders {clause} ORDER BY id DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
        many=True,
    )


def count_orders(status=None):
    if status:
        return q("SELECT COUNT(*) AS n FROM orders WHERE status=?", (status,), one=True)["n"]
    return q("SELECT COUNT(*) AS n FROM orders", one=True)["n"]


def set_status(order_id, status):
    """Меняет статус. Отменённый заказ изменить нельзя, при отмене товары возвращаются на склад."""
    order = get_order(order_id)
    if not order or status not in STATUSES:
        return False
    if order["status"] == "cancelled" or order["status"] == status:
        return False
    if status == "cancelled":
        for it in order_items(order_id):
            if it["product_id"]:
                q(
                    "UPDATE products SET stock = stock + ? WHERE id=? AND stock IS NOT NULL",
                    (it["qty"], it["product_id"]),
                )
    q("UPDATE orders SET status=?, updated_ts=? WHERE id=?", (status, int(time.time()), order_id))
    return True


def stats():
    now = int(time.time())
    by_status = {r["status"]: r["n"] for r in q("SELECT status, COUNT(*) AS n FROM orders GROUP BY status", many=True)}
    done = q("SELECT COALESCE(SUM(total), 0) AS s FROM orders WHERE status='done'", one=True)["s"]
    week = q(
        "SELECT COALESCE(SUM(total), 0) AS s FROM orders WHERE status='done' AND created_ts>=?",
        (now - 7 * 86400,),
        one=True,
    )["s"]
    return {"by_status": by_status, "revenue": done, "revenue_week": week, "products": q("SELECT COUNT(*) AS n FROM products", one=True)["n"]}


# ---------- CSV: импорт и экспорт ----------

HEADER_ALIASES = {
    "category": "category", "категория": "category", "раздел": "category",
    "name": "name", "название": "name", "товар": "name", "наименование": "name",
    "price": "price", "цена": "price",
    "description": "description", "описание": "description",
    "photo": "photo", "фото": "photo", "картинка": "photo",
    "stock": "stock", "остаток": "stock", "количество": "stock",
    "active": "active", "показывать": "active",
}


def import_csv(text):
    """Загружает товары из CSV. Возвращает (добавлено, обновлено, список ошибок)."""
    text = text.lstrip("\ufeff")
    if not text.strip():
        raise ValueError("Файл пустой")
    first = text.splitlines()[0]
    delimiter = ";" if ";" in first else ("," if "," in first else "\t")
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    header = [HEADER_ALIASES.get(h.strip().lower()) for h in rows[0]]
    for need in ("category", "name", "price"):
        if need not in header:
            raise ValueError("В первой строке должны быть колонки: категория, название, цена (остальные по желанию)")

    added = updated = 0
    errors = []
    for line_no, row in enumerate(rows[1:], start=2):
        if not any(cell.strip() for cell in row):
            continue
        data = {}
        for key, cell in zip(header, row):
            if key:
                data[key] = cell.strip()
        category = data.get("category", "")
        name = data.get("name", "")
        price = parse_price(data.get("price", ""))
        if not category or not name:
            errors.append(f"строка {line_no}: нет категории или названия")
            continue
        if price is None:
            errors.append(f"строка {line_no}: непонятная цена «{data.get('price', '')}»")
            continue
        stock = None
        raw_stock = data.get("stock", "")
        if raw_stock:
            if not raw_stock.isdigit():
                errors.append(f"строка {line_no}: остаток должен быть числом, а тут «{raw_stock}»")
                continue
            stock = int(raw_stock)
        active = 0 if data.get("active", "").lower() in ("0", "нет", "no", "false") else 1

        category_id = add_category(category)
        existing = find_product(category_id, name)
        if existing:
            update_product(
                existing["id"],
                price=price,
                description=data.get("description", existing["description"]),
                photo=data.get("photo") or existing["photo"],
                stock=stock,
                active=active,
            )
            updated += 1
        else:
            add_product(category_id, name, price, data.get("description", ""), data.get("photo") or None, stock)
            if not active:
                update_product(find_product(category_id, name)["id"], active=0)
            added += 1
    return added, updated, errors


def export_products_csv():
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["категория", "название", "цена", "описание", "фото", "остаток", "показывать"])
    for c in categories():
        for p in products(c["id"], only_active=False):
            price = f"{p['price'] / 100:.2f}".rstrip("0").rstrip(".")
            w.writerow([c["name"], p["name"], price, p["description"], p["photo"] or "",
                        "" if p["stock"] is None else p["stock"], p["active"]])
    return out.getvalue()


def export_orders_csv():
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["номер", "дата", "статус", "имя", "телефон", "адрес", "комментарий", "сумма", "товары"])
    for o in q("SELECT * FROM orders ORDER BY id", many=True):
        items = "; ".join(f"{i['name']} x{i['qty']}" for i in order_items(o["id"]))
        date = time.strftime("%d.%m.%Y %H:%M", time.localtime(o["created_ts"]))
        w.writerow([o["id"], date, STATUSES.get(o["status"], o["status"]), o["name"], o["phone"],
                    o["address"], o["comment"] or "", f"{o['total'] / 100:.2f}", items])
    return out.getvalue()
