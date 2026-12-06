"""Рассылка в личку всем, кто писал боту. Одна рассылка за раз, идёт в фоне, её можно остановить."""

from __future__ import annotations

import asyncio
import logging
import time

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

from bot import posts
from bot.db import Database

log = logging.getLogger(__name__)


class Broadcast:
    def __init__(self, rate: float = 20) -> None:
        self.delay = 1 / max(rate, 1)
        self.task: asyncio.Task | None = None
        self.stop = False
        self.total = self.sent = self.blocked = self.failed = 0

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def progress(self) -> str:
        done = self.sent + self.blocked + self.failed
        return (f"Отправлено: <b>{self.sent}</b> из {self.total}\n"
                f"Заблокировали бота: {self.blocked}\nОшибок: {self.failed}\n"
                f"Осталось: {self.total - done}")

    def start(self, bot: Bot, db: Database, job: dict, report_chat: int) -> bool:
        """job: {"mode": "forward", "chat_id", "message_id"} или {"mode": "post", "post": {...}}"""
        if self.running:
            return False
        self.stop = False
        self.task = asyncio.create_task(self._run(bot, db, job, report_chat))
        return True

    async def _send_one(self, bot: Bot, user_id: int, job: dict) -> None:
        if job["mode"] == "forward":
            await bot.forward_message(user_id, job["chat_id"], job["message_id"])
        else:
            await posts.send(bot, user_id, job["post"])

    async def _run(self, bot: Bot, db: Database, job: dict, report_chat: int) -> None:
        users = await db.audience()
        self.total, self.sent, self.blocked, self.failed = len(users), 0, 0, 0
        status = await bot.send_message(report_chat, "📣 Рассылка началась\n\n" + self.progress(), parse_mode="HTML")
        last_edit = time.monotonic()
        for user_id in users:
            if self.stop:
                break
            for _ in range(3):
                try:
                    await self._send_one(bot, user_id, job)
                    self.sent += 1
                except TelegramRetryAfter as exc:
                    await asyncio.sleep(exc.retry_after + 1)
                    continue
                except TelegramForbiddenError:
                    self.blocked += 1
                    await db.set_blocked(user_id)
                except TelegramBadRequest as exc:
                    self.failed += 1
                    if "chat not found" in str(exc).lower():
                        await db.set_blocked(user_id)
                    else:
                        log.warning("рассылка: %s: %s", user_id, exc)
                except Exception:
                    self.failed += 1
                    log.exception("рассылка: %s", user_id)
                break
            else:
                self.failed += 1   # три раза подряд упёрлись в антифлуд
            await asyncio.sleep(self.delay)
            if time.monotonic() - last_edit > 5:
                last_edit = time.monotonic()
                try:
                    await status.edit_text("📣 Рассылка идёт\n\n" + self.progress(), parse_mode="HTML")
                except TelegramBadRequest:
                    pass
        head = "⏹ Рассылка остановлена" if self.stop else "✅ Рассылка завершена"
        try:
            await bot.send_message(report_chat, head + "\n\n" + self.progress(), parse_mode="HTML")
        except Exception:
            log.exception("не отправил отчёт о рассылке")
