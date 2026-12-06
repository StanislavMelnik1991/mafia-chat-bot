"""Живой harness плагина mafia_hermes внутри контейнера hermes-tg.

Запускается процессом, который видит настоящую сессию Hermes: подхватывает
``$HERMES_HOME/.env`` как gateway, находит плагин через обычное обнаружение
(``discover_plugins``), биндит сессию тестового сотрудника и вызывает инструменты
через ``registry.dispatch`` — то есть тем же путём, что и агент.

    python harness.py publish "текст поста"   # создать пост от tg 111 «Ира»
    python harness.py edit 131 "новый текст"  # заменить текст
    python harness.py delete 131              # снять пост
    python harness.py whoami                  # имя/роль из staff
    python harness.py tools                   # что видит агент в telegram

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
            result = registry.dispatch("publish_post", {"text": text})
            match = re.search(r"#(\d+)", str(result))
            print("publish_post:", result)
            print("post_id:", match.group(1) if match else None)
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
