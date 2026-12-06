"""Обработчики лички: deep-link, запись игрока в один шаг, отмена."""

from __future__ import annotations

import logging
import re
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.api import ApiClient, ApiError
from bot.config import Settings
from bot.schedule import schedule_text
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
    GREETING,
    NICK_TAKEN,
    REGISTER_FAILED,
    confirmation_text,
    event_text,
    looks_like_nick,
    seat_suffix,
)

log = logging.getLogger("bot.handlers")

CANCEL_WORDS = ("не смогу", "не смогу прийти", "отмена")
DEEP_LINK_RE = re.compile(r"e_(\d+)")
# Команды расписания: английские варианты и русская раскладка.
SCHEDULE_COMMANDS = ("games", "schedule", "игры")


class Reg(StatesGroup):
    """Состояния диалога записи в личке: только вопрос о нике.

    Время прибытия и гостей бот не спрашивает — их вносит админ через API.
    """

    waiting_name = State()


def join_keyboard(event_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Записаться", callback_data=f"join:{event_id}")]
        ]
    )


def _event_id_from_raw(raw: str | None) -> int | None:
    if not raw:
        return None
    match = DEEP_LINK_RE.fullmatch(raw.strip())
    return int(match.group(1)) if match else None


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
) -> None:
    """Единственное сообщение после записи: дата, время, место и /cancel."""
    if event is None:
        try:
            event = await api.get_event(event_id)
        except ApiError:
            log.warning("подтверждение: событие %s недоступно, текст без деталей", event_id)
            event = {}
    await message.answer(confirmation_text(event, settings.app_tz))


async def on_start(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    api: ApiClient,
    settings: Settings,
) -> None:
    """Без payload — приветствие; с payload ``e_<id>`` — карточка события."""
    await state.clear()
    if not command.args:
        await message.answer(GREETING)
        return

    event_id = _event_id_from_raw(command.args)
    if event_id is None:
        await message.answer(BAD_DEEP_LINK)
        return

    try:
        event = await api.get_event(event_id)
    except ApiError as exc:
        await message.answer(EVENT_NOT_FOUND if exc.status_code == 404 else API_UNAVAILABLE)
        return

    await state.update_data(event_id=event_id)
    text = event_text(event, settings.app_tz)
    if str(event.get("status")) == "published":
        await message.answer(text, reply_markup=join_keyboard(event_id))
    else:
        await message.answer(f"{text}\n\nЗапись сейчас недоступна.")


async def on_games(message: Message, api: ApiClient, settings: Settings) -> None:
    """«/games», «/schedule», «/игры»: расписание недели в личке.

    События берутся из API (окно по умолчанию — неделя от текущего момента),
    ссылка на пост строится по username канала и message_id публикации.
    """
    user = message.from_user
    try:
        data = await api.schedule(tg_id=user.id if user is not None else None)
    except ApiError:
        await message.answer(API_UNAVAILABLE)
        return
    await message.answer(schedule_text(data.get("items"), settings.app_tz))


async def on_stats(message: Message, command: CommandObject, api: ApiClient) -> None:
    """«/stats» — своя статистика в личке; аргумент — период.

    Без аргумента показываем 30 дней и кнопки «7 дней», «30 дней», «Всё время»;
    с аргументом (``/stats 30``) — только текст, без кнопок. tg_id берётся из
    сообщения: чужие профили бот не запрашивает.
    """
    user = message.from_user
    if user is None:
        return
    key = parse_period(command.args)
    text, keyboard = await stats_answer(api, user.id, key or STATS_DEFAULT)
    if key is None and keyboard is not None:
        await message.answer(text, reply_markup=keyboard)
    else:
        await message.answer(text)


async def on_stats_period(callback: CallbackQuery, api: ApiClient) -> None:
    """Кнопка периода: пересчитать статистику за выбранное окно."""
    await callback.answer()
    target = callback.message
    user = callback.from_user
    if target is None or user is None:
        return
    raw = str(callback.data or "").split(":", 1)[-1]
    key = parse_period(raw) or STATS_DEFAULT
    text, keyboard = await stats_answer(api, user.id, key)
    await target.answer(text, reply_markup=keyboard)


async def on_join(
    callback: CallbackQuery, state: FSMContext, api: ApiClient, settings: Settings
) -> None:
    """Кнопка «Записаться»: регистрация сразу, известного игрока не дублируем."""
    await callback.answer()
    target = callback.message
    if target is None:
        return
    raw = str(callback.data or "")
    try:
        event_id = int(raw.split(":", 1)[1])
    except (IndexError, ValueError):
        await target.answer(BAD_DEEP_LINK)
        return

    user = callback.from_user
    try:
        event = await api.get_event(event_id)
    except ApiError as exc:
        await target.answer(EVENT_NOT_FOUND if exc.status_code == 404 else API_UNAVAILABLE)
        return
    if str(event.get("status")) != "published":
        await target.answer("Запись на это событие закрыта.")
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
        # Ник уже привязан к tg_id: сразу подтверждение, вопросов нет.
        await _confirm(target, api, settings, event_id, event)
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
        await message.answer(GREETING)
        return

    player: dict[str, Any] = {"tg_id": message.from_user.id}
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
            message.from_user.id,
            event_id,
            brief,
        )
    await state.set_state(None)
    await state.update_data(event_id=event_id, reg_id=reg.get("id"))
    await _confirm(message, api, settings, event_id, None)


async def _cancel(message: Message, args: str | None, state: FSMContext, api: ApiClient) -> None:
    data = await state.get_data()
    from_args = _event_id_from_raw(args)
    event_id = from_args or data.get("event_id")
    if not isinstance(event_id, int):
        await message.answer(CANCEL_ASK_EVENT)
        return

    reg_id = data.get("reg_id")
    if from_args is not None and from_args != data.get("event_id"):
        # /cancel e_<id> про другое событие: reg_id из состояния к нему не относится.
        reg_id = None
    created_probe = False
    if not isinstance(reg_id, int):
        # API не отдаёт tg_id участников: идемпотентный POST находит запись по tg_id.
        # Подсказку имени не шлём — иначе проба создала бы игроку ник из профиля.
        try:
            reg, created_probe = await api.register(
                event_id,
                player={"tg_id": message.from_user.id},
                kind="registered",
                source="bot_dm",
            )
        except ApiError as exc:
            await message.answer(CANCEL_NOTHING if exc.status_code == 404 else CANCEL_FAILED)
            return
        reg_id = reg.get("id")

    if not isinstance(reg_id, int):
        await state.clear()
        await message.answer(CANCEL_NOTHING)
        return

    try:
        await api.cancel_registration(event_id, reg_id)
    except ApiError as exc:
        await state.clear()
        await message.answer(CANCEL_NOTHING if exc.status_code == 404 else CANCEL_FAILED)
        return

    await state.clear()
    await message.answer(CANCEL_NOTHING if created_probe else CANCEL_DONE)
    log.info("cancel: tg_id=%s event=%s reg=%s", message.from_user.id, event_id, reg_id)


async def on_cancel(
    message: Message, command: CommandObject, state: FSMContext, api: ApiClient
) -> None:
    await _cancel(message, command.args, state, api)


async def on_cannot_come(message: Message, state: FSMContext, api: ApiClient) -> None:
    await _cancel(message, None, state, api)


async def on_other(message: Message) -> None:
    await message.answer(
        "Не понял. Откройте анонс и нажмите «Записаться» или пришлите /start."
    )


def build_router() -> Router:
    """Свежий роутер на каждый Dispatcher (aiogram запрещает переиспользование)."""
    router = Router(name="public")
    router.message.register(on_start, CommandStart())
    # Расписание — только в личке; регистрируем до шагов записи, чтобы команда
    # не попадала в обработчик «пришлите имя».
    router.message.register(
        on_games,
        Command(*SCHEDULE_COMMANDS, ignore_case=True),
        F.chat.type == "private",
    )
    # Статистика — только своя и только в личке; команда идёт до шагов записи.
    router.message.register(
        on_stats, Command("stats", ignore_case=True), F.chat.type == "private"
    )
    router.callback_query.register(on_stats_period, F.data.startswith("stats:"))
    router.callback_query.register(on_join, F.data.startswith("join:"))
    router.message.register(on_cancel, Command("cancel"))
    router.message.register(on_cannot_come, F.text.lower().in_(CANCEL_WORDS))
    router.message.register(on_name, Reg.waiting_name, F.text)
    router.message.register(on_other, F.text)
    return router
