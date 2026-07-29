"""Версионированный API платформы (ТЗ §25).

Версия зашита в префикс `/api/v1`, а не в заголовок: клиент здесь — свой же
веб-интерфейс, и путь виден в логах и в сетевой панели браузера без
дополнительных усилий. Мажорная версия меняется только вместе со сменой
стабильных `code` ошибок (§25.3).

Существующие маршруты `/api/projects` и `/api/builds` остаются как есть:
ломать работающий интерфейс ради единообразия префиксов нельзя, и они
переедут вместе с переходом на Application (этап Э4).
"""

from fastapi import APIRouter

from apps.api.v1 import (
    account_routes,
    platform_routes,
    registry_routes,
    verification_routes,
)

router = APIRouter(prefix="/api/v1")
router.include_router(registry_routes.router, prefix="")
router.include_router(account_routes.router, prefix="")
router.include_router(verification_routes.router, prefix="")
router.include_router(platform_routes.router, prefix="")


@router.get("/ping", tags=["service"])
async def ping() -> dict[str, str]:
    """Проверка, что каркас поднят и отвечает конвертом. Используется тестами
    и мониторингом."""
    return {"status": "ok"}
