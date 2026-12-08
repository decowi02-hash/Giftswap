
import os
import sqlite3
import telebot
from telebot import types

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
if not TOKEN:
    raise RuntimeError("Token missing")

bot = telebot.TeleBot(TOKEN)

db = sqlite3.connect("gifts.db", check_same_thread=False)
db.execute("""
CREATE TABLE IF NOT EXISTS gifts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner INTEGER,
    name TEXT,
    description TEXT
)
""")

# Добавляем статусы подарков
try:
    db.execute("ALTER TABLE gifts ADD COLUMN status TEXT DEFAULT 'available'")
except sqlite3.OperationalError:
    pass

db.execute("""
CREATE TABLE IF NOT EXISTS offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    wanted_gift INTEGER,
    offered_gift INTEGER,
    sender INTEGER,
    receiver INTEGER,
    status TEXT DEFAULT 'pending'
)
""")
db.commit()


def menu():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("🎁 Добавить подарок", "🔍 Найти подарки")
    kb.row("📨 Мои предложения", "👤 Мой профиль")
    return kb


@bot.message_handler(commands=["start"])
def start(message):
    bot.send_message(
        message.chat.id,
        "Добро пожаловать в GiftSwap! 🎁",
        reply_markup=menu()
    )


# Добавление подарка
@bot.message_handler(func=lambda m: m.text == "🎁 Добавить подарок")
def add_gift(message):
    msg = bot.send_message(message.chat.id, "Название подарка:")
    bot.register_next_step_handler(msg, get_name)


def get_name(message):
    if not message.text:
        bot.send_message(message.chat.id, "Нужно написать название текстом.")
        return

    name = message.text.strip()[:100]
    msg = bot.send_message(message.chat.id, "Описание подарка:")
    bot.register_next_step_handler(msg, get_description, name)


def get_description(message, name):
    if not message.text:
        bot.send_message(message.chat.id, "Напиши описание текстом.")
        return

    db.execute(
        "INSERT INTO gifts(owner,name,description) VALUES(?,?,?)",
        (message.from_user.id, name, message.text[:500])
    )
    db.commit()

    bot.send_message(
        message.chat.id,
        "✅ Подарок опубликован!",
        reply_markup=menu()
    )


# Поиск подарков
@bot.message_handler(func=lambda m: m.text == "🔍 Найти подарки")
def find_gifts(message):
    gifts = db.execute("""
        SELECT id, owner, name, description
        FROM gifts
        WHERE owner != ? AND status = 'available'
    """, (message.from_user.id,)).fetchall()

    if not gifts:
        bot.send_message(message.chat.id, "Пока подарков нет.")
        return

    for gift_id, owner, name, description in gifts:
        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton(
            "🔄 Предложить обмен",
            callback_data=f"offer_{gift_id}"
        ))

        bot.send_message(
            message.chat.id,
            f"🎁 {name}\n\n{description}",
            reply_markup=kb
        )


# Выбор подарка, который предлагается взамен
@bot.callback_query_handler(func=lambda c: c.data.startswith("offer_"))
def choose_my_gift(call):
    wanted_id = int(call.data.split("_")[1])

    wanted = db.execute("""
        SELECT owner, name FROM gifts
        WHERE id = ? AND status = 'available'
    """, (wanted_id,)).fetchone()

    if not wanted or wanted[0] == call.from_user.id:
        bot.answer_callback_query(call.id, "Подарок недоступен")
        return

    my_gifts = db.execute("""
        SELECT id, name FROM gifts
        WHERE owner = ? AND status = 'available'
    """, (call.from_user.id,)).fetchall()

    if not my_gifts:
        bot.answer_callback_query(call.id, "Нет своих подарков")
        bot.send_message(
            call.message.chat.id,
            "Сначала добавь свой подарок для обмена."
        )
        return

    kb = types.InlineKeyboardMarkup()

    for gift_id, name in my_gifts:
        kb.add(types.InlineKeyboardButton(
            f"🎁 {name}",
            callback_data=f"choose_{wanted_id}_{gift_id}"
        ))

    bot.answer_callback_query(call.id)
    bot.send_message(
        call.message.chat.id,
        "Выбери свой подарок, который предлагаешь взамен:",
        reply_markup=kb
    )


# Создание предложения
@bot.callback_query_handler(func=lambda c: c.data.startswith("choose_"))
def create_offer(call):
    _, wanted_id, offered_id = call.data.split("_")
    wanted_id = int(wanted_id)
    offered_id = int(offered_id)
    user_id = call.from_user.id

    wanted = db.execute("""
        SELECT owner, name FROM gifts
        WHERE id = ? AND status = 'available'
    """, (wanted_id,)).fetchone()

    offered = db.execute("""
        SELECT owner, name FROM gifts
        WHERE id = ? AND status = 'available'
    """, (offered_id,)).fetchone()

    if (not wanted or not offered
        or wanted[0] == user_id
        or offered[0] != user_id):
        bot.answer_callback_query(call.id, "Подарки недоступны")
        return

    receiver = wanted[0]

    cursor = db.execute("""
        INSERT INTO offers(
            wanted_gift, offered_gift, sender, receiver
        ) VALUES(?,?,?,?)
    """, (wanted_id, offered_id, user_id, receiver))
    offer_id = cursor.lastrowid
    db.commit()

    kb = types.InlineKeyboardMarkup()
    kb.row(
        types.InlineKeyboardButton(
            "✅ Принять",
            callback_data=f"accept_{offer_id}"
        ),
        types.InlineKeyboardButton(
            "❌ Отклонить",
            callback_data=f"reject_{offer_id}"
        )
    )

    bot.send_message(
        receiver,
        f"🎁 Новое предложение обмена!\n\n"
        f"Ваш подарок: {wanted[1]}\n"
        f"Взамен предлагают: {offered[1]}\n\n"
        f"Вы согласны на обмен?",
        reply_markup=kb
    )

    bot.answer_callback_query(call.id, "Предложение отправлено!")
    bot.send_message(call.message.chat.id, "📨 Предложение отправлено владельцу!")


# Принятие или отклонение
@bot.callback_query_handler(
    func=lambda c: c.data.startswith(("accept_", "reject_"))
)
def decide_offer(call):
    action, raw_id = call.data.split("_")
    offer_id = int(raw_id)

    offer = db.execute("""
        SELECT wanted_gift, offered_gift, sender, receiver, status
        FROM offers WHERE id = ?
    """, (offer_id,)).fetchone()

    if not offer or offer[3] != call.from_user.id:
        bot.answer_callback_query(call.id, "Это не ваше предложение")
        return

    wanted_id, offered_id, sender, receiver, status = offer

    if status != "pending":
        bot.answer_callback_query(call.id, "Предложение уже обработано")
        return

    if action == "reject":
        db.execute(
            "UPDATE offers SET status='rejected' WHERE id=?",
            (offer_id,)
        )
        db.commit()

        bot.answer_callback_query(call.id, "Предложение отклонено")
        bot.send_message(receiver, "❌ Вы отклонили предложение.")
        bot.send_message(sender, "❌ Ваше предложение обмена отклонено.")
        return

    # Повторно проверяем владельцев и доступность подарков
    gifts = db.execute("""
        SELECT id, owner, name, status FROM gifts
        WHERE id IN (?, ?)
    """, (wanted_id, offered_id)).fetchall()

    gift_map = {g[0]: g for g in gifts}
    wanted = gift_map.get(wanted_id)
    offered = gift_map.get(offered_id)

    if (
        not wanted or not offered
        or wanted[1] != receiver
        or offered[1] != sender
        or wanted[3] != "available"
        or offered[3] != "available"
    ):
        bot.answer_callback_query(call.id, "Один из подарков уже недоступен")
        return

    db.execute("BEGIN IMMEDIATE")

    db.execute(
        "UPDATE gifts SET status='exchanged' WHERE id IN (?, ?)",
        (wanted_id, offered_id)
    )

    db.execute(
        "UPDATE offers SET status='accepted' WHERE id=?",
        (offer_id,)
    )

    db.commit()

    bot.answer_callback_query(call.id, "Обмен принят!")

    text = (
        "✅ Обмен согласован!\n\n"
        f"Подарок пользователя: {wanted[2]}\n"
        f"Подарок в обмен: {offered[2]}\n\n"
        "Теперь свяжитесь друг с другом и договоритесь о передаче.\n"
        "Передача подарков выполняется самими владельцами."
    )

    bot.send_message(sender, text)
    bot.send_message(receiver, text)


# Мои предложения
@bot.message_handler(func=lambda m: m.text == "📨 Мои предложения")
def my_offers(message):
    offers = db.execute("""
        SELECT id, status FROM offers
        WHERE sender = ? OR receiver = ?
        ORDER BY id DESC LIMIT 20
    """, (message.from_user.id, message.from_user.id)).fetchall()

    if not offers:
        bot.send_message(message.chat.id, "Предложений пока нет.")
        return

    for offer_id, status in offers:
        bot.send_message(
            message.chat.id,
            f"Предложение №{offer_id}: {status}"
        )


# Профиль
@bot.message_handler(func=lambda m: m.text == "👤 Мой профиль")
def profile(message):
    count = db.execute("""
        SELECT COUNT(*) FROM gifts
        WHERE owner = ? AND status = 'available'
    """, (message.from_user.id,)).fetchone()[0]

    bot.send_message(
        message.chat.id,
        f"👤 Ваш профиль\n"
        f"ID: {message.from_user.id}\n"
        f"🎁 Доступных подарков: {count}",
        reply_markup=menu()
    )


print("GiftSwap запущен!")
bot.infinity_polling(skip_pending=True)
