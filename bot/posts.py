"""Пост для рассылки, собранный в боте: текст или медиа с подписью, премиум-эмодзи и кнопки-ссылки
с цветом и премиум-значком (как в Бакси)."""

from __future__ import annotations

import re

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

COLORS = {"син": "primary", "зел": "success", "крас": "danger",
          "blue": "primary", "green": "success", "red": "danger"}
COLOR_NAMES = {"primary": "синяя", "success": "зелёная", "danger": "красная"}
_URL = re.compile(r"^(https?://|tg://)\S+$", re.I)
_TG_EMOJI = re.compile(r'<tg-emoji emoji-id="\d+">(.*?)</tg-emoji>', re.S)

BUTTONS_HINT = (
    "Каждая строка — ряд кнопок, кнопки в одном ряду через <code>|</code>. "
    "Цвет можно дописать в конце: <b>синяя</b>, <b>зелёная</b> или <b>красная</b>. "
    "Премиум-эмодзи в начале подписи станет значком кнопки.\n\n"
    "<code>Написать менеджеру - https://t.me/username</code>\n"
    "<code>Каталог - https://t.me/channel - зелёная | Отзывы - https://t.me/otzyvy - синяя</code>"
)


# ---------- кнопки ----------

def custom_emojis(message: Message) -> list[tuple[str, str]]:
    """Премиум-эмодзи из сообщения: [(обычный эмодзи, id)]. Смещения в Telegram считаются в UTF-16."""
    text = message.text or message.caption or ""
    raw = text.encode("utf-16-le")
    out = []
    for ent in (message.entities or message.caption_entities or []):
        if ent.type == "custom_emoji" and ent.custom_emoji_id:
            alt = raw[ent.offset * 2:(ent.offset + ent.length) * 2].decode("utf-16-le", "ignore")
            out.append((alt, ent.custom_emoji_id))
    return out


def parse_buttons(message: Message) -> tuple[list[list[list[str]]], list[str]]:
    """Кнопки из сообщения. Кнопка: [текст, ссылка, цвет, id премиум-значка]. Возвращает (ряды, ошибки)."""
    icons = custom_emojis(message)
    rows, errors = [], []
    for n, line in enumerate((message.text or "").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        row = []
        for part in line.split("|"):
            part = part.strip()
            pieces = re.split(r"\s+[-—–]\s+", part)
            if len(pieces) < 2:
                errors.append(f"строка {n}: «{part}» — нужно Текст - ссылка")
                continue
            style = ""
            if len(pieces) >= 3 and not _URL.match(pieces[-1].strip()):
                word = pieces[-1].strip().lower()
                style = next((v for k, v in COLORS.items() if word.startswith(k)), "")
                if not style:
                    errors.append(f"строка {n}: цвет «{pieces[-1]}» не знаю, есть синяя, зелёная, красная")
                    continue
                pieces = pieces[:-1]
            label, url = " - ".join(pieces[:-1]).strip(), pieces[-1].strip()
            if url.lower().startswith("t.me/"):
                url = "https://" + url
            if not _URL.match(url):
                errors.append(f"строка {n}: «{url}» не похоже на ссылку")
                continue
            icon = ""
            for alt, emoji_id in icons:
                if alt and label.startswith(alt):
                    icon, label = emoji_id, label[len(alt):].strip() or label
                    break
            row.append([label[:64], url, style, icon])
        if row:
            rows.append(row[:8])
    return rows, errors


def buttons_text(rows: list) -> str:
    def one(b: list) -> str:
        star = "⭐ " if len(b) > 3 and b[3] else ""
        color = f" - {COLOR_NAMES[b[2]]}" if len(b) > 2 and b[2] in COLOR_NAMES else ""
        return f"{star}{b[0]} - {b[1]}{color}"
    return "\n".join(" | ".join(one(b) for b in row) for row in rows)


def markup(rows: list, icons: bool = True) -> InlineKeyboardMarkup | None:
    if not rows:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=b[0], url=b[1], style=(b[2] or None) if len(b) > 2 else None,
                             icon_custom_emoji_id=(b[3] or None) if icons and len(b) > 3 else None)
        for b in row] for row in rows])


# ---------- пост ----------

def extract(message: Message) -> dict | str:
    """Пост из сообщения владельца или строка с ошибкой."""
    if message.photo:
        kind, file_id = "photo", message.photo[-1].file_id
    elif message.video:
        kind, file_id = "video", message.video.file_id
    elif message.animation:
        kind, file_id = "gif", message.animation.file_id
    elif message.text:
        kind, file_id = "", ""
    else:
        return "Пришлите текст, фото, видео или гифку (можно с подписью)."
    if kind and message.caption and len(message.caption) > 1024:
        return "Подпись к медиа длиннее 1024 символов, Telegram такое не отправит. Сократите."
    html = message.html_text if (message.text or message.caption) else ""
    return {"kind": kind, "file_id": file_id, "html": html, "buttons": []}


async def _send(bot: Bot, chat_id: int, post: dict, html: str | None, kb) -> Message:
    kind = post["kind"]
    if kind == "photo":
        return await bot.send_photo(chat_id, post["file_id"], caption=html, parse_mode="HTML", reply_markup=kb)
    if kind == "video":
        return await bot.send_video(chat_id, post["file_id"], caption=html, parse_mode="HTML", reply_markup=kb)
    if kind == "gif":
        return await bot.send_animation(chat_id, post["file_id"], caption=html, parse_mode="HTML", reply_markup=kb)
    return await bot.send_message(chat_id, html or "…", parse_mode="HTML", reply_markup=kb)


async def send(bot: Bot, chat_id: int, post: dict) -> Message:
    """Отправляет пост. Если Telegram не принял премиум-эмодзи (у владельца бота нет Premium),
    отправляет с обычными эмодзи, чтобы рассылка не встала."""
    html = post["html"] or None
    try:
        return await _send(bot, chat_id, post, html, markup(post["buttons"]))
    except TelegramBadRequest as exc:
        if "emoji" not in str(exc).lower() and "entit" not in str(exc).lower():
            raise
    plain = _TG_EMOJI.sub(r"\1", html) if html else html
    return await _send(bot, chat_id, post, plain, markup(post["buttons"], icons=False))
