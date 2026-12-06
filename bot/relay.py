"""Пересылка: пользователь → группа (форвардом) и ответ из группы → пользователю (с подписью внизу)."""

from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import Message, MessageEntity, ReactionTypeEmoji, ReplyParameters

from bot import sender
from bot.db import Database

log = logging.getLogger(__name__)

ANON_ADMIN_ID = 1087968824          # @GroupAnonymousBot: так приходят сообщения анонимных админов
CAPTIONABLE = ("photo", "video", "animation", "audio", "document", "voice")


async def to_group(bot: Bot, db: Database, message: Message) -> bool:
    group_id = db.group_id
    if group_id is None:
        return False
    try:
        fwd = await sender.to_group(lambda: bot.forward_message(group_id, message.chat.id, message.message_id))
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        log.warning("не переслал сообщение %s в группу %s: %s", message.from_user.id, group_id, exc)
        return False
    await db.link(group_id, fwd.message_id, message.from_user.id)
    return True


def who(message: Message) -> str:
    """Кто ответил: @username, а если его нет — имя."""
    if message.sender_chat or (message.from_user and message.from_user.id == ANON_ADMIN_ID):
        return message.author_signature or "администратор"
    u = message.from_user
    if u.username:
        return "@" + u.username
    return u.full_name


def footer(db: Database, message: Message) -> str:
    label = db.get("signature").strip()
    return f"{label}: {who(message)}" if label else ""


async def to_user(bot: Bot, db: Database, message: Message, user_id: int, sign: bool = True) -> str | None:
    """Доставляет ответ сотрудника. Возвращает None или причину, почему не дошло."""
    tail = footer(db, message) if sign else ""
    try:
        await sender.retry(lambda: _deliver(bot, message, user_id, tail))
    except TelegramForbiddenError:
        await db.set_blocked(user_id)
        return "пользователь заблокировал бота"
    except TelegramBadRequest as exc:
        return exc.message
    try:
        await bot.set_message_reaction(message.chat.id, message.message_id, [ReactionTypeEmoji(emoji="👍")])
    except TelegramBadRequest:
        pass   # реакции в группе выключены — ответ всё равно доставлен
    return None


async def _deliver(bot: Bot, message: Message, user_id: int, tail: str) -> None:
    group_id = message.chat.id
    if not tail:
        await bot.copy_message(user_id, group_id, message.message_id)
        return

    if message.text is not None:
        text = message.text + "\n\n" + tail
        if sender.utf16_len(text) <= 4096:
            await bot.send_message(user_id, text, entities=_entities(message.entities),
                                   link_preview_options=message.link_preview_options)
            return
    elif message.content_type in CAPTIONABLE:
        caption = (message.caption + "\n\n" + tail) if message.caption else tail
        if sender.utf16_len(caption) <= 1024:
            await bot.copy_message(user_id, group_id, message.message_id, caption=caption,
                                   caption_entities=_entities(message.caption_entities),
                                   show_caption_above_media=message.show_caption_above_media)
            return

    # стикер, кружок, гео и т.п. (или слишком длинный текст): само сообщение, подпись отдельно под ним
    copy = await bot.copy_message(user_id, group_id, message.message_id)
    await bot.send_message(user_id, tail, reply_parameters=ReplyParameters(
        message_id=copy.message_id, allow_sending_without_reply=True))


def _entities(entities: list[MessageEntity] | None) -> list[MessageEntity] | None:
    # подпись дописывается в конец, поэтому смещения форматирования оригинала не меняются
    return list(entities) if entities else None
