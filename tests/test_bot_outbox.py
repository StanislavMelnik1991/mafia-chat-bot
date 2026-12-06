"""Тесты outbox-цикла на respx-моках Telegram и API."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
import respx

from bot.outbox import OutboxRow, PublicationCache, outbox_loop, process_row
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
FAIL_URL = f"{API_BASE}/api/outbox/1/fail"


def row(kind: str = "announce", text: str = "Анонс игры", **overrides: Any) -> OutboxRow:
    payload: dict[str, Any] = {"text": text, "kind": kind, "target_id": 1}
    payload.update(overrides.pop("payload", {}))
    data = {
        "id": 1,
        "event_id": 7,
        "target_id": 1,
        "chat_id": -1001,
        "kind": kind,
        "payload": payload,
        "attempts": 0,
    }
    data.update(overrides)
    return OutboxRow.from_api(data)


def event_with_publication(kind: str, message_id: int | None, thread_id: int | None = None) -> dict:
    from tests.bot_helpers import event_json

    payload = event_json()
    payload["publications"] = [
        {
            "id": 1,
            "event_id": 7,
            "target_id": 1,
            "kind": kind,
            "message_id": message_id,
            "thread_id": thread_id,
            "rendered_hash": "hash",
            "updated_at": "2026-12-06T10:00:00+00:00",
        }
    ]
    return payload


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


@respx.mock
async def test_announce_sent_with_deep_link_button() -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_with_publication("announce", None))
    )
    send = respx.post(f"{TG_BASE}/sendMessage").mock(return_value=channel_message(555))
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    api = api_client()
    bot = make_bot()
    try:
        await process_row(
            row("announce"),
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
    assert fields["text"] == "Анонс игры"
    markup = json.loads(fields["reply_markup"])
    button = markup["inline_keyboard"][0][0]
    assert button["text"] == "Записаться"
    assert button["url"] == "https://t.me/test_bot?start=e_7"
    assert json_body(done.calls[-1]) == {"message_id": 555}


@respx.mock
async def test_players_edited_when_message_known() -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_with_publication("players", 500))
    )
    edit = respx.post(f"{TG_BASE}/editMessageText").mock(return_value=channel_message(500))
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    api = api_client()
    bot = make_bot()
    try:
        await process_row(
            row("players", "Список участников"),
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
    assert fields["text"] == "Список участников"
    assert json_body(done.calls[-1]) == {"message_id": 500}


@respx.mock
async def test_players_sent_when_no_message_id() -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_with_publication("players", None))
    )
    send = respx.post(f"{TG_BASE}/sendMessage").mock(return_value=channel_message(501))
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    api = api_client()
    bot = make_bot()
    try:
        await process_row(
            row("players"),
            bot=bot,
            api=api,
            cache=PublicationCache(api=api),
            username=fixed_username,
        )
    finally:
        await bot.session.close()
        await api.aclose()

    assert form(send.calls[-1])["text"] == "Анонс игры"
    assert json_body(done.calls[-1]) == {"message_id": 501}


@respx.mock
async def test_players_fallback_resends_when_edit_impossible() -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_with_publication("players", 500))
    )
    respx.post(f"{TG_BASE}/editMessageText").mock(
        return_value=httpx.Response(
            400,
            json={
                "ok": False,
                "error_code": 400,
                "description": "Bad Request: message to edit not found",
            },
        )
    )
    send = respx.post(f"{TG_BASE}/sendMessage").mock(return_value=channel_message(777))
    delete = respx.post(f"{TG_BASE}/deleteMessage").mock(return_value=tg_ok(True))
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    api = api_client()
    bot = make_bot()
    try:
        await process_row(
            row("players"),
            bot=bot,
            api=api,
            cache=PublicationCache(api=api),
            username=fixed_username,
        )
    finally:
        await bot.session.close()
        await api.aclose()

    assert form(send.calls[-1])["text"] == "Анонс игры"
    assert form(delete.calls[-1])["message_id"] == "500"
    assert json_body(done.calls[-1]) == {"message_id": 777}


@respx.mock
async def test_players_not_modified_counts_as_success() -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_with_publication("players", 500))
    )
    respx.post(f"{TG_BASE}/editMessageText").mock(
        return_value=httpx.Response(
            400,
            json={
                "ok": False,
                "error_code": 400,
                "description": "Bad Request: message is not modified",
            },
        )
    )
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    api = api_client()
    bot = make_bot()
    try:
        await process_row(
            row("players"),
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
async def test_unknown_kind_fails_row() -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_with_publication("announce", None))
    )
    fail = respx.post(FAIL_URL).mock(return_value=httpx.Response(200, json={}))
    api = api_client()
    bot = make_bot()
    try:
        await process_row(
            row("digest", "текст"),
            bot=bot,
            api=api,
            cache=PublicationCache(api=api),
            username=fixed_username,
        )
    finally:
        await bot.session.close()
        await api.aclose()

    assert "неизвестный kind" in json_body(fail.calls[-1])["error"]


@respx.mock
async def test_empty_text_fails_without_telegram() -> None:
    fail = respx.post(FAIL_URL).mock(return_value=httpx.Response(200, json={}))
    api = api_client()
    bot = make_bot()
    try:
        await process_row(
            row("announce", ""),
            bot=bot,
            api=api,
            cache=PublicationCache(api=api),
            username=fixed_username,
        )
    finally:
        await bot.session.close()
        await api.aclose()

    assert "payload.text" in json_body(fail.calls[-1])["error"]


@respx.mock
async def test_loop_survives_telegram_outage() -> None:
    pending_row = {
        "id": 1,
        "event_id": 7,
        "target_id": 1,
        "chat_id": -1001,
        "kind": "announce",
        "payload": {"text": "Анонс", "kind": "announce", "target_id": 1},
        "attempts": 0,
    }
    respx.get(f"{API_BASE}/api/outbox/pending").mock(
        return_value=httpx.Response(200, json=[pending_row])
    )
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_with_publication("announce", None))
    )
    respx.post(f"{TG_BASE}/sendMessage").mock(
        return_value=httpx.Response(
            500, json={"ok": False, "error_code": 500, "description": "Internal Server Error"}
        )
    )
    fail = respx.post(FAIL_URL).mock(return_value=httpx.Response(200, json={}))
    api = api_client()
    bot = make_bot()
    task = asyncio.create_task(
        outbox_loop(api=api, bot=bot, username=fixed_username, interval=0.01, limit=20)
    )
    try:
        await asyncio.sleep(0.1)
        assert not task.done()  # падение Telegram не убило поллер
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await bot.session.close()
        await api.aclose()

    assert fail.called
