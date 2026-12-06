"""Личка с ботом: всё, что пишет человек (включая самый первый /start), уходит форвардом в группу."""

from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.types import Message

from bot import relay
from bot.config import Config
from bot.db import Database

router = Router(name="user")
router.message.filter(F.chat.type == "private")

SERVICE = {"pinned_message", "write_access_allowed", "users_shared", "chat_shared",
           "message_auto_delete_timer_changed", "chat_background_set"}


@router.message()
async def from_user(message: Message, bot: Bot, db: Database, config: Config) -> None:
    if message.content_type in SERVICE or message.from_user is None:
        return
    u = message.from_user
    row = await db.touch_user(u.id, u.username or "", u.full_name)
    if row["banned"]:
        return

    delivered = await relay.to_group(bot, db, message)
    if not delivered and u.id in config.owner_ids:
        await message.answer("Группа не подключена или недоступна. Добавьте бота в рабочую группу и "
                             "отправьте там /setgroup. Админка: /admin")

    if (message.text or "").split("@")[0].split(" ")[0] == "/start":
        welcome = db.get("welcome")
        if welcome:
            await message.answer(welcome, parse_mode="HTML")
        elif u.id in config.owner_ids and delivered:
            await message.answer("Вы владелец бота. Админка: /admin")
