"""Инструменты мафии для агента: схемы и обработчики.

Все пишущие инструменты вызывают API без параметра автора: tg_id берётся из
сессии Hermes внутри :mod:`plugins.mafia_hermes.client`. Ошибки (401/403/404,
недоступный сервис, некорректные параметры) возвращаются агенту текстом —
исключения наружу не выходят и плагин не роняют.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .client import MafiaApiError, default_target_id, request

# Multipart-загрузка обложек: имя поля и типы по расширению. API всё равно
# определяет формат по магическим байтам (JPEG/PNG/WebP) и отвечает 415 на чужое.
MEDIA_FIELD = "file"
MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
COVER_PATH_DESCRIPTION = (
    "путь к файлу фото, которое ты получил в сообщении: локальный путь вложения "
    "сессии Hermes; URL не принимается"
)


def _schema(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: tuple[str, ...] = (),
) -> dict[str, Any]:
    """JSON-схема инструмента в формате Hermes (``name/description/parameters``)."""
    params: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        params["required"] = list(required)
    params["additionalProperties"] = False
    return {"name": name, "description": description, "parameters": params}


def _str(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


def _int(description: str) -> dict[str, Any]:
    return {"type": "integer", "description": description}


def _int_arg(args: dict[str, Any], key: str, *, required: bool = True) -> int | None:
    """Целое из аргумента: пустое значение — None (или ошибка, если обязателен)."""
    raw = args.get(key)
    if raw in (None, ""):
        if required:
            raise ValueError(f"не задан {key}")
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{key} должен быть числом") from None
    if value <= 0:
        raise ValueError(f"{key} должен быть больше 0")
    return value


def _text_arg(args: dict[str, Any], key: str = "text") -> str:
    raw = args.get(key)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"не задан {key}")
    return raw


def _media_file(args: dict[str, Any], key: str) -> tuple[Path, bytes]:
    """Локальный файл фото из аргумента: путь и байты.

    Путь приходит из вложения сессии Hermes; URL и несуществующие файлы
    отклоняются текстом, до запроса в API.
    """
    raw = args.get(key)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"не задан {key}")
    path = Path(raw.strip()).expanduser()
    if not path.is_file():
        raise ValueError(f"{key}: файл не найден — {raw}")
    data = path.read_bytes()
    if not data:
        raise ValueError(f"{key}: файл пуст — {raw}")
    return path, data


def _media_form(path: Path, data: bytes) -> dict[str, tuple[str, bytes, str]]:
    """Multipart-форма с полем ``file``: имя и тип по расширению."""
    content_type = MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")
    return {MEDIA_FIELD: (path.name or "cover", data, content_type)}


def _upload_media(path: Path, data: bytes) -> dict[str, Any]:
    """POST /api/media: файл уходит multipart-полем ``file``, ответ — MediaOut."""
    return request("POST", "/api/media", files=_media_form(path, data))


UPLOAD_MEDIA_SCHEMA = _schema(
    "upload_media",
    "Загрузить фото в медиа-хранилище клуба (JPEG, PNG или WebP до 10 МиБ). Файл уходит "
    "multipart-полем file, ответ — «media_id: N, url: /api/media/N». Тот же файл повторно "
    "не загружается: API возвращает существующий media_id. Отдельный вызов нужен, чтобы "
    "получить media_id заранее; create_event и publish_post с cover_path загружают фото "
    "сами.",
    {"file_path": _str(COVER_PATH_DESCRIPTION)},
    required=("file_path",),
)

SET_EVENT_COVER_SCHEMA = _schema(
    "set_event_cover",
    "Поставить обложку уже созданному событию одной операцией (загрузка + привязка). "
    "Только для черновика (draft): у опубликованного события API отвечает 409 «обложку "
    "опубликованного события не меняем», инструмент вернёт это текстом, без исключения.",
    {
        "event_id": _int("Номер события."),
        "file_path": _str(COVER_PATH_DESCRIPTION),
    },
    required=("event_id", "file_path"),
)


def guarded(handler: Callable[[dict[str, Any]], str]) -> Callable[..., str]:
    """Текст ошибки вместо исключения: агент видит причину, плагин живёт дальше."""

    @functools.wraps(handler)
    def wrapper(args: dict[str, Any] | None = None, **_kwargs: Any) -> str:
        try:
            return handler(dict(args or {}))
        except MafiaApiError as exc:
            return f"Не выполнено: {exc}"
        except (TypeError, ValueError) as exc:
            return f"Не выполнено: некорректные параметры — {exc}"
        except Exception as exc:  # pragma: no cover — защитная сетка, текст без деталей
            return f"Не выполнено: внутренняя ошибка плагина ({type(exc).__name__})"

    return wrapper


PUBLISH_POST_SCHEMA = _schema(
    "publish_post",
    "Опубликовать пост свободным текстом в канал клуба. Текст уходит как есть, без "
    "разметки и рендера. Автор поста — отправитель сообщения (tg_id из сессии Hermes): "
    "указать другого автора нельзя, параметра author нет. Если передан cover_path, фото "
    "сначала загружается (POST /api/media) и пост публикуется с обложкой: короткий текст "
    "уходит подписью к фото, длинный — отдельным сообщением после фото. Публикация идёт "
    "через очередь outbox, ответ содержит номер поста, message_id и ссылку на сообщение.",
    {
        "text": _str("Текст поста (до 4000 символов)."),
        "target_id": _int(
            "Цель публикации (id канала из /api/targets). Необязателен: по умолчанию "
            "MAFIA_DEFAULT_TARGET_ID контейнера."
        ),
        "event_id": _int("Необязательная привязка поста к событию."),
        "cover_path": _str(COVER_PATH_DESCRIPTION),
    },
    required=("text",),
)

EDIT_POST_SCHEMA = _schema(
    "edit_post",
    "Заменить текст уже опубликованного поста целиком. Сообщение в канале правится через "
    "outbox (правка доходит за пару секунд).",
    {
        "post_id": _int("Номер поста (id из publish_post/list_posts)."),
        "text": _str("Новый текст поста (до 4000 символов)."),
    },
    required=("post_id", "text"),
)

DELETE_POST_SCHEMA = _schema(
    "delete_post",
    "Снять пост: статус становится deleted, сообщение удаляется из канала. Повторный вызов "
    "идемпотентен.",
    {"post_id": _int("Номер поста.")},
    required=("post_id",),
)

LIST_POSTS_SCHEMA = _schema(
    "list_posts",
    "Показать посты клуба за окно времени: номер, статус, автор (tg_id и имя), начало текста "
    "и ссылка на сообщение в канале.",
    {
        "from": _str(
            "Начало окна, ISO 8601 с часовым поясом (например 2026-12-06T00:00:00+03:00)."
        ),
        "to": _str("Конец окна, ISO 8601 с часовым поясом."),
        "limit": {
            "type": "integer",
            "description": "Сколько постов вернуть (1-200, по умолчанию 20).",
        },
    },
)

CREATE_EVENT_SCHEMA = _schema(
    "create_event",
    "Создать игровое событие (игровой день или турнир). Время — ISO 8601 с часовым поясом, "
    "строго в будущем. Событие создаётся в статусе draft: анонс в канал публикуется отдельно.",
    {
        "title": _str("Название события."),
        "starts_at": _str("Начало, ISO 8601 с часовым поясом (2026-12-12T18:30:00+03:00)."),
        "kind": {
            "type": "string",
            "enum": ["game_day", "tournament"],
            "description": "Тип события.",
        },
        "format": {
            "type": "string",
            "enum": ["sport", "semisport", "city"],
            "description": "Формат.",
        },
        "ends_at": _str("Конец, ISO 8601 с часовым поясом. Необязательно."),
        "venue": _str("Площадка."),
        "host_name": _str("Ведущий."),
        "capacity": _int("Размер стола (мест)."),
        "tables_count": _int("Сколько столов (по умолчанию 1)."),
        "table_capacities": {
            "type": "array",
            "items": {"type": "integer"},
            "description": "Размеры столов по порядку.",
        },
        "cta_text": _str("Призыв в конце анонса."),
        "notes": _str("Заметки для сотрудников."),
        "cover_path": _str(COVER_PATH_DESCRIPTION),
    },
    required=("title", "starts_at"),
)

ADD_REGISTRATION_SCHEMA = _schema(
    "add_registration",
    "Записать участника на событие. По умолчанию записывается сам отправитель (tg_id из "
    "сессии); tg_id другого игрока можно передать явно. Повторная запись того же игрока "
    "идемпотентна.",
    {
        "event_id": _int("Номер события."),
        "tg_id": _int("tg_id игрока. Необязателен: по умолчанию отправитель из сессии."),
        "nick": _str("Ник игрока (для записи без tg_id или смены ника)."),
        "name": _str("Имя, если профиля ещё нет."),
        "kind": {
            "type": "string",
            "enum": ["registered", "guest", "anonymous"],
            "description": "registered — игрок, guest — гость, anonymous — анонимный участник.",
        },
        "guest_of_tg_id": _int("Для гостя — tg_id пригласившего."),
        "table_no": _int("Стол (по умолчанию 1)."),
        "arrival_time": _str("Время прибытия в формате HH:MM."),
    },
    required=("event_id",),
)

ENTER_RESULTS_SCHEMA = _schema(
    "enter_results",
    "Внести результаты партии: роли, победы и баллы участников. Если номер партии не задан, "
    "партия создаётся в событии (нужно seats_count), затем результаты выставляются одним "
    "набором.",
    {
        "event_id": _int("Номер события."),
        "game_id": _int("Номер существующей партии. Необязателен: без него партия создаётся."),
        "seq": _int("Номер партии внутри события, если партия создаётся."),
        "seats_count": _int("Число мест в новой партии (по умолчанию — размер списка results)."),
        "results": {
            "type": "array",
            "description": "Результаты участников.",
            "items": {
                "type": "object",
                "properties": {
                    "registration_id": _int("Номер регистрации участника."),
                    "role_slug": _str("Роль: slug из /api/roles (например don, mafia, citizen)."),
                    "team_result": {
                        "type": "string",
                        "enum": ["win", "lose", "na"],
                        "description": "Итог команды.",
                    },
                    "points_win": _int("Баллы за победу, 0-10."),
                    "points_skill": {"type": "number", "description": "Доп. балл за игру, -5..5."},
                    "penalty": {"type": "number", "description": "Штраф, -10..0."},
                },
                "required": ["registration_id", "role_slug"],
                "additionalProperties": False,
            },
        },
    },
    required=("event_id", "results"),
)

WHOAMI_SCHEMA = _schema(
    "whoami",
    "Показать, кем агент действует: tg_id и имя отправителя из сессии Hermes, роль и "
    "активность из справочника сотрудников клуба (staff).",
    {},
)


def _format_post(post: dict[str, Any]) -> str:
    """Одна строка про пост: номер, статус, автор, начало текста и ссылка."""
    author = post.get("author") or {}
    tg_id = post.get("author_tg_id")
    name = author.get("name")
    who = f"{tg_id}" + (f" ({name})" if name else "")
    text = " ".join(str(post.get("text") or "").split())
    if len(text) > 80:
        text = text[:77] + "…"
    link = post.get("link") or "ссылки нет"
    return f"#{post.get('id')} [{post.get('status')}] автор {who}: {text} — {link}"


@guarded
def publish_post(args: dict[str, Any]) -> str:
    """POST /api/posts: автор — из сессии, тело без author_tg_id."""
    text = _text_arg(args)
    target_id = _int_arg(args, "target_id", required=False) or default_target_id()
    if not target_id:
        raise ValueError(
            "не задан target_id, а MAFIA_DEFAULT_TARGET_ID в окружении контейнера пуст"
        )
    body: dict[str, Any] = {"target_id": target_id, "text": text}
    event_id = _int_arg(args, "event_id", required=False)
    if event_id is not None:
        body["event_id"] = event_id
    cover_note = ""
    if args.get("cover_path") not in (None, ""):
        path, data = _media_file(args, "cover_path")
        media = _upload_media(path, data)
        body["cover_media_id"] = media["id"]
        cover_note = f", обложка media_id {media['id']}"
    post = request("POST", "/api/posts", body=body)
    link = (post or {}).get("link") or "ссылка появится после отправки"
    return (
        f"Пост #{post['id']} опубликован (цель {post['target_id']}, "
        f"автор tg {post['author_tg_id']}, сообщение {post.get('message_id')}"
        f"{cover_note}): {link}"
    )


@guarded
def edit_post(args: dict[str, Any]) -> str:
    """PUT /api/posts/{id}: новый текст целиком."""
    post_id = _int_arg(args, "post_id")
    text = _text_arg(args)
    post = request("PUT", f"/api/posts/{post_id}", body={"text": text})
    link = (post or {}).get("link") or "ссылка появится после отправки"
    return f"Пост #{post['id']} обновлён (статус {post.get('status')}): {link}"


@guarded
def delete_post(args: dict[str, Any]) -> str:
    """DELETE /api/posts/{id}: снять пост и удалить сообщение."""
    post_id = _int_arg(args, "post_id")
    post = request("DELETE", f"/api/posts/{post_id}")
    return f"Пост #{post['id']} снят (статус {post.get('status')}), сообщение удаляется из канала"


@guarded
def list_posts(args: dict[str, Any]) -> str:
    """GET /api/posts: посты окна времени."""
    limit = _int_arg(args, "limit", required=False) or 20
    limit = min(limit, 200)
    params = {"from": args.get("from"), "to": args.get("to"), "limit": limit}
    payload = request("GET", "/api/posts", params=params, require_actor=False)
    items = (payload or {}).get("items") or []
    if not items:
        return "Постов за это окно нет"
    return "\n".join(_format_post(item) for item in items)


@guarded
def upload_media(args: dict[str, Any]) -> str:
    """POST /api/media: файл уходит multipart-полем file."""
    path, data = _media_file(args, "file_path")
    media = _upload_media(path, data)
    return f"media_id: {media['id']}, url: {media['url']}"


@guarded
def create_event(args: dict[str, Any]) -> str:
    """POST /api/events: событие в статусе draft, обложка — если задан cover_path."""
    body: dict[str, Any] = {
        "title": args.get("title"),
        "starts_at": args.get("starts_at"),
        "kind": args.get("kind") or "game_day",
        "format": args.get("format") or "semisport",
    }
    for key in (
        "ends_at",
        "venue",
        "host_name",
        "capacity",
        "tables_count",
        "table_capacities",
        "cta_text",
        "notes",
    ):
        value = args.get(key)
        if value not in (None, "", []):
            body[key] = value
    cover_note = ""
    if args.get("cover_path") not in (None, ""):
        path, data = _media_file(args, "cover_path")
        media = _upload_media(path, data)
        body["cover_media_id"] = media["id"]
        cover_note = f", обложка media_id {media['id']}"
    event = request("POST", "/api/events", body=body)
    return (
        f"Событие #{event['id']} создано: «{event['title']}», начало {event['starts_at']}, "
        f"статус {event['status']} (анонс публикуется отдельно){cover_note}"
    )


@guarded
def set_event_cover(args: dict[str, Any]) -> str:
    """POST /api/events/{id}/cover: загрузка файла и привязка обложки одной операцией."""
    event_id = _int_arg(args, "event_id")
    path, data = _media_file(args, "file_path")
    event = request(
        "POST", f"/api/events/{event_id}/cover", files=_media_form(path, data)
    )
    cover = (event or {}).get("cover") or {}
    return (
        f"Обложка события #{event_id} обновлена: media_id {cover.get('id')}, "
        f"url {cover.get('url')}"
    )


@guarded
def add_registration(args: dict[str, Any]) -> str:
    """POST /api/events/{id}/registrations: запись участника."""
    from .client import session_identity

    event_id = _int_arg(args, "event_id")
    kind = str(args.get("kind") or "registered")
    player: dict[str, Any] = {}
    tg_id = _int_arg(args, "tg_id", required=False)
    session_tg_id, _session_name = session_identity()
    if tg_id is None and kind != "anonymous" and session_tg_id:
        tg_id = int(session_tg_id)
    if tg_id is not None:
        player["tg_id"] = tg_id
    for key in ("nick", "name"):
        value = args.get(key)
        if value not in (None, ""):
            player[key] = value
    body: dict[str, Any] = {"player": player, "kind": kind}
    guest_of = _int_arg(args, "guest_of_tg_id", required=False)
    if guest_of is not None:
        body["guest_of_tg_id"] = guest_of
    table_no = _int_arg(args, "table_no", required=False)
    if table_no is not None:
        body["table_no"] = table_no
    if args.get("arrival_time") not in (None, ""):
        body["arrival_time"] = args["arrival_time"]
    reg = request("POST", f"/api/events/{event_id}/registrations", body=body)
    return (
        f"Запись #{reg['id']} на событие {reg['event_id']}: {reg.get('display')} "
        f"({reg.get('kind')}, стол {reg.get('table_no')}, статус {reg.get('status')})"
    )


@guarded
def enter_results(args: dict[str, Any]) -> str:
    """POST /api/events/{id}/games (если нужно) + PUT /api/games/{id}/results."""
    event_id = _int_arg(args, "event_id")
    results = args.get("results")
    if not isinstance(results, list) or not results:
        raise ValueError("results должен быть непустым списком результатов")
    game_id = _int_arg(args, "game_id", required=False)
    created = False
    if game_id is None:
        seats = _int_arg(args, "seats_count", required=False) or len(results)
        body: dict[str, Any] = {"seats_count": seats}
        seq = _int_arg(args, "seq", required=False)
        if seq is not None:
            body["seq"] = seq
        game = request("POST", f"/api/events/{event_id}/games", body=body)
        game_id = game["id"]
        created = True
    payload = request("PUT", f"/api/games/{game_id}/results", body=results)
    head = (
        f"Партия #{game_id} создана в событии {event_id}, "
        if created
        else f"Партия #{game_id}: "
    )
    return (
        f"{head}результаты выставлены ({len(results)} участников, "
        f"scored={payload.get('scored') if isinstance(payload, dict) else 'н/д'})"
    )


@guarded
def whoami(args: dict[str, Any]) -> str:  # noqa: ARG001 — параметров у инструмента нет
    """GET /api/staff: имя и роль отправителя из справочника сотрудников."""
    from .client import session_identity

    tg_id, user_name = session_identity()
    if not tg_id:
        raise MafiaApiError("в сессии Hermes нет tg_id (HERMES_SESSION_USER_ID пуст)")
    staff = request("GET", "/api/staff") or []
    me = next((row for row in staff if str(row.get("tg_id")) == tg_id), None)
    if me is None:
        name = f" ({user_name})" if user_name else ""
        return (
            f"tg_id {tg_id}{name}: в справочнике staff записи нет; "
            "авторство берётся из сессии, права — из токена плагина"
        )
    state = "активен" if me.get("active") else "отключён"
    return f"tg_id {me['tg_id']} — {me['name']}, роль {me['role']}, {state}"


TOOLS: tuple[tuple[str, dict[str, Any], Callable[..., str], str], ...] = (
    ("publish_post", PUBLISH_POST_SCHEMA, publish_post, "📣"),
    ("edit_post", EDIT_POST_SCHEMA, edit_post, "✏️"),
    ("delete_post", DELETE_POST_SCHEMA, delete_post, "🗑️"),
    ("list_posts", LIST_POSTS_SCHEMA, list_posts, "📄"),
    ("upload_media", UPLOAD_MEDIA_SCHEMA, upload_media, "🖼️"),
    ("create_event", CREATE_EVENT_SCHEMA, create_event, "📅"),
    ("set_event_cover", SET_EVENT_COVER_SCHEMA, set_event_cover, "🎨"),
    ("add_registration", ADD_REGISTRATION_SCHEMA, add_registration, "🙋"),
    ("enter_results", ENTER_RESULTS_SCHEMA, enter_results, "🏁"),
    ("whoami", WHOAMI_SCHEMA, whoami, "👤"),
)
