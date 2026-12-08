
import os
import sqlite3
import telebot
from telebot import types

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
if not TOKEN:
    raise RuntimeError("Не задан токен")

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
db.commit()

def menu():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("🎁 Добавить подарок", "🔍 Найти подарки")
    kb.row("👤 Мой профиль")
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
    msg = bot.send_message(
        message.chat.id,
        "🎁 Напиши название своего подарка:"
    )
    bot.register_next_step_handler(msg, get_name)

def get_name(message):
    if not message.text:
        bot.send_message(message.chat.id, "Напиши название текстом.")
        return

    name = message.text.strip()[:100]
    msg = bot.send_message(
        message.chat.id,
        "Теперь напиши описание подарка:"
    )
    bot.register_next_step_handler(msg, get_description, name)

def get_description(message, name):
    if not message.text:
        bot.send_message(message.chat.id, "Напиши описание текстом.")
        return

    description = message.text.strip()[:500]

    db.execute(
        "INSERT INTO gifts (owner, name, description) VALUES (?, ?, ?)",
        (message.from_user.id, name, description)
    )
    db.commit()

    bot.send_message(
        message.chat.id,
        "✅ Подарок успешно добавлен!",
        reply_markup=menu()
    )

# Поиск подарков
@bot.message_handler(func=lambda m: m.text == "🔍 Найти подарки")
def find_gifts(message):
    gifts = db.execute(
        "SELECT id, owner, name, description FROM gifts WHERE owner != ?",
        (message.from_user.id,)
    ).fetchall()

    if not gifts:
        bot.send_message(
            message.chat.id,
            "😔 Пока нет подарков от других пользователей."
        )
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

# Предложение обмена
@bot.callback_query_handler(func=lambda c: c.data.startswith("offer_"))
def offer_gift(call):
    gift_id = int(call.data.split("_")[1])

    gift = db.execute(
        "SELECT owner, name FROM gifts WHERE id = ?",
        (gift_id,)
    ).fetchone()

    if not gift or gift[0] == call.from_user.id:
        bot.answer_callback_query(call.id, "Подарок недоступен")
        return

    owner, name = gift

    try:
        bot.send_message(
            owner,
            f"🎁 Пользователь предложил обмен вашим подарком: {name}\n"
            f"Его Telegram ID: {call.from_user.id}"
        )
        bot.answer_callback_query(call.id, "Предложение отправлено!")
    except Exception:
        bot.answer_callback_query(
            call.id,
            "Не удалось отправить предложение"
        )

# Профиль
@bot.message_handler(func=lambda m: m.text == "👤 Мой профиль")
def profile(message):
    count = db.execute(
        "SELECT COUNT(*) FROM gifts WHERE owner = ?",
        (message.from_user.id,)
    ).fetchone()[0]

    bot.send_message(
        message.chat.id,
        f"👤 Ваш профиль\n"
        f"ID: {message.from_user.id}\n"
        f"🎁 Ваших подарков: {count}",
        reply_markup=menu()
    )

print("GiftSwap запущен!")
bot.infinity_polling(skip_pending=True)
