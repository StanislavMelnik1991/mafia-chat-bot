"""Юнит-тесты плагина mafia_hermes: автор из сессии, схемы, ошибки API.

Тесты гоняются в образе API (``docker compose exec -T api pytest``): Hermes там
не установлен, поэтому ``gateway.session_context`` подменяется минимальной
реализацией на ``ContextVar`` с той же семантикой (ContextVar → os.environ →
default). В контейнере hermes-tg тот же код работает с настоящим модулем.
"""

from __future__ import annotations

import base64
import importlib
import json
import os
import sys
import types
from collections.abc import Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import httpx
import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1] / "plugins"

# 1x1 PNG: API определяет формат по магическим байтам, поэтому это настоящий файл.
PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)

_SESSION_VARS = (
    "HERMES_SESSION_USER_ID",
    "HERMES_SESSION_USER_NAME",
    "HERMES_SESSION_ACTOR_ID",
    "HERMES_SESSION_ACTOR_NAME",
)
_UNSET: Any = object()


def _fake_session_context() -> types.ModuleType:
    """Заменитель ``gateway.session_context`` с семантикой настоящего модуля."""
    module = types.ModuleType("gateway.session_context")
    variables = {name: ContextVar(name, default=_UNSET) for name in _SESSION_VARS}

    def set_session_vars(**kwargs: Any) -> list:
        for name in _SESSION_VARS:
            short = name.replace("HERMES_SESSION_", "").lower()
            variables[name].set(str(kwargs.get(short, "") or ""))
        return []

    def clear_session_vars(tokens: list | None = None) -> None:  # noqa: ARG001
        for variable in variables.values():
            variable.set("")

    def get_session_env(name: str, default: str = "") -> str:
        value = variables[name].get() if name in variables else _UNSET
        if value is not _UNSET:
            return value
        return os.getenv(name, default)

    module.set_session_vars = set_session_vars  # type: ignore[attr-defined]
    module.clear_session_vars = clear_session_vars  # type: ignore[attr-defined]
    module.get_session_env = get_session_env  # type: ignore[attr-defined]
    return module


def _ensure_session_context() -> types.ModuleType:
    """Настоящий модуль Hermes, если он есть; иначе — заменитель в sys.modules."""
    try:
        from gateway import session_context  # noqa: F401

        return importlib.import_module("gateway.session_context")
    except ImportError:
        gateway = sys.modules.get("gateway")
        if gateway is None:
            gateway = types.ModuleType("gateway")
            gateway.__path__ = []  # type: ignore[attr-defined]
            sys.modules["gateway"] = gateway
        module = _fake_session_context()
        sys.modules["gateway.session_context"] = module
        gateway.session_context = module  # type: ignore[attr-defined]
        return module


def _load_plugin() -> types.ModuleType:
    if str(PLUGIN_ROOT) not in sys.path:
        sys.path.insert(0, str(PLUGIN_ROOT))
    return importlib.import_module("mafia_hermes")


class FakeCtx:
    """Минимальный ``PluginContext``: только ``register_tool``."""

    def __init__(self) -> None:
        self.tools: dict[str, tuple[str, dict[str, Any], Any, dict[str, Any]]] = {}

    def register_tool(self, name: str, toolset: str, schema: dict, handler, **kwargs) -> None:
        self.tools[name] = (toolset, schema, handler, kwargs)


@pytest.fixture()
def plugin() -> tuple[types.ModuleType, FakeCtx]:
    package = _load_plugin()
    ctx = FakeCtx()
    package.register(ctx)
    return package, ctx


@pytest.fixture()
def hermes_session() -> Iterator[types.ModuleType]:
    module = _ensure_session_context()
    module.clear_session_vars([])
    yield module
    module.clear_session_vars([])


class ApiHarness:
    """Перехват исходящих запросов: настоящий httpx.Client + MockTransport."""

    def __init__(self, client: types.ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
        self.client = client
        self._monkeypatch = monkeypatch
        self.seen: list[httpx.Request] = []

    def install(self, reply) -> list[httpx.Request]:
        def handler(request: httpx.Request) -> httpx.Response:
            self.seen.append(request)
            return reply(request)

        self._monkeypatch.setattr(
            self.client, "_TRANSPORT", httpx.MockTransport(handler), raising=True
        )
        return self.seen


@pytest.fixture()
def api(monkeypatch: pytest.MonkeyPatch) -> ApiHarness:
    """Токен, URL и подменный транспорт httpx для перехвата исходящих запросов."""
    from mafia_hermes import client

    monkeypatch.setenv("MAFIA_API_TOKEN", "test-token-0123456789")
    monkeypatch.setenv("MAFIA_API_URL", "http://api.test:8080")
    return ApiHarness(client, monkeypatch)


def _post_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "id": 54,
        "event_id": None,
        "target_id": 22,
        "text": "проверка контура",
        "author_tg_id": 111,
        "author": {"tg_id": 111, "name": "Ира"},
        "status": "published",
        "publication_id": 365,
        "message_id": 17,
        "link": "https://t.me/drani4ak_test_chennel/17",
        "created_at": "2026-12-06T16:00:00Z",
        "updated_at": "2026-12-06T16:00:00Z",
    }
    payload.update(overrides)
    return payload


def test_publish_post_takes_actor_from_session(plugin, hermes_session, api, monkeypatch):
    """set_session_vars(111, Ира) → заголовок X-Actor-Tg-Id: 111, author в теле нет."""
    _, ctx = plugin
    monkeypatch.setenv("MAFIA_DEFAULT_TARGET_ID", "22")
    seen = api.install(lambda request: httpx.Response(201, json=_post_payload()))

    hermes_session.set_session_vars(user_id="111", user_name="Ира")
    result = ctx.tools["publish_post"][2]({"text": "проверка контура"})

    assert len(seen) == 1
    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == "http://api.test:8080/api/posts"
    assert request.headers["X-Actor-Tg-Id"] == "111"
    assert request.headers["X-Api-Token"] == "test-token-0123456789"
    body = json.loads(request.content)
    assert body == {"target_id": 22, "text": "проверка контура"}
    assert "author" not in body and "author_tg_id" not in body
    assert "#54" in result


def test_actor_header_change_follows_session(plugin, hermes_session, api):
    """Заголовок читается в момент вызова, а не кэшируется при регистрации."""
    _, ctx = plugin
    seen = api.install(lambda request: httpx.Response(201, json=_post_payload()))

    hermes_session.set_session_vars(user_id="111", user_name="Ира")
    ctx.tools["publish_post"][2]({"text": "первый", "target_id": 22})
    hermes_session.set_session_vars(user_id="222", user_name="Пётр")
    ctx.tools["publish_post"][2]({"text": "второй", "target_id": 22})

    assert [r.headers["X-Actor-Tg-Id"] for r in seen] == ["111", "222"]


def test_tool_schemas_have_no_author_parameter(plugin):
    """Ни у одного инструмента нет параметра author/author_tg_id."""
    _, ctx = plugin
    assert set(ctx.tools) == {
        "publish_post",
        "edit_post",
        "delete_post",
        "list_posts",
        "upload_media",
        "create_event",
        "set_event_cover",
        "add_registration",
        "enter_results",
        "whoami",
    }
    for name, (toolset, schema, _handler, _kwargs) in ctx.tools.items():
        assert toolset == "mafia_hermes"
        assert schema["name"] == name
        properties = schema["parameters"]["properties"]
        offenders = [key for key in properties if "author" in key.lower()]
        assert offenders == [], f"{name}: параметр автора в схеме — {offenders}"


def test_whoami_returns_name_and_role_from_staff(plugin, hermes_session, api):
    """whoami для 111 отдаёт имя и роль из справочника staff."""
    _, ctx = plugin
    staff = [
        {"tg_id": 111, "name": "Ира", "role": "staff", "active": True},
        {"tg_id": 7446018310, "name": "Владелец", "role": "owner", "active": True},
    ]
    api.install(lambda request: httpx.Response(200, json=staff))

    hermes_session.set_session_vars(user_id="111", user_name="Ира")
    result = ctx.tools["whoami"][2]({})

    assert "Ира" in result
    assert "staff" in result


def test_whoami_without_staff_row_names_session_user(plugin, hermes_session, api):
    """Нет записи в staff — whoami честно говорит об этом и показывает имя из сессии."""
    _, ctx = plugin
    api.install(lambda request: httpx.Response(200, json=[]))

    hermes_session.set_session_vars(user_id="111", user_name="Ира")
    result = ctx.tools["whoami"][2]({})

    assert "111" in result and "Ира" in result
    assert "staff" in result


@pytest.mark.parametrize("status", [401, 403])
def test_api_error_returned_as_text_without_token(plugin, hermes_session, api, status):
    """401/403 приходят агенту текстом: без токена, без исключения."""
    _, ctx = plugin
    api.install(
        lambda request: httpx.Response(
            status, json={"detail": "роль «staff» не имеет доступа к GET /api/staff"}
        )
    )

    hermes_session.set_session_vars(user_id="111", user_name="Ира")
    result = ctx.tools["whoami"][2]({})

    assert isinstance(result, str)
    assert result.startswith("Не выполнено:")
    assert str(status) in result
    assert "test-token-0123456789" not in result


def test_writes_require_session_actor(plugin, hermes_session, api):
    """Без tg_id в сессии пишущий инструмент не ходит в API вовсе."""
    _, ctx = plugin
    seen = api.install(lambda request: httpx.Response(201, json=_post_payload()))

    hermes_session.clear_session_vars([])
    result = ctx.tools["publish_post"][2]({"text": "без автора", "target_id": 22})

    assert seen == []
    assert "Не выполнено:" in result
    assert "HERMES_SESSION_USER_ID" in result


def test_missing_token_is_reported_without_request(plugin, hermes_session, api, monkeypatch):
    """Пустой MAFIA_API_TOKEN — понятный текст, запроса нет."""
    _, ctx = plugin
    seen = api.install(lambda request: httpx.Response(201, json=_post_payload()))
    monkeypatch.delenv("MAFIA_API_TOKEN", raising=False)

    hermes_session.set_session_vars(user_id="111", user_name="Ира")
    result = ctx.tools["publish_post"][2]({"text": "без токена", "target_id": 22})

    assert seen == []
    assert "MAFIA_API_TOKEN" in result


def test_delete_post_and_edit_post_use_session_actor(plugin, hermes_session, api):
    """Правка и снятие тоже идут от автора из сессии."""
    _, ctx = plugin
    seen = api.install(
        lambda request: httpx.Response(200, json=_post_payload(status="deleted", text="новый"))
    )

    hermes_session.set_session_vars(user_id="111", user_name="Ира")
    ctx.tools["edit_post"][2]({"post_id": 54, "text": "новый"})
    ctx.tools["delete_post"][2]({"post_id": 54})

    assert [(r.method, str(r.url)) for r in seen] == [
        ("PUT", "http://api.test:8080/api/posts/54"),
        ("DELETE", "http://api.test:8080/api/posts/54"),
    ]
    assert [r.headers["X-Actor-Tg-Id"] for r in seen] == ["111", "111"]


# --------------------------------------------------------------------------- #
# Обложки: upload_media, cover_path у create_event/publish_post, set_event_cover
# --------------------------------------------------------------------------- #


def _media_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "id": 7,
        "sha256": "a" * 64,
        "content_type": "image/png",
        "size_bytes": len(PNG_1PX),
        "url": "/api/media/7",
    }
    payload.update(overrides)
    return payload


def _event_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "id": 12,
        "title": "Игровой день",
        "kind": "game_day",
        "format": "semisport",
        "starts_at": "2026-12-12T18:30:00+03:00",
        "ends_at": None,
        "venue": None,
        "host_name": None,
        "capacity": None,
        "tables_count": 1,
        "table_capacities": None,
        "cta_text": None,
        "status": "draft",
        "notes": None,
        "cover": None,
        "created_at": "2026-12-06T16:00:00Z",
        "updated_at": "2026-12-06T16:00:00Z",
    }
    payload.update(overrides)
    return payload


def _cover_file(tmp_path: Path, name: str = "cover.png", data: bytes = PNG_1PX) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _multipart_body(request: httpx.Request) -> str:
    """Тело multipart как текст: байты PNG в нём ищем по latin-1."""
    return request.content.decode("latin-1")


def test_upload_media_sends_multipart_file(plugin, hermes_session, api, tmp_path):
    """upload_media читает файл, шлёт multipart-поле file и отдаёт media_id + url."""
    _, ctx = plugin
    seen = api.install(lambda request: httpx.Response(201, json=_media_payload()))
    cover = _cover_file(tmp_path)

    hermes_session.set_session_vars(user_id="111", user_name="Ира")
    result = ctx.tools["upload_media"][2]({"file_path": str(cover)})

    assert len(seen) == 1
    request = seen[0]
    assert (request.method, str(request.url)) == ("POST", "http://api.test:8080/api/media")
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    assert request.headers["X-Actor-Tg-Id"] == "111"
    body = _multipart_body(request)
    assert 'name="file"' in body
    assert 'filename="cover.png"' in body
    assert "image/png" in body
    assert PNG_1PX.decode("latin-1") in body
    assert result == "media_id: 7, url: /api/media/7"


def test_respx_upload_media_and_create_event_cover_path(
    plugin, hermes_session, api, tmp_path
):
    """respx-заглушка: upload_media шлёт multipart, create_event делает два вызова."""
    import respx

    _, ctx = plugin
    cover = _cover_file(tmp_path)

    hermes_session.set_session_vars(user_id="111", user_name="Ира")
    with respx.mock(base_url="http://api.test:8080") as router:
        media_route = router.post("/api/media").mock(
            return_value=httpx.Response(201, json=_media_payload())
        )
        events_route = router.post("/api/events").mock(
            return_value=httpx.Response(
                201, json=_event_payload(cover=_media_payload(), cover_media_id=7)
            )
        )

        assert (
            ctx.tools["upload_media"][2]({"file_path": str(cover)})
            == "media_id: 7, url: /api/media/7"
        )
        result = ctx.tools["create_event"][2](
            {
                "title": "Игровой день",
                "starts_at": "2026-12-12T18:30:00+03:00",
                "cover_path": str(cover),
            }
        )

    assert media_route.call_count == 2
    uploaded = media_route.calls[0].request
    assert uploaded.headers["content-type"].startswith("multipart/form-data; boundary=")
    assert 'name="file"' in _multipart_body(uploaded)
    assert events_route.call_count == 1
    events_body = json.loads(events_route.calls[0].request.content)
    assert events_body["cover_media_id"] == 7
    assert "#12" in result


def test_upload_media_missing_file_is_text_without_request(plugin, hermes_session, api):
    """Несуществующий путь — текст агенту, в API запроса нет."""
    _, ctx = plugin
    seen = api.install(lambda request: httpx.Response(201, json=_media_payload()))

    hermes_session.set_session_vars(user_id="111", user_name="Ира")
    result = ctx.tools["upload_media"][2]({"file_path": "/nope/cover.png"})

    assert seen == []
    assert result.startswith("Не выполнено:")
    assert "файл не найден" in result


def test_create_event_with_cover_path_uploads_then_creates(
    plugin, hermes_session, api, tmp_path
):
    """create_event(cover_path) делает два вызова: media, затем events с cover_media_id."""
    _, ctx = plugin

    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/media":
            return httpx.Response(201, json=_media_payload())
        assert request.url.path == "/api/events"
        body = json.loads(request.content)
        assert body["cover_media_id"] == 7
        return httpx.Response(
            201, json=_event_payload(cover=_media_payload(), cover_media_id=7)
        )

    seen = api.install(reply)
    cover = _cover_file(tmp_path)

    hermes_session.set_session_vars(user_id="111", user_name="Ира")
    result = ctx.tools["create_event"][2](
        {
            "title": "Игровой день",
            "starts_at": "2026-12-12T18:30:00+03:00",
            "cover_path": str(cover),
        }
    )

    assert [r.url.path for r in seen] == ["/api/media", "/api/events"]
    events_body = json.loads(seen[1].content)
    assert events_body["cover_media_id"] == 7
    assert "author" not in events_body and "author_tg_id" not in events_body
    assert "#12" in result
    assert "обложка media_id 7" in result


def test_publish_post_with_cover_path_uploads_then_publishes(
    plugin, hermes_session, api, tmp_path, monkeypatch
):
    """publish_post(cover_path) загружает фото и публикует пост с cover_media_id."""
    _, ctx = plugin
    monkeypatch.setenv("MAFIA_DEFAULT_TARGET_ID", "22")

    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/media":
            return httpx.Response(201, json=_media_payload())
        body = json.loads(request.content)
        assert body["cover_media_id"] == 7
        assert "author_tg_id" not in body
        return httpx.Response(201, json=_post_payload(cover_media_id=7))

    seen = api.install(reply)
    cover = _cover_file(tmp_path)

    hermes_session.set_session_vars(user_id="111", user_name="Ира")
    result = ctx.tools["publish_post"][2](
        {"text": "пост с обложкой", "cover_path": str(cover)}
    )

    assert [r.url.path for r in seen] == ["/api/media", "/api/posts"]
    assert json.loads(seen[1].content)["target_id"] == 22
    assert "обложка media_id 7" in result
    assert "#54" in result


def test_publish_post_without_cover_path_makes_one_call(
    plugin, hermes_session, api, monkeypatch
):
    """Без cover_path поведение прежнее: один вызов POST /api/posts."""
    _, ctx = plugin
    monkeypatch.setenv("MAFIA_DEFAULT_TARGET_ID", "22")
    seen = api.install(lambda request: httpx.Response(201, json=_post_payload()))

    hermes_session.set_session_vars(user_id="111", user_name="Ира")
    ctx.tools["publish_post"][2]({"text": "обычный пост"})

    assert [r.url.path for r in seen] == ["/api/posts"]
    assert "cover_media_id" not in json.loads(seen[0].content)


def test_set_event_cover_multipart_and_returns_media(plugin, hermes_session, api, tmp_path):
    """set_event_cover шлёт файл в /api/events/{id}/cover и печатает media_id."""
    _, ctx = plugin
    seen = api.install(
        lambda request: httpx.Response(200, json=_event_payload(cover=_media_payload()))
    )
    cover = _cover_file(tmp_path)

    hermes_session.set_session_vars(user_id="111", user_name="Ира")
    result = ctx.tools["set_event_cover"][2](
        {"event_id": 12, "file_path": str(cover)}
    )

    assert len(seen) == 1
    request = seen[0]
    assert (request.method, request.url.path) == ("POST", "/api/events/12/cover")
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    assert 'name="file"' in _multipart_body(request)
    assert "media_id 7" in result
    assert "/api/media/7" in result


def test_set_event_cover_409_published_returned_as_text(
    plugin, hermes_session, api, tmp_path
):
    """409 на опубликованное событие — текст «Не выполнено: …», без исключения."""
    _, ctx = plugin
    seen = api.install(
        lambda request: httpx.Response(
            409, json={"detail": "обложку опубликованного события не меняем"}
        )
    )
    cover = _cover_file(tmp_path)

    hermes_session.set_session_vars(user_id="111", user_name="Ира")
    result = ctx.tools["set_event_cover"][2](
        {"event_id": 307, "file_path": str(cover)}
    )

    assert isinstance(result, str)
    assert result.startswith("Не выполнено: Ошибка API 409")
    assert "обложку опубликованного события не меняем" in result
    assert "test-token-0123456789" not in result
    assert [r.url.path for r in seen] == ["/api/events/307/cover"]


def test_cover_path_descriptions_name_session_attachment(plugin):
    """В схемах cover_path/file_path описан путь из вложения сессии, а не URL."""
    _, ctx = plugin
    phrase = "путь к файлу фото, которое ты получил в сообщении"
    for tool, key in (
        ("upload_media", "file_path"),
        ("set_event_cover", "file_path"),
        ("create_event", "cover_path"),
        ("publish_post", "cover_path"),
    ):
        description = ctx.tools[tool][1]["parameters"]["properties"][key]["description"]
        assert phrase in description, f"{tool}.{key}: нет дословной фразы"
        assert "URL не принимается" in description
