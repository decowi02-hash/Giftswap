import os
import sqlite3
import time
import threading
from datetime import datetime, timedelta
from urllib.parse import urlparse, quote

import telebot
from telebot import types

# ---------------- CONFIG ----------------

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
if not TOKEN:
    raise RuntimeError("Не задан TELEGRAM_BOT_TOKEN")

MANAGER_USERNAME = "manager_giftswap"
DB_FILE = "giftswap.db"
BASE_COMMISSION = 50
MIN_COMMISSION = 25
REFERRAL_DISCOUNT = 1
REFERRAL_LEVELS = [
    (5, 2),
    (10, 5),
    (25, 10),
]
MAX_ACTIVE_DEALS = 3
SPEEDUP_PRICE = 10
STREAK_FOR_FREE = 5
REMIND_PENDING_HOURS = 24
REMIND_PAID_HOURS = 1

bot = telebot.TeleBot(TOKEN)

db = sqlite3.connect(DB_FILE, check_same_thread=False)
db.row_factory = sqlite3.Row
from telebot.apihelper import ApiTelegramException

REQUIRED_CHANNEL = "@giftswap_news"

def check_subscription(user_id):
    """Возвращает True, если пользователь подписан на канал."""
    try:
        member = bot.get_chat_member(REQUIRED_CHANNEL, user_id)
        # Валидные статусы: member (подписан), administrator, creator
        if member.status in ("member", "administrator", "creator"):
            return True
        return False
    except ApiTelegramException:
        # Если пользователь не найден или другая ошибка — считаем, что не подписан
        return False

def require_subscription(func):
    """Декоратор: пускает дальше только подписанных."""
    def wrapper(message, *args, **kwargs):
        if not check_subscription(message.from_user.id):
            markup = types.InlineKeyboardMarkup()
            markup.add(types.InlineKeyboardButton(
                "📢 Подписаться на канал",
                url=f"https://t.me/{REQUIRED_CHANNEL.lstrip('@')}"
            ))
            bot.send_message(
                message.chat.id,
                "⚠️ Для использования бота подпишись на наш канал:\n"
                f"{REQUIRED_CHANNEL}\n\n"
                "После подписки нажми /start снова.",
                reply_markup=markup
            )
            return
        return func(message, *args, **kwargs)
    return wrapper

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
    paid_b INTEGER NOT NULL DEFAULT 0,
    paid_a_charge TEXT,
    paid_b_charge TEXT,
    speedup INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
)
""")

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
    comment TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(deal_id, from_user)
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    verified INTEGER NOT NULL DEFAULT 0,
    referrer INTEGER,
    completed_deals INTEGER NOT NULL DEFAULT 0,
    streak INTEGER NOT NULL DEFAULT 0,
    free_deal_available INTEGER NOT NULL DEFAULT 0,
    referral_bonus_applied INTEGER NOT NULL DEFAULT 0
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS bans (
    user_id INTEGER PRIMARY KEY,
    reason TEXT,
    banned_at TEXT NOT NULL
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS admin_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    admin_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    details TEXT,
    created_at TEXT NOT NULL
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS promos (
    code TEXT PRIMARY KEY,
    discount INTEGER NOT NULL,
    max_uses INTEGER NOT NULL DEFAULT 0,
    used INTEGER NOT NULL DEFAULT 0,
    created_by INTEGER NOT NULL,
    created_at TEXT NOT NULL
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS user_promos (
    user_id INTEGER PRIMARY KEY,
    code TEXT NOT NULL,
    discount INTEGER NOT NULL
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS favorites (
    user_id INTEGER NOT NULL,
    gift_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(user_id, gift_id)
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS deal_feedback (
    deal_id INTEGER NOT NULL,
    from_user INTEGER NOT NULL,
    comment TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(deal_id, from_user)
)
""")

for col, ddl in [
    ("paid_a", "ALTER TABLE deals ADD COLUMN paid_a INTEGER NOT NULL DEFAULT 0"),
    ("paid_b", "ALTER TABLE deals ADD COLUMN paid_b INTEGER NOT NULL DEFAULT 0"),
    ("paid_a_charge", "ALTER TABLE deals ADD COLUMN paid_a_charge TEXT"),
    ("paid_b_charge", "ALTER TABLE deals ADD COLUMN paid_b_charge TEXT"),
    ("speedup", "ALTER TABLE deals ADD COLUMN speedup INTEGER NOT NULL DEFAULT 0"),
    ("created_at", "ALTER TABLE deals ADD COLUMN created_at TEXT"),
    ("streak", "ALTER TABLE users ADD COLUMN streak INTEGER NOT NULL DEFAULT 0"),
    ("free_deal_available", "ALTER TABLE users ADD COLUMN free_deal_available INTEGER NOT NULL DEFAULT 0"),
    ("comment", "ALTER TABLE ratings ADD COLUMN comment TEXT"),
]:
    try:
        db.execute(ddl)
    except sqlite3.OperationalError:
        pass

db.execute("""
INSERT OR IGNORE INTO settings(key, value)
VALUES('started_at', ?)
""", (str(int(time.time())),))

db.commit()


# ---------------- LOG ----------------

def log_action(admin_id, action, details=""):
    db.execute("""
        INSERT INTO admin_log(admin_id, action, details, created_at)
        VALUES(?, ?, ?, ?)
    """, (
        admin_id, action, details,
        datetime.now().isoformat()
    ))
    db.commit()


# ---------------- BANS ----------------

def is_banned(user_id):
    return db.execute(
        "SELECT 1 FROM bans WHERE user_id=?", (user_id,)
    ).fetchone() is not None


def ban_user(user_id, reason=""):
    db.execute("""
        INSERT OR REPLACE INTO bans(user_id, reason, banned_at)
        VALUES(?, ?, ?)
    """, (user_id, reason, datetime.now().isoformat()))
    db.commit()


def unban_user(user_id):
    db.execute("DELETE FROM bans WHERE user_id=?", (user_id,))
    db.commit()


def guard_banned(func):
    def wrapper(message, *args, **kwargs):
        if is_banned(message.from_user.id):
            bot.send_message(
                message.chat.id,
                "🚫 Ты заблокирован в GiftSwap. Обратись к менеджеру."
            )
            return
        return func(message, *args, **kwargs)
    return wrapper


# ---------------- USER HELPERS ----------------

def ensure_user(user_id, referrer=None):
    row = db.execute(
        "SELECT * FROM users WHERE user_id=?", (user_id,)
    ).fetchone()
    if row is None:
        db.execute(
            "INSERT INTO users(user_id, referrer) VALUES(?, ?)",
            (user_id, referrer)
        )
        db.commit()
        return db.execute(
            "SELECT * FROM users WHERE user_id=?", (user_id,)
        ).fetchone()
    return row


def user_commission(user_id):
    ensure_user(user_id)
    row = db.execute(
        "SELECT * FROM users WHERE user_id=?", (user_id,)
    ).fetchone()

    if row["free_deal_available"]:
        return 0

    referrer = row["referrer"]
    discount = 0
    if referrer:
        invited = db.execute("""
            SELECT COUNT(*) AS n FROM users
            WHERE referrer=? AND completed_deals > 0
        """, (referrer,)).fetchone()["n"]
        discount += invited * REFERRAL_DISCOUNT
        for threshold, bonus in REFERRAL_LEVELS:
            if invited >= threshold:
                discount += bonus

    promo = db.execute(
        "SELECT discount FROM user_promos WHERE user_id=?", (user_id,)
    ).fetchone()
    if promo:
        discount += promo["discount"]

    return max(BASE_COMMISSION - discount, MIN_COMMISSION)


def referral_link(user_id):
    bot_username = bot.get_me().username
    return f"https://t.me/{bot_username}?start=ref_{user_id}"


# ---------------- BASIC HELPERS ----------------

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


def link_exists(link):
    return db.execute(
        "SELECT 1 FROM gifts WHERE nft_link=?", (link.strip(),)
    ).fetchone() is not None


def active_deals_count(user_id):
    return db.execute("""
        SELECT COUNT(*) AS n FROM deals
        WHERE (user_a=? OR user_b=?)
          AND status NOT IN ('Сделка завершена', 'Отклонено', 'Отменена')
    """, (user_id, user_id)).fetchone()["n"]


def main_menu():
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    markup.row("🎁 Добавить NFT", "🔍 Найти NFT")
    markup.row("📨 Мои сделки", "👤 Мой профиль")
    markup.row("🔗 Пригласить друга", "🏆 Топ рефералов")
    markup.row("⭐ Избранное", "📜 История")
    return markup


def user_name(user_id):
    try:
        user = bot.get_chat(user_id)
        if user.username:
            return "@" + user.username
        return user.first_name or str(user_id)
    except Exception:
        return str(user_id)


def user_rating(user_id):
    row = db.execute("""
        SELECT COUNT(*) AS n, AVG(stars) AS avg
        FROM ratings WHERE to_user=?
    """, (user_id,)).fetchone()
    if not row["n"]:
        return "нет оценок"
    return f"{row['avg']:.2f}/5 ({row['n']})"


# ---------------- COMMISSION VIA GIFT ----------------

def commission_instructions(user_id, deal_id):
    amount = user_commission(user_id)
    if amount <= 0:
        deal = get_deal(deal_id)
        if user_id == deal["user_a"]:
            db.execute(
                "UPDATE deals SET paid_a=1, paid_a_charge='free' WHERE id=?",
                (deal_id,)
            )
        else:
            db.execute(
                "UPDATE deals SET paid_b=1, paid_b_charge='free' WHERE id=?",
                (deal_id,)
            )
        db.commit()
        bot.send_message(
            user_id,
            f"🎁 Бесплатная сделка №{deal_id} активирована!"
        )
        _check_both_confirmed(deal_id)
        return

    try:
        bot.send_message(
            user_id,
            f"💸 Комиссия по сделке №{deal_id} — {amount} Stars.\n\n"
            f"Передайте подарок на {amount} Stars менеджеру "
            f"@{MANAGER_USERNAME} (Telegram Gifts → Отправить подарок).\n\n"
            f"После отправки нажмите кнопку «✅ Я отправил подарок» — "
            f"менеджер проверит и подтвердит получение.\n\n"
            f"⚠️ Сделка начнётся только после подтверждения обоих подарков.",
            reply_markup=gift_sent_keyboard(deal_id)
        )
    except Exception:
        pass


def gift_sent_keyboard(deal_id):
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(
        "✅ Я отправил подарок",
        callback_data=f"giftsent_{deal_id}"
    ))
    return markup


@bot.callback_query_handler(func=lambda c: c.data.startswith("giftsent_"))
def gift_sent(call):
    deal_id = int(call.data.split("_")[1])
    deal = get_deal(deal_id)
    if not deal:
        bot.answer_callback_query(call.id, "Сделка не найдена.")
        return
    if call.from_user.id not in (deal["user_a"], deal["user_b"]):
        bot.answer_callback_query(call.id, "Ты не участник сделки.")
        return

    if call.from_user.id == deal["user_a"]:
        if deal["paid_a"]:
            bot.answer_callback_query(call.id, "Ты уже отметил отправку.")
            return
        db.execute(
            "UPDATE deals SET paid_a=1, paid_a_charge='gift' WHERE id=?",
            (deal_id,)
        )
    else:
        if deal["paid_b"]:
            bot.answer_callback_query(call.id, "Ты уже отметил отправку.")
            return
        db.execute(
            "UPDATE deals SET paid_b=1, paid_b_charge='gift' WHERE id=?",
            (deal_id,)
        )
    db.commit()

    bot.answer_callback_query(call.id, "Отмечено. Ждём подтверждения менеджера.")
    bot.send_message(
        call.message.chat.id,
        "✅ Отметка принята. Менеджер проверит подарок и подтвердит."
    )

    mid = manager_id()
    if mid:
        updated = get_deal(deal_id)
        bot.send_message(
            mid,
            f"🎁 Участник {user_name(call.from_user.id)} отметил отправку "
            f"подарка-комиссии по сделке №{deal_id}.\n\n"
            f"Проверь получение подарка и подтверди.",
            reply_markup=manager_commission_keyboard(updated),
            disable_web_page_preview=True
        )


def manager_commission_keyboard(deal):
    markup = types.InlineKeyboardMarkup()
    deal_id = deal["id"]
    if deal["paid_a"] and deal["paid_a_charge"] != "confirmed":
        markup.add(types.InlineKeyboardButton(
            "✅ Подтвердить подарок от А",
            callback_data=f"confgift_{deal_id}_a"
        ))
    if deal["paid_b"] and deal["paid_b_charge"] != "confirmed":
        markup.add(types.InlineKeyboardButton(
            "✅ Подтвердить подарок от Б",
            callback_data=f"confgift_{deal_id}_b"
        ))
    return markup


@bot.callback_query_handler(func=lambda c: c.data.startswith("confgift_"))
def confirm_gift(call):
    if call.from_user.id != manager_id():
        bot.answer_callback_query(call.id, "Только менеджер.", show_alert=True)
        return

    _, deal_id, side = call.data.split("_")
    deal_id = int(deal_id)
    deal = get_deal(deal_id)
    if not deal:
        bot.answer_callback_query(call.id, "Сделка не найдена.")
        return

    if side == "a":
        db.execute(
            "UPDATE deals SET paid_a_charge='confirmed' WHERE id=?",
            (deal_id,)
        )
    else:
        db.execute(
            "UPDATE deals SET paid_b_charge='confirmed' WHERE id=?",
            (deal_id,)
        )
    db.commit()

    deal = get_deal(deal_id)
    bot.answer_callback_query(call.id, "Подарок подтверждён.")
    _check_both_confirmed(deal_id)


def _check_both_confirmed(deal_id):
    deal = get_deal(deal_id)
    if not deal:
        return
    a_ok = deal["paid_a_charge"] in ("confirmed", "free")
    b_ok = deal["paid_b_charge"] in ("confirmed", "free")
    if not (a_ok and b_ok):
        return

    mid = manager_id()
    if mid:
        updated = get_deal(deal_id)
        bot.send_message(
            mid,
            "💰 Оба подарка-комиссии подтверждены!\n\n"
            + manager_deal_message(updated),
            reply_markup=manager_keyboard(updated),
            disable_web_page_preview=True
        )
    for uid in (deal["user_a"], deal["user_b"]):
        try:
            bot.send_message(
                uid,
                f"🎉 Комиссия по сделке №{deal_id} подтверждена обоими.\n"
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
    speedup = "⚡ Ускорена\n" if deal["speedup"] else ""
    return (
        f"🤝 СДЕЛКА GIFTswap №{deal['id']}\n\n"
        f"Участник А: {user_name(deal['user_a'])} "
        f"(⭐ {user_rating(deal['user_a'])})\n"
        f"Участник Б: {user_name(deal['user_b'])} "
        f"(⭐ {user_rating(deal['user_b'])})\n\n"
        f"Первый NFT — от участника А:\n"
        f"{gift_a['name']}\n{gift_a['nft_link']}\n\n"
        f"Второй NFT — от участника Б:\n"
        f"{gift_b['name']}\n{gift_b['nft_link']}\n\n"
        f"{paid}\n{speedup}"
        f"Статус: {deal['status']}"
    )


def notify_participants(deal, message):
    for uid in (deal["user_a"], deal["user_b"]):
        try:
            bot.send_message(uid, message)
        except Exception:
            pass


def rating_keyboard(deal_id):
    markup = types.InlineKeyboardMarkup()
    buttons = []
    for stars in range(1, 6):
        buttons.append(types.InlineKeyboardButton(
            "⭐" * stars, callback_data=f"rate_{deal_id}_{stars}"
        ))
    markup.row(*buttons)
    return markup
    # ---------------- START ----------------

@bot.message_handler(commands=["start"])
def start(message):
    username = (message.from_user.username or "").lower()

    if is_banned(message.from_user.id):
        bot.send_message(
            message.chat.id,
            "🚫 Ты заблокирован в GiftSwap. Обратись к менеджеру."
        )
        return

    if username == MANAGER_USERNAME.lower():
        save_manager(message.from_user.id)
        ensure_user(message.from_user.id)
        bot.send_message(
            message.chat.id,
            "✅ Ты зарегистрирован как менеджер GiftSwap.\n"
            "Заявки на обмен будут приходить сюда.\n\n"
            "/deals — активные сделки\n"
            "/log — последние действия\n"
            "/ban <id> <причина>, /unban <id>\n"
            "/createpromo <код> <скидка> [лимит]\n"
            "/summary — сводка за сегодня"
        )
        return

    parts = (message.text or "").split(maxsplit=1)
    referrer = None
    if len(parts) == 2 and parts[1].startswith("ref_"):
        try:
            ref_id = int(parts[1][4:])
            if ref_id != message.from_user.id:
                referrer = ref_id
        except ValueError:
            pass

    ensure_user(message.from_user.id, referrer)

    bot.send_message(
        message.chat.id,
        "Добро пожаловать в GiftSwap! 🎁\n\n"
        "Здесь можно предлагать обмен NFT-подарками.\n"
        f"Каждая сделка проходит через менеджера @{MANAGER_USERNAME}.\n"
        f"Комиссия — от {MIN_COMMISSION} до {BASE_COMMISSION} Stars "
        "подарком менеджеру с каждого участника.\n\n"
        "Твоя комиссия сейчас: "
        f"⭐ {user_commission(message.from_user.id)} Stars.\n\n"
        "Для добавления NFT обязательно нужна ссылка.",
        reply_markup=main_menu()
    )


# ---------------- ADD NFT ----------------

@bot.message_handler(func=lambda m: m.text == "🎁 Добавить NFT")
@guard_banned
def add_gift(message):
    ensure_user(message.from_user.id)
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
    if link_exists(link):
        msg = bot.send_message(
            message.chat.id,
            "⚠️ Этот NFT уже добавлен в GiftSwap. Укажи другую ссылку:"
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
@guard_banned
def search_gifts(message):
    ensure_user(message.from_user.id)
    markup = types.InlineKeyboardMarkup()
    markup.row(
        types.InlineKeyboardButton("🆕 Все", callback_data="search_all"),
        types.InlineKeyboardButton(
            "🏅 Только проверенные", callback_data="search_verified"
        )
    )
    markup.row(
        types.InlineKeyboardButton(
            "📅 Новые сначала", callback_data="search_new"
        ),
        types.InlineKeyboardButton(
            "📅 Старые сначала", callback_data="search_old"
        )
    )
    bot.send_message(
        message.chat.id, "Выбери фильтр поиска:", reply_markup=markup
    )


@bot.callback_query_handler(func=lambda c: c.data.startswith("search_"))
def search_filter(call):
    mode = call.data.split("_", 1)[1]

    query = """
        SELECT g.* FROM gifts g
        JOIN users u ON u.user_id = g.owner
        WHERE g.status='available' AND g.owner != ?
    """
    params = [call.from_user.id]

    if mode == "verified":
        query += " AND u.verified=1"
    if mode == "new":
        query += " ORDER BY g.id DESC"
    elif mode == "old":
        query += " ORDER BY g.id ASC"
    else:
        query += " ORDER BY g.id DESC"

    gifts = db.execute(query, params).fetchall()
    bot.answer_callback_query(call.id)
    if not gifts:
        bot.send_message(
            call.message.chat.id,
            "Пока нет доступных NFT по этому фильтру."
        )
        return

    for gift in gifts:
        owner_row = db.execute(
            "SELECT verified FROM users WHERE user_id=?",
            (gift["owner"],)
        ).fetchone()
        badge = "🏅 " if owner_row and owner_row["verified"] else ""
        is_fav = db.execute(
            "SELECT 1 FROM favorites WHERE user_id=? AND gift_id=?",
            (call.from_user.id, gift["id"])
        ).fetchone() is not None

        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton(
            "Предложить обмен", callback_data=f"choose_{gift['id']}"
        ))
        markup.add(types.InlineKeyboardButton(
            "💔 Убрать из избранного" if is_fav else "⭐ В избранное",
            callback_data=f"fav_{gift['id']}"
        ))
        bot.send_message(
            call.message.chat.id,
            f"{badge}🎁 {gift['name']}\n"
            f"Описание: {gift['description'] or 'Нет описания'}\n"
            f"Ссылка: {gift['nft_link']}",
            reply_markup=markup,
            disable_web_page_preview=True
        )


# ---------------- FAVORITES ----------------

@bot.callback_query_handler(func=lambda c: c.data.startswith("fav_"))
def toggle_favorite(call):
    gift_id = int(call.data.split("_")[1])
    gift = get_gift(gift_id)
    if not gift:
        bot.answer_callback_query(call.id, "NFT не найден.")
        return

    existing = db.execute(
        "SELECT 1 FROM favorites WHERE user_id=? AND gift_id=?",
        (call.from_user.id, gift_id)
    ).fetchone()

    if existing:
        db.execute(
            "DELETE FROM favorites WHERE user_id=? AND gift_id=?",
            (call.from_user.id, gift_id)
        )
        db.commit()
        bot.answer_callback_query(call.id, "Убрано из избранного.")
    else:
        db.execute("""
            INSERT OR IGNORE INTO favorites(user_id, gift_id, created_at)
            VALUES(?, ?, ?)
        """, (
            call.from_user.id, gift_id, datetime.now().isoformat()
        ))
        db.commit()
        bot.answer_callback_query(call.id, "⭐ Добавлено в избранное.")


@bot.message_handler(func=lambda m: m.text == "⭐ Избранное")
def show_favorites(message):
    rows = db.execute("""
        SELECT g.* FROM favorites f
        JOIN gifts g ON g.id = f.gift_id
        WHERE f.user_id=?
        ORDER BY f.created_at DESC
    """, (message.from_user.id,)).fetchall()

    if not rows:
        bot.send_message(message.chat.id, "У тебя пока нет избранных NFT.")
        return

    for gift in rows:
        markup = types.InlineKeyboardMarkup()
        if gift["status"] == "available" and gift["owner"] != message.from_user.id:
            markup.add(types.InlineKeyboardButton(
                "Предложить обмен", callback_data=f"choose_{gift['id']}"
            ))
        markup.add(types.InlineKeyboardButton(
            "💔 Убрать из избранного", callback_data=f"fav_{gift['id']}"
        ))
        status_line = (
            "✅ Доступен" if gift["status"] == "available"
            else f"⏳ {gift['status']}"
        )
        bot.send_message(
            message.chat.id,
            f"⭐ {gift['name']}\n{status_line}\n"
            f"Ссылка: {gift['nft_link']}",
            reply_markup=markup,
            disable_web_page_preview=True
        )


# ---------------- CHOOSE NFT ----------------

@bot.callback_query_handler(func=lambda c: c.data.startswith("choose_"))
def choose_gift(call):
    if is_banned(call.from_user.id):
        bot.answer_callback_query(call.id, "Ты заблокирован.", show_alert=True)
        return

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
    if is_banned(call.from_user.id):
        bot.answer_callback_query(call.id, "Ты заблокирован.", show_alert=True)
        return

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

    if active_deals_count(call.from_user.id) >= MAX_ACTIVE_DEALS:
        bot.answer_callback_query(
            call.id,
            f"У тебя уже {MAX_ACTIVE_DEALS} активные сделки. "
            "Заверши или отмени одну.",
            show_alert=True
        )
        return
    if active_deals_count(wanted["owner"]) >= MAX_ACTIVE_DEALS:
        bot.answer_callback_query(
            call.id,
            "У второго участника уже максимум активных сделок.",
            show_alert=True
        )
        return

    ensure_user(call.from_user.id)
    ensure_user(wanted["owner"])

    cur = db.execute("""
        INSERT INTO deals(gift_a, gift_b, user_a, user_b, status, created_at)
        VALUES(?, ?, ?, ?, 'Ожидает принятия', ?)
    """, (
        offered_id, wanted_id,
        call.from_user.id, wanted["owner"],
        datetime.now().isoformat()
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
        f"Пользователь: {user_name(call.from_user.id)} "
        f"(⭐ {user_rating(call.from_user.id)})\n\n"
        f"Предлагает: {offered['name']}\n"
        f"NFT: {offered['nft_link']}\n\n"
        f"Хочет получить: {wanted['name']}\n"
        f"NFT: {wanted['nft_link']}\n\n"
        f"Комиссия: ⭐ {user_commission(call.from_user.id)} / "
        f"⭐ {user_commission(wanted['owner'])} Stars "
        f"(А / Б).\nПринять обмен?",
        reply_markup=markup,
        disable_web_page_preview=True
    )

    bot.answer_callback_query(call.id, "Предложение отправлено.")
    bot.send_message(
        call.message.chat.id,
        f"Предложение №{deal_id} отправлено. Ожидается принятие."
    )


# ---------------- SPEEDUP ----------------

@bot.message_handler(commands=["speedup"])
def speedup_deal(message):
    parts = (message.text or "").split()
    if len(parts) < 2 or not parts[1].isdigit():
        bot.send_message(
            message.chat.id,
            f"Формат: /speedup <номер сделки> "
            f"(+{SPEEDUP_PRICE} Stars)"
        )
        return
    deal_id = int(parts[1])
    deal = get_deal(deal_id)
    if not deal:
        bot.send_message(message.chat.id, "Сделка не найдена.")
        return
    if message.from_user.id not in (deal["user_a"], deal["user_b"]):
        bot.send_message(message.chat.id, "Ты не участник этой сделки.")
        return
    if deal["speedup"]:
        bot.send_message(message.chat.id, "Сделка уже ускорена.")
        return

    bot.send_invoice(
        chat_id=message.chat.id,
        title=f"Ускорение сделки №{deal_id}",
        description=f"Приоритетная обработка сделки №{deal_id}.",
        invoice_payload=f"speedup_{deal_id}",
        provider_token="",
        currency="XTR",
        prices=[types.LabeledPrice(
            label="Ускорение", amount=SPEEDUP_PRICE
        )],
        start_parameter=f"speedup_{deal_id}"
    )


@bot.message_handler(content_types=["successful_payment"])
def on_speedup_payment(message):
    payload = message.successful_payment.invoice_payload
    if not payload.startswith("speedup_"):
        return
    deal_id = int(payload.split("_")[1])
    db.execute("UPDATE deals SET speedup=1 WHERE id=?", (deal_id,))
    db.commit()
    bot.send_message(
        message.chat.id,
        f"⚡ Сделка №{deal_id} ускорена! Менеджер обработает её первой."
    )
    mid = manager_id()
    if mid:
        bot.send_message(
            mid,
            f"⚡ Сделка №{deal_id} ускорена участником "
            f"{user_name(message.from_user.id)}."
        )


# ---------------- ACCEPT / REJECT ----------------

@bot.callback_query_handler(func=lambda c: c.data.startswith("accept_"))
def accept_deal(call):
    if is_banned(call.from_user.id):
        bot.answer_callback_query(call.id, "Ты заблокирован.", show_alert=True)
        return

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

    for uid in (deal["user_a"], deal["user_b"]):
        try:
            commission_instructions(uid, deal_id)
        except Exception:
            pass

    bot.send_message(
        deal["user_a"],
        f"✅ Обмен №{deal_id} принят!\n"
        f"Комиссия: {user_commission(deal['user_a'])} Stars подарком "
        f"менеджеру @{MANAGER_USERNAME}.\nИнструкция отправлена выше."
    )
    bot.send_message(
        deal["user_b"],
        f"✅ Обмен №{deal_id} принят!\n"
        f"Комиссия: {user_commission(deal['user_b'])} Stars подарком "
        f"менеджеру @{MANAGER_USERNAME}.\nИнструкция отправлена выше."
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

    db.execute("UPDATE deals SET status='Отклонено' WHERE id=?", (deal_id,))
    db.commit()
    bot.send_message(deal["user_a"], f"Предложение №{deal_id} отклонено.")
    bot.answer_callback_query(call.id, "Предложение отклонено.")
    try:
        bot.edit_message_reply_markup(
            call.message.chat.id,
            call.message.message_id,
            reply_markup=None
        )
    except Exception:
        pass


# ---------------- CANCEL DEAL ----------------

@bot.callback_query_handler(func=lambda c: c.data.startswith("cancel_"))
def cancel_deal(call):
    deal_id = int(call.data.split("_")[1])
    deal = get_deal(deal_id)

    if not deal or call.from_user.id not in (deal["user_a"], deal["user_b"]):
        bot.answer_callback_query(call.id, "Сделка недоступна.")
        return

    allowed_statuses = ("Ожидает принятия", "Обмен принят")
    if deal["status"] not in allowed_statuses:
        bot.answer_callback_query(
            call.id,
            "Отменить можно только до начала приёма NFT.",
            show_alert=True
        )
        return

    db.execute("UPDATE deals SET status='Отменена' WHERE id=?", (deal_id,))
    db.execute(
        "UPDATE gifts SET status='available' WHERE id IN (?, ?)",
        (deal["gift_a"], deal["gift_b"])
    )
    db.commit()

    for gift_id in (deal["gift_a"], deal["gift_b"]):
        _notify_favorites(gift_id)

    for uid in (deal["user_a"], deal["user_b"]):
        try:
            bot.send_message(
                uid,
                f"🛑 Сделка №{deal_id} отменена участником "
                f"{user_name(call.from_user.id)}."
            )
        except Exception:
            pass

    mid = manager_id()
    if mid:
        note = ""
        if deal["paid_a"] or deal["paid_b"]:
            note = (
                "\n\n⚠️ По сделке был отправлен подарок-комиссия. "
                "Свяжись с участником для возврата."
            )
        log_action(call.from_user.id, "cancel_deal", f"deal {deal_id}")
        try:
            bot.send_message(
                mid,
                f"🛑 Сделка №{deal_id} отменена участником "
                f"{user_name(call.from_user.id)}.{note}"
            )
        except Exception:
            pass

    bot.answer_callback_query(call.id, "Сделка отменена.")


def _notify_favorites(gift_id):
    gift = get_gift(gift_id)
    if not gift:
        return
    favs = db.execute(
        "SELECT user_id FROM favorites WHERE gift_id=?", (gift_id,)
    ).fetchall()
    for f in favs:
        try:
            bot.send_message(
                f["user_id"],
                f"⭐ Подарок из твоего избранного снова доступен:\n"
                f"🎁 {gift['name']}\n{gift['nft_link']}",
                disable_web_page_preview=True
            )
        except Exception:
            pass


# ---------------- REPORT / BAN ----------------

@bot.callback_query_handler(func=lambda c: c.data.startswith("report_"))
def report_deal(call):
    _, deal_id, target = call.data.split("_")
    deal_id = int(deal_id)
    target = int(target)
    deal = get_deal(deal_id)
    if not deal:
        bot.answer_callback_query(call.id, "Сделка не найдена.")
        return

    mid = manager_id()
    if not mid:
        bot.answer_callback_query(call.id, "Менеджер не подключён.")
        return

    log_action(call.from_user.id, "report", f"deal {deal_id} target {target}")
    try:
        bot.send_message(
            mid,
            f"🚩 Жалоба на {user_name(target)} (id {target})\n"
            f"Сделка №{deal_id}\n"
            f"От: {user_name(call.from_user.id)}\n\n"
            f"/ban {target} <причина> — заблокировать\n"
            f"/unban {target} — разблокировать"
        )
    except Exception:
        pass
    bot.answer_callback_query(call.id, "Жалоба отправлена менеджеру.")


@bot.message_handler(commands=["ban"])
def ban_cmd(message):
    if message.from_user.id != manager_id():
        bot.send_message(message.chat.id, "Только менеджер.")
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        bot.send_message(message.chat.id, "Формат: /ban <id> <причина>")
        return
    uid = int(parts[1])
    reason = parts[2] if len(parts) > 2 else ""
    ban_user(uid, reason)
    log_action(message.from_user.id, "ban", f"user {uid} reason={reason}")
    bot.send_message(message.chat.id, f"🚫 {uid} заблокирован.")


@bot.message_handler(commands=["unban"])
def unban_cmd(message):
    if message.from_user.id != manager_id():
        bot.send_message(message.chat.id, "Только менеджер.")
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        bot.send_message(message.chat.id, "Формат: /unban <id>")
        return
    uid = int(parts[1])
    unban_user(uid)
    log_action(message.from_user.id, "unban", f"user {uid}")
    bot.send_message(message.chat.id, f"✅ {uid} разблокирован.")


@bot.message_handler(commands=["log"])
def log_cmd(message):
    if message.from_user.id != manager_id():
        bot.send_message(message.chat.id, "Только менеджер.")
        return
    rows = db.execute("""
        SELECT * FROM admin_log ORDER BY id DESC LIMIT 20
    """).fetchall()
    if not rows:
        bot.send_message(message.chat.id, "Лог пуст.")
        return
    text = "🗂 Последние 20 действий:\n\n"
    for r in rows:
        text += (
            f"#{r['id']} {r['created_at'][:16]} "
            f"admin={r['admin_id']} {r['action']}: {r['details']}\n"
        )
    bot.send_message(message.chat.id, text)


# ---------------- MANAGER ACTIONS ----------------

@bot.callback_query_handler(func=lambda c: c.data.startswith("mgr_"))
def manager_action(call):
    if call.from_user.id != manager_id():
        bot.answer_callback_query(
            call.id, "Эта кнопка доступна только менеджеру.",
            show_alert=True
        )
        return

    _, deal_id, action = call.data.split("_")
    deal_id = int(deal_id)
    deal = get_deal(deal_id)
    if not deal:
        bot.answer_callback_query(call.id, "Сделка не найдена.")
        return

    if action == "start" and not (
        deal["paid_a_charge"] in ("confirmed", "free")
        and deal["paid_b_charge"] in ("confirmed", "free")
    ):
        bot.answer_callback_query(
            call.id,
            "Нельзя начать: подарки-комиссии подтверждены не обоими участниками.",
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

    db.execute("UPDATE deals SET status=? WHERE id=?", (new_status, deal_id))

    if new_status == "Сделка завершена":
        db.execute(
            "UPDATE gifts SET status='exchanged' WHERE id IN (?, ?)",
            (deal["gift_a"], deal["gift_b"])
        )
        newly_verified = []
        for uid in (deal["user_a"], deal["user_b"]):
            ensure_user(uid)
            db.execute("""
                UPDATE users
                SET completed_deals = completed_deals + 1,
                    streak = streak + 1,
                    verified = 1
                WHERE user_id=?
            """, (uid,))
            row = db.execute(
                "SELECT completed_deals, streak FROM users WHERE user_id=?",
                (uid,)
            ).fetchone()
            if row["completed_deals"] == 1:
                newly_verified.append(uid)
            if row["streak"] >= STREAK_FOR_FREE:
                db.execute("""
                    UPDATE users
                    SET free_deal_available = 1, streak = 0
                    WHERE user_id=?
                """, (uid,))
                try:
                    bot.send_message(
                        uid,
                        f"🎉 {STREAK_FOR_FREE} сделок подряд! "
                        "Следующая сделка — бесплатно (0 Stars)."
                    )
                except Exception:
                    pass
        db.commit()

        for uid in newly_verified:
            try:
                bot.send_message(
                    uid,
                    "🏅 Ты получил статус «Проверенный» в GiftSwap!\n"
                    "Теперь это отображается в твоём профиле."
                )
            except Exception:
                pass

        for uid in (deal["user_a"], deal["user_b"]):
            ref_row = db.execute(
                "SELECT referrer FROM users WHERE user_id=?", (uid,)
            ).fetchone()
            if ref_row and ref_row["referrer"]:
                ref_id = ref_row["referrer"]
                completed = db.execute(
                    "SELECT completed_deals FROM users WHERE user_id=?",
                    (uid,)
                ).fetchone()["completed_deals"]
                if completed == 1:
                    new_comm = user_commission(ref_id)
                    try:
                        bot.send_message(
                            ref_id,
                            f"🎉 Твой друг {user_name(uid)} "
                            f"завершил первую сделку!\n\n"
                            f"💸 Твоя комиссия снижена до {new_comm} Stars.\n"
                            "Приглашай ещё — скидка растёт!"
                        )
                    except Exception:
                        pass
    else:
        db.commit()

    updated = get_deal(deal_id)
    bot.answer_callback_query(call.id, "Статус обновлён.")
    log_action(
        call.from_user.id, "status",
        f"deal {deal_id} -> {new_status}"
    )

    if new_status == "Сделка завершена":
        for uid, partner in [
            (deal["user_a"], deal["user_b"]),
            (deal["user_b"], deal["user_a"])
        ]:
            markup = rating_keyboard(deal_id)
            markup.add(types.InlineKeyboardButton(
                "📝 Оставить отзыв", callback_data=f"comment_{deal_id}"
            ))
            markup.add(types.InlineKeyboardButton(
                "🚩 Пожаловаться на участника",
                callback_data=f"report_{deal_id}_{partner}"
            ))
            bot.send_message(
                uid,
                f"🏁 Сделка №{deal_id} завершена!\n\n"
                f"⭐ Оцени второго участника: {user_name(partner)}",
                reply_markup=markup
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
    ensure_user(message.from_user.id)
    deals = db.execute("""
        SELECT * FROM deals
        WHERE user_a=? OR user_b=?
        ORDER BY id DESC
    """, (message.from_user.id, message.from_user.id)).fetchall()

    if not deals:
        bot.send_message(message.chat.id, "У тебя пока нет сделок.")
        return

    for deal in deals:
        markup = types.InlineKeyboardMarkup()
        if deal["status"] in ("Ожидает принятия", "Обмен принят"):
            markup.add(types.InlineKeyboardButton(
                "❌ Отменить сделку",
                callback_data=f"cancel_{deal['id']}"
            ))
        bot.send_message(
            message.chat.id,
            f"🤝 Сделка №{deal['id']}\n"
            f"Статус: {deal['status']}\n"
            f"Оплата: A={'✅' if deal['paid_a'] else '❌'}, "
            f"B={'✅' if deal['paid_b'] else '❌'}",
            reply_markup=markup if markup.keyboard else None
        )


# ---------------- MANAGER DEALS ----------------

@bot.message_handler(commands=["deals"])
def manager_deals(message):
    if message.from_user.id != manager_id():
        bot.send_message(message.chat.id, "Эта команда доступна только менеджеру.")
        return

    deals = db.execute("""
        SELECT * FROM deals
        WHERE status NOT IN ('Сделка завершена', 'Отклонено', 'Отменена')
        ORDER BY speedup DESC, id DESC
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
    ensure_user(message.from_user.id)
    row = db.execute(
        "SELECT * FROM users WHERE user_id=?", (message.from_user.id,)
    ).fetchone()
    available = db.execute("""
        SELECT COUNT(*) AS total FROM gifts
        WHERE owner=? AND status='available'
    """, (message.from_user.id,)).fetchone()["total"]
    active = active_deals_count(message.from_user.id)

    verified_line = (
        "🏅 Статус: Проверенный\n"
        if row["verified"] else "🆕 Статус: Новый участник\n"
    )
    ref_link = referral_link(message.from_user.id)
    invited = db.execute(
        "SELECT COUNT(*) AS n FROM users WHERE referrer=? AND completed_deals > 0",
        (message.from_user.id,)
    ).fetchone()["n"]

    next_level = "—"
    for threshold, bonus in REFERRAL_LEVELS:
        if invited < threshold:
            next_level = f"до −{bonus} Stars: ещё {threshold - invited} друзей"
            break

    free_line = (
        "🎁 Бесплатная сделка доступна!\n"
        if row["free_deal_available"] else ""
    )

    bot.send_message(
        message.chat.id,
        f"👤 Профиль GiftSwap\n\n"
        f"{verified_line}"
        f"🤝 Завершённых сделок: {row['completed_deals']}\n"
        f"🔥 Серия: {row['streak']}/{STREAK_FOR_FREE}\n"
        f"{free_line}"
        f"📦 Доступных NFT: {available}\n"
        f"🔄 Активных сделок: {active}/{MAX_ACTIVE_DEALS}\n"
        f"⭐ Твоя комиссия: {user_commission(message.from_user.id)} Stars\n"
        f"👥 Приведено (сделки): {invited}\n"
        f"🎯 Следующий уровень: {next_level}\n\n"
        f"🔗 Твоя реферальная ссылка:\n{ref_link}\n\n"
        f"Менеджер: @{MANAGER_USERNAME}"
    )


# ---------------- REFERRAL INVITE ----------------

@bot.message_handler(func=lambda m: m.text == "🔗 Пригласить друга")
def invite_friend(message):
    ensure_user(message.from_user.id)
    uid = message.from_user.id
    ref_link = referral_link(uid)

    invited_total = db.execute(
        "SELECT COUNT(*) AS n FROM users WHERE referrer=?", (uid,)
    ).fetchone()["n"]
    invited_active = db.execute(
        "SELECT COUNT(*) AS n FROM users WHERE referrer=? AND completed_deals > 0",
        (uid,)
    ).fetchone()["n"]

    current_commission = user_commission(uid)
    discount = BASE_COMMISSION - current_commission
    max_discount = BASE_COMMISSION - MIN_COMMISSION

    markup = types.InlineKeyboardMarkup()
    share_text = (
        "🎁 Обменивай NFT-подарки в GiftSwap!\n"
        f"Безопасно, через менеджера. Комиссия от {MIN_COMMISSION} Stars.\n"
        f"Залетай: {ref_link}"
    )
    share_url = (
        "https://t.me/share/url?url="
        + quote(ref_link, safe="")
        + "&text="
        + quote(share_text, safe="")
    )
    markup.add(types.InlineKeyboardButton(
        "📤 Поделиться ссылкой", url=share_url
    ))
    markup.add(types.InlineKeyboardButton(
        "📋 Скопировать ссылку", callback_data="copy_ref"
    ))

    bot.send_message(
        message.chat.id,
        f"🔗 Приглашай друзей в GiftSwap!\n\n"
        f"Твоя ссылка:\n`{ref_link}`\n\n"
        f"👥 Приглашено всего: {invited_total}\n"
        f"✅ Из них завершили сделку: {invited_active}\n\n"
        f"💸 Твоя скидка: −{discount} Star "
        f"(максимум −{max_discount})\n"
        f"⭐ Текущая комиссия: {current_commission} Stars\n\n"
        f"За каждого друга, завершившего первую сделку, "
        f"ты получаешь −{REFERRAL_DISCOUNT} Star к комиссии.",
        reply_markup=markup,
        parse_mode="Markdown"
    )


@bot.callback_query_handler(func=lambda c: c.data == "copy_ref")
def copy_ref(call):
    link = referral_link(call.from_user.id)
    bot.answer_callback_query(
        call.id, "Ссылка отправлена отдельным сообщением."
    )
    bot.send_message(
        call.message.chat.id, f"`{link}`", parse_mode="Markdown"
    )


# ---------------- TOP REFERRERS ----------------

@bot.message_handler(commands=["top"])
def top_referrers(message):
    rows = db.execute("""
        SELECT referrer, COUNT(*) AS n
        FROM users
        WHERE referrer IS NOT NULL AND completed_deals > 0
        GROUP BY referrer
        ORDER BY n DESC
        LIMIT 10
    """).fetchall()

    if not rows:
        bot.send_message(message.chat.id, "Пока нет активных рефералов.")
        return

    text = "🏆 ТОП-10 РЕФЕРАЛОВ GIFTSWAP\n\n"
    for i, r in enumerate(rows, 1):
        medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(i, f"{i}.")
        text += (
            f"{medal} {user_name(r['referrer'])} — "
            f"{r['n']} сделок рефералов\n"
        )
    text += "\nПриглашай друзей и попади в топ!"
    bot.send_message(message.chat.id, text)


@bot.message_handler(func=lambda m: m.text == "🏆 Топ рефералов")
def top_button(message):
    top_referrers(message)
# ---------------- PROMOS ----------------

@bot.message_handler(commands=["createpromo"])
def create_promo(message):
    if message.from_user.id != manager_id():
        bot.send_message(message.chat.id, "Только менеджер.")
        return
    parts = (message.text or "").split()
    if len(parts) < 3:
        bot.send_message(
            message.chat.id,
            "Формат: /createpromo <код> <скидка> [макс_использований]\n"
            "Пример: /createpromo GIFT10 10 100"
        )
        return
    code = parts[1].upper()
    try:
        discount = int(parts[2])
        max_uses = int(parts[3]) if len(parts) > 3 else 0
    except ValueError:
        bot.send_message(message.chat.id, "Скидка и лимит — числа.")
        return
    if discount < 1 or discount > 25:
        bot.send_message(message.chat.id, "Скидка от 1 до 25 Stars.")
        return
    try:
        db.execute("""
            INSERT INTO promos(code, discount, max_uses, created_by, created_at)
            VALUES(?, ?, ?, ?, ?)
        """, (
            code, discount, max_uses, message.from_user.id,
            datetime.now().isoformat()
        ))
        db.commit()
    except sqlite3.IntegrityError:
        bot.send_message(message.chat.id, "Такой промокод уже есть.")
        return
    log_action(message.from_user.id, "createpromo", f"{code} -{discount}")
    bot.send_message(
        message.chat.id,
        f"✅ Промокод {code} создан: −{discount} Stars, "
        f"лимит {max_uses or '∞'}."
    )


@bot.message_handler(commands=["promo"])
def use_promo(message):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        bot.send_message(message.chat.id, "Формат: /promo <код>")
        return
    code = parts[1].strip().upper()

    promo = db.execute(
        "SELECT * FROM promos WHERE code=?", (code,)
    ).fetchone()
    if not promo:
        bot.send_message(message.chat.id, "❌ Промокод не найден.")
        return
    if promo["max_uses"] > 0 and promo["used"] >= promo["max_uses"]:
        bot.send_message(message.chat.id, "❌ Промокод исчерпан.")
        return

    existing = db.execute(
        "SELECT * FROM user_promos WHERE user_id=?", (message.from_user.id,)
    ).fetchone()
    if existing:
        bot.send_message(
            message.chat.id,
            f"У тебя уже активирован промокод {existing['code']} "
            f"(−{existing['discount']} Stars)."
        )
        return

    db.execute("""
        INSERT OR REPLACE INTO user_promos(user_id, code, discount)
        VALUES(?, ?, ?)
    """, (message.from_user.id, code, promo["discount"]))
    db.execute(
        "UPDATE promos SET used = used + 1 WHERE code=?", (code,)
    )
    db.commit()

    bot.send_message(
        message.chat.id,
        f"✅ Промокод активирован: −{promo['discount']} Stars.\n"
        f"⭐ Твоя комиссия: {user_commission(message.from_user.id)} Stars."
    )


# ---------------- HISTORY ----------------

@bot.message_handler(func=lambda m: m.text == "📜 История")
def history(message):
    deals = db.execute("""
        SELECT * FROM deals
        WHERE (user_a=? OR user_b=?)
          AND status IN ('Сделка завершена', 'Отклонено', 'Отменена')
        ORDER BY id DESC
        LIMIT 20
    """, (message.from_user.id, message.from_user.id)).fetchall()

    if not deals:
        bot.send_message(message.chat.id, "История пока пуста.")
        return

    for deal in deals:
        partner = (
            deal["user_b"] if deal["user_a"] == message.from_user.id
            else deal["user_a"]
        )
        rating = db.execute("""
            SELECT stars FROM ratings
            WHERE deal_id=? AND from_user=?
        """, (deal["id"], message.from_user.id)).fetchone()
        rating_line = (
            f"Твоя оценка: {'⭐' * rating['stars']}\n" if rating
            else ""
        )
        bot.send_message(
            message.chat.id,
            f"📜 Сделка №{deal['id']}\n"
            f"Партнёр: {user_name(partner)}\n"
            f"Статус: {deal['status']}\n"
            f"{rating_line}"
        )


# ---------------- PUBLIC PROFILE ----------------

@bot.callback_query_handler(func=lambda c: c.data.startswith("profile_"))
def public_profile(call):
    uid = int(call.data.split("_")[1])
    row = db.execute(
        "SELECT * FROM users WHERE user_id=?", (uid,)
    ).fetchone()
    if not row:
        bot.answer_callback_query(call.id, "Пользователь не найден.")
        return

    reviews = db.execute("""
        SELECT r.stars, r.comment, r.from_user
        FROM ratings r
        WHERE r.to_user=? AND r.comment IS NOT NULL
        ORDER BY r.id DESC LIMIT 5
    """, (uid,)).fetchall()

    text = (
        f"👤 Профиль {user_name(uid)}\n\n"
        f"{'🏅 Проверенный' if row['verified'] else '🆕 Новый участник'}\n"
        f"🤝 Сделок: {row['completed_deals']}\n"
        f"⭐ Рейтинг: {user_rating(uid)}\n"
    )
    if reviews:
        text += "\n📝 Последние отзывы:\n"
        for r in reviews:
            text += (
                f"{'⭐' * r['stars']} от {user_name(r['from_user'])}: "
                f"{r['comment']}\n"
            )
    bot.answer_callback_query(call.id)
    bot.send_message(call.message.chat.id, text)


# ---------------- TEXT REVIEWS ----------------

@bot.callback_query_handler(func=lambda c: c.data.startswith("comment_"))
def comment_prompt(call):
    deal_id = int(call.data.split("_")[1])
    deal = get_deal(deal_id)
    if not deal or deal["status"] != "Сделка завершена":
        bot.answer_callback_query(call.id, "Сделка не завершена.")
        return
    if call.from_user.id not in (deal["user_a"], deal["user_b"]):
        bot.answer_callback_query(call.id, "Ты не участник.")
        return
    existing = db.execute("""
        SELECT 1 FROM deal_feedback WHERE deal_id=? AND from_user=?
    """, (deal_id, call.from_user.id)).fetchone()
    if existing:
        bot.answer_callback_query(
            call.id, "Ты уже оставил отзыв.", show_alert=True
        )
        return
    bot.answer_callback_query(call.id)
    msg = bot.send_message(
        call.message.chat.id,
        "📝 Напиши короткий отзыв о партнёре (до 200 символов):"
    )
    bot.register_next_step_handler(
        msg, lambda m: save_comment(m, deal_id)
    )


def save_comment(message, deal_id):
    text = (message.text or "").strip()[:200]
    if not text:
        bot.send_message(message.chat.id, "Отзыв пустой — отменено.")
        return
    deal = get_deal(deal_id)
    if not deal:
        return
    partner = (
        deal["user_b"] if message.from_user.id == deal["user_a"]
        else deal["user_a"]
    )
    try:
        db.execute("""
            INSERT INTO deal_feedback(deal_id, from_user, comment, created_at)
            VALUES(?, ?, ?, ?)
        """, (
            deal_id, message.from_user.id, text,
            datetime.now().isoformat()
        ))
        db.execute("""
            UPDATE ratings SET comment=?
            WHERE deal_id=? AND from_user=?
        """, (text, deal_id, message.from_user.id))
        db.commit()
    except sqlite3.IntegrityError:
        bot.send_message(message.chat.id, "Отзыв уже оставлен.")
        return
    bot.send_message(message.chat.id, "✅ Спасибо за отзыв!")
    try:
        bot.send_message(
            partner,
            f"📝 Новый отзыв по сделке №{deal_id}: {text}"
        )
    except Exception:
        pass


# ---------------- RATINGS ----------------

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
            datetime.now().isoformat()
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


# ---------------- MANAGER SUMMARY ----------------

@bot.message_handler(commands=["summary"])
def daily_summary(message):
    if message.from_user.id != manager_id():
        bot.send_message(message.chat.id, "Только менеджер.")
        return
    _send_summary(message.chat.id)


def _send_summary(chat_id):
    since = (datetime.now() - timedelta(days=1)).isoformat()
    new_deals = db.execute("""
        SELECT COUNT(*) AS n FROM deals WHERE created_at >= ?
    """, (since,)).fetchone()["n"]
    completed = db.execute("""
        SELECT COUNT(*) AS n FROM deals
        WHERE status='Сделка завершена' AND created_at >= ?
    """, (since,)).fetchone()["n"]
    pending = db.execute("""
        SELECT COUNT(*) AS n FROM deals
        WHERE status NOT IN ('Сделка завершена', 'Отклонено', 'Отменена')
    """).fetchone()["n"]
    revenue = completed * BASE_COMMISSION * 2
    bot.send_message(
        chat_id,
        "📊 СВОДКА ЗА СУТКИ\n\n"
        f"🆕 Новых сделок: {new_deals}\n"
        f"🏆 Завершено: {completed}\n"
        f"⏳ В работе: {pending}\n"
        f"💰 Комиссий (подарками): ~{revenue} Stars"
    )


def summary_scheduler():
    while True:
        time.sleep(86400)
        mid = manager_id()
        if mid:
            try:
                _send_summary(mid)
            except Exception:
                pass


# ---------------- QUICK REPLIES ----------------

@bot.message_handler(commands=["q"])
def quick_reply(message):
    if message.from_user.id != manager_id():
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3 or not parts[1].lstrip("-").isdigit():
        bot.send_message(
            message.chat.id,
            "Формат: /q <user_id> <текст>\n"
            "Шаблоны: /q 123 wait | /q 123 send | /q 123 done"
        )
        return
    target = int(parts[1])
    body = parts[2]
    templates = {
        "wait": "⏳ Ожидаю NFT. Пожалуйста, передайте подарок менеджеру.",
        "send": "📤 Подтвердите передачу NFT, пожалуйста.",
        "done": "🏁 Сделка завершена. Спасибо за обмен!",
    }
    text = templates.get(body, body)
    try:
        bot.send_message(target, text)
        bot.send_message(message.chat.id, "✅ Отправлено.")
    except Exception as e:
        bot.send_message(message.chat.id, f"Ошибка: {e}")


# ---------------- INLINE MODE ----------------

@bot.inline_handler(lambda q: True)
def inline_search(query):
    q = (query.query or "").strip()
    if not q:
        return
    rows = db.execute("""
        SELECT * FROM gifts
        WHERE status='available' AND name LIKE ?
        ORDER BY id DESC LIMIT 10
    """, (f"%{q}%",)).fetchall()
    results = []
    for r in rows:
        results.append(types.InlineQueryResultArticle(
            id=str(r["id"]),
            title=r["name"],
            description=f"{r['description'] or ''} | {r['nft_link']}",
            input_message_content=types.InputTextMessageContent(
                f"🎁 {r['name']}\n{r['nft_link']}\n\n"
                f"Обменять: @{bot.get_me().username}"
            )
        ))
    try:
        bot.answer_inline_query(query.id, results, cache_time=5)
    except Exception:
        pass


# ---------------- REMINDERS ----------------

def reminder_scheduler():
    while True:
        time.sleep(3600)
        try:
            _send_reminders()
        except Exception:
            pass


def _send_reminders():
    old = db.execute("""
        SELECT * FROM deals
        WHERE status='Ожидает принятия'
          AND created_at IS NOT NULL
          AND created_at <= ?
    """, (
        (datetime.now() - timedelta(hours=REMIND_PENDING_HOURS)).isoformat(),
    )).fetchall()
    for deal in old:
        try:
            bot.send_message(
                deal["user_b"],
                f"⏰ Напоминание: предложение по сделке №{deal['id']} "
                "всё ещё ждёт вашего решения."
            )
        except Exception:
            pass

    paid_one = db.execute("""
        SELECT * FROM deals
        WHERE status='Обмен принят'
          AND ((paid_a=1 AND paid_b=0) OR (paid_a=0 AND paid_b=1))
          AND created_at IS NOT NULL
          AND created_at <= ?
    """, (
        (datetime.now() - timedelta(hours=REMIND_PAID_HOURS)).isoformat(),
    )).fetchall()
    for deal in paid_one:
        target = deal["user_b"] if deal["paid_a"] else deal["user_a"]
        try:
            bot.send_message(
                target,
                f"⏰ Напоминание: второй участник уже отметил отправку "
                f"подарка-комиссии по сделке №{deal['id']}. "
                "Осталось отправить вам."
            )
        except Exception:
            pass


# ---------------- STATS ----------------

@bot.message_handler(commands=["stats"])
def statistics(message):
    total = db.execute("SELECT COUNT(*) AS n FROM deals").fetchone()["n"]
    completed = db.execute("""
        SELECT COUNT(*) AS n FROM deals WHERE status='Сделка завершена'
    """).fetchone()["n"]
    cancelled = db.execute("""
        SELECT COUNT(*) AS n FROM deals
        WHERE status IN ('Отклонено', 'Отменена')
    """).fetchone()["n"]
    banned = db.execute("SELECT COUNT(*) AS n FROM bans").fetchone()["n"]
    participants = db.execute("""
        SELECT COUNT(*) AS n FROM (
            SELECT user_a AS uid FROM deals
            UNION SELECT user_b AS uid FROM deals
            UNION SELECT owner AS uid FROM gifts
        )
    """).fetchone()["n"]
    rating_data = db.execute("""
        SELECT COUNT(*) AS n, AVG(stars) AS avg FROM ratings
    """).fetchone()

    started = db.execute(
        "SELECT value FROM settings WHERE key='started_at'"
    ).fetchone()
    seconds = max(0, int(time.time()) - int(started["value"]))
    days = seconds // 86400
    hours = (seconds % 86400) // 3600
    minutes = (seconds % 3600) // 60

    average = (
        f"{rating_data['avg']:.2f} / 5"
        if rating_data["avg"] is not None else "Пока нет оценок"
    )
    revenue = completed * BASE_COMMISSION * 2

    bot.send_message(
        message.chat.id,
        "📊 СТАТИСТИКА GIFTSWAP\n\n"
        f"⏳ Время работы: {days} дн. {hours} ч. {minutes} мин.\n"
        f"🤝 Всего сделок: {total}\n"
        f"🏆 Успешных: {completed}\n"
        f"🛑 Отменено: {cancelled}\n"
        f"🚫 Забанено: {banned}\n"
        f"👥 Участников: {participants}\n"
        f"⭐ Средняя оценка: {average}\n"
        f"📝 Оценок: {rating_data['n']}\n"
        f"💰 Комиссия: от {MIN_COMMISSION} до {BASE_COMMISSION} (подарком)\n"
        f"💵 Собрано: ~{revenue} Stars\n\n"
        f"Менеджер: @{MANAGER_USERNAME}"
    )


# ---------------- INFO ----------------

@bot.message_handler(commands=["info"])
def info(message):
    bot.send_message(
        message.chat.id,
        "🎁 GiftSwap — обмен NFT-подарками!\n\n"
        "🔍 Фильтры поиска, избранное, история.\n"
        f"🤝 Сделки через менеджера @{MANAGER_USERNAME}.\n"
        f"⭐ Комиссия {BASE_COMMISSION} Stars (мин. {MIN_COMMISSION}) "
        "подарком менеджеру.\n"
        f"💸 За друзей: −{REFERRAL_DISCOUNT} Star, "
        "уровни 5/10/25 → до −10.\n"
        f"🏅 Первая сделка → статус «Проверенный».\n"
        f"🔥 {STREAK_FOR_FREE} сделок подряд → бесплатная.\n"
        f"⚡ Ускорение сделки: +{SPEEDUP_PRICE} Stars.\n"
        f"🔄 До {MAX_ACTIVE_DEALS} активных сделок.\n\n"
        f"⚠️ Передавайте NFT и подарок-комиссию только менеджеру "
        f"@{MANAGER_USERNAME}."
    )


# ---------------- RUN ----------------

print("GiftSwap запущен")
threading.Thread(target=summary_scheduler, daemon=True).start()
threading.Thread(target=reminder_scheduler, daemon=True).start()
bot.infinity_polling(skip_pending=True)
    
