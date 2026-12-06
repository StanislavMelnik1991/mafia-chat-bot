"""Обложки: медиа-хранилище, обложка события/поста и ``photo`` в outbox."""

from __future__ import annotations

import base64
import hashlib
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.config import settings
from tests.conftest import create_event, create_target, unique_tg_id, unique_title

# Настоящие однопиксельные картинки: формат определяется по магическим байтам,
# поэтому файлы должны начинаться как JPEG/PNG/WebP, а не просто иметь имя .jpg.
PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/"
    "q842iQAAAABJRU5ErkJggg=="
)
JPEG_1PX = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0a"
    "HBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAA"
    "AAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=="
)
WEBP_1PX = base64.b64decode("UklGRhoAAABXRUJQVlA4TA0AAAAvAAAAEAcQERGIiP4HAA==")

PATH_RE = re.compile(r"^\d{4}/\d{2}/[0-9a-f]{64}\.(jpg|png|webp)$")


@pytest.fixture
def media_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Своё хранилище на тест: файлы не попадают в общий том /data/media."""
    root = tmp_path / "media"
    monkeypatch.setattr(settings, "media_root", str(root))
    return root


async def upload(
    client: httpx.AsyncClient,
    data: bytes,
    *,
    filename: str = "cover.bin",
    content_type: str = "application/octet-stream",
) -> httpx.Response:
    return await client.post(
        "/api/media", files={"file": (filename, data, content_type)}
    )


async def upload_ok(client: httpx.AsyncClient, data: bytes = PNG_1PX) -> dict[str, Any]:
    response = await upload(client, data)
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def event_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "title": unique_title(),
        "kind": "game_day",
        "format": "sport",
        "starts_at": (datetime.now(UTC) + timedelta(days=3)).isoformat(),
    }
    payload.update(overrides)
    return payload


async def audit_actions(
    session: AsyncSession, object_type: str, object_id: int
) -> list[str]:
    stmt = (
        select(models.AuditLog.action)
        .where(
            models.AuditLog.object_type == object_type,
            models.AuditLog.object_id == str(object_id),
        )
        .order_by(models.AuditLog.id)
    )
    return list((await session.execute(stmt)).scalars())


# --------------------------------------------------------------------------- #
# POST /api/media: формат по магическим байтам, лимит размера, дедуп
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("data", "content_type", "extension"),
    [
        (JPEG_1PX, "image/jpeg", "jpg"),
        (PNG_1PX, "image/png", "png"),
        (WEBP_1PX, "image/webp", "webp"),
    ],
)
async def test_upload_sniffs_format_by_magic_bytes(
    session: AsyncSession,
    client: httpx.AsyncClient,
    media_root: Path,
    data: bytes,
    content_type: str,
    extension: str,
) -> None:
    """Имя файла и Content-Type запроса не важны: смотрим первые байты."""
    response = await upload(
        client, data, filename="cover.pdf", content_type="application/pdf"
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["content_type"] == content_type
    assert body["size_bytes"] == len(data)
    assert body["sha256"] == hashlib.sha256(data).hexdigest()
    assert body["url"] == f"/api/media/{body['id']}"

    media = await session.get(models.Media, body["id"])
    assert media is not None
    assert PATH_RE.fullmatch(media.path), media.path
    assert media.path.endswith(f".{extension}")
    stored = media_root / media.path
    assert stored.read_bytes() == data


async def test_pdf_is_rejected_even_with_image_name(
    client: httpx.AsyncClient, media_root: Path
) -> None:
    response = await upload(
        client, b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n", filename="cover.png", content_type="image/png"
    )
    assert response.status_code == 415, response.text
    assert "JPEG" in response.json()["detail"]
    assert not media_root.exists() or not any(  # noqa: ASYNC240 — проверка теста
        path.is_file() for path in media_root.rglob("*")  # noqa: ASYNC240
    )


async def test_too_big_file_is_rejected(
    client: httpx.AsyncClient, media_root: Path
) -> None:
    data = b"\x89PNG\r\n\x1a\n" + b"\x00" * (11 * 1024 * 1024)
    response = await upload(client, data)
    assert response.status_code == 413, response.text
    assert "10485760" in response.json()["detail"]


async def test_empty_file_is_rejected(client: httpx.AsyncClient) -> None:
    response = await upload(client, b"")
    assert response.status_code == 413, response.text


async def test_dedup_by_sha256_keeps_single_row_and_file(
    session: AsyncSession, client: httpx.AsyncClient, media_root: Path
) -> None:
    first = await upload_ok(client)
    second = await upload_ok(client)
    assert second["id"] == first["id"]
    assert second["sha256"] == first["sha256"]

    sha = hashlib.sha256(PNG_1PX).hexdigest()
    rows = list(
        (
            await session.execute(select(models.Media).where(models.Media.sha256 == sha))
        ).scalars()
    )
    assert len(rows) == 1
    files = [path for path in media_root.rglob("*") if path.is_file()]  # noqa: ASYNC240
    assert len(files) == 1


async def test_media_size_and_type_constraints_in_db(session: AsyncSession) -> None:
    """CHECK'и миграции 0009: тип только из трёх, размер в (0, 10 МиБ]."""
    session.add(
        models.Media(
            sha256="a" * 64, path="2026/12/a.gif", content_type="image/gif", size_bytes=1
        )
    )
    with pytest.raises(IntegrityError) as exc:
        await session.commit()
    assert "ck_media_content_type" in str(exc.value)
    await session.rollback()

    session.add(
        models.Media(
            sha256="b" * 64, path="2026/12/b.png", content_type="image/png", size_bytes=0
        )
    )
    with pytest.raises(IntegrityError) as exc:
        await session.commit()
    assert "ck_media_size_bytes" in str(exc.value)
    await session.rollback()


# --------------------------------------------------------------------------- #
# GET /api/media/{id}
# --------------------------------------------------------------------------- #


async def test_get_media_returns_same_bytes_with_immutable_cache(
    client: httpx.AsyncClient, media_root: Path
) -> None:
    body = await upload_ok(client, WEBP_1PX)
    response = await client.get(body["url"])
    assert response.status_code == 200
    assert response.content == WEBP_1PX
    assert response.headers["content-type"] == "image/webp"
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"


async def test_get_media_404_for_unknown_row(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/media/999999999")
    assert response.status_code == 404


async def test_get_media_404_when_file_is_gone(
    session: AsyncSession, client: httpx.AsyncClient, media_root: Path
) -> None:
    body = await upload_ok(client)
    media = await session.get(models.Media, body["id"])
    assert media is not None
    (media_root / media.path).unlink()
    response = await client.get(body["url"])
    assert response.status_code == 404


# --------------------------------------------------------------------------- #
# Обложка события: create, upload/delete, 409 у опубликованного
# --------------------------------------------------------------------------- #


async def test_create_event_with_cover_returns_cover(
    session: AsyncSession, client: httpx.AsyncClient, media_root: Path
) -> None:
    media = await upload_ok(client, JPEG_1PX)
    event = await create_event(client, cover_media_id=media["id"])
    assert event["cover"]["url"] == media["url"]
    assert event["cover"]["sha256"] == media["sha256"]
    assert event["cover"]["content_type"] == "image/jpeg"

    detail = await client.get(f"/api/events/{event['id']}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["cover"]["url"] == media["url"]

    row = await session.get(models.Event, event["id"])
    assert row is not None
    assert row.cover_media_id == media["id"]


async def test_create_event_with_unknown_cover_is_422(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/events", json=await event_payload(cover_media_id=999_999_999)
    )
    assert response.status_code == 422, response.text
    assert "не найдена" in response.json()["detail"]


async def test_upload_and_delete_cover_of_draft_event(
    session: AsyncSession, client: httpx.AsyncClient, media_root: Path
) -> None:
    event = await create_event(client)
    uploaded = await client.post(
        f"/api/events/{event['id']}/cover",
        files={"file": ("cover.png", PNG_1PX, "image/png")},
    )
    assert uploaded.status_code == 200, uploaded.text
    body = uploaded.json()
    assert body["cover"]["content_type"] == "image/png"
    assert body["cover"]["url"].startswith("/api/media/")
    assert await audit_actions(session, "event", event["id"]) == ["create", "upload_cover"]

    media = await session.get(models.Media, body["cover"]["id"])
    assert media is not None
    assert (media_root / media.path).read_bytes() == PNG_1PX

    deleted = await client.delete(f"/api/events/{event['id']}/cover")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["cover"] is None
    assert await audit_actions(session, "event", event["id"]) == [
        "create",
        "upload_cover",
        "delete_cover",
    ]
    row = await session.get(models.Event, event["id"])
    assert row is not None
    assert row.cover_media_id is None


async def test_cover_of_published_event_is_locked(
    client: httpx.AsyncClient, media_root: Path
) -> None:
    event = await create_event(client)
    target = await create_target(client)
    published = await client.post(
        f"/api/events/{event['id']}/publish", json={"target_id": target["id"]}
    )
    assert published.status_code == 202, published.text

    upload = await client.post(
        f"/api/events/{event['id']}/cover",
        files={"file": ("cover.png", PNG_1PX, "image/png")},
    )
    assert upload.status_code == 409, upload.text
    assert "обложку опубликованного события не меняем" in upload.json()["detail"]

    delete = await client.delete(f"/api/events/{event['id']}/cover")
    assert delete.status_code == 409, delete.text
    assert "обложку опубликованного события не меняем" in delete.json()["detail"]


# --------------------------------------------------------------------------- #
# publish / touch_players_post: photo в payload и путь на диске
# --------------------------------------------------------------------------- #


async def test_publish_puts_photo_path_into_outbox(
    session: AsyncSession, client: httpx.AsyncClient, media_root: Path
) -> None:
    media = await upload_ok(client)
    event = await create_event(client, cover_media_id=media["id"])
    target = await create_target(client)
    response = await client.post(
        f"/api/events/{event['id']}/publish", json={"target_id": target["id"]}
    )
    assert response.status_code == 202, response.text
    row = response.json()["outbox"][0]
    photo = row["payload"]["photo"]
    assert photo["media_id"] == media["id"]
    assert PATH_RE.fullmatch(photo["path"])
    assert row["payload"]["text"]  # ключ text не менялся
    # Путь из payload реально существует на диске api-контейнера.
    assert Path(settings.media_root, photo["path"]).is_file()  # noqa: ASYNC240

    # Правка поста «участники» тоже несёт обложку.
    reg = await client.post(
        f"/api/events/{event['id']}/registrations",
        json={"player": {"tg_id": unique_tg_id()}, "source": "admin"},
    )
    assert reg.status_code == 201, reg.text
    refreshed = await session.scalar(
        select(models.Outbox).where(
            models.Outbox.event_id == event["id"],
            models.Outbox.kind == "players",
        )
    )
    assert refreshed is not None
    assert refreshed.payload["photo"]["path"] == photo["path"]


async def test_outbox_done_writes_photo_message_id(
    session: AsyncSession, client: httpx.AsyncClient, media_root: Path
) -> None:
    media = await upload_ok(client)
    event = await create_event(client, cover_media_id=media["id"])
    target = await create_target(client)
    published = await client.post(
        f"/api/events/{event['id']}/publish", json={"target_id": target["id"]}
    )
    assert published.status_code == 202, published.text
    body = published.json()
    outbox_id = body["outbox"][0]["id"]
    publication_id = body["publications"][0]["id"]

    done = await client.post(
        f"/api/outbox/{outbox_id}/done",
        json={"message_id": 501, "photo_message_id": 502},
    )
    assert done.status_code == 200, done.text
    assert done.json()["payload"]["message_id"] == 501
    assert done.json()["payload"]["photo_message_id"] == 502

    publication = await session.get(models.Publication, publication_id)
    assert publication is not None
    assert publication.message_id == 501
    assert publication.photo_message_id == 502


# --------------------------------------------------------------------------- #
# Контент-пост с обложкой
# --------------------------------------------------------------------------- #


async def create_post(
    client: httpx.AsyncClient, target_id: int, **overrides: Any
) -> httpx.Response:
    payload: dict[str, Any] = {
        "target_id": target_id,
        "text": "Пост с обложкой",
        "author_tg_id": unique_tg_id(),
    }
    payload.update(overrides)
    return await client.post("/api/posts", json=payload)


async def test_content_post_with_cover_payload_and_delete(
    session: AsyncSession, client: httpx.AsyncClient, media_root: Path
) -> None:
    media = await upload_ok(client, WEBP_1PX)
    target = await create_target(client, type="channel", username="pytest_cover")
    response = await create_post(client, target["id"], cover_media_id=media["id"])
    assert response.status_code == 201, response.text
    post = response.json()
    assert post["cover"]["url"] == media["url"]

    media_row = await session.get(models.Media, media["id"])
    assert media_row is not None
    row = await session.scalar(
        select(models.Outbox).where(
            models.Outbox.kind == "content",
            models.Outbox.payload["post_id"].astext == str(post["id"]),
        )
    )
    assert row is not None
    assert row.payload["photo"] == {
        "media_id": media["id"],
        "path": media_row.path,
    }
    assert Path(settings.media_root, row.payload["photo"]["path"]).is_file()  # noqa: ASYNC240

    done = await client.post(
        f"/api/outbox/{row.id}/done",
        json={"message_id": 601, "photo_message_id": 602},
    )
    assert done.status_code == 200, done.text
    publication = await session.get(models.Publication, post["publication_id"])
    assert publication is not None
    assert publication.message_id == 601
    assert publication.photo_message_id == 602

    deleted = await client.delete(f"/api/posts/{post['id']}")
    assert deleted.status_code == 200, deleted.text
    delete_row = await session.scalar(
        select(models.Outbox).where(
            models.Outbox.kind == "content_delete",
            models.Outbox.payload["post_id"].astext == str(post["id"]),
        )
    )
    assert delete_row is not None
    # Бот удаляет и текстовое, и фото-сообщение: номер фото едет в payload.
    assert delete_row.payload["photo_message_id"] == 602


async def test_put_post_cannot_change_cover(
    client: httpx.AsyncClient, media_root: Path
) -> None:
    target = await create_target(client)
    created = await create_post(client, target["id"])
    assert created.status_code == 201, created.text
    post_id = created.json()["id"]
    media = await upload_ok(client)

    response = await client.put(
        f"/api/posts/{post_id}",
        json={"text": "Новый текст", "cover_media_id": media["id"]},
    )
    assert response.status_code == 422, response.text
    assert "обложку поста правкой не меняем" in response.text

    # Явный null — тоже попытка изменить обложку, а не «поле не передали».
    nulled = await client.put(
        f"/api/posts/{post_id}", json={"text": "Новый текст", "cover_media_id": None}
    )
    assert nulled.status_code == 422, nulled.text


async def test_content_post_with_unknown_cover_is_422(
    client: httpx.AsyncClient, media_root: Path
) -> None:
    target = await create_target(client)
    response = await create_post(client, target["id"], cover_media_id=999_999_999)
    assert response.status_code == 422, response.text
    assert "не найдена" in response.json()["detail"]
