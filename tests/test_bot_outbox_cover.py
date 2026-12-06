"""Тесты outbox с обложкой: фото с подписью, раздельно, правка и снятие."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from bot.outbox import OutboxRow, PublicationCache, caption_fits, process_row
from tests.bot_helpers import (
    API_BASE,
    TG_BASE,
    api_client,
    event_json,
    fixed_username,
    form,
    json_body,
    make_bot,
    multipart,
)

DONE_URL = f"{API_BASE}/api/outbox/1/done"
FAIL_URL = f"{API_BASE}/api/outbox/1/fail"

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/"
    "q842iQAAAABJRU5ErkJggg=="
)
PHOTO = {"media_id": 3, "path": "2026/12/cover.png"}
PHOTO_PATH = PHOTO["path"]


@pytest.fixture
def media_root(tmp_path: Path) -> Path:
    """Своё хранилище на тест: файл обложки там, где его ждёт бот."""
    root = tmp_path / "media"
    target = root / PHOTO_PATH
    target.parent.mkdir(parents=True)
    target.write_bytes(PNG_1PX)
    return root


def row(
    kind: str = "players",
    text: str = "Список участников",
    *,
    event_id: int | None = 7,
    photo: dict[str, Any] | None = None,
    photo_message_id: int | None = None,
    **overrides: Any,
) -> OutboxRow:
    payload: dict[str, Any] = {"text": text, "kind": kind, "target_id": 1}
    if event_id is None:
        payload.update({"post_id": 12, "publication_id": 34, "thread_id": None})
    if photo is not None:
        payload["photo"] = photo
    if photo_message_id is not None:
        payload["photo_message_id"] = photo_message_id
    payload.update(overrides.pop("payload", {}))
    data = {
        "id": 1,
        "event_id": event_id,
        "target_id": 1,
        "chat_id": -1001,
        "kind": kind,
        "payload": payload,
        "attempts": 0,
    }
    data.update(overrides)
    return OutboxRow.from_api(data)


def channel_photo(message_id: int) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "ok": True,
            "result": {
                "message_id": message_id,
                "date": 1_700_000_000,
                "chat": {"id": -1001, "type": "channel", "title": "Клуб"},
                "photo": [
                    {
                        "file_id": "file",
                        "file_unique_id": "uniq",
                        "width": 1,
                        "height": 1,
                    }
                ],
            },
        },
    )


def channel_message(message_id: int) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "ok": True,
            "result": {
                "message_id": message_id,
                "date": 1_700_000_000,
                "chat": {"id": -1001, "type": "channel", "title": "Клуб"},
                "text": "ok",
            },
        },
    )


def bad_request(description: str) -> httpx.Response:
    return httpx.Response(
        400, json={"ok": False, "error_code": 400, "description": description}
    )


def event_with_publication(
    kind: str,
    message_id: int | None,
    *,
    photo_message_id: int | None = None,
    thread_id: int | None = None,
) -> dict[str, Any]:
    payload = event_json()
    payload["publications"] = [
        {
            "id": 1,
            "event_id": 7,
            "target_id": 1,
            "kind": kind,
            "message_id": message_id,
            "photo_message_id": photo_message_id,
            "thread_id": thread_id,
            "rendered_hash": "hash",
            "updated_at": "2026-12-06T10:00:00+00:00",
        }
    ]
    return payload


async def run(row_: OutboxRow, media_root: Path) -> None:
    api = api_client()
    bot = make_bot()
    try:
        await process_row(
            row_,
            bot=bot,
            api=api,
            cache=PublicationCache(api=api),
            username=fixed_username,
            media_root=media_root,
        )
    finally:
        await bot.session.close()
        await api.aclose()


def test_caption_limit_counts_utf16_units() -> None:
    # 1024 обычных символа влезают, 1025 — нет; эмодзи занимают две единицы.
    assert caption_fits("а" * 1024)
    assert not caption_fits("а" * 1025)
    assert not caption_fits("😀" * 600)  # len() == 600, а Telegram видит 1200


@respx.mock
async def test_short_text_sent_as_photo_caption(media_root: Path) -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_with_publication("players", None))
    )
    send = respx.post(f"{TG_BASE}/sendPhoto").mock(return_value=channel_photo(555))
    send_message = respx.post(f"{TG_BASE}/sendMessage")
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    await run(row(photo=PHOTO), media_root)

    fields = multipart(send.calls[-1])
    assert fields["chat_id"] == b"-1001"
    assert fields["caption"].decode() == "Список участников"
    assert fields["photo"].startswith(b"attach://")
    assert PNG_1PX in fields.values()
    assert "parse_mode" not in fields
    markup = json.loads(fields["reply_markup"])
    button = markup["inline_keyboard"][0][0]
    assert button["text"] == "Записаться"
    assert button["url"] == "https://t.me/test_bot?start=e_7"
    assert not send_message.called
    assert json_body(done.calls[-1]) == {"message_id": 555}


@respx.mock
async def test_announce_with_cover_sent_as_photo(media_root: Path) -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_with_publication("announce", None))
    )
    send = respx.post(f"{TG_BASE}/sendPhoto").mock(return_value=channel_photo(801))
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    await run(row("announce", "Анонс игры", photo=PHOTO), media_root)

    fields = multipart(send.calls[-1])
    assert fields["caption"].decode() == "Анонс игры"
    markup = json.loads(fields["reply_markup"])
    assert markup["inline_keyboard"][0][0]["text"] == "Записаться"
    assert json_body(done.calls[-1]) == {"message_id": 801}


@respx.mock
async def test_long_text_sent_as_photo_and_separate_post(media_root: Path) -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_with_publication("players", None))
    )
    send_photo = respx.post(f"{TG_BASE}/sendPhoto").mock(return_value=channel_photo(555))
    send_message = respx.post(f"{TG_BASE}/sendMessage").mock(
        return_value=channel_message(556)
    )
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    await run(row(text="длинный текст " * 100, photo=PHOTO), media_root)

    photo_fields = multipart(send_photo.calls[-1])
    assert "caption" not in photo_fields
    assert "reply_markup" not in photo_fields
    assert photo_fields["photo"].startswith(b"attach://")
    assert PNG_1PX in photo_fields.values()
    message_fields = form(send_message.calls[-1])
    assert message_fields["text"].startswith("длинный текст")
    assert "reply_markup" in message_fields
    assert json_body(done.calls[-1]) == {"message_id": 556, "photo_message_id": 555}


@respx.mock
async def test_emoji_text_does_not_fit_caption(media_root: Path) -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_with_publication("players", None))
    )
    send_photo = respx.post(f"{TG_BASE}/sendPhoto").mock(return_value=channel_photo(555))
    send_message = respx.post(f"{TG_BASE}/sendMessage").mock(
        return_value=channel_message(556)
    )
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    await run(row(text="😀" * 600, photo=PHOTO), media_root)

    assert "caption" not in multipart(send_photo.calls[-1])
    assert send_message.called
    assert json_body(done.calls[-1]) == {"message_id": 556, "photo_message_id": 555}


@respx.mock
async def test_text_growth_switches_caption_to_split(media_root: Path) -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_with_publication("players", 500))
    )
    send_photo = respx.post(f"{TG_BASE}/sendPhoto").mock(return_value=channel_photo(601))
    send_message = respx.post(f"{TG_BASE}/sendMessage").mock(
        return_value=channel_message(602)
    )
    delete = respx.post(f"{TG_BASE}/deleteMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": True})
    )
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    await run(row(text="выросший текст " * 100, photo=PHOTO), media_root)

    assert "caption" not in multipart(send_photo.calls[-1])
    assert form(send_message.calls[-1])["text"].startswith("выросший")
    assert form(delete.calls[-1])["message_id"] == "500"
    assert json_body(done.calls[-1]) == {"message_id": 602, "photo_message_id": 601}


@respx.mock
async def test_caption_mode_edit_uses_edit_caption(media_root: Path) -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_with_publication("players", 500))
    )
    edit = respx.post(f"{TG_BASE}/editMessageCaption").mock(
        return_value=channel_photo(500)
    )
    edit_text = respx.post(f"{TG_BASE}/editMessageText")
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    await run(row(text="Новый список", photo=PHOTO), media_root)

    fields = form(edit.calls[-1])
    assert fields["message_id"] == "500"
    assert fields["caption"] == "Новый список"
    assert "reply_markup" in fields
    assert not edit_text.called
    assert json_body(done.calls[-1]) == {"message_id": 500}


@respx.mock
async def test_split_mode_edit_touches_only_text(media_root: Path) -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(
            200, json=event_with_publication("players", 500, photo_message_id=501)
        )
    )
    edit_text = respx.post(f"{TG_BASE}/editMessageText").mock(
        return_value=channel_message(500)
    )
    edit_caption = respx.post(f"{TG_BASE}/editMessageCaption")
    send_photo = respx.post(f"{TG_BASE}/sendPhoto")
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    await run(row(text="Короткий список", photo=PHOTO), media_root)

    fields = form(edit_text.calls[-1])
    assert fields["message_id"] == "500"
    assert fields["text"] == "Короткий список"
    assert not edit_caption.called
    assert not send_photo.called
    assert json_body(done.calls[-1]) == {"message_id": 500}


@respx.mock
async def test_content_post_with_cover_sent_as_photo_caption(media_root: Path) -> None:
    send = respx.post(f"{TG_BASE}/sendPhoto").mock(return_value=channel_photo(700))
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    await run(row("content", "Текст поста", event_id=None, photo=PHOTO), media_root)

    fields = multipart(send.calls[-1])
    assert fields["caption"].decode() == "Текст поста"
    assert json_body(done.calls[-1]) == {"message_id": 700}


@respx.mock
async def test_content_split_edit_changes_text_only(media_root: Path) -> None:
    edit_text = respx.post(f"{TG_BASE}/editMessageText").mock(
        return_value=channel_message(500)
    )
    edit_caption = respx.post(f"{TG_BASE}/editMessageCaption")
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    await run(
        row(
            "content",
            "Новый текст",
            event_id=None,
            photo=PHOTO,
            payload={"message_id": 500, "photo_message_id": 501},
        ),
        media_root,
    )

    assert form(edit_text.calls[-1])["message_id"] == "500"
    assert not edit_caption.called
    assert json_body(done.calls[-1]) == {"message_id": 500}


@respx.mock
async def test_content_delete_removes_text_and_photo(media_root: Path) -> None:
    delete = respx.post(f"{TG_BASE}/deleteMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": True})
    )
    done = respx.post(DONE_URL).mock(return_value=httpx.Response(200, json={}))
    fail = respx.post(FAIL_URL)
    await run(
        row(
            "content_delete",
            "",
            event_id=None,
            payload={"message_id": 500, "photo_message_id": 501},
        ),
        media_root,
    )

    deleted = [form(call)["message_id"] for call in delete.calls]
    assert deleted == ["500", "501"]
    assert json_body(done.calls[-1]) == {}
    assert not fail.called


@respx.mock
async def test_missing_cover_file_fails_row(media_root: Path) -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_with_publication("players", None))
    )
    send_photo = respx.post(f"{TG_BASE}/sendPhoto")
    fail = respx.post(FAIL_URL).mock(return_value=httpx.Response(200, json={}))
    await run(
        row(photo={"media_id": 3, "path": "2026/12/missing.png"}), media_root
    )

    assert not send_photo.called
    assert json_body(fail.calls[-1])["error"] == "обложка не найдена: 2026/12/missing.png"
