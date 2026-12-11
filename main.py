import os
import sqlite3
import time
from urllib.parse import urlparse

import telebot
from telebot import types

# ---------------- CONFIG ----------------

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
if not TOKEN:
    raise RuntimeError("Не задан TELEGRAM_BOT_TOKEN")

MANAGER_USERNAME = "manager_giftswap"
DB_FILE = "giftswap.db"
COMMISSION_STARS = 50  # комиссия с каждого участника

bot = telebot.TeleBot(TOKEN)

db = sqlite3.connect(DB_FILE, check_same_thread=False)
db.row_factory = sqlite3.Row

# ---------------- DATABASE ----------------

db.execute("""
CREATE TABLE IF NOT EXISTS gifts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner INTEGER NOT NULL,
    name TEXT NOT NULL,
    description TEXT,
    nft_link TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'available'
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS deals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gift_a INTEGER NOT NULL,
    gift_b INTEGER NOT NULL,
    user_a INTEGER NOT NULL,
    user_b INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'Ожидает принятия',
    paid_a INTEGER NOT NULL DEFAULT 0,
    paid_b INTEGER NOT NULL DEFAULT 0
)
""")

# миграция на случай старой БД
for col in ("paid_a", "paid_b"):
    try:
        db.execute(f"ALTER TABLE deals ADD COLUMN {col} INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass

db.execute("""
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS ratings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deal_id INTEGER NOT NULL,
    from_user INTEGER NOT NULL,
    to_user INTEGER NOT NULL,
    stars INTEGER NOT NULL CHECK(stars BETWEEN 1 AND 5),
    created_at TEXT NOT NULL,
    UNIQUE(deal_id, from_user)
)
""")

db.execute("""
INSERT OR IGNORE INTO settings(key, value)
VALUES('started_at', ?)
""", (str(int(time.time())),))

db.commit()


def manager_id():
    row = db.execute(
        "SELECT value FROM settings WHERE key='manager_id'"
    ).fetchone()
    return int(row["value"]) if row else None


def save_manager(user_id):
    db.execute("""
        INSERT OR REPLACE INTO settings(key, value)
        VALUES('manager_id', ?)
    """, (str(user_id),))
    db.commit()


def get_deal(deal_id):
    return db.execute(
        "SELECT * FROM deals WHERE id=?", (deal_id,)
    ).fetchone()


def get_gift(gift_id):
    return db.execute(
        "SELECT * FROM gifts WHERE id=?", (gift_id,)
    ).fetchone()


def valid_nft_link(link):
    try:
        parsed = urlparse(link.strip())
        return (
            parsed.scheme == "https"
            and bool(parsed.netloc)
            and "." in parsed.netloc
        )
    except Exception:
        return False


def main_menu():
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    markup.row("🎁 Добавить NFT", "🔍 Найти NFT")
    markup.row("📨 Мои сделки", "👤 Мой профиль")
    return markup


def user_name(user_id):
    try:
        user = bot.get_chat(user_id)
        if user.username:
            return "@" + user.username
        return user.first_name or str(user_id)
    except Exception:
        return str(user_id)


# ---------------- COMMISSION PAYMENTS ----------------

def send_commission_invoice(user_id, deal_id):
    """Отправляет счёт на оплату комиссии в Stars (XTR) напрямую менеджеру."""
    prices = [types.LabeledPrice(
        label=f"Комиссия GiftSwap (сделка №{deal_id})",
        amount=COMMISSION_STARS  # для XTR amount = кол-во звёзд
    )]
    bot.send_invoice(
        chat_id=user_id,
        title=f"Комиссия GiftSwap №{deal_id}",
        description=(
            f"Оплата комиссии за сделку №{deal_id}. "
            f"{COMMISSION_STARS} Stars зачисляются менеджеру."
        ),
        invoice_payload=f"commission_{deal_id}",
        provider_token="",          # для XTR не нужен
        currency="XTR",             # Telegram Stars
        prices=prices,
        start_parameter=f"deal_{deal_id}"
    )


@bot.pre_checkout_query_handler(func=lambda q: True)
def pre_checkout(query):
    payload = query.invoice_payload or ""
    if not payload.startswith("commission_"):
        bot.answer_pre_checkout_query(
            query.id, ok=False,
            error_message="Неизвестный платёж."
        )
        return

    deal_id = int(payload.split("_")[1])
    deal = get_deal(deal_id)

    if not deal:
        bot.answer_pre_checkout_query(
            query.id, ok=False,
            error_message="Сделка не найдена."
        )
        return

    if query.from_user.id not in (deal["user_a"], deal["user_b"]):
        bot.answer_pre_checkout_query(
            query.id, ok=False,
            error_message="Ты не участник этой сделки."
        )
        return

    # уже оплатил?
    if query.from_user.id == deal["user_a"] and deal["paid_a"]:
        bot.answer_pre_checkout_query(
            query.id, ok=False,
            error_message="Ты уже оплатил комиссию."
        )
        return
    if query.from_user.id == deal["user_b"] and deal["paid_b"]:
        bot.answer_pre_checkout_query(
            query.id, ok=False,
            error_message="Ты уже оплатил комиссию."
        )
        return

    bot.answer_pre_checkout_query(query.id, ok=True)


@bot.message_handler(content_types=["successful_payment"])
def on_payment(message):
    payload = message.successful_payment.invoice_payload
    if not payload.startswith("commission_"):
        return

    deal_id = int(payload.split("_")[1])
    deal = get_deal(deal_id)
    if not deal:
        return

    payer = message.from_user.id

    if payer == deal["user_a"]:
        db.execute(
            "UPDATE deals SET paid_a=1 WHERE id=?", (deal_id,)
        )
    elif payer == deal["user_b"]:
        db.execute(
            "UPDATE deals SET paid_b=1 WHERE id=?", (deal_id,)
        )
    db.commit()

    deal = get_deal(deal_id)

    bot.send_message(
        payer,
        f"✅ Комиссия {COMMISSION_STARS} Stars по сделке №{deal_id} оплачена."
    )

    # уведомим второго участника
    other = deal["user_b"] if payer == deal["user_a"] else deal["user_a"]
    try:
        bot.send_message(
            other,
            f"💫 Второй участник оплатил комиссию по сделке №{deal_id}. "
            f"Не забудь оплатить свои {COMMISSION_STARS} Stars."
        )
    except Exception:
        pass

    # если оба оплатили — запускаем сделку у менеджера
    if deal["paid_a"] and deal["paid_b"]:
        mid = manager_id()
        if mid:
            updated = get_deal(deal_id)
            bot.send_message(
                mid,
                "💰 Оба участника оплатили комиссию!\n\n"
                + manager_deal_message(updated),
                reply_markup=manager_keyboard(updated),
                disable_web_page_preview=True
            )
        for uid in (deal["user_a"], deal["user_b"]):
            try:
                bot.send_message(
                    uid,
                    f"🎉 Оба участника оплатили комиссию по сделке №{deal_id}.\n"
                    f"Ожидайте инструкций от менеджера @{MANAGER_USERNAME}."
                )
            except Exception:
                pass


# ---------------- MANAGER KEYBOARD ----------------

def manager_keyboard(deal):
    markup = types.InlineKeyboardMarkup()
    status = deal["status"]
    deal_id = deal["id"]

    if status == "Обмен принят":
        markup.add(types.InlineKeyboardButton(
            "▶️ Начать приём NFT",
            callback_data=f"mgr_{deal_id}_start"
        ))
    elif status == "Ожидается первый NFT":
        markup.add(types.InlineKeyboardButton(
            "📥 Подтвердить получение первого NFT",
            callback_data=f"mgr_{deal_id}_first"
        ))
    elif status == "Ожидается второй NFT":
        markup.add(types.InlineKeyboardButton(
            "📥 Подтвердить получение второго NFT",
            callback_data=f"mgr_{deal_id}_second"
        ))
    elif status == "Оба NFT получены менеджером":
        markup.add(types.InlineKeyboardButton(
            "📤 Подтвердить передачу первого NFT",
            callback_data=f"mgr_{deal_id}_sendfirst"
        ))
    elif status == "Первый NFT передан":
        markup.add(types.InlineKeyboardButton(
            "📤 Подтвердить передачу второго NFT",
            callback_data=f"mgr_{deal_id}_sendsecond"
        ))
    elif status == "Второй NFT передан":
        markup.add(types.InlineKeyboardButton(
            "🏁 Завершить сделку",
            callback_data=f"mgr_{deal_id}_finish"
        ))

    return markup


def manager_deal_message(deal):
    gift_a = get_gift(deal["gift_a"])
    gift_b = get_gift(deal["gift_b"])
    paid = (
        f"Оплата: A={'✅' if deal['paid_a'] else '❌'} "
        f"B={'✅' if deal['paid_b'] else '❌'}"
    )
    return (
        f"🤝 СДЕЛКА GIFTswap №{deal['id']}\n\n"
        f"Участник А: {user_name(deal['user_a'])}\n"
        f"Участник Б: {user_name(deal['user_b'])}\n\n"
        f"Первый NFT — от участника А:\n"
        f"{gift_a['name']}\n{gift_a['nft_link']}\n\n"
        f"Второй NFT — от участника Б:\n"
        f"{gift_b['name']}\n{gift_b['nft_link']}\n\n"
        f"{paid}\n"
        f"Статус: {deal['status']}"
    )


def notify_participants(deal, message):
    for uid in (deal["user_a"], deal["user_b"]):
        try:
            bot.send_message(uid, message)
        except Exception:
            pass


# ---------------- START ----------------

@bot.message_handler(commands=["start"])
def start(message):
    username = (message.from_user.username or "").lower()

    if username == MANAGER_USERNAME.lower():
        save_manager(message.from_user.id)
        bot.send_message(
            message.chat.id,
            "✅ Ты зарегистрирован как менеджер GiftSwap.\n"
            "Заявки на обмен будут приходить сюда.\n\n"
            "Команда /deals показывает активные сделки."
        )
        return

    bot.send_message(
        message.chat.id,
        "Добро пожаловать в GiftSwap! 🎁\n\n"
        "Здесь можно предлагать обмен NFT-подарками.\n"
        f"Каждая сделка проходит через менеджера @{MANAGER_USERNAME}.\n"
        f"Комиссия — {COMMISSION_STARS} Stars с каждого участника.\n\n"
        "Для добавления NFT обязательно нужна ссылка.",
        reply_markup=main_menu()
    )


# ---------------- ADD NFT ----------------

@bot.message_handler(func=lambda m: m.text == "🎁 Добавить NFT")
def add_gift(message):
    msg = bot.send_message(message.chat.id, "Напиши название своего NFT:")
    bot.register_next_step_handler(msg, gift_name)


def gift_name(message):
    name = (message.text or "").strip()
    if not name or len(name) > 100:
        msg = bot.send_message(
            message.chat.id,
            "Название должно быть от 1 до 100 символов. Попробуй ещё раз:"
        )
        bot.register_next_step_handler(msg, gift_name)
        return
    msg = bot.send_message(message.chat.id, "Напиши описание NFT:")
    bot.register_next_step_handler(msg, lambda m: gift_description(m, name))


def gift_description(message, name):
    description = (message.text or "").strip()
    msg = bot.send_message(
        message.chat.id, "Пришли обязательную HTTPS-ссылку на NFT:"
    )
    bot.register_next_step_handler(
        msg, lambda m: gift_link(m, name, description)
    )


def gift_link(message, name, description):
    link = (message.text or "").strip()
    if not valid_nft_link(link):
        msg = bot.send_message(
            message.chat.id,
            "Ссылка должна начинаться с https://. Отправь ссылку ещё раз:"
        )
        bot.register_next_step_handler(
            msg, lambda m: gift_link(m, name, description)
        )
        return
    db.execute("""
        INSERT INTO gifts(owner, name, description, nft_link, status)
        VALUES(?, ?, ?, ?, 'available')
    """, (message.from_user.id, name, description, link))
    db.commit()
    bot.send_message(
        message.chat.id, "✅ NFT добавлен в GiftSwap!",
        reply_markup=main_menu()
    )


# ---------------- SEARCH NFT ----------------

@bot.message_handler(func=lambda m: m.text == "🔍 Найти NFT")
def search_gifts(message):
    gifts = db.execute("""
        SELECT * FROM gifts
        WHERE status='available' AND owner != ?
        ORDER BY id DESC
    """, (message.from_user.id,)).fetchall()

    if not gifts:
        bot.send_message(message.chat.id, "Пока нет доступных NFT для обмена.")
        return

    for gift in gifts:
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton(
            "Предложить обмен",
            callback_data=f"choose_{gift['id']}"
        ))
        bot.send_message(
            message.chat.id,
            f"🎁 {gift['name']}\n"
            f"Описание: {gift['description'] or 'Нет описания'}\n"
            f"Ссылка: {gift['nft_link']}",
            reply_markup=markup,
            disable_web_page_preview=True
        )


# ---------------- CHOOSE NFT ----------------

@bot.callback_query_handler(func=lambda c: c.data.startswith("choose_"))
def choose_gift(call):
    wanted_id = int(call.data.split("_")[1])
    wanted = get_gift(wanted_id)

    if (
        not wanted
        or wanted["status"] != "available"
        or wanted["owner"] == call.from_user.id
    ):
        bot.answer_callback_query(call.id, "Этот NFT уже недоступен.")
        return

    own_gifts = db.execute("""
        SELECT * FROM gifts
        WHERE owner=? AND status='available'
    """, (call.from_user.id,)).fetchall()

    if not own_gifts:
        bot.answer_callback_query(
            call.id, "Сначала добавь свой NFT.", show_alert=True
        )
        return

    markup = types.InlineKeyboardMarkup()
    for gift in own_gifts:
        markup.add(types.InlineKeyboardButton(
            gift["name"],
            callback_data=f"offer_{wanted_id}_{gift['id']}"
        ))
    bot.answer_callback_query(call.id)
    bot.send_message(
        call.message.chat.id,
        "Выбери NFT, который предлагаешь взамен:",
        reply_markup=markup
    )


# ---------------- CREATE DEAL ----------------

@bot.callback_query_handler(func=lambda c: c.data.startswith("offer_"))
def create_deal(call):
    _, wanted_id, offered_id = call.data.split("_")
    wanted_id = int(wanted_id)
    offered_id = int(offered_id)

    wanted = get_gift(wanted_id)
    offered = get_gift(offered_id)

    if (
        not wanted or not offered
        or wanted["status"] != "available"
        or offered["status"] != "available"
        or offered["owner"] != call.from_user.id
        or wanted["owner"] == call.from_user.id
    ):
        bot.answer_callback_query(call.id, "Один из NFT уже недоступен.")
        return

    if not valid_nft_link(wanted["nft_link"]) or not valid_nft_link(offered["nft_link"]):
        bot.answer_callback_query(
            call.id, "Для обоих NFT обязательны ссылки."
        )
        return

    cur = db.execute("""
        INSERT INTO deals(gift_a, gift_b, user_a, user_b, status)
        VALUES(?, ?, ?, ?, 'Ожидает принятия')
    """, (
        offered_id, wanted_id,
        call.from_user.id, wanted["owner"]
    ))
    db.commit()
    deal_id = cur.lastrowid

    markup = types.InlineKeyboardMarkup()
    markup.row(
        types.InlineKeyboardButton(
            "✅ Принять обмен", callback_data=f"accept_{deal_id}"
        ),
        types.InlineKeyboardButton(
            "❌ Отклонить", callback_data=f"reject_{deal_id}"
        )
    )

    bot.send_message(
        wanted["owner"],
        f"🎁 Новое предложение в GiftSwap!\n\n"
        f"Пользователь: {user_name(call.from_user.id)}\n\n"
        f"Предлагает: {offered['name']}\n"
        f"NFT: {offered['nft_link']}\n\n"
        f"Хочет получить: {wanted['name']}\n"
        f"NFT: {wanted['nft_link']}\n\n"
        f"Комиссия за сделку: {COMMISSION_STARS} Stars с каждого.\n"
        "Принять обмен?",
        reply_markup=markup,
        disable_web_page_preview=True
    )

    bot.answer_callback_query(call.id, "Предложение отправлено.")
    bot.send_message(
        call.message.chat.id,
        f"Предложение №{deal_id} отправлено. Ожидается принятие."
    )


# ---------------- ACCEPT / REJECT ----------------

@bot.callback_query_handler(func=lambda c: c.data.startswith("accept_"))
def accept_deal(call):
    deal_id = int(call.data.split("_")[1])
    deal = get_deal(deal_id)

    if (
        not deal
        or deal["user_b"] != call.from_user.id
        or deal["status"] != "Ожидает принятия"
    ):
        bot.answer_callback_query(call.id, "Предложение недоступно.")
        return

    mid = manager_id()
    if not mid:
        bot.answer_callback_query(
            call.id, "Менеджер ещё не подключил бота.", show_alert=True
        )
        return

    gift_a = get_gift(deal["gift_a"])
    gift_b = get_gift(deal["gift_b"])
    if (
        not gift_a or not gift_b
        or gift_a["status"] != "available"
        or gift_b["status"] != "available"
    ):
        bot.answer_callback_query(call.id, "Один из NFT уже недоступен.")
        return

    # Резервируем подарки и переводим в статус "Обмен принят"
    db.execute(
        "UPDATE gifts SET status='reserved' WHERE id IN (?, ?)",
        (deal["gift_a"], deal["gift_b"])
    )
    db.execute(
        "UPDATE deals SET status='Обмен принят' WHERE id=?",
        (deal_id,)
    )
    db.commit()
    updated = get_deal(deal_id)

    # Оба участника получают счёт на 50 Stars напрямую менеджеру
    for uid in (deal["user_a"], deal["user_b"]):
        try:
            send_commission_invoice(uid, deal_id)
        except Exception:
            pass

    bot.send_message(
        deal["user_a"],
        f"✅ Обмен №{deal_id} принят!\n"
        f"Оплати комиссию {COMMISSION_STARS} Stars (счёт выше) — "
        f"после оплаты обоими участниками сделка начнётся."
    )
    bot.send_message(
        deal["user_b"],
        f"✅ Обмен №{deal_id} принят!\n"
        f"Оплати комиссию {COMMISSION_STARS} Stars (счёт выше) — "
        f"после оплаты обоими участниками сделка начнётся."
    )

    bot.answer_callback_query(call.id, "Обмен принят!")
    try:
        bot.edit_message_reply_markup(
            call.message.chat.id,
            call.message.message_id,
            reply_markup=None
        )
    except Exception:
        pass


@bot.callback_query_handler(func=lambda c: c.data.startswith("reject_"))
def reject_deal(call):
    deal_id = int(call.data.split("_")[1])
    deal = get_deal(deal_id)

    if (
        not deal
        or deal["user_b"] != call.from_user.id
        or deal["status"] != "Ожидает принятия"
    ):
        bot.answer_callback_query(call.id, "Предложение недоступно.")
        return

    db.execute(
        "UPDATE deals SET status='Отклонено' WHERE id=?", (deal_id,)
    )
    db.commit()
    bot.send_message(
        deal["user_a"], f"Предложение №{deal_id} отклонено."
    )
    bot.answer_callback_query(call.id, "Предложение отклонено.")
    try:
        bot.edit_message_reply_markup(
            call.message.chat.id,
            call.message.message_id,
            reply_markup=None
        )
    except Exception:
        pass


# ---------------- MANAGER ACTIONS ----------------

@bot.callback_query_handler(func=lambda c: c.data.startswith("mgr_"))
def manager_action(call):
    if call.from_user.id != manager_id():
        bot.answer_callback_query(
            call.id,
            "Эта кнопка доступна только менеджеру.",
            show_alert=True
        )
        return

    _, deal_id, action = call.data.split("_")
    deal_id = int(deal_id)
    deal = get_deal(deal_id)
    if not deal:
        bot.answer_callback_query(call.id, "Сделка не найдена.")
        return

    # Страховка: приём NFT начинается только после оплаты обоими
    if action == "start" and not (deal["paid_a"] and deal["paid_b"]):
        bot.answer_callback_query(
            call.id,
            "Нельзя начать: комиссия оплачена не всеми участниками.",
            show_alert=True
        )
        return

    transitions = {
        ("Обмен принят", "start"): "Ожидается первый NFT",
        ("Ожидается первый NFT", "first"): "Ожидается второй NFT",
        ("Ожидается второй NFT", "second"): "Оба NFT получены менеджером",
        ("Оба NFT получены менеджером", "sendfirst"): "Первый NFT передан",
        ("Первый NFT передан", "sendsecond"): "Второй NFT передан",
        ("Второй NFT передан", "finish"): "Сделка завершена"
    }
    new_status = transitions.get((deal["status"], action))
    if not new_status:
        bot.answer_callback_query(call.id, "Это действие сейчас недоступно.")
        return

    db.execute(
        "UPDATE deals SET status=? WHERE id=?", (new_status, deal_id)
    )
    if new_status == "Сделка завершена":
        db.execute(
            "UPDATE gifts SET status='exchanged' WHERE id IN (?, ?)",
            (deal["gift_a"], deal["gift_b"])
        )
    db.commit()
    updated = get_deal(deal_id)

    bot.answer_callback_query(call.id, "Статус обновлён.")
    if new_status == "Сделка завершена":
        for uid, partner in [
            (deal["user_a"], deal["user_b"]),
            (deal["user_b"], deal["user_a"])
        ]:
            bot.send_message(
                uid,
                f"🏁 Сделка №{deal_id} завершена!\n\n"
                f"⭐ Оцени второго участника: {user_name(partner)}",
                reply_markup=rating_keyboard(deal_id)
            )
    else:
        notify_participants(
            updated,
            f"🔔 Сделка №{deal_id}\nНовый статус: {new_status}"
        )
    try:
        bot.edit_message_text(
            manager_deal_message(updated),
            call.message.chat.id,
            call.message.message_id,
            reply_markup=manager_keyboard(updated),
            disable_web_page_preview=True
        )
    except Exception:
        pass


# ---------------- MY DEALS ----------------

@bot.message_handler(func=lambda m: m.text == "📨 Мои сделки")
def my_deals(message):
    deals = db.execute("""
        SELECT * FROM deals
        WHERE user_a=? OR user_b=?
        ORDER BY id DESC
    """, (message.from_user.id, message.from_user.id)).fetchall()

    if not deals:
        bot.send_message(message.chat.id, "У тебя пока нет сделок.")
        return

    for deal in deals:
        bot.send_message(
            message.chat.id,
            f"🤝 Сделка №{deal['id']}\n"
            f"Статус: {deal['status']}\n"
            f"Оплата: "
            f"A={'✅' if deal['paid_a'] else '❌'}, "
            f"B={'✅' if deal['paid_b'] else '❌'}"
        )


# ---------------- MANAGER DEALS ----------------

@bot.message_handler(commands=["deals"])
def manager_deals(message):
    if message.from_user.id != manager_id():
        bot.send_message(message.chat.id, "Эта команда доступна только менеджеру.")
        return

    deals = db.execute("""
        SELECT * FROM deals
        WHERE status NOT IN ('Сделка завершена', 'Отклонено')
        ORDER BY id DESC
    """).fetchall()

    if not deals:
        bot.send_message(message.chat.id, "Активных сделок нет.")
        return

    for deal in deals:
        bot.send_message(
            message.chat.id,
            manager_deal_message(deal),
            reply_markup=manager_keyboard(deal),
            disable_web_page_preview=True
        )


# ---------------- PROFILE ----------------

@bot.message_handler(func=lambda m: m.text == "👤 Мой профиль")
def profile(message):
    count = db.execute("""
        SELECT COUNT(*) AS total FROM gifts
        WHERE owner=? AND status='available'
    """, (message.from_user.id,)).fetchone()["total"]

    bot.send_message(
        message.chat.id,
        f"👤 Профиль GiftSwap\n\n"
        f"Доступных NFT: {count}\n"
        f"Менеджер: @{MANAGER_USERNAME}\n"
        f"Комиссия: {COMMISSION_STARS} Stars"
    )


# ---------------- INFO ----------------

@bot.message_handler(commands=["info"])
def info(message):
    bot.send_message(
        message.chat.id,
        "🎁 GiftSwap — обмен NFT-подарками!\n\n"
        "🔍 Ищи подарки и предлагай обмен.\n"
        f"🤝 Все сделки проходят через менеджера @{MANAGER_USERNAME}.\n"
        f"⭐ Комиссия — {COMMISSION_STARS} Stars с каждого участника. "
        "Оплата звёздами напрямую на аккаунт менеджера, без подарков.\n\n"
        f"⚠️ Передавайте NFT только проверенному менеджеру "
        f"@{MANAGER_USERNAME} в рамках подтверждённой сделки. "
        "Не отправляйте подарки посторонним лицам."
    )


# ---------------- RATINGS ----------------

def rating_keyboard(deal_id):
    markup = types.InlineKeyboardMarkup()
    buttons = []
    for stars in range(1, 6):
        buttons.append(types.InlineKeyboardButton(
            "⭐" * stars, callback_data=f"rate_{deal_id}_{stars}"
        ))
    markup.row(*buttons)
    return markup


@bot.callback_query_handler(func=lambda c: c.data.startswith("rate_"))
def rate_deal(call):
    _, deal_id, stars = call.data.split("_")
    deal_id = int(deal_id)
    stars = int(stars)

    if stars < 1 or stars > 5:
        bot.answer_callback_query(call.id, "Недопустимая оценка.")
        return

    deal = get_deal(deal_id)
    if not deal or deal["status"] != "Сделка завершена":
        bot.answer_callback_query(
            call.id, "Оценить можно только завершённую сделку."
        )
        return

    if call.from_user.id == deal["user_a"]:
        recipient = deal["user_b"]
    elif call.from_user.id == deal["user_b"]:
        recipient = deal["user_a"]
    else:
        bot.answer_callback_query(call.id, "Ты не участник этой сделки.")
        return

    try:
        db.execute("""
            INSERT INTO ratings(deal_id, from_user, to_user, stars, created_at)
            VALUES(?, ?, ?, ?, ?)
        """, (
            deal_id, call.from_user.id, recipient, stars,
            __import__("datetime").datetime.now().isoformat()
        ))
        db.commit()
    except sqlite3.IntegrityError:
        bot.answer_callback_query(
            call.id, "Ты уже оценил этого участника."
        )
        return

    bot.answer_callback_query(call.id, "Спасибо за оценку!")
    try:
        bot.edit_message_text(
            f"✅ Твоя оценка: {'⭐' * stars}\nСпасибо за отзыв!",
            call.message.chat.id,
            call.message.message_id
        )
    except Exception:
        pass

    try:
        bot.send_message(
            recipient,
            f"⭐ Участник сделки №{deal_id} оставил тебе оценку: "
            f"{'⭐' * stars}"
        )
    except Exception:
        pass


# ---------------- STATS ----------------

@bot.message_handler(commands=["stats"])
def statistics(message):
    total = db.execute("SELECT COUNT(*) AS n FROM deals").fetchone()["n"]
    completed = db.execute("""
        SELECT COUNT(*) AS n FROM deals
        WHERE status='Сделка завершена'
    """).fetchone()["n"]
    participants = db.execute("""
        SELECT COUNT(*) AS n FROM (
            SELECT user_a AS uid FROM deals
            UNION
            SELECT user_b AS uid FROM deals
            UNION
            SELECT owner AS uid FROM gifts
        )
    """).fetchone()["n"]
    rating_data = db.execute("""
        SELECT COUNT(*) AS n, AVG(stars) AS avg FROM ratings
    """).fetchone()

    started = db.execute(
        "SELECT value FROM settings WHERE key='started_at'"
    ).fetchone()
    start_timestamp = int(started["value"])
    seconds = max(0, int(time.time()) - start_timestamp)
    days = seconds // 86400
    hours = (seconds % 86400) // 3600
    minutes = (seconds % 3600) // 60

    average = (
        f"{rating_data['avg']:.2f} / 5"
        if rating_data["avg"] is not None else "Пока нет оценок"
    )

    revenue = completed * COMMISSION_STARS * 2

    bot.send_message(
        message.chat.id,
        "📊 СТАТИСТИКА GIFTSWAP\n\n"
        f"⏳ Время работы: {days} дн. {hours} ч. {minutes} мин.\n"
        f"🤝 Всего сделок: {total}\n"
        f"🏆 Успешных сделок: {completed}\n"
        f"👥 Участников: {participants}\n"
        f"⭐ Средняя оценка: {average}\n"
        f"📝 Всего оценок: {rating_data['n']}\n"
        f"💰 Комиссия: {COMMISSION_STARS} Stars ×2 с сделки\n"
        f"💵 Собрано комиссий: ~{revenue} Stars\n\n"
        f"Менеджер: @{MANAGER_USERNAME}"
    )


print("GiftSwap запущен")
bot.infinity_polling(skip_pending=True)
