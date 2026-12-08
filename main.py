
import os
import telebot
from telebot import types

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

if not TOKEN:
    raise RuntimeError("Не задан TELEGRAM_BOT_TOKEN")

bot = telebot.TeleBot(TOKEN)

@bot.message_handler(commands=["start"])
def start(message):
    keyboard = types.ReplyKeyboardMarkup(resize_keyboard=True)
    keyboard.row("🎁 Добавить подарок", "🔍 Найти подарки")
    keyboard.row("👤 Мой профиль")

    bot.send_message(
        message.chat.id,
        "Привет! Добро пожаловать в GiftSwap 🎁",
        reply_markup=keyboard
    )

@bot.message_handler(func=lambda message: message.text == "👤 Мой профиль")
def profile(message):
    bot.send_message(
        message.chat.id,
        f"Ваш Telegram ID: {message.from_user.id}"
    )

@bot.message_handler(func=lambda message: True)
def other(message):
    bot.send_message(
        message.chat.id,
        "Выберите действие в меню 🎁"
    )

print("GiftSwap запущен!")
bot.infinity_polling(skip_pending=True)
