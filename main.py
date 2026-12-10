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
        "Добро
