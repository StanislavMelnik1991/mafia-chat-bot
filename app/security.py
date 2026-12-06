"""Доступ к внутреннему API по заголовку X-Admin-Token.

Сравнение с ADMIN_API_TOKEN из env, постоянное время, без эха самого токена.
Пустой ADMIN_API_TOKEN означает «API не сконфигурирован» — наружу 503, а не доступ.
"""

import secrets
from typing import Annotated

from fastapi import Header, HTTPException, status

from app.config import settings


async def require_admin(
    x_admin_token: Annotated[str | None, Header(alias="X-Admin-Token")] = None,
) -> None:
    """FastAPI-зависимость для всех /api-роутов."""
    expected = settings.admin_api_token
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ADMIN_API_TOKEN не задан в окружении",
        )
    if not x_admin_token or not secrets.compare_digest(x_admin_token, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="неверный X-Admin-Token",
        )
