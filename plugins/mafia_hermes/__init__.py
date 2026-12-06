"""Плагин «мафия» для админ-бота Hermes: инструменты клуба.

Инструменты публикуют посты, ведут события, записи и результаты, показывают
whoami. Автор каждого действия берётся из сессии Hermes (``HERMES_SESSION_USER_ID``)
и уходит в API заголовком ``X-Actor-Tg-Id`` — параметра ``author`` у инструментов
нет вообще, подменить автора промптом нельзя.

Плагин ставится копированием каталога в ``$HERMES_HOME/plugins/`` профиля
контейнера (см. ``docs/runbook.md``).
"""

from __future__ import annotations

import logging

from .tools import TOOLS

logger = logging.getLogger(__name__)

# Имя набора инструментов: по нему плагин включается в platform_toolsets.
TOOLSET = "mafia_hermes"


def register(ctx) -> None:
    """Зарегистрировать инструменты мафии (вызывает загрузчик Hermes)."""
    for name, schema, handler, emoji in TOOLS:
        ctx.register_tool(
            name=name,
            toolset=TOOLSET,
            schema=schema,
            handler=handler,
            description=schema["description"],
            emoji=emoji,
        )
    logger.info("mafia_hermes: зарегистрировано инструментов — %d", len(TOOLS))
