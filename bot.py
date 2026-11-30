import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, BotCommandScopeChat

import admin
import db
import shop
from common import ADMIN_IDS, CFG


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    db.init_db()

    bot = Bot(token=CFG["token"], default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(admin.router)  # админка должна идти первой
    dp.include_router(shop.router)

    customer_commands = [
        BotCommand(command="start", description="Главное меню"),
        BotCommand(command="catalog", description="Каталог"),
        BotCommand(command="cart", description="Корзина"),
        BotCommand(command="orders", description="Мои заказы"),
        BotCommand(command="cancel", description="Отмена"),
    ]
    await bot.set_my_commands(customer_commands)
    for admin_id in ADMIN_IDS:
        try:
            await bot.set_my_commands(
                customer_commands
                + [
                    BotCommand(command="admin", description="Панель администратора"),
                    BotCommand(command="add", description="Быстро добавить товар"),
                ],
                scope=BotCommandScopeChat(chat_id=admin_id),
            )
        except Exception as e:  # админ мог ещё не писать боту
            logging.info("Меню команд для админа %s не поставилось: %s", admin_id, e)

    me = await bot.get_me()
    logging.info("Магазин запущен: @%s", me.username)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
