"""Тесты outbox для контент-постов: отправка, правка и удаление сообщения."""

from __future__ import annotations

from typing import Any

import httpx
import respx

from bot.outbox import OutboxRow, PublicationCache, process_row
from tests.bot_helpers import (
    API_BASE,
    TG_BASE,
    api_client,
    fixed_username,
    form,
    json_body,
    make_bot,
    tg_ok,
)

DONE_URL = f"{API_BASE}/api/outbox/1/done"


def content_row(
    kind: str = "content",
    text: str = "Текст поста",
    *,
    message_id: int | None = None,
    thread_id: int | None = None,
    **overrides: Any,
) -> OutboxRow:
    payload: dict[str, Any] = {
        "kind": kind,
        "text": text,
        "target_id": 1,
        "post_id": 12,
        "publication_id": 34,
        "thread_id": thread_id,
    }
    if message_id is not None:
        payload["message_id"] = message_id
    payload.update(overrides.pop("payload", {}))
    data = {
        "id": 1,
        "event_id": None,
        "target_id": 1,
        "chat_id": -1001,
        "kind": kind,
        "payload": payload,
        "attempts": 0,
    }
    data.update(overrides)
    return OutboxRow.from_api(data)


def channel_message(message_id: int) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "ok": True,
            "result": {
                "message_id": message_id,
                "date": 1_700_000_000,
                "chat": {"id": -1001, "type": "channel", "title": "Клуб"},
            },
        },
    )


def bad_request(description: str) -> httpx.Response:
    return httpx.Response(
        400,
        json={"ok": False, "error_code": 400, "description": description},
    )


@respx.mock
async def test_content_sent_when_message_unknown() -> None:
    send = respx.post(f"{TG_BASE}/sendMessage").mock(return_value=channel_message(555))
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    api = api_client()
    bot = make_bot()
    try:
        await process_row(
            content_row(),
            bot=bot,
            api=api,
            cache=PublicationCache(api=api),
            username=fixed_username,
        )
    finally:
        await bot.session.close()
        await api.aclose()

    fields = form(send.calls[-1])
    assert fields["chat_id"] == "-1001"
    assert fields["text"] == "Текст поста"
    assert "reply_markup" not in fields
    assert json_body(done.calls[-1]) == {"message_id": 555}


@respx.mock
async def test_content_edited_when_message_known() -> None:
    edit = respx.post(f"{TG_BASE}/editMessageText").mock(return_value=channel_message(500))
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    api = api_client()
    bot = make_bot()
    try:
        await process_row(
            content_row(message_id=500),
            bot=bot,
            api=api,
            cache=PublicationCache(api=api),
            username=fixed_username,
        )
    finally:
        await bot.session.close()
        await api.aclose()

    fields = form(edit.calls[-1])
    assert fields["message_id"] == "500"
    assert fields["text"] == "Текст поста"
    assert json_body(done.calls[-1]) == {"message_id": 500}


@respx.mock
async def test_content_sent_into_topic() -> None:
    send = respx.post(f"{TG_BASE}/sendMessage").mock(return_value=channel_message(556))
    respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    api = api_client()
    bot = make_bot()
    try:
        await process_row(
            content_row(thread_id=77),
            bot=bot,
            api=api,
            cache=PublicationCache(api=api),
            username=fixed_username,
        )
    finally:
        await bot.session.close()
        await api.aclose()

    assert form(send.calls[-1])["message_thread_id"] == "77"


@respx.mock
async def test_content_not_modified_counts_as_success() -> None:
    respx.post(f"{TG_BASE}/editMessageText").mock(
        return_value=bad_request("Bad Request: message is not modified")
    )
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    api = api_client()
    bot = make_bot()
    try:
        await process_row(
            content_row(message_id=500),
            bot=bot,
            api=api,
            cache=PublicationCache(api=api),
            username=fixed_username,
        )
    finally:
        await bot.session.close()
        await api.aclose()

    assert json_body(done.calls[-1]) == {"message_id": 500}


@respx.mock
async def test_content_deleted_in_channel_is_not_resurrected() -> None:
    respx.post(f"{TG_BASE}/editMessageText").mock(
        return_value=bad_request("Bad Request: message to edit not found")
    )
    send = respx.post(f"{TG_BASE}/sendMessage")
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    api = api_client()
    bot = make_bot()
    try:
        await process_row(
            content_row(message_id=500),
            bot=bot,
            api=api,
            cache=PublicationCache(api=api),
            username=fixed_username,
        )
    finally:
        await bot.session.close()
        await api.aclose()

    assert not send.called  # пост не воскрешаем повторной отправкой
    assert json_body(done.calls[-1]) == {"message_id": 500}


@respx.mock
async def test_content_delete_removes_message() -> None:
    delete = respx.post(f"{TG_BASE}/deleteMessage").mock(return_value=tg_ok(True))
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    api = api_client()
    bot = make_bot()
    try:
        await process_row(
            content_row(kind="content_delete", text="", message_id=500),
            bot=bot,
            api=api,
            cache=PublicationCache(api=api),
            username=fixed_username,
        )
    finally:
        await bot.session.close()
        await api.aclose()

    fields = form(delete.calls[-1])
    assert fields["chat_id"] == "-1001"
    assert fields["message_id"] == "500"
    assert json_body(done.calls[-1]) == {}


@respx.mock
async def test_content_delete_is_idempotent() -> None:
    respx.post(f"{TG_BASE}/deleteMessage").mock(
        return_value=bad_request("Bad Request: message to delete not found")
    )
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    fail = respx.post(f"{API_BASE}/api/outbox/1/fail")
    api = api_client()
    bot = make_bot()
    try:
        await process_row(
            content_row(kind="content_delete", text="", message_id=500),
            bot=bot,
            api=api,
            cache=PublicationCache(api=api),
            username=fixed_username,
        )
    finally:
        await bot.session.close()
        await api.aclose()

    assert json_body(done.calls[-1]) == {}  # уже удалено — считаем успехом
    assert not fail.called


@respx.mock
async def test_content_delete_without_message_id_closes_row() -> None:
    delete = respx.post(f"{TG_BASE}/deleteMessage")
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    api = api_client()
    bot = make_bot()
    try:
        await process_row(
            content_row(kind="content_delete", text=""),
            bot=bot,
            api=api,
            cache=PublicationCache(api=api),
            username=fixed_username,
        )
    finally:
        await bot.session.close()
        await api.aclose()

    assert not delete.called
    assert json_body(done.calls[-1]) == {}
