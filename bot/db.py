"""SQLite: пользователи, связь сообщений в группе с пользователями, настройки."""

from __future__ import annotations

import time

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY,
    username    TEXT NOT NULL DEFAULT '',
    name        TEXT NOT NULL DEFAULT '',
    first_seen  INTEGER NOT NULL,
    last_seen   INTEGER NOT NULL,
    banned      INTEGER NOT NULL DEFAULT 0,
    blocked     INTEGER NOT NULL DEFAULT 0   -- пользователь заблокировал бота
);
CREATE TABLE IF NOT EXISTS links (
    group_id    INTEGER NOT NULL,
    msg_id      INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    created     INTEGER NOT NULL,
    PRIMARY KEY (group_id, msg_id)
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

DEFAULT_WELCOME = ("⚡️ Официальный бот связи с операторами.\n\n"
                   "Напишите сюда ваш вопрос одним или несколькими сообщениями. Я передам его доверенным "
                   "операторам, а ответ придёт прямо в этот диалог.")

DEFAULTS = {
    "group_id": "",
    "group_title": "",
    "signature": "Ответил",   # подпись под ответом: Ответил: @username; пусто = без подписи
    "welcome": DEFAULT_WELCOME,   # html приветствия на /start; пусто = бот молчит
}


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        self.conn: aiosqlite.Connection | None = None
        self._settings: dict[str, str] = dict(DEFAULTS)

    async def connect(self) -> None:
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.execute("PRAGMA journal_mode=WAL")
        await self.conn.executescript(SCHEMA)
        await self.conn.commit()
        async with self.conn.execute("SELECT key, value FROM settings") as cur:
            for row in await cur.fetchall():
                self._settings[row["key"]] = row["value"]

    async def close(self) -> None:
        if self.conn:
            await self.conn.close()

    # ---------- настройки (держим в памяти, пишем в базу) ----------

    def get(self, key: str) -> str:
        return self._settings.get(key, DEFAULTS.get(key, ""))

    async def set(self, key: str, value: str) -> None:
        self._settings[key] = value
        await self.conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value))
        await self.conn.commit()

    @property
    def group_id(self) -> int | None:
        v = self.get("group_id")
        return int(v) if v else None

    # ---------- пользователи ----------

    async def touch_user(self, user_id: int, username: str, name: str) -> aiosqlite.Row:
        now = int(time.time())
        await self.conn.execute(
            "INSERT INTO users(id, username, name, first_seen, last_seen) VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET username=excluded.username, name=excluded.name, "
            "last_seen=excluded.last_seen, blocked=0",
            (user_id, username, name, now, now))
        await self.conn.commit()
        return await self.user(user_id)

    async def user(self, user_id: int) -> aiosqlite.Row | None:
        async with self.conn.execute("SELECT * FROM users WHERE id=?", (user_id,)) as cur:
            return await cur.fetchone()

    async def set_banned(self, user_id: int, banned: bool) -> None:
        now = int(time.time())
        # пользователя могли забанить по ID до того, как он написал боту
        await self.conn.execute(
            "INSERT INTO users(id, first_seen, last_seen, banned) VALUES(?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET banned=excluded.banned",
            (user_id, now, now, int(banned)))
        await self.conn.commit()

    async def set_blocked(self, user_id: int) -> None:
        await self.conn.execute("UPDATE users SET blocked=1 WHERE id=?", (user_id,))
        await self.conn.commit()

    async def banned_users(self, limit: int = 40) -> list[aiosqlite.Row]:
        async with self.conn.execute(
                "SELECT * FROM users WHERE banned=1 ORDER BY last_seen DESC LIMIT ?", (limit,)) as cur:
            return list(await cur.fetchall())

    async def audience(self) -> list[int]:
        """Кому слать рассылку: писали боту, не в бане, не заблокировали бота."""
        async with self.conn.execute(
                "SELECT id FROM users WHERE banned=0 AND blocked=0 ORDER BY id") as cur:
            return [r[0] for r in await cur.fetchall()]

    async def stats(self) -> dict[str, int]:
        async with self.conn.execute(
                "SELECT COUNT(*), "
                "COALESCE(SUM(banned=0 AND blocked=0), 0), "
                "COALESCE(SUM(blocked), 0), COALESCE(SUM(banned), 0), "
                "COALESCE(SUM(last_seen > ?), 0) FROM users",
                (int(time.time()) - 86400,)) as cur:
            total, active, blocked, banned, day = await cur.fetchone()
        return {"total": total, "active": active, "blocked": blocked, "banned": banned, "day": day}

    # ---------- связь сообщений ----------

    async def link(self, group_id: int, msg_id: int, user_id: int) -> None:
        await self.conn.execute(
            "INSERT OR REPLACE INTO links(group_id, msg_id, user_id, created) VALUES(?, ?, ?, ?)",
            (group_id, msg_id, user_id, int(time.time())))
        await self.conn.commit()

    async def linked_user(self, group_id: int, msg_id: int) -> int | None:
        async with self.conn.execute(
                "SELECT user_id FROM links WHERE group_id=? AND msg_id=?", (group_id, msg_id)) as cur:
            row = await cur.fetchone()
        return row[0] if row else None

    async def move_group(self, old_id: int, new_id: int) -> None:
        """Группа стала супергруппой: у неё новый ID, старые сообщения остаются с прежними номерами."""
        await self.conn.execute("UPDATE links SET group_id=? WHERE group_id=?", (new_id, old_id))
        await self.conn.commit()
