"""Живой harness плагина mafia_hermes внутри контейнера hermes-tg.

Запускается процессом, который видит настоящую сессию Hermes: подхватывает
``$HERMES_HOME/.env`` как gateway, находит плагин через обычное обнаружение
(``discover_plugins``), биндит сессию тестового сотрудника и вызывает инструменты
через ``registry.dispatch`` — то есть тем же путём, что и агент.

    python harness.py publish "текст поста" [фото.png]  # пост, с обложкой если путь задан
    python harness.py edit 131 "новый текст"            # заменить текст
    python harness.py delete 131                        # снять пост
    python harness.py upload /tmp/cover.png             # media_id из POST /api/media
    python harness.py create_event "Название" 2026-12-12T18:30:00+03:00 [/tmp/cover.png]
    python harness.py set_cover 12 /tmp/cover.png       # обложка черновику события
    python harness.py whoami                            # имя/роль из staff
    python harness.py tools                             # что видит агент в telegram

Скрипт ничего не печатает из секретов: только факт наличия токена.
"""

from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, "/opt/hermes")

from hermes_cli.env_loader import load_hermes_dotenv  # noqa: E402

load_hermes_dotenv()

from gateway.session_context import clear_session_vars, set_session_vars  # noqa: E402
from hermes_cli.config import load_config  # noqa: E402
from hermes_cli.plugins import discover_plugins  # noqa: E402
from hermes_cli.tools_config import _get_platform_tools  # noqa: E402
from tools.registry import registry  # noqa: E402
from toolsets import resolve_toolset  # noqa: E402

TEST_TG_ID = "111"
TEST_USER_NAME = "Ира"


def _session():
    return set_session_vars(
        platform="telegram",
        source="telegram",
        chat_id=TEST_TG_ID,
        chat_type="private",
        user_id=TEST_TG_ID,
        user_name=TEST_USER_NAME,
        session_key=f"telegram:{TEST_TG_ID}",
        session_id="harness-mafia-plugin",
    )


def _tools() -> None:
    config = load_config() or {}
    enabled = sorted(_get_platform_tools(config, "telegram"))
    selected: set[str] = set()
    for name in enabled:
        selected |= set(resolve_toolset(name))
    mafia = []
    for name in sorted(selected):
        entry = registry.get_entry(name)
        if entry is not None and entry.toolset == "mafia_hermes":
            mafia.append(name)
    print("telegram toolsets:", enabled)
    print("mafia tools visible:", mafia)
    print("terminal in telegram toolsets:", "terminal" in enabled)


def _id_of(result: str) -> str | None:
    match = re.search(r"#(\d+)", str(result))
    return match.group(1) if match else None


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "publish"
    print(
        f"env: token={bool(os.getenv('MAFIA_API_TOKEN'))} "
        f"url={os.getenv('MAFIA_API_URL')} "
        f"target={os.getenv('MAFIA_DEFAULT_TARGET_ID')}"
    )
    discover_plugins(force=True)
    print("toolset mafia_hermes:", registry.get_tool_names_for_toolset("mafia_hermes"))
    if command == "tools":
        _tools()
        return 0
    tokens = _session()
    try:
        if command == "publish":
            text = argv[2] if len(argv) > 2 else "Плагин мафии: проверка контура"
            args: dict[str, object] = {"text": text}
            if len(argv) > 3:
                args["cover_path"] = argv[3]
            result = registry.dispatch("publish_post", args)
            print("publish_post:", result)
            print("post_id:", _id_of(result))
        elif command == "upload":
            print("upload_media:", registry.dispatch("upload_media", {"file_path": argv[2]}))
        elif command == "create_event":
            event_args: dict[str, object] = {"title": argv[2], "starts_at": argv[3]}
            if len(argv) > 4:
                event_args["cover_path"] = argv[4]
            result = registry.dispatch("create_event", event_args)
            print("create_event:", result)
            print("event_id:", _id_of(result))
        elif command == "set_cover":
            print(
                "set_event_cover:",
                registry.dispatch(
                    "set_event_cover",
                    {"event_id": int(argv[2]), "file_path": argv[3]},
                ),
            )
        elif command == "delete":
            print("delete_post:", registry.dispatch("delete_post", {"post_id": int(argv[2])}))
        elif command == "edit":
            print(
                "edit_post:",
                registry.dispatch("edit_post", {"post_id": int(argv[2]), "text": argv[3]}),
            )
        elif command == "whoami":
            print("whoami:", registry.dispatch("whoami", {}))
        else:
            print(f"неизвестная команда: {command}")
            return 2
    finally:
        clear_session_vars(tokens)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))