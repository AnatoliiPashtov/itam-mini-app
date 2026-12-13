import asyncio
import logging
import os

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import CommandStart
from aiogram.types import (
    InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonDefault, MenuButtonWebApp, Message, WebAppInfo,
)

MINI_APP_URL = os.environ.get("MINI_APP_URL", "https://alinaunique657-del.github.io/itam-mini-app/")
OPEN_LABEL = "Открыть Мой ITAM"

dp = Dispatcher()


@dp.message(CommandStart())
async def start(message: Message):
    if message.chat.type != "private":
        await message.answer("Привет! Открой личный чат с ботом и отправь /start.")
        return

    web_app = WebAppInfo(url=MINI_APP_URL)
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=OPEN_LABEL, web_app=web_app)]
        ]
    )
    await message.answer("Привет! Это демо ITAM.Bot.", reply_markup=keyboard)

    menu_mode = os.environ.get("ITAM_SYNC_CHAT_MENU")
    if menu_mode in ("1", "web-app") and message.bot:
        menu_button = MenuButtonDefault()
        if menu_mode == "web-app":
            menu_button = MenuButtonWebApp(text=OPEN_LABEL, web_app=web_app)
        try:
            await message.bot.set_chat_menu_button(chat_id=message.chat.id, menu_button=menu_button)
        except TelegramAPIError as error:
            logging.getLogger(__name__).warning("Could not sync private chat menu: %s", type(error).__name__)


async def main():
    async with Bot(token=os.environ["BOT_TOKEN"]) as bot:
        await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
