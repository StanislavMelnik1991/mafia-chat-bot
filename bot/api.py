"""HTTP-клиент внутреннего API. Бот не читает БД: только эти эндпоинты."""

from __future__ import annotations

from typing import Any

import httpx

ADMIN_TOKEN_HEADER = "X-Admin-Token"
# Ресурс статистики игрока в контракте API: /api/players/<tg_id>/<ресурс>.
PLAYER_STATS_RESOURCE = "stats"


class ApiError(Exception):
    """Ошибка внутреннего API с HTTP-кодом и текстом ответа."""

    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"{status_code}: {detail}")


class ApiClient:
    """Тонкая обёртка над контрактом ``/api`` среза A."""

    def __init__(
        self,
        base_url: str,
        admin_token: str,
        *,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={ADMIN_TOKEN_HEADER: admin_token},
            timeout=timeout,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = await self._client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise ApiError(0, f"api недоступен: {type(exc).__name__}") from exc
        if response.status_code >= 400:
            detail = ""
            try:
                payload = response.json()
            except ValueError:
                payload = {}
            if isinstance(payload, dict):
                detail = str(payload.get("detail") or payload.get("error") or "")
            raise ApiError(response.status_code, detail or response.text[:200])
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            return None

    async def get_event(self, event_id: int) -> dict[str, Any]:
        data = await self._request("GET", f"/api/events/{event_id}")
        return data if isinstance(data, dict) else {}

    async def schedule(
        self,
        *,
        tg_id: int | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        status: str | None = "published",
        limit: int = 100,
    ) -> dict[str, Any]:
        """Расписание событий окна: ``GET /api/events`` с отметкой записи.

        ``limit=100`` — потолок API, чтобы «…и ещё N» в личке считалось от
        настоящего числа событий, а не обрезалось дефолтными 20.
        """
        params: dict[str, Any] = {"limit": limit}
        if tg_id is not None:
            params["tg_id"] = tg_id
        if date_from is not None:
            params["from"] = date_from
        if date_to is not None:
            params["to"] = date_to
        if status is not None:
            params["status"] = status
        data = await self._request("GET", "/api/events", params=params)
        return data if isinstance(data, dict) else {}

    async def get_participants(self, event_id: int) -> dict[str, Any]:
        data = await self._request("GET", f"/api/events/{event_id}/participants")
        return data if isinstance(data, dict) else {}

    async def player_stats(
        self,
        tg_id: int,
        *,
        date_from: str | None = None,
    ) -> dict[str, Any]:
        """Статистика игрока за период; ``tg_id`` — из сообщения игрока.

        Без ``date_from`` — всё время, конец окна API берёт по текущему моменту.
        """
        params: dict[str, Any] = {}
        if date_from is not None:
            params["from"] = date_from
        data = await self._request(
            "GET",
            f"/api/players/{tg_id}/{PLAYER_STATS_RESOURCE}",
            params=params,
        )
        return data if isinstance(data, dict) else {}

    async def register(
        self,
        event_id: int,
        *,
        player: dict[str, Any],
        kind: str = "registered",
        source: str | None = None,
        table_no: int | None = None,
        arrival_time: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """POST регистрации. Возвращает (регистрация, создана_ли_новая).

        Гостевые пути бот не вызывает: гостей и время прибытия вносит админ
        через API.
        """
        body: dict[str, Any] = {"player": player, "kind": kind}
        if source is not None:
            body["source"] = source
        if table_no is not None:
            body["table_no"] = table_no
        if arrival_time is not None:
            body["arrival_time"] = arrival_time
        response = await self._client.post(
            f"/api/events/{event_id}/registrations", json=body
        )
        if response.status_code >= 400:
            detail = ""
            try:
                payload = response.json()
            except ValueError:
                payload = {}
            if isinstance(payload, dict):
                detail = str(payload.get("detail") or "")
            raise ApiError(response.status_code, detail or response.text[:200])
        try:
            data = response.json()
        except ValueError:
            data = {}
        created = response.status_code == 201
        return (data if isinstance(data, dict) else {}), created

    async def update_registration(
        self,
        event_id: int,
        registration_id: int,
        *,
        arrival_time: str | None = None,
        table_no: int | None = None,
    ) -> dict[str, Any]:
        """PATCH регистрации: уточнить время прибытия или стол."""
        body: dict[str, Any] = {}
        if arrival_time is not None:
            body["arrival_time"] = arrival_time
        if table_no is not None:
            body["table_no"] = table_no
        data = await self._request(
            "PATCH", f"/api/events/{event_id}/registrations/{registration_id}", json=body
        )
        return data if isinstance(data, dict) else {}

    async def cancel_registration(self, event_id: int, registration_id: int) -> dict[str, Any]:
        data = await self._request(
            "DELETE", f"/api/events/{event_id}/registrations/{registration_id}"
        )
        return data if isinstance(data, dict) else {}

    async def pending(self, limit: int = 20) -> list[dict[str, Any]]:
        data = await self._request("GET", "/api/outbox/pending", params={"limit": limit})
        return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []

    async def outbox_done(
        self,
        outbox_id: int,
        message_id: int | None,
        photo_message_id: int | None = None,
    ) -> None:
        body: dict[str, Any] = {}
        if message_id is not None:
            body["message_id"] = message_id
        if photo_message_id is not None:
            body["photo_message_id"] = photo_message_id
        await self._request("POST", f"/api/outbox/{outbox_id}/done", json=body)

    async def outbox_fail(self, outbox_id: int, error: str) -> None:
        await self._request(
            "POST", f"/api/outbox/{outbox_id}/fail", json={"error": error[:1000] or "error"}
        )
