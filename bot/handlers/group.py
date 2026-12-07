"""Рабочая группа: /setgroup, ответы реплаем, /ban и /unban."""

from __future__ import annotations

import time

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from bot import relay, sender
from bot.config import Config
from bot.db import Database

router = Router(name="group")
router.message.filter(F.chat.type.in_({"group", "supergroup"}))

# альбом ответом: реплай есть только у первого фото, остальные доставляем тому же пользователю
_albums: dict[str, tuple[int, float]] = {}


async def _say(bot: Bot, message: Message, text: str) -> None:
    await sender.to_group(lambda: message.reply(text, parse_mode="HTML"))


@router.message(F.migrate_to_chat_id)
async def on_migrate(message: Message, db: Database) -> None:
    if message.chat.id == db.group_id:
        await db.move_group(message.chat.id, message.migrate_to_chat_id)
        await db.set("group_id", str(message.migrate_to_chat_id))


@router.message(Command("setgroup"))
async def cmd_setgroup(message: Message, bot: Bot, db: Database, config: Config) -> None:
    user = message.from_user
    if message.sender_chat or user is None or user.id == relay.ANON_ADMIN_ID:
        return await _say(bot, message, "Вы пишете как анонимный администратор. "
                                        "Отключите анонимность и отправьте /setgroup ещё раз.")
    if user.id not in config.owner_ids:
        return await _say(bot, message, "Подключить группу может только владелец бота.")
    old = db.group_id
    await db.set("group_id", str(message.chat.id))
    await db.set("group_title", message.chat.title or "")
    text = "✅ Группа подключена. Сообщения пользователей будут приходить сюда. Чтобы ответить, используйте реплай."
    if old and old != message.chat.id:
        text += "\n\nПредыдущая группа отключена."
    await _say(bot, message, text)


async def _target(message: Message, command: CommandObject, db: Database) -> int | None:
    if message.reply_to_message:
        return await db.linked_user(message.chat.id, message.reply_to_message.message_id)
    arg = (command.args or "").strip()
    return int(arg) if arg.lstrip("-").isdigit() else None


async def is_group_admin(bot: Bot, message: Message) -> bool:
    """Админ группы с любыми правами. Анонимный админ пишет от имени самой группы, он тоже админ."""
    if message.sender_chat and message.sender_chat.id == message.chat.id:
        return True
    user = message.from_user
    if user is None:
        return False
    if user.id == relay.ANON_ADMIN_ID:
        return True
    try:
        member = await bot.get_chat_member(message.chat.id, user.id)
    except TelegramBadRequest:
        return False
    return member.status in ("creator", "administrator")


@router.message(Command("ban", "unban"))
async def cmd_ban(message: Message, command: CommandObject, bot: Bot, db: Database) -> None:
    if message.chat.id != db.group_id:
        return
    if not await is_group_admin(bot, message):
        return await _say(bot, message, "Эта команда доступна только администраторам группы.")
    user_id = await _target(message, command, db)
    if user_id is None:
        return await _say(bot, message, f"Отправьте /{command.command} ответом на сообщение пользователя "
                                        f"или укажите ID: <code>/{command.command} 123456789</code>")
    ban = command.command == "ban"
    await db.set_banned(user_id, ban)
    row = await db.user(user_id)
    name = (("@" + row["username"]) if row and row["username"] else (row["name"] if row and row["name"] else ""))
    who = f"{name} (<code>{user_id}</code>)" if name else f"<code>{user_id}</code>"
    await _say(bot, message, f"🚫 Пользователь {who} заблокирован." if ban
               else f"✅ Пользователь {who} разблокирован.")


@router.message(F.reply_to_message | F.media_group_id)
async def on_reply(message: Message, bot: Bot, db: Database) -> None:
    if message.chat.id != db.group_id:
        return
    author = message.from_user
    if author and author.is_bot and author.id != relay.ANON_ADMIN_ID:
        return   # другие боты в группе (например, Карамелька) клиентам не отвечают
    now = time.time()
    sign = True
    user_id = None
    if message.reply_to_message:
        user_id = await db.linked_user(message.chat.id, message.reply_to_message.message_id)
    if user_id is None and message.media_group_id:
        user_id, ts = _albums.get(message.media_group_id, (None, 0))
        if now - ts > 60:
            user_id = None
        sign = False   # подпись уже ушла с первым фото альбома
    if user_id is None:
        return
    if message.media_group_id:
        for key, (_, ts) in list(_albums.items()):
            if now - ts > 60:
                _albums.pop(key, None)
        _albums.setdefault(message.media_group_id, (user_id, now))
    error = await relay.to_user(bot, db, message, user_id, sign=sign)
    if error:
        await _say(bot, message, f"❌ Сообщение не доставлено: {error}.")
