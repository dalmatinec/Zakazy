from aiogram import F, Router

from bot.handlers import admin, group, user

_root: Router | None = None


def build_router(owner_ids: frozenset[int]) -> Router:
    """Роутеры модульные, поэтому собираем их один раз на процесс."""
    global _root
    if _root is not None:
        return _root
    root = Router(name="root")
    # админка: только владельцы и только в личке; подключается первой, чтобы её шаги не уходили в группу
    admin.router.message.filter(F.chat.type == "private", F.from_user.id.in_(owner_ids))
    admin.router.callback_query.filter(F.from_user.id.in_(owner_ids))
    root.include_router(admin.router)
    root.include_router(group.router)
    root.include_router(user.router)
    _root = root
    return root
