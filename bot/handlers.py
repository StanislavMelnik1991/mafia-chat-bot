"""Обработчики лички: кнопочные экраны меню, запись игрока и отмена.

Навигация — inline-кнопки: главное меню → расписание с играми-кнопками →
карточка игры. Callback-экраны правят текущее сообщение; «message is not
modified» глотается молча, прочие сбои редактирования уходят новым сообщением
с тем же экраном. Команды остаются алиасами и открывают те же экраны.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.api import ApiClient, ApiError
from bot.config import Settings
from bot.menu import (
    DEFAULT_ORIGIN,
    ORIGIN_MENUS,
    back_only,
    game_screen,
    main_screen,
    regs_screen,
    schedule_screen,
    stats_keyboard,
)
from bot.stats import STATS_DEFAULT, parse_period, stats_answer
from bot.texts import (
    ALREADY_REGISTERED,
    API_UNAVAILABLE,
    ASK_NAME,
    BAD_DEEP_LINK,
    CANCEL_ASK_EVENT,
    CANCEL_DONE,
    CANCEL_FAILED,
    CANCEL_NOTHING,
    EVENT_NOT_FOUND,
    GAME_CLOSED,
    GROUP_ONLY_DM,
    NICK_TAKEN,
    REGISTER_FAILED,
    confirmation_text,
    looks_like_nick,
    seat_suffix,
)

log = logging.getLogger("bot.handlers")

CANCEL_WORDS = ("не смогу", "не смогу прийти", "отмена")
DEEP_LINK_RE = re.compile(r"e_(\d+)")
# Команды расписания: английские варианты и русская раскладка.
SCHEDULE_COMMANDS = ("games", "schedule", "игры")
MENU_MAIN = "menu:main"
MENU_SCHEDULE = "menu:schedule"
MENU_REGS = "menu:regs"
MENU_STATS = "menu:stats"
GAME_PREFIX = "game:"
JOIN_PREFIX = "join:"
CANCEL_PREFIX = "cancel:"
STATS_PREFIX = "stats:"

# Бот держат админом в группе, а Telegram отдаёт админам весь текст чата мимо
# privacy: любой текст в группе доходил до on_other. Все текстовые ответы —
# только в личке; кнопки в группе уводят игрока в личный чат.
IN_PRIVATE = F.chat.type == "private"
IN_GROUP = F.message.chat.type.in_({"group", "supergroup", "channel"})
IN_PRIVATE_CB = F.message.chat.type == "private"


class Reg(StatesGroup):
    """Состояния диалога записи в личке: только вопрос о нике.

    Время прибытия и гостей бот не спрашивает — их вносит админ через API.
    """

    waiting_name = State()


def _event_id_from_raw(raw: str | None) -> int | None:
    if not raw:
        return None
    match = DEEP_LINK_RE.fullmatch(raw.strip())
    return int(match.group(1)) if match else None


def _parse_event_origin(raw: str) -> tuple[int, str] | None:
    """Разбирает ``game:<id>:<origin>`` / ``cancel:<id>:<origin>``."""
    parts = raw.split(":")
    if len(parts) != 3 or parts[2] not in ORIGIN_MENUS or not parts[1].isdigit():
        return None
    return int(parts[1]), parts[2]


def _parse_event_id(raw: str) -> int | None:
    """Разбирает ``join:<id>``."""
    parts = raw.split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        return None
    return int(parts[1])


async def _ack(callback: CallbackQuery) -> None:
    """Гасит «часики» у кнопки; сбой ответа не мешает показать экран."""
    try:
        await callback.answer()
    except TelegramAPIError as exc:  # noqa: BLE001 - подтверждение не критично
        log.debug("answerCallbackQuery: %s", type(exc).__name__)


async def _show(
    callback: CallbackQuery, text: str, keyboard: InlineKeyboardMarkup
) -> None:
    """Правит текущее сообщение экраном; «не изменено» — молча, прочее — новым."""
    target = callback.message
    if target is None:
        return
    try:
        await target.edit_text(text, reply_markup=keyboard)
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return
        log.info("экран не отредактирован (%s): шлём новым сообщением", str(exc)[:120])
        await target.answer(text, reply_markup=keyboard)
    except TelegramAPIError as exc:
        log.warning(
            "экран не отредактирован (%s): шлём новым сообщением", type(exc).__name__
        )
        await target.answer(text, reply_markup=keyboard)


async def _week_events(api: ApiClient, tg_id: int | None) -> list[dict[str, Any]] | None:
    """События окна недели для игрока; None — API недоступен."""
    try:
        data = await api.schedule(tg_id=tg_id)
    except ApiError:
        return None
    items = data.get("items")
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


async def _place(api: ApiClient, event_id: int, reg_id: Any) -> int | None:
    """Место = seat_no из API, иначе позиция в списке участников."""
    if not isinstance(reg_id, int):
        return None
    try:
        data = await api.get_participants(event_id)
    except ApiError:
        return None
    items = data.get("items")
    if not isinstance(items, list):
        return None
    for index, item in enumerate(items, start=1):
        if isinstance(item, dict) and item.get("id") == reg_id:
            seat = item.get("seat_no")
            return int(seat) if seat else index
    return None


async def _confirm(
    message: Message,
    api: ApiClient,
    settings: Settings,
    event_id: int,
    event: dict[str, Any] | None,
) -> dict[str, Any]:
    """Единственное сообщение после записи: дата, время, место и что дальше."""
    if event is None:
        try:
            event = await api.get_event(event_id)
        except ApiError:
            log.warning("подтверждение: событие %s недоступно, текст без деталей", event_id)
            event = {}
    await message.answer(confirmation_text(event, settings.app_tz))
    return event


async def _send_game(
    message: Message,
    api: ApiClient,
    settings: Settings,
    event_id: int,
    origin: str,
    *,
    registered: bool | None = None,
) -> None:
    """Карточка игры новым сообщением (команды и deep-link)."""
    try:
        event = await api.get_event(event_id)
    except ApiError as exc:
        await message.answer(EVENT_NOT_FOUND if exc.status_code == 404 else API_UNAVAILABLE)
        return
    text, keyboard = game_screen(event, settings.app_tz, origin, registered=registered)
    await message.answer(text, reply_markup=keyboard)


async def on_start(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    api: ApiClient,
    settings: Settings,
) -> None:
    """Без payload — главное меню; с payload ``e_<id>`` — карточка игры."""
    await state.clear()
    if not command.args:
        text, keyboard = main_screen()
        await message.answer(text, reply_markup=keyboard)
        return

    event_id = _event_id_from_raw(command.args)
    if event_id is None:
        await message.answer(BAD_DEEP_LINK)
        return

    await state.update_data(event_id=event_id)
    await _send_game(message, api, settings, event_id, DEFAULT_ORIGIN)


async def on_games(message: Message, api: ApiClient, settings: Settings) -> None:
    """«/games», «/schedule», «/игры»: экран расписания с играми-кнопками."""
    user = message.from_user
    items = await _week_events(api, user.id if user is not None else None)
    if items is None:
        await message.answer(API_UNAVAILABLE)
        return
    text, keyboard = schedule_screen(items, settings.app_tz)
    await message.answer(text, reply_markup=keyboard)


async def on_stats(message: Message, command: CommandObject, api: ApiClient) -> None:
    """«/stats» [период] — экран статистики с рядом периодов и «← Назад».

    tg_id берётся из сообщения: чужие профили бот не запрашивает.
    """
    user = message.from_user
    if user is None:
        return
    key = parse_period(command.args) or STATS_DEFAULT
    text, base = await stats_answer(api, user.id, key)
    await message.answer(text, reply_markup=stats_keyboard(base))


async def on_stats_period(callback: CallbackQuery, api: ApiClient) -> None:
    """Кнопка периода: пересчитать статистику и перерисовать текущий экран."""
    await _ack(callback)
    user = callback.from_user
    if user is None:
        return
    key = parse_period(str(callback.data or "").split(":", 1)[-1]) or STATS_DEFAULT
    text, base = await stats_answer(api, user.id, key)
    await _show(callback, text, stats_keyboard(base))


async def on_menu_main(callback: CallbackQuery) -> None:
    """Экран «Меню клуба»."""
    await _ack(callback)
    text, keyboard = main_screen()
    await _show(callback, text, keyboard)


async def on_menu_schedule(callback: CallbackQuery, api: ApiClient, settings: Settings) -> None:
    """Экран расписания: игры окна недели кнопками."""
    await _ack(callback)
    user = callback.from_user
    items = await _week_events(api, user.id if user is not None else None)
    if items is None:
        await _show(callback, API_UNAVAILABLE, back_only())
        return
    text, keyboard = schedule_screen(items, settings.app_tz)
    await _show(callback, text, keyboard)


async def on_menu_regs(callback: CallbackQuery, api: ApiClient, settings: Settings) -> None:
    """Экран «Мои записи»: только события с активной записью игрока."""
    await _ack(callback)
    user = callback.from_user
    items = await _week_events(api, user.id if user is not None else None)
    if items is None:
        await _show(callback, API_UNAVAILABLE, back_only())
        return
    text, keyboard = regs_screen(items, settings.app_tz)
    await _show(callback, text, keyboard)


async def on_menu_stats(callback: CallbackQuery, api: ApiClient) -> None:
    """Экран статистики из главного меню: окно по умолчанию."""
    await _ack(callback)
    user = callback.from_user
    if user is None:
        return
    text, base = await stats_answer(api, user.id, STATS_DEFAULT)
    await _show(callback, text, stats_keyboard(base))


async def on_game(callback: CallbackQuery, api: ApiClient, settings: Settings) -> None:
    """Карточка игры: событие из API, кнопка записи и возврат по origin."""
    parsed = _parse_event_origin(str(callback.data or ""))
    await _ack(callback)
    if parsed is None:
        return
    event_id, origin = parsed
    try:
        event = await api.get_event(event_id)
    except ApiError as exc:
        text = EVENT_NOT_FOUND if exc.status_code == 404 else API_UNAVAILABLE
        await _show(callback, text, back_only(to=ORIGIN_MENUS[origin]))
        return
    text, keyboard = game_screen(event, settings.app_tz, origin)
    await _show(callback, text, keyboard)


async def _cancel_player_registration(api: ApiClient, event_id: int, tg_id: int) -> str:
    """Отменяет активную запись игрока; возвращает текст исхода для карточки.

    API не отдаёт tg_id участников: идемпотентный POST находит запись по tg_id.
    Если записи не было, проба её создаёт — тут же удаляем, чтобы не оставить
    игрока записанным.
    """
    try:
        reg, created = await api.register(
            event_id,
            player={"tg_id": tg_id},
            kind="registered",
            source="bot_dm",
        )
    except ApiError as exc:
        return CANCEL_NOTHING if exc.status_code == 404 else CANCEL_FAILED
    reg_id = reg.get("id")
    if not isinstance(reg_id, int):
        return CANCEL_NOTHING
    try:
        await api.cancel_registration(event_id, reg_id)
    except ApiError as exc:
        return CANCEL_NOTHING if exc.status_code == 404 else CANCEL_FAILED
    return CANCEL_NOTHING if created else CANCEL_DONE


async def on_cancel_registration(
    callback: CallbackQuery, state: FSMContext, api: ApiClient, settings: Settings
) -> None:
    """Кнопка «Отменить запись»: DELETE и карточка с итогом и «Записаться»."""
    parsed = _parse_event_origin(str(callback.data or ""))
    await _ack(callback)
    if parsed is None:
        return
    event_id, origin = parsed
    user = callback.from_user
    try:
        event = await api.get_event(event_id)
    except ApiError as exc:
        text = EVENT_NOT_FOUND if exc.status_code == 404 else API_UNAVAILABLE
        await _show(callback, text, back_only(to=ORIGIN_MENUS[origin]))
        return
    status = await _cancel_player_registration(
        api, event_id, user.id if user is not None else 0
    )
    await state.clear()
    text, keyboard = game_screen(
        event, settings.app_tz, origin, status=status, registered=False
    )
    await _show(callback, text, keyboard)
    log.info("cancel: tg_id=%s event=%s (%s)", user.id if user else None, event_id, status)


async def on_join(
    callback: CallbackQuery, state: FSMContext, api: ApiClient, settings: Settings
) -> None:
    """Кнопка «Записаться»: регистрация сразу, известного игрока не дублируем."""
    await _ack(callback)
    target = callback.message
    if target is None:
        return
    event_id = _parse_event_id(str(callback.data or ""))
    if event_id is None:
        await target.answer(BAD_DEEP_LINK)
        return

    user = callback.from_user
    if user is None:
        return
    try:
        event = await api.get_event(event_id)
    except ApiError as exc:
        await target.answer(EVENT_NOT_FOUND if exc.status_code == 404 else API_UNAVAILABLE)
        return
    if str(event.get("status")) != "published":
        await target.answer(GAME_CLOSED)
        return

    # Подсказку из профиля Telegram не отправляем: иначе новый игрок сразу
    # получил бы ник из first_name, и вопрос «как вас записать» не задался бы
    # ни разу. Идентичность — только tg_id, ник игрок выбирает сам.
    identity: dict[str, Any] = {"tg_id": user.id}
    try:
        reg, created = await api.register(
            event_id, player=identity, kind="registered", source="bot_dm"
        )
    except ApiError as exc:
        await target.answer(API_UNAVAILABLE if exc.status_code >= 500 else REGISTER_FAILED)
        return

    if not created:
        place = await _place(api, event_id, reg.get("id"))
        await target.answer(ALREADY_REGISTERED.format(seat=seat_suffix(place)))
        log.info("deep-link: повторная запись tg_id=%s event=%s", user.id, event_id)
        return

    # Данные события/регистрации нужны /cancel без аргументов: состояние шага
    # не включаем, но data оставляем.
    await state.set_state(None)
    await state.update_data(event_id=event_id, reg_id=reg.get("id"))

    brief = reg.get("player")
    brief = brief if isinstance(brief, dict) else {}
    if bool(brief.get("has_nick")):
        # Ник уже привязан к tg_id: сразу подтверждение и карточка, вопросов нет.
        event = await _confirm(target, api, settings, event_id, event)
        card, keyboard = game_screen(
            event, settings.app_tz, DEFAULT_ORIGIN, registered=True
        )
        await target.answer(card, reply_markup=keyboard)
        log.info(
            "deep-link: tg_id=%s event=%s ник известен, подтверждение отправлено",
            user.id,
            event_id,
        )
        return

    await state.set_state(Reg.waiting_name)
    await target.answer(ASK_NAME)


async def on_name(
    message: Message, state: FSMContext, api: ApiClient, settings: Settings
) -> None:
    """Ответ на «как вас записать»: ник или имя, затем подтверждение записи."""
    text = (message.text or "").strip()
    if not text:
        await message.answer(ASK_NAME)
        return
    data = await state.get_data()
    event_id = data.get("event_id")
    if not isinstance(event_id, int):
        await state.clear()
        text, keyboard = main_screen()
        await message.answer(text, reply_markup=keyboard)
        return

    user = message.from_user
    player: dict[str, Any] = {"tg_id": user.id if user is not None else 0}
    if looks_like_nick(text):
        player["nick"] = text
    else:
        player["name"] = text

    try:
        reg, _created = await api.register(event_id, player=player, source="bot_dm")
    except ApiError as exc:
        if exc.status_code == 409:
            await message.answer(NICK_TAKEN)
        elif exc.status_code == 422:
            await message.answer(REGISTER_FAILED)
        else:
            await message.answer(API_UNAVAILABLE)
        return

    brief = reg.get("player")
    if isinstance(brief, dict) and not brief.get("has_nick"):
        # Ник должен осесть на players по tg_id: иначе на следующем событии
        # спросим ещё раз. Сигнал в лог — повод разобраться с API.
        log.warning(
            "ник не сохранился на игроке tg_id=%s event=%s: %s",
            player["tg_id"],
            event_id,
            brief,
        )
    await state.set_state(None)
    await state.update_data(event_id=event_id, reg_id=reg.get("id"))
    event = await _confirm(message, api, settings, event_id, None)
    if isinstance(event.get("id"), int):
        # Карточка после подтверждения: запись видна кнопкой «Отменить запись».
        card, keyboard = game_screen(
            event, settings.app_tz, DEFAULT_ORIGIN, registered=True
        )
        await message.answer(card, reply_markup=keyboard)


async def _cancel(
    message: Message, args: str | None, state: FSMContext, api: ApiClient
) -> None:
    """Прежняя отмена по состоянию: ``/cancel e_<id>`` и слова «не смогу»."""
    data = await state.get_data()
    from_args = _event_id_from_raw(args)
    event_id = from_args or data.get("event_id")
    if not isinstance(event_id, int):
        await message.answer(CANCEL_ASK_EVENT)
        return

    user = message.from_user
    reg_id = data.get("reg_id")
    if from_args is not None and from_args != data.get("event_id"):
        # /cancel e_<id> про другое событие: reg_id из состояния к нему не относится.
        reg_id = None
    await state.clear()

    if isinstance(reg_id, int):
        try:
            await api.cancel_registration(event_id, reg_id)
        except ApiError as exc:
            await message.answer(CANCEL_NOTHING if exc.status_code == 404 else CANCEL_FAILED)
            return
        await message.answer(CANCEL_DONE)
        log.info(
            "cancel: tg_id=%s event=%s reg=%s",
            user.id if user is not None else None,
            event_id,
            reg_id,
        )
        return

    status = await _cancel_player_registration(
        api, event_id, user.id if user is not None else 0
    )
    await message.answer(status)
    log.info(
        "cancel: tg_id=%s event=%s (%s)",
        user.id if user is not None else None,
        event_id,
        status,
    )


async def on_cancel(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    api: ApiClient,
    settings: Settings,
) -> None:
    """«/cancel» без аргумента — экран «Мои записи»; с ``e_<id>`` — отмена."""
    if not command.args:
        user = message.from_user
        items = await _week_events(api, user.id if user is not None else None)
        if items is None:
            await message.answer(API_UNAVAILABLE)
            return
        text, keyboard = regs_screen(items, settings.app_tz)
        await message.answer(text, reply_markup=keyboard)
        return
    await _cancel(message, command.args, state, api)


async def on_cannot_come(message: Message, state: FSMContext, api: ApiClient) -> None:
    await _cancel(message, None, state, api)


async def on_other(message: Message) -> None:
    await message.answer(
        "Не понял. Пришлите /start — покажу меню клуба, или откройте анонс и "
        "нажмите «Записаться»."
    )


def _callback_event_id(raw: str) -> int | None:
    """Номер события из данных кнопки: ``join:7``, ``game:7:menu``, ``menu:*``."""
    parsed = _parse_event_origin(raw)
    if parsed is not None:
        return parsed[0]
    return _parse_event_id(raw)


async def on_group_callback(callback: CallbackQuery) -> None:
    """Кнопка нажата в группе или канале: уводим игрока в личный чат с ботом.

    В группе бот молчит, но кнопки анонса там живые. Регистрировать прямо в
    чате группы нельзя — вопрос о нике и подтверждение попали бы в общий чат.
    ``answer(url=...)`` открывает ссылку только нажавшему, без сообщения в чат.
    """
    event_id = _callback_event_id(str(callback.data or ""))
    username = ""
    try:
        me = await callback.bot.me()
    except TelegramAPIError as exc:
        log.debug("getMe для кнопки в группе: %s", type(exc).__name__)
        me = None
    if me is not None:
        username = me.username or ""
    url = f"https://t.me/{username}" if username else ""
    if url and event_id is not None:
        url = f"{url}?start=e_{event_id}"
    try:
        if url:
            await callback.answer(url=url)
        else:
            await callback.answer(GROUP_ONLY_DM, show_alert=True)
    except TelegramAPIError as exc:
        log.debug("кнопка в группе не открыта: %s", type(exc).__name__)


def build_router() -> Router:
    """Свежий роутер на каждый Dispatcher (aiogram запрещает переиспользование)."""
    router = Router(name="public")
    router.message.register(on_start, CommandStart(), IN_PRIVATE)
    # Расписание — только в личке; регистрируем до шагов записи, чтобы команда
    # не попадала в обработчик «пришлите имя».
    router.message.register(
        on_games,
        Command(*SCHEDULE_COMMANDS, ignore_case=True),
        IN_PRIVATE,
    )
    # Статистика — только своя и только в личке; команда идёт до шагов записи.
    router.message.register(on_stats, Command("stats", ignore_case=True), IN_PRIVATE)
    router.message.register(on_cancel, Command("cancel"), IN_PRIVATE)
    router.message.register(on_cannot_come, F.text.lower().in_(CANCEL_WORDS), IN_PRIVATE)
    router.callback_query.register(on_menu_main, F.data == MENU_MAIN, IN_PRIVATE_CB)
    router.callback_query.register(on_menu_schedule, F.data == MENU_SCHEDULE, IN_PRIVATE_CB)
    router.callback_query.register(on_menu_regs, F.data == MENU_REGS, IN_PRIVATE_CB)
    router.callback_query.register(on_menu_stats, F.data == MENU_STATS, IN_PRIVATE_CB)
    router.callback_query.register(on_game, F.data.startswith(GAME_PREFIX), IN_PRIVATE_CB)
    router.callback_query.register(
        on_cancel_registration, F.data.startswith(CANCEL_PREFIX), IN_PRIVATE_CB
    )
    router.callback_query.register(on_join, F.data.startswith(JOIN_PREFIX), IN_PRIVATE_CB)
    router.callback_query.register(
        on_stats_period, F.data.startswith(STATS_PREFIX), IN_PRIVATE_CB
    )
    # Кнопки анонса нажаты в группе: в личку, а не регистрация в общем чате.
    router.callback_query.register(on_group_callback, IN_GROUP)
    router.message.register(on_name, Reg.waiting_name, F.text, IN_PRIVATE)
    router.message.register(on_other, F.text, IN_PRIVATE)
    return router
