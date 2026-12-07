"""Проверка бота без Telegram: фейковая сессия записывает запросы и отвечает правдоподобно."""

from __future__ import annotations

import asyncio
import datetime as dt
import itertools

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import Chat, Message, User

from bot import posts
from bot.__main__ import build_dispatcher
from bot.config import Config
from bot.db import Database

OWNER, STAFF, CLIENT, OTHER, ADMIN = 100, 200, 300, 400, 500
GROUP, GROUP2 = -1001, -1002
BOT_ID = 999


class FakeSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list = []
        self.fail: dict[str, list[Exception]] = {}
        self.ids = itertools.count(5000)
        self.admins = {OWNER, ADMIN}

    async def close(self) -> None:
        pass

    async def stream_content(self, *a, **k):
        yield b""

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        if self.fail.get(name):
            raise self.fail[name].pop(0)
        self.calls.append((name, method))
        if name == "GetMe":
            return User(id=BOT_ID, is_bot=True, first_name="Bot", username="express_bot")
        ret = method.__returning__
        if ret is bool:
            return True
        chat_id = getattr(method, "chat_id", 0)
        msg = Message(message_id=next(self.ids), date=dt.datetime.now(),
                      chat=Chat(id=chat_id, type="private" if chat_id > 0 else "supergroup"))
        if name == "GetChatMember":
            from aiogram.types import ChatMemberAdministrator, ChatMemberMember
            u = User(id=method.user_id, is_bot=False, first_name="x")
            if method.user_id in self.admins:
                return ChatMemberAdministrator(user=u, can_be_edited=False, is_anonymous=False,
                                               can_manage_chat=False, can_delete_messages=False,
                                               can_manage_video_chats=False, can_restrict_members=False,
                                               can_promote_members=False, can_change_info=False,
                                               can_invite_users=False, can_post_stories=False,
                                               can_edit_stories=False, can_delete_stories=False,
                                               can_send_welcome_messages=False)
            return ChatMemberMember(user=u)
        if name in ("CopyMessage",):
            from aiogram.types import MessageId
            return MessageId(message_id=msg.message_id)
        return msg

    def of(self, name: str) -> list:
        return [m for n, m in self.calls if n == name]


def user(uid: int, username: str | None = None) -> dict:
    d = {"id": uid, "is_bot": False, "first_name": f"U{uid}"}
    if username:
        d["username"] = username
    return d


_mid = itertools.count(1)


def msg(chat_id: int, from_id: int, text: str | None = None, username: str | None = None, **extra) -> dict:
    chat = ({"id": chat_id, "type": "private", "first_name": "x"} if chat_id > 0
            else {"id": chat_id, "type": "supergroup", "title": "Work"})
    m = {"message_id": next(_mid), "date": 1700000000, "chat": chat, "from": user(from_id, username)}
    if text is not None:
        m["text"] = text
        if text.startswith("/"):
            m["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
    m.update(extra)
    return m


class Env:
    def __init__(self, dp, bot, session, db):
        self.dp, self.bot, self.s, self.db = dp, bot, session, db

    async def send(self, message: dict) -> None:
        await self.dp.feed_raw_update(self.bot, {"update_id": next(_mid), "message": message})

    async def click(self, from_id: int, data: str, chat_id: int | None = None) -> None:
        chat_id = chat_id or from_id
        await self.dp.feed_raw_update(self.bot, {"update_id": next(_mid), "callback_query": {
            "id": str(next(_mid)), "from": user(from_id), "chat_instance": "1", "data": data,
            "message": {"message_id": next(_mid), "date": 1700000000, "text": "menu",
                        "chat": {"id": chat_id, "type": "private", "first_name": "x"}}}})


_dp = None


@pytest.fixture
async def env(tmp_path):
    global _dp
    db = Database(str(tmp_path / "t.db"))
    await db.connect()
    config = Config(bot_token="1:x", owner_ids=frozenset({OWNER}), db_path="", proxy=None, broadcast_rate=1000)
    if _dp is None:
        _dp = build_dispatcher(config, db)
    _dp["db"] = db
    from bot.broadcast import Broadcast
    _dp["broadcast"] = Broadcast(1000)
    session = FakeSession()
    bot = Bot("1:x", session=session)
    e = Env(_dp, bot, session, db)
    yield e
    await db.close()


async def bind(env: Env) -> None:
    await env.send(msg(GROUP, OWNER, "/setgroup"))
    assert env.db.group_id == GROUP


async def forward_from_client(env: Env, text: str = "/start") -> int:
    """Клиент пишет, возвращает id пересланного сообщения в группе."""
    before = len(env.s.calls)
    await env.send(msg(CLIENT, CLIENT, text, username="client"))
    fwds = [m for n, m in env.s.calls[before:] if n == "ForwardMessage"]
    assert len(fwds) == 1 and fwds[0].chat_id == GROUP and fwds[0].from_chat_id == CLIENT
    async with env.db.conn.execute("SELECT msg_id FROM links WHERE user_id=? ORDER BY created DESC, rowid DESC",
                                   (CLIENT,)) as cur:
        return (await cur.fetchone())[0]


# ---------- подключение группы ----------

async def test_no_group_owner_gets_hint(env):
    await env.send(msg(OWNER, OWNER, "/start"))
    assert not env.s.of("ForwardMessage")
    assert "setgroup" in env.s.of("SendMessage")[0].text


async def test_start_gets_default_welcome(env):
    await bind(env)
    await forward_from_client(env, "/start")
    w = [m for m in env.s.of("SendMessage") if m.chat_id == CLIENT][-1]
    assert w.text.startswith("💬 Напишите ваш вопрос.")
    n = len(env.s.of("SendMessage"))
    await forward_from_client(env, "обычное сообщение")
    assert len(env.s.of("SendMessage")) == n   # на обычные сообщения бот не отвечает


async def test_setgroup_only_owner_and_rebind(env):
    await env.send(msg(GROUP, STAFF, "/setgroup"))
    assert env.db.group_id is None
    await bind(env)
    await env.send(msg(GROUP2, OWNER, "/setgroup"))
    assert env.db.group_id == GROUP2
    assert "Предыдущая группа отключена" in env.s.of("SendMessage")[-1].text


# ---------- пересылка и ответы ----------

async def test_first_start_is_forwarded_and_text_reply_signed(env):
    await bind(env)
    gmid = await forward_from_client(env, "/start")
    reply = msg(GROUP, STAFF, "Здравствуйте! Пишите оператору", username="seller_1",
                entities=[{"type": "bold", "offset": 0, "length": 12}],
                reply_to_message={**msg(GROUP, BOT_ID, "/start"), "message_id": gmid})
    await env.send(reply)
    sent = [m for m in env.s.of("SendMessage") if m.chat_id == CLIENT][-1]
    assert sent.text == "Здравствуйте! Пишите оператору\n\nОтветил: @seller_1"
    assert sent.entities[0].type == "bold" and sent.entities[0].length == 12
    assert env.s.of("SetMessageReaction")


async def test_later_message_reaches_without_start(env):
    await bind(env)
    await forward_from_client(env, "/start")
    await forward_from_client(env, "Через месяц: есть в наличии?")


async def test_photo_reply_caption_and_sticker_reply(env):
    await bind(env)
    gmid = await forward_from_client(env, "фото есть?")
    rt = {**msg(GROUP, BOT_ID, "x"), "message_id": gmid}
    await env.send(msg(GROUP, STAFF, None, username="s", photo=[{"file_id": "p", "file_unique_id": "u",
                                                               "width": 1, "height": 1}],
                       caption="Вот", reply_to_message=rt))
    copy = env.s.of("CopyMessage")[-1]
    assert copy.chat_id == CLIENT and copy.caption == "Вот\n\nОтветил: @s"
    await env.send(msg(GROUP, STAFF, None, sticker={"file_id": "s", "file_unique_id": "u", "type": "regular",
                                                    "width": 1, "height": 1, "is_animated": False,
                                                    "is_video": False}, reply_to_message=rt))
    assert env.s.of("CopyMessage")[-1].caption is None
    assert env.s.of("SendMessage")[-1].text == "Ответил: U200"


async def test_reply_to_unlinked_message_ignored(env):
    await bind(env)
    await env.send(msg(GROUP, STAFF, "болтаем", reply_to_message=msg(GROUP, OTHER, "привет")))
    assert not [m for m in env.s.of("SendMessage") if m.chat_id > 0]


async def test_signature_off_copies_as_is(env):
    await bind(env)
    await env.db.set("signature", "")
    gmid = await forward_from_client(env, "?")
    await env.send(msg(GROUP, STAFF, "ok", reply_to_message={**msg(GROUP, BOT_ID, "x"), "message_id": gmid}))
    assert env.s.of("CopyMessage")[-1].chat_id == CLIENT


async def test_blocked_user_reported(env):
    await bind(env)
    gmid = await forward_from_client(env, "?")
    env.s.fail["SendMessage"] = [TelegramForbiddenError(method=None, message="Forbidden: bot was blocked")]
    await env.send(msg(GROUP, STAFF, "ok", reply_to_message={**msg(GROUP, BOT_ID, "x"), "message_id": gmid}))
    assert "заблокировал бота" in env.s.of("SendMessage")[-1].text
    assert (await env.db.user(CLIENT))["blocked"] == 1


async def test_flood_wait_retried(env):
    await bind(env)
    env.s.fail["ForwardMessage"] = [TelegramRetryAfter(method=None, message="Too Many Requests", retry_after=0)]
    await forward_from_client(env, "срочно")


# ---------- бан ----------

async def test_ban_unban_by_reply_and_id(env):
    await bind(env)
    gmid = await forward_from_client(env, "спам")
    rt = {**msg(GROUP, BOT_ID, "x"), "message_id": gmid}
    await env.send(msg(GROUP, STAFF, "/ban", reply_to_message=rt))     # не админ группы
    assert (await env.db.user(CLIENT))["banned"] == 0
    assert "только администраторам" in env.s.of("SendMessage")[-1].text
    await env.send(msg(GROUP, ADMIN, "/ban", reply_to_message=rt))
    assert (await env.db.user(CLIENT))["banned"] == 1
    n = len(env.s.of("ForwardMessage"))
    await env.send(msg(CLIENT, CLIENT, "ещё"))
    assert len(env.s.of("ForwardMessage")) == n
    await env.send(msg(GROUP, ADMIN, f"/unban {CLIENT}"))
    assert (await env.db.user(CLIENT))["banned"] == 0
    await forward_from_client(env, "снова")


# ---------- рассылка и админка ----------

def test_parse_buttons_color_and_icon():
    m = Message(message_id=1, date=dt.datetime.now(), chat=Chat(id=1, type="private"),
                text="🔥Каталог - t.me/shop - зелёная | Отзывы - https://t.me/o\nМенеджер - https://t.me/m - красная",
                entities=[{"type": "custom_emoji", "offset": 0, "length": 2, "custom_emoji_id": "777"}])
    rows, errors = posts.parse_buttons(m)
    assert not errors
    assert rows == [[["Каталог", "https://t.me/shop", "success", "777"], ["Отзывы", "https://t.me/o", "", ""]],
                    [["Менеджер", "https://t.me/m", "danger", ""]]]
    kb = posts.markup(rows)
    b = kb.inline_keyboard[0][0]
    assert b.style == "success" and b.icon_custom_emoji_id == "777"


async def _wait_broadcast(env):
    bc = env.dp["broadcast"]
    for _ in range(100):
        if not bc.running:
            return bc
        await asyncio.sleep(0.02)
    raise AssertionError("рассылка не закончилась")


async def test_broadcast_forward(env):
    await bind(env)
    await forward_from_client(env, "hi")
    await env.db.touch_user(OTHER, "", "o")
    await env.send(msg(OWNER, OWNER, "/admin"))
    await env.click(OWNER, "a:bc:fwd")
    n_group = len(env.s.of("ForwardMessage"))
    await env.send(msg(OWNER, OWNER, "Пост из канала"))
    assert len(env.s.of("ForwardMessage")) == n_group   # шаг админки не ушёл в группу
    env.s.fail["ForwardMessage"] = [TelegramForbiddenError(method=None, message="blocked")]
    await env.click(OWNER, "a:bc:go")
    bc = await _wait_broadcast(env)
    assert bc.total == 2 and bc.sent == 1 and bc.blocked == 1


async def test_broadcast_builder(env):
    await bind(env)
    await forward_from_client(env, "hi")
    await env.click(OWNER, "a:bc:new")
    await env.send(msg(OWNER, OWNER, "Акция", entities=[{"type": "bold", "offset": 0, "length": 5}]))
    await env.send(msg(OWNER, OWNER, "Купить - https://t.me/shop - синяя"))
    preview = env.s.of("SendMessage")[-2]
    assert preview.chat_id == OWNER and preview.text == "<b>Акция</b>"
    assert preview.reply_markup.inline_keyboard[0][0].style == "primary"
    await env.click(OWNER, "a:bc:go")
    bc = await _wait_broadcast(env)
    assert bc.sent == 1
    assert any(m.chat_id == CLIENT and m.text == "<b>Акция</b>" for m in env.s.of("SendMessage"))


async def test_admin_menu_and_settings(env):
    await env.send(msg(OWNER, OWNER, "/admin"))
    assert "Панель управления" in env.s.of("SendMessage")[-1].text
    await env.click(OWNER, "a:sig")
    await env.send(msg(OWNER, OWNER, "Оператор"))
    assert env.db.get("signature") == "Оператор"
    await env.click(OWNER, "a:sig:off")
    assert env.db.get("signature") == ""
    await env.click(OWNER, "a:welcome")
    await env.send(msg(OWNER, OWNER, "Пишите, ответим"))
    assert env.db.get("welcome") == "Пишите, ответим"
    await env.click(OWNER, "a:welcome:def")
    assert env.db.get("welcome").startswith("💬")
    await env.send(msg(OWNER, OWNER, "/admin"))
    n = len(env.s.of("SendMessage"))
    await env.send(msg(STAFF, STAFF, "/admin"))   # не владелец: просто сообщение, админку не видит
    assert len(env.s.of("SendMessage")) == n


async def test_other_bot_reply_not_delivered(env):
    await bind(env)
    gmid = await forward_from_client(env, "/start")
    n = len([m for m in env.s.of("SendMessage") if m.chat_id == CLIENT])
    bot_reply = msg(GROUP, 777, "Карамелька тут для общения", username="karamelka_robot",
                    reply_to_message={**msg(GROUP, BOT_ID, "/start"), "message_id": gmid})
    bot_reply["from"]["is_bot"] = True
    await env.send(bot_reply)
    assert len([m for m in env.s.of("SendMessage") if m.chat_id == CLIENT]) == n
    assert not [m for m in env.s.of("CopyMessage") if m.chat_id == CLIENT]
