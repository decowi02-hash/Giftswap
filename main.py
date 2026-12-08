
import os
import sqlite3
import telebot
from telebot import types

TOKEN = os.getenv("9278513093:AAEtDG0tSIf149OzxzQ_-PpkH651NbDyEMg")
if not TOKEN:
    raise RuntimeError("9278513093:AAEtDG0tSIf149OzxzQ_-PpkH651NbDyEMg")

bot = telebot.TeleBot(9278513093:AAEtDG0tSIf149OzxzQ_-PpkH651NbDyEMg)
db = sqlite3.connect("gifts.db", check_same_thread=False)

db.execute("""
CREATE TABLE IF NOT EXISTS gifts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner INTEGER NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gift_id INTEGER NOT NULL,
    sender INTEGER NOT NULL,
    receiver INTEGER NOT NULL,
    status TEXT DEFAULT 'pending'
)
""")
db.commit()

states = {}

def menu():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("🎁 Добавить подарок", "🔍 Найти подарки")
    kb.row("📨 Мои предложения", "👤 Профиль")
    return kb

@bot.message_handler(commands=["start"])
def start(message):
    bot.send_message(
        message.chat.id,
        "🎁 Добро пожаловать в GiftSwap!\n\n"
        "Здесь люди могут находить подарки "
        "и предлагать друг другу обмен.",
        reply_markup=menu()
    )

@bot.message_handler(func=lambda m: m.text == "🎁 Добавить подарок")
def add_start(message):
    states[message.from_user.id] = "name"
    bot.send_message(message.chat.id, "Напиши название подарка:")

@bot.message_handler(func=lambda m: states.get(m.from_user.id) == "name")
def add_name(message):
    if not message.text:
        return
    states[message.from_user.id] = {
        "step": "description",
        "name": message.text[:100]
    }
    bot.send_message(message.chat.id, "Напиши описание подарка:")

@bot.message_handler(func=lambda m: isinstance(states.get(m.from_user.id), dict))
def add_description(message):
    state = states.get(message.from_user.id)
    if state["step"] != "description" or not message.text:
        return

    db.execute(
        "INSERT INTO gifts(owner,name,description) VALUES(?,?,?)",
        (message.from_user.id, state["name"], message.text[:500])
    )
    db.commit()
    states.pop(message.from_user.id, None)
    bot.send_message(message.chat.id, "✅ Подарок опубликован!", reply_markup=menu())

@bot.message_handler(func=lambda m: m.text == "🔍 Найти подарки")
def find_gifts(message):
    gifts = db.execute(
        "SELECT id,owner,name,description FROM gifts WHERE owner != ?",
        (message.from_user.id,)
    ).fetchall()

    if not gifts:
        bot.send_message(message.chat.id, "Пока чужих подарков нет.")
        return

    for gift_id, owner, name, description in gifts:
        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton(
            "🔄 Предложить обмен",
            callback_data=f"offer:{gift_id}"
        ))
        bot.send_message(
            message.chat.id,
            f"🎁 {name}\n\n{description}",
            reply_markup=kb
        )

@bot.callback_query_handler(func=lambda c: c.data.startswith("offer:"))
def make_offer(call):
    gift_id = int(call.data.split(":")[1])
    gift = db.execute(
        "SELECT owner,name FROM gifts WHERE id=?",
        (gift_id,)
    ).fetchone()

    if not gift or gift[0] == call.from_user.id:
        bot.answer_callback_query(call.id, "Этот подарок недоступен")
        return

    owner, name = gift
    db.execute(
        "INSERT INTO offers(gift_id,sender,receiver) VALUES(?,?,?)",
        (gift_id, call.from_user.id, owner)
    )
    db.commit()

    bot.send_message(
        owner,
        f"🎁 Вам предложили обмен подарка «{name}»!\n"
        f"Профиль отправителя: {call.from_user.id}\n"
        f"Откройте «📨 Мои предложения»."
    )
    bot.answer_callback_query(call.id, "Предложение отправлено!")

@bot.message_handler(func=lambda m: m.text == "📨 Мои предложения")
def show_offers(message):
    offers = db.execute("""
        SELECT offers.id, gifts.name, offers.sender
        FROM offers
        JOIN gifts ON gifts.id=offers.gift_id
        WHERE offers.receiver=? AND offers.status='pending'
    """, (message.from_user.id,)).fetchall()

    if not offers:
        bot.send_message(message.chat.id, "Новых предложений нет.")
        return

    for offer_id, name, sender in offers:
        kb = types.InlineKeyboardMarkup()
        kb.row(
            types.InlineKeyboardButton("✅ Принять", callback_data=f"yes:{offer_id}"),
            types.InlineKeyboardButton("❌ Отклонить", callback_data=f"no:{offer_id}")
        )
        bot.send_message(
            message.chat.id,
            f"🎁 Обмен: {name}\nОт пользователя {sender}",
            reply_markup=kb
        )

@bot.callback_query_handler(func=lambda c: c.data.startswith(("yes:", "no:")))
def decide_offer(call):
    action, raw_id = call.data.split(":")
    offer_id = int(raw_id)

    offer = db.execute(
        "SELECT sender,receiver,status FROM offers WHERE id=?",
        (offer_id,)
    ).fetchone()

    if not offer or offer[1] != call.from_user.id or offer[2] != "pending":
        bot.answer_callback_query(call.id, "Предложение недоступно")
        return

    status = "accepted" if action == "yes" else "rejected"
    db.execute("UPDATE offers SET status=? WHERE id=?", (status, offer_id))
    db.commit()

    sender, receiver, _ = offer
    answer = "✅ Предложение принято!" if action == "yes" else "❌ Предложение отклонено."

    bot.send_message(receiver, answer)
    bot.send_message(sender, f"Ответ на ваше предложение:\n{answer}")

    bot.answer_callback_query(call.id, "Готово!")

@bot.message_handler(func=lambda m: m.text == "👤 Профиль")
def profile(message):
    count = db.execute(
        "SELECT COUNT(*) FROM gifts WHERE owner=?",
        (message.from_user.id,)
    ).fetchone()[0]

    bot.send_message(
        message.chat.id,
        f"👤 Ваш профиль\n"
        f"ID: {message.from_user.id}\n"
        f"🎁 Опубликовано подарков: {count}"
    )

print("GiftSwap запущен!")
bot.infinity_polling(skip_pending=True)
