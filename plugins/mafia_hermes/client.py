"""HTTP-клиент API мафии для плагина Hermes.

Автор запроса не приходит из аргументов инструмента: он берётся из сессии
Hermes (`gateway.session_context.get_session_env`) и уходит в API заголовком
``X-Actor-Tg-Id``. Токен плагина читается только из окружения контейнера
(``MAFIA_API_TOKEN``) и никогда не попадает в тексты ошибок.
"""

from __future__ import annotations

import os
from typing import Any

import httpx

DEFAULT_BASE_URL = "http://api:8080"
TOKEN_ENV = "MAFIA_API_TOKEN"
BASE_URL_ENV = "MAFIA_API_URL"
TARGET_ENV = "MAFIA_DEFAULT_TARGET_ID"
REQUEST_TIMEOUT = 20.0
_REDACTED = "***"
_MAX_DETAIL = 400

# Транспорт httpx. Тесты подменяют его на httpx.MockTransport: так проверяется
# ровно тот запрос, который плагин отправил бы в сеть.
_TRANSPORT: httpx.BaseTransport | None = None


class MafiaApiError(RuntimeError):
    """Ошибка вызова API, пригодная для показа агенту: без токена и заголовков."""


def base_url() -> str:
    """Базовый URL API: ``MAFIA_API_URL`` или ``http://api:8080``."""
    return (os.getenv(BASE_URL_ENV) or DEFAULT_BASE_URL).strip().rstrip("/")


def api_token() -> str:
    """Токен плагина из окружения контейнера (пустая строка, если не задан)."""
    return (os.getenv(TOKEN_ENV) or "").strip()


def default_target_id() -> int | None:
    """Цель публикации по умолчанию из ``MAFIA_DEFAULT_TARGET_ID``."""
    raw = (os.getenv(TARGET_ENV) or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value > 0 else None


def session_identity() -> tuple[str, str]:
    """tg_id и имя автора из сессии Hermes: ``(user_id, user_name)``.

    Читает именно ``HERMES_SESSION_USER_ID``/``HERMES_SESSION_USER_NAME``;
    ``HERMES_SESSION_ACTOR_*`` — запасной вариант для чатов, где маршрут сессии
    не совпадает с отправителем. В CLI без сессии обе пары пусты.
    """
    from gateway.session_context import get_session_env

    def read(primary: str, fallback: str) -> str:
        return str(get_session_env(primary) or get_session_env(fallback) or "").strip()

    return (
        read("HERMES_SESSION_USER_ID", "HERMES_SESSION_ACTOR_ID"),
        read("HERMES_SESSION_USER_NAME", "HERMES_SESSION_ACTOR_NAME"),
    )


def _scrub(text: str) -> str:
    """Убрать из текста значение токена плагина, если оно туда случайно попало."""
    token = api_token()
    return text.replace(token, _REDACTED) if token else text


def _detail(response: httpx.Response) -> str:
    """Человекочитаемая деталь ошибки API из тела ответа."""
    try:
        payload = response.json()
    except ValueError:
        return response.text.strip()[:_MAX_DETAIL]
    if isinstance(payload, dict):
        detail = payload.get("detail")
        if isinstance(detail, list):
            parts = []
            for item in detail:
                if isinstance(item, dict):
                    parts.append(str(item.get("msg") or item))
                else:
                    parts.append(str(item))
            return "; ".join(parts)[:_MAX_DETAIL]
        if detail:
            return str(detail)[:_MAX_DETAIL]
        return str(payload)[:_MAX_DETAIL]
    return str(payload)[:_MAX_DETAIL]


def request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    body: dict[str, Any] | list[Any] | None = None,
    files: dict[str, tuple[str, bytes, str]] | None = None,
    require_actor: bool = True,
) -> Any:
    """Вызов API мафии от имени автора из сессии.

    ``files`` — multipart-загрузка (``{поле: (имя файла, байты, content-type)}``):
    так уходят ``POST /api/media`` и ``POST /api/events/{id}/cover``. Вместе с
    ``body`` файлы не передаются.

    ``require_actor=True`` (пишущие инструменты) без tg_id в сессии не делает
    запрос вовсе: иначе API пришлось бы угадывать автора.
    """
    token = api_token()
    if not token:
        raise MafiaApiError(
            f"не задан {TOKEN_ENV} в окружении контейнера — "
            "инструменты мафии без токена не работают"
        )
    tg_id, _user_name = session_identity()
    if require_actor and not tg_id:
        raise MafiaApiError(
            "в сессии Hermes нет tg_id (HERMES_SESSION_USER_ID пуст) — автора взять неоткуда"
        )
    headers = {"Accept": "application/json", "X-Api-Token": token}
    if tg_id:
        headers["X-Actor-Tg-Id"] = tg_id
    clean_params = {key: value for key, value in (params or {}).items() if value is not None}
    try:
        with httpx.Client(
            base_url=base_url(),
            timeout=REQUEST_TIMEOUT,
            transport=_TRANSPORT,
            trust_env=False,
        ) as client:
            if files is not None:
                # Content-Type с boundary выставляет httpx: вручную его не задаём.
                response = client.request(
                    method, path, params=clean_params or None, files=files, headers=headers
                )
            else:
                response = client.request(
                    method, path, params=clean_params or None, json=body, headers=headers
                )
    except httpx.HTTPError as exc:
        raise MafiaApiError(
            f"сервис мафии недоступен по адресу {base_url()} ({type(exc).__name__})"
        ) from None
    if response.status_code >= 400:
        message = f"Ошибка API {response.status_code} ({method} {path})"
        detail = _detail(response)
        if detail:
            message = f"{message}: {detail}"
        raise MafiaApiError(message)
    if response.status_code == 204 or not response.content:
        return None
    try:
        return response.json()
    except ValueError:
        raise MafiaApiError(
            f"API вернул не JSON ({method} {path}, {response.status_code})"
        ) from None
