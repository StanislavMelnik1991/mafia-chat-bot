"""Тесты контент-постов: публикация, правка, снятие и аудит."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, services
from app.services import mark_sent as service_mark_sent
from app.tokens import ensure_staff
from tests.conftest import ADMIN_TOKEN, create_target, make_client, unique_tg_id


def actor_client(tg_id: int) -> httpx.AsyncClient:
    """Клиент сервисного токена с авторством: X-Actor-Tg-Id — только для аудита."""
    return make_client(**{"X-Admin-Token": ADMIN_TOKEN, "X-Actor-Tg-Id": str(tg_id)})


async def post_json(
    client: httpx.AsyncClient, target_id: int, text: str, author_tg_id: int, **extra: Any
) -> httpx.Response:
    body = {"target_id": target_id, "text": text, "author_tg_id": author_tg_id}
    body.update(extra)
    return await client.post("/api/posts", json=body)


async def outbox_rows(
    session: AsyncSession, post_id: int, kind: str = "content"
) -> list[models.Outbox]:
    stmt = (
        select(models.Outbox)
        .where(
            models.Outbox.kind == kind,
            models.Outbox.payload["post_id"].astext == str(post_id),
        )
        .order_by(models.Outbox.id)
    )
    return list((await session.execute(stmt)).scalars().all())


async def audit_actions(session: AsyncSession, post_id: int) -> list[tuple[str, int | None]]:
    stmt = (
        select(models.AuditLog.action, models.AuditLog.actor_tg_id)
        .where(
            models.AuditLog.object_type == "content_post",
            models.AuditLog.object_id == str(post_id),
        )
        .order_by(models.AuditLog.id)
    )
    return [(action, actor) for action, actor in (await session.execute(stmt)).all()]


async def mark_sent(
    session: AsyncSession, outbox_id: int, message_id: int
) -> None:
    """Имитирует отчёт бота: строка отправлена с таким номером сообщения."""
    await service_mark_sent(session, outbox_id, message_id)
    await session.commit()


async def test_create_post_publishes_through_outbox(
    session: AsyncSession, client: httpx.AsyncClient
) -> None:
    target = await create_target(client, type="channel", username="pytest_channel")
    tg_id = unique_tg_id()
    text = "Заголовок *без* рендера <b>и разметки</b>\nвторая строка"
    async with actor_client(tg_id) as http:
        response = await post_json(http, target["id"], text, tg_id)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "published"
    assert body["text"] == text  # текст как есть, без рендера
    assert body["publication_id"] is not None
    assert body["message_id"] is None
    assert body["link"] is None
    assert body["author"] == {"tg_id": tg_id, "name": None}

    post = await session.get(models.ContentPost, body["id"])
    assert post is not None
    assert post.text == text
    assert post.author_tg_id == tg_id
    assert post.publication_id == body["publication_id"]

    publication = await session.get(models.Publication, post.publication_id)
    assert publication is not None
    assert publication.kind == "content"
    assert publication.event_id is None  # у контент-поста своего события нет
    assert publication.target_id == target["id"]
    assert publication.message_id is None

    rows = await outbox_rows(session, post.id)
    assert len(rows) == 1
    row = rows[0]
    assert row.kind == "content"
    assert row.status == "pending"
    assert row.target_id == target["id"]
    assert row.chat_id == target["chat_id"]
    assert row.payload["text"] == text
    assert row.payload["publication_id"] == post.publication_id
    assert row.payload["post_id"] == post.id

    actions = await audit_actions(session, post.id)
    assert actions == [("create", tg_id)]


async def test_author_taken_from_actor_header_when_body_omits_it(
    session: AsyncSession, client: httpx.AsyncClient
) -> None:
    """Инструменты без параметра author: автор — из X-Actor-Tg-Id."""
    target = await create_target(client, type="group")
    tg_id = unique_tg_id()
    async with actor_client(tg_id) as http:
        response = await http.post(
            "/api/posts", json={"target_id": target["id"], "text": "Текст из сессии"}
        )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["author_tg_id"] == tg_id
    assert body["author"] == {"tg_id": tg_id, "name": None}
    assert await audit_actions(session, body["id"]) == [("create", tg_id)]


async def test_author_required_somewhere(client: httpx.AsyncClient) -> None:
    """Ни тела, ни заголовка — 422: пост без автора не создаётся."""
    target = await create_target(client, type="group")
    response = await client.post(
        "/api/posts", json={"target_id": target["id"], "text": "Без автора"}
    )
    assert response.status_code == 422


async def test_text_must_fit_telegram_limit(
    session: AsyncSession, client: httpx.AsyncClient
) -> None:
    target = await create_target(client, type="group")
    tg_id = unique_tg_id()
    async with actor_client(tg_id) as http:
        too_long = await post_json(http, target["id"], "я" * 4001, tg_id)
        blank = await post_json(http, target["id"], "   \n ", tg_id)
        exactly = await post_json(http, target["id"], "я" * 4000, tg_id)
    assert too_long.status_code == 422
    assert blank.status_code == 422
    assert exactly.status_code == 201, exactly.text


async def test_two_identical_posts_are_two_posts(
    session: AsyncSession, client: httpx.AsyncClient
) -> None:
    target = await create_target(client, type="channel", username="pytest_channel")
    tg_id = unique_tg_id()
    async with actor_client(tg_id) as http:
        first = await post_json(http, target["id"], "Один и тот же текст", tg_id)
        second = await post_json(http, target["id"], "Один и тот же текст", tg_id)
    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["id"] != second.json()["id"]
    assert first.json()["publication_id"] != second.json()["publication_id"]

    first_rows = await outbox_rows(session, first.json()["id"])
    second_rows = await outbox_rows(session, second.json()["id"])
    assert len(first_rows) == 1 and len(second_rows) == 1
    assert first_rows[0].id != second_rows[0].id

    async with actor_client(tg_id) as http:
        listing = await http.get("/api/posts", params={"author_tg_id": tg_id})
    ids = [item["id"] for item in listing.json()["items"]]
    assert {first.json()["id"], second.json()["id"]} <= set(ids)


async def test_update_post_edits_message_with_debounce(
    session: AsyncSession, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Окно склейки растянуто: живой бот-поллер не должен успеть забрать строку
    # между двумя PUT, иначе проверка «две правки — одна строка» стала бы гонкой.
    monkeypatch.setattr(services, "CONTENT_EDIT_DEBOUNCE_SECONDS", 5.0)
    target = await create_target(client, type="channel", username="pytest_channel")
    tg_id = unique_tg_id()
    async with actor_client(tg_id) as http:
        created = (await post_json(http, target["id"], "Первый текст", tg_id)).json()
        rows = await outbox_rows(session, created["id"])
        await mark_sent(session, rows[0].id, 555)

        response = await http.put(f"/api/posts/{created['id']}", json={"text": "Второй текст"})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["text"] == "Второй текст"
        assert body["message_id"] == 555
        assert body["link"] == "https://t.me/pytest_channel/555"

        # Повторная правка до отправки схлопывается в ту же строку outbox.
        again = await http.put(f"/api/posts/{created['id']}", json={"text": "Третий текст"})
        assert again.status_code == 200

    post = await session.get(models.ContentPost, created["id"])
    assert post is not None and post.text == "Третий текст"
    rows = await outbox_rows(session, created["id"])
    pending = [row for row in rows if row.status == "pending"]
    assert len(pending) == 1  # дебаунс: две правки — одна строка
    row = pending[0]
    assert row.status == "pending"
    assert row.payload["text"] == "Третий текст"
    assert row.payload["message_id"] == 555
    # Дебаунс: строка не отправляется сразу, а отложена относительно создания.
    shift = (row.available_at - row.created_at).total_seconds()
    assert 0.5 <= shift <= 15.0, shift

    publication = await session.get(models.Publication, post.publication_id)
    assert publication is not None
    assert publication.message_id == 555

    actions = await audit_actions(session, post.id)
    assert [action for action, _actor in actions] == ["create", "update", "update"]
    assert {actor for _action, actor in actions} == {tg_id}


async def test_update_with_same_text_is_noop(
    session: AsyncSession, client: httpx.AsyncClient
) -> None:
    target = await create_target(client, type="channel", username="pytest_channel")
    tg_id = unique_tg_id()
    async with actor_client(tg_id) as http:
        created = (await post_json(http, target["id"], "Текст", tg_id)).json()
        rows = await outbox_rows(session, created["id"])
        await mark_sent(session, rows[0].id, 700)
        response = await http.put(f"/api/posts/{created['id']}", json={"text": "Текст"})
    assert response.status_code == 200
    left = await outbox_rows(session, created["id"])
    assert len(left) == 1 and left[0].status == "sent"  # новой строки не появилось
    actions = await audit_actions(session, created["id"])
    assert actions == [("create", tg_id)]  # менять нечего — аудита правки нет


async def test_delete_post_is_idempotent(
    session: AsyncSession, client: httpx.AsyncClient
) -> None:
    target = await create_target(client, type="channel", username="pytest_channel")
    tg_id = unique_tg_id()
    async with actor_client(tg_id) as http:
        created = (await post_json(http, target["id"], "Снять меня", tg_id)).json()
        rows = await outbox_rows(session, created["id"])
        await mark_sent(session, rows[0].id, 777)

        first = await http.delete(f"/api/posts/{created['id']}")
        assert first.status_code == 200, first.text
        assert first.json()["status"] == "deleted"
        assert first.json()["message_id"] == 777

        second = await http.delete(f"/api/posts/{created['id']}")
        assert second.status_code == 200, second.text
        assert second.json()["status"] == "deleted"

    deletes = await outbox_rows(session, created["id"], kind="content_delete")
    assert len(deletes) == 1  # повторный DELETE не плодит строк
    assert deletes[0].payload["message_id"] == 777
    # Статус строки может быть и pending, и failed: живой поллер бота в это время
    # тоже видит очередь. Нам важен факт одной строки удаления с нужным message_id.
    assert deletes[0].status in ("pending", "failed", "sent")

    actions = await audit_actions(session, created["id"])
    assert [action for action, _actor in actions] == ["create", "delete"]
    assert {actor for _action, actor in actions} == {tg_id}


async def test_delete_before_send_cancels_outbox(
    session: AsyncSession, client: httpx.AsyncClient
) -> None:
    target = await create_target(client, type="channel", username="pytest_channel")
    tg_id = unique_tg_id()
    async with actor_client(tg_id) as http:
        created = (await post_json(http, target["id"], "Ещё не отправлен", tg_id)).json()
        # Строка ещё «не наступила»: живой поллер бота не должен забрать её раньше
        # DELETE, иначе тест ловил бы гонку с реальным ботом, а не поведение API.
        await session.execute(
            update(models.Outbox)
            .where(models.Outbox.kind == "content")
            .where(models.Outbox.payload["post_id"].astext == str(created["id"]))
            .values(available_at=datetime.now(UTC) + timedelta(seconds=60))
        )
        await session.commit()
        response = await http.delete(f"/api/posts/{created['id']}")
    assert response.status_code == 200
    rows = await outbox_rows(session, created["id"])
    assert len(rows) == 1
    assert rows[0].status == "failed"  # бот не пришлёт пост после снятия
    assert "снят до отправки" in (rows[0].last_error or "")
    assert await outbox_rows(session, created["id"], kind="content_delete") == []


async def test_update_deleted_post_conflicts(
    session: AsyncSession, client: httpx.AsyncClient
) -> None:
    target = await create_target(client, type="channel", username="pytest_channel")
    tg_id = unique_tg_id()
    async with actor_client(tg_id) as http:
        created = (await post_json(http, target["id"], "Текст", tg_id)).json()
        await http.delete(f"/api/posts/{created['id']}")
        response = await http.put(f"/api/posts/{created['id']}", json={"text": "Новый"})
    assert response.status_code == 409


async def test_unknown_post_404(client: httpx.AsyncClient) -> None:
    async with actor_client(unique_tg_id()) as http:
        put = await http.put("/api/posts/99999999", json={"text": "нет"})
        delete = await http.delete("/api/posts/99999999")
    assert put.status_code == 404
    assert delete.status_code == 404


async def test_inactive_target_rejected(
    session: AsyncSession, client: httpx.AsyncClient
) -> None:
    target = await create_target(client, type="group")
    patch = await client.patch(f"/api/targets/{target['id']}", json={"is_active": False})
    assert patch.status_code == 200
    async with actor_client(unique_tg_id()) as http:
        response = await post_json(http, target["id"], "Текст", unique_tg_id())
    assert response.status_code == 409


async def test_list_posts_shows_author_and_link(
    session: AsyncSession, client: httpx.AsyncClient
) -> None:
    target = await create_target(client, type="channel", username="pytest_channel")
    author_one = unique_tg_id()
    author_two = unique_tg_id()
    await ensure_staff(session, tg_id=author_one, name="Автор Один", role="staff")
    await session.commit()

    async with actor_client(author_one) as http:
        first = (await post_json(http, target["id"], "Пост один", author_one)).json()
        rows = await outbox_rows(session, first["id"])
        await mark_sent(session, rows[0].id, 901)
    async with actor_client(author_two) as http:
        second = (await post_json(http, target["id"], "Пост два", author_two)).json()

    async with actor_client(author_one) as http:
        by_author = await http.get("/api/posts", params={"author_tg_id": author_one})
        by_window = await http.get(
            "/api/posts",
            params={
                "from": (datetime.now(UTC) - timedelta(minutes=5)).isoformat(),
                "to": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
                "author_tg_id": author_two,
            },
        )
        stale = await http.get(
            "/api/posts",
            params={"from": (datetime.now(UTC) + timedelta(minutes=5)).isoformat()},
        )
    items = by_author.json()["items"]
    assert [item["id"] for item in items] == [first["id"]]
    assert items[0]["author"] == {"tg_id": author_one, "name": "Автор Один"}
    assert items[0]["message_id"] == 901
    assert items[0]["link"] == "https://t.me/pytest_channel/901"

    window_items = by_window.json()["items"]
    assert [item["id"] for item in window_items] == [second["id"]]
    assert window_items[0]["status"] == "published"
    assert stale.json()["items"] == []


async def test_audit_has_three_records_with_one_actor(
    session: AsyncSession, client: httpx.AsyncClient
) -> None:
    """Приёмка 5: create + update + delete пишутся с одним actor_tg_id."""
    target = await create_target(client, type="channel", username="pytest_channel")
    tg_id = unique_tg_id()
    async with actor_client(tg_id) as http:
        created = (await post_json(http, target["id"], "Черновик", tg_id)).json()
        rows = await outbox_rows(session, created["id"])
        await mark_sent(session, rows[0].id, 313)
        updated = await http.put(f"/api/posts/{created['id']}", json={"text": "Правка"})
        assert updated.status_code == 200
        assert (await http.delete(f"/api/posts/{created['id']}")).status_code == 200

    actions = await audit_actions(session, created["id"])
    assert [action for action, _actor in actions] == ["create", "update", "delete"]
    actors = {actor for _action, actor in actions}
    assert actors == {tg_id}
