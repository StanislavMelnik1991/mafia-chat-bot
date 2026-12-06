"""HTTP-сессия aiogram поверх httpx.

Зачем своя сессия: у бота уже есть httpx для внутреннего API, а тесты
перехватывают оба направления одним инструментом (respx). Реализуем
минимальный контракт ``BaseSession`` для методов без загрузки файлов.
"""

from __future__ import annotations

import mimetypes
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any, cast

import httpx
from aiogram.client.session.base import BaseSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import TelegramMethod
from aiogram.methods.base import TelegramType
from aiogram.types import BufferedInputFile, FSInputFile, InputFile

DEFAULT_TELEGRAM_API = "https://api.telegram.org"


def read_input_file(value: InputFile) -> tuple[str, bytes, str]:
    """Файл для multipart-запроса: имя, байты и content-type.

    aiogram отдаёт файлы асинхронным генератором (для aiohttp), а httpx ждёт
    готовые байты. Обложки маленькие (лимит MEDIA_MAX_BYTES), поэтому читаем их
    целиком в память.
    """
    if isinstance(value, FSInputFile):
        data = Path(value.path).read_bytes()
    elif isinstance(value, BufferedInputFile):
        data = value.data
    else:  # pragma: no cover — других InputFile бот не использует
        raise NotImplementedError(f"неизвестный тип файла: {type(value).__name__}")
    filename = value.filename or "file"
    content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return filename, data, content_type



class HttpxSession(BaseSession):
    """Сессия Telegram Bot API на httpx: urlencoded form, JSON-ответы."""

    def __init__(
        self,
        base_url: str = DEFAULT_TELEGRAM_API,
        timeout: float = 30.0,
    ) -> None:
        super().__init__(api=TelegramAPIServer.from_base(base_url), timeout=timeout)
        self._client = httpx.AsyncClient(timeout=timeout)

    async def close(self) -> None:
        await self._client.aclose()

    async def make_request(
        self,
        bot: Any,
        method: TelegramMethod[TelegramType],
        timeout: int | None = None,  # noqa: ASYNC109 - сигнатура aiogram BaseSession
    ) -> TelegramType:
        url = self.api.api_url(token=bot.token, method=method.__api_method__)
        files: dict[str, Any] = {}
        data: dict[str, str] = {}
        for key, value in method.model_dump(warnings=False).items():
            prepared = self.prepare_value(value, bot=bot, files=files)
            if not prepared:
                continue
            data[key] = prepared
        uploads = {
            key: read_input_file(input_file) for key, input_file in files.items()
        }

        request_timeout = self.timeout if timeout is None else timeout
        try:
            response = await self._client.post(
                url, data=data, files=uploads or None, timeout=request_timeout
            )
        except httpx.TimeoutException as exc:
            raise TelegramNetworkError(
                method=method, message="Request timeout error"
            ) from exc
        except httpx.HTTPError as exc:
            raise TelegramNetworkError(
                method=method,
                message=self._redact(f"{type(exc).__name__}: {exc}", bot.token),
            ) from exc

        checked = self.check_response(
            bot=bot,
            method=method,
            status_code=response.status_code,
            content=response.text,
        )
        return cast(TelegramType, checked.result)

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,  # noqa: ASYNC109 - сигнатура aiogram BaseSession
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes]:
        """Скачивание файлов; боту пока не нужно, но контракт сессии требует."""
        async with self._client.stream(
            "GET", url, headers=headers, timeout=timeout
        ) as response:
            if raise_for_status:
                response.raise_for_status()
            async for chunk in response.aiter_bytes(chunk_size):
                yield chunk

    @staticmethod
    def _redact(text: str, token: str) -> str:
        return text.replace(token, "<token>") if token else text
