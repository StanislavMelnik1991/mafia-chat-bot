# mafia-chat-bot

Каркас сервиса для чат-бота игры «Мафия»: FastAPI + PostgreSQL 16 + Alembic.
Срез A — доменное ядро (события, участники: игрок / гость / аноним, очередь
публикаций) и публичный Telegram-бот (aiogram 3) в личке и в канале.

## Срез A: что умеет

Проверено на живом канале `@drani4ak_test_chennel` (бот — администратор канала).

**Умеет**

* создавать событие через внутренний API: дата/время (начало и конец) в часовом
  поясе площадки, формат (`sport`/`semisport`/`city`), ведущие, число столов
  (`tables_count`) и размер стола (`capacity`), призыв (`cta_text`);
* публиковать событие в канал одной командой `POST /api/events/{id}/publish`:
  один пост в стиле клуба — шапка (дата, время, формат, ведущие), нумерованные
  списки столов с пустыми местами, призыв и кнопка «Записаться»
  (deep-link `https://t.me/<бот>?start=e_<id>`); отдельного анонса больше нет;
* записывать через API трёх типов участников: зарегистрированный игрок
  (`tg_id`), гость (`guest_of_tg_id` пригласившего, в посте `+1` / `+1 (Имя)`)
  и аноним («Аноним N», без профиля). Гостя и время прибытия вносит администратор
  через API — бот в личке их не спрашивает и гостей не создаёт;
* хранить номер стола (`table_no`) и время прибытия (`arrival_time`, `HH:MM`):
  в посте строка выглядит как `8. Мелисса 19:30`;
* идемпотентно повторять запись того же `tg_id` (`200`, без дубля), отменять
  запись статусом `cancelled` (история остаётся);
* обновлять пост «участники» после каждой записи/отмены: окно склейки 1.5 с,
  поллер раз в 1 с, фактическая задержка 1.5–2.5 с (правило ≤3 с);
* канонизировать ники (`nick_slug`: NFKC, гомоглифы, транслитерация), занятый
  ник → `409`; ник спрашивается у игрока один раз — дальше бот узнаёт его по
  `tg_id` (ответ регистрации несёт `player.has_nick`);
* вести очередь `outbox` в БД: `pending → sent/failed`, `message_id` пишется в
  `publications`, повторный `publish` не плодит посты;
* переживать падение `api`: бот не умирает, продолжает поллинг и догоняет
  очередь после подъёма API;
* рендерить посты на сервере с лимитом 4000 символов («…и ещё N»);
* отдавать расписание ближайшей недели: `GET /api/events` (окно `from`/`to`,
  сортировка по старту, `registered` для `tg_id`, публикации с `username`) и
  команды бота в личке `/games`, `/schedule`, `/игры` — дата, время, формат,
  ведущие, ссылка `https://t.me/<канал>/<message_id>` и отметка «вы записаны»
  (без поста — «пост готовится»), пусто — «На ближайшую неделю игр пока нет.»;
* отвечать в личке: `/start`, `/start e_<id>`, кнопка «Записаться» — запись в
  один шаг (вопрос о нике только новому игроку, затем одно подтверждение),
  `/cancel` / `/cancel e_<id>` / «Не смогу»; гостей и время прибытия бот не
  спрашивает — их вносит администратор через API;
* показывать игроку его статистику: `GET /api/players/{tg_id}/stats` (окно
  `from`/`to`, игры, победы, роли, партии с баллами, средний доп. балл и всего
  баллов; гости и анонимы не считаются) и команду `/stats` в личке — кнопки
  «7 дней», «30 дней», «Всё время» или `/stats 30` без кнопок;
* молчать в группе: в группе бот — админ, и Telegram отдаёт админам весь текст
  чата мимо privacy, поэтому все текстовые ответы (`/start`, `/cancel`, «не смогу»,
  «не понял») зарегистрированы только для лички; кнопки анонса, нажатые в группе
  или канале, открывают игроку личный чат с ботом (`answerCallbackQuery(url=…)`)
  и ничего не пишут в общий чат;
* публиковать посты свободным текстом без шаблона и рендера: `POST /api/posts`
  (автор фиксируется), править сообщение `PUT /api/posts/{id}` (дебаунс, ≤3 с) и
  снимать `DELETE /api/posts/{id}` (идемпотентно); список с автором и ссылкой —
  `GET /api/posts?from&to&author_tg_id`;
* принимать обложки события и контент-поста: `POST /api/media` (JPEG/PNG/WebP по
  магическим байтам, ≤10 МиБ, дедуп по sha256), `POST /api/events/{id}/cover`
  загрузкой одной операцией и `DELETE /api/events/{id}/cover` — только у
  черновика. Файл лежит на общем томе `media` (`MEDIA_ROOT`), в outbox едет
  `payload.photo = {media_id, path}`, и бот отправляет фото с подписью или
  отдельным сообщением.

**Не умеет (честно)**

* нет планировщика: посты уходят сразу после `publish`/регистрации, отложенной
  публикации и авто-закрытия записи нет;
* нет ретраев с backoff: после трёх неудачных попыток строка `outbox` уходит в
  `failed` и ждёт ручного разбора (`docs/runbook.md`, §8);
* нет веб-админки и авторизации пользователей — только внутренний API под
  `X-Admin-Token`;
* нет рейтинга, оплат и уведомлений о старте события;
* `topic_id` (ветки форума) поддержан схемой, но на живом форуме не проверялся;
* публикация проверена на канале; группы/несколько целей сразу — не проверялись;
* пост «участники» показывает имя, зафиксированное на момент записи: смена ника
  в профиле не переписывает уже прошедшие события.

Операционные команды — в [`docs/runbook.md`](docs/runbook.md).

## Что внутри

| Путь | Назначение |
| --- | --- |
| `docker-compose.yml` | сервисы `db` (postgres:16-alpine), `api` (python:3.13-slim) и `bot`, healthcheck'и |
| `Dockerfile`, `docker-entrypoint.sh` | сборка api, `alembic upgrade head` перед стартом uvicorn |
| `app/main.py` | FastAPI-приложение, `GET /health` (проверяет БД) |
| `app/api.py` | внутренний API `/api/*` (заголовок `X-Admin-Token`) |
| `app/models.py` | доменные модели: targets, events, players, registrations, publications, content_posts, media, outbox |
| `app/services.py` | правила домена: регистрация, публикация, дебаунс outbox |
| `app/render.py` | рендер поста клуба: `players_text` — шапка, столы, призыв (лимит 4000) |
| `app/nicks.py` | канонизация ников в `nick_slug` |
| `app/schemas.py` | pydantic-схемы запросов и ответов |
| `app/security.py` | проверка `X-Admin-Token` против `ADMIN_API_TOKEN` |
| `app/db.py` | async-движок SQLAlchemy 2 + asyncpg, `Base`, `check_db()` |
| `app/config.py` | настройки из переменных окружения (pydantic-settings) |
| `migrations/` | Alembic: `0001_initial`, `0002_domain`, `0003_club_style`, `0004_target_username`, `0005_accounting`, `0006_actors`, `0007_content_posts`, `0008_readonly`, `0009_media` |
| `bot/` | публичный бот: aiogram 3, httpx-клиент API, outbox-поллер (`python -m bot`) |
| `tests/` | pytest: health, API домена и расписания, ограничения схемы, рендер, ники, бот на respx-моках |
| `docs/runbook.md` | операционка: поднять, создать событие, очередь, откат, 401/403 Telegram |
| `docs/admin-contour.md` | эксплуатация админ-контура: добавить сотрудника (пейринг), выпуск и отзыв токена, публикация и откат поста, матрица прав |
| `.github/workflows/ci.yml` | CI: ruff + alembic + pytest на postgres-сервисе |

## Быстрый старт

```bash
cp .env.example .env        # один раз, заполнить токены позже
make up                     # docker compose up -d --build
curl -fsS http://127.0.0.1:8080/health
# {"status":"ok","db":"ok"}
```

Наружу публикуется только `127.0.0.1:8080` → api. Порт БД наружу не проброшен.

## Команды

```bash
make up        # собрать и поднять db + api
make down      # остановить и удалить контейнеры (данные в томе pgdata остаются)
make logs      # логи в реальном времени
make ps        # статус контейнеров
make test      # pytest -q внутри контейнера api
make lint      # ruff check . внутри контейнера api
make migrate   # alembic upgrade head
make revision m="add events"   # новая пустая ревизия
```

## Переменные окружения

См. `.env.example`. Реальный `.env` в git не попадает (`.gitignore`).
`DATABASE_URL` собирается в compose из `POSTGRES_USER`/`POSTGRES_PASSWORD`/`POSTGRES_DB`
и указывает на хост `db` внутри docker-сети.

Внутренний API закрыт заголовком `X-Admin-Token`, значение сравнивается с `ADMIN_API_TOKEN`.
Пустой `ADMIN_API_TOKEN` = API отвечает `503` (а не пускает всех). `SITE_TZ` задаёт часовой
пояс площадки для текстов постов (по умолчанию `Europe/Moscow`).

Медиа: `MEDIA_ROOT` — корень хранилища внутри контейнера (по умолчанию `/data/media`,
общий named volume `media` у `api` и `bot`), `MEDIA_MAX_BYTES` — предел размера
загружаемого файла (по умолчанию `10485760`, 10 МиБ). Абсолютный корень в БД не
хранится: `media.path` относительный (`YYYY/MM/<sha256>.<ext>`), бот склеивает его
со своим `MEDIA_ROOT`.

## Домен среза A

Шесть таблиц (`0002_domain`):

| Таблица | Назначение |
| --- | --- |
| `targets` | куда публикуем: канал/группа, `chat_id`, `username` канала (для ссылок), ветка форума, привязанный чат |
| `events` | турнир или игровой день: формат, старт/конец, ведущие, столы (`tables_count`, `capacity`), призыв, статус |
| `players` | зарегистрированные (`tg_id`, `nick_slug`) и гости (`kind=guest`) |
| `registrations` | участие в событии: игрок, гость или аноним («Аноним N»), `table_no`, `arrival_time`, отмена — статусом |
| `publications` | какой пост (`players`) куда создан, `message_id`, отпечаток текста |
| `outbox` | очередь отправки: одна строка на пост, дебаунс через `available_at` |

Ключевые ограничения: `UNIQUE(players.tg_id)`, `UNIQUE(players.nick_slug)`,
`UNIQUE(registrations.event_id, player_id)`, `UNIQUE(registrations.event_id, anon_seq)`,
`CHECK (is_anonymous = (player_id IS NULL))`, у анонима `display_snapshot = 'Аноним N'`.

Учёт партий (`0005_accounting`): `roles` (slug/подпись, сид: мирный, шериф, дон,
мафия), `games` (`UNIQUE(event_id, seq)`, статус `draft`/`played`) и
`game_participants` (роль, `team_result`, баллы `points_win`/`points_skill`/`penalty`
с CHECK по диапазонам, `UNIQUE(game_id, registration_id)`).

Акторы (`0006_actors`): `staff` (tg_id, имя, роль owner|staff, active),
`api_tokens` (SHA-256 токена, привязка к staff NULL, роль, подпись, `revoked_at`)
и `audit_log` (автор `actor_tg_id`, роль, действие, объект, `payload` JSONB).

## Внутренний API

Каждый роут требует токен (кроме `/health`):

* `X-Admin-Token` — сервисный токен из `ADMIN_API_TOKEN` (им ходит публичный
  бот), роль `service`, в аудите `actor_tg_id = NULL`;
* `X-Api-Token` — токен человека из `api_tokens` (роль `owner` или `staff`).

`X-Actor-Tg-Id` — только авторство для аудита: он не меняет роль и не повышает
прав. Без токена — 401, неизвестный или отозванный токен — 401, нехватка прав —
403 с текстом, в котором названы роль и нужное право.

| Метод и путь | Что делает |
| --- | --- |
| `POST /api/targets`, `GET /api/targets` | цели публикации (нужны для `publish`); `username` канала — для ссылок в расписании |
| `PATCH /api/targets/{id}` | уточнить `username` / `title` / `is_active` цели |
| `POST /api/events` | создать событие (201); `starts_at` в будущем, `capacity > 0`, `tables_count >= 1`, `table_capacities` = длина `tables_count`; `cover_media_id` — id из `POST /api/media` (несуществующий — 422) |
| `GET /api/events?from=&to=&tg_id=&status=` | расписание окна (`from=now`, `to=from+7 дней`, `limit=20`): `starts_at ASC`, флаг `registered` для `tg_id`, публикации с `message_id` и `username` |
| `GET /api/events/{id}` | событие + строки публикаций |
| `POST /api/events/{id}/publish` | `{target_id}`: одна публикация `players` + outbox, статус `published` (202) |
| `POST /api/events/{id}/cover` | multipart `file`: загрузить и поставить обложку одной операцией (только `draft`, иначе 409); audit `upload_cover` |
| `DELETE /api/events/{id}/cover` | снять обложку (`cover_media_id=NULL`, только `draft`, иначе 409); audit `delete_cover` |
| `POST /api/events/{id}/registrations` | запись игрока/гостя/анонима с `table_no` и `arrival_time` (201, повторно — 200); в ответе объект `player` (`id`, `tg_id`, `nick`, `display`, `has_nick`) |
| `PATCH /api/events/{id}/registrations/{reg_id}` | уточнить `table_no` / `arrival_time` (вносит админ, вручную) |
| `DELETE /api/events/{id}/registrations/{reg_id}` | отмена: статус `cancelled`, строка остаётся |
| `GET /api/events/{id}/participants` | участники в порядке заявок (стол, затем `created_at`) + `total` |
| `GET /api/outbox/pending?limit=20` | `pending` со сроком `available_at <= now()` |
| `POST /api/outbox/{id}/done` | `{message_id?, photo_message_id?}`: статус `sent`, номера пишутся в publications и в payload |
| `POST /api/outbox/{id}/fail` | `{error}`: статус `failed`, текст ошибки в `last_error` |

### Акторы, роли и аудит (`0006_actors`)

`staff` — сотрудник клуба (`tg_id`, `name`, `role` owner|staff, `active`),
`api_tokens` — токены (`token_sha256` UNIQUE, `staff_id` FK NULL, `role`,
`label`, `revoked_at`), `audit_log` — аудит мутаций (`at`, `actor_tg_id`,
`role`, `action`, `object_type`, `object_id`, `payload` JSONB).

| Право | `service` (бот) | `owner` | `staff` |
| --- | --- | --- | --- |
| события, записи, гости, партии, результаты, баллы, посты, роли | да | да | да |
| `/api/targets`, управление `staff` и токенами | да (нужно боту и тестам) | да | 403 |
| `/api/outbox/*` | да | да | 403 |

Каждый мутирующий вызов пишет `audit_log` в той же транзакции; отказ в правах
тоже пишется (`action='access.denied'`, `payload.min_role`) — включая случай
«чужой `X-Actor-Tg-Id` при staff-токене»: права остаются staff, в аудите автор
заголовка.

| Метод и путь | Что делает |
| --- | --- |
| `GET /api/staff`, `POST /api/staff`, `PATCH /api/staff/{tg_id}` | список, create-or-update и точечная правка сотрудника (owner) |
| `GET /api/tokens`, `POST /api/tokens`, `DELETE /api/tokens/{id}` | токены без секрета, выпуск (открытый токен — только в ответе 201) и отзыв (owner) |

Токен выпускается утилитой (в контейнере `api`):

```bash
docker compose exec -T api python -m app.tokens create --role staff --label "Ира" --tg-id 123456789
# токен печатается один раз; в БД только SHA-256
docker compose exec -T api python -m app.tokens list
docker compose exec -T api python -m app.tokens revoke --id 3
```

Клиент человека:

```bash
curl -sS -H "X-Api-Token: $MAFIA_API_TOKEN" http://127.0.0.1:8080/api/events
curl -sS -H "X-Api-Token: $MAFIA_API_TOKEN" -H "X-Actor-Tg-Id: 123456789" \
  -H "Content-Type: application/json" -d '{...}' http://127.0.0.1:8080/api/events
```

### Учёт партий (`0005_accounting`)

| Метод и путь | Что делает |
| --- | --- |
| `POST /api/roles`, `GET /api/roles` | завести роль (`{title, slug?}`, slug транслитерируется из title) и список ролей |
| `POST /api/events/{id}/games` | партия события `{seq?, seats_count}` (201); без `seq` — следующий номер |
| `GET /api/events/{id}/games` | партии с участниками и производным `scored` |
| `PUT /api/games/{id}/results` | идемпотентная замена набора результатов (`[{registration_id, role_slug, team_result, points_win?, points_skill?, penalty?}]`) |

Баллы — значения от админа, API их только хранит: отсутствующее поле = `NULL`
(«не выставлены»), ноль = выставленный ноль. Рейтинговой считается партия, у
которой есть хотя бы один участник с `points_win IS NOT NULL` — это и есть
`scored`. Анонимный участник сохраняется с `is_anonymous=true` (из регистрации),
но в статистику игрока не попадает.

```bash
curl -sS -H "X-Admin-Token: $TOKEN" -H "Content-Type: application/json" \
  -X PUT http://127.0.0.1:8080/api/games/34/results \
  -d '[{"registration_id": 805, "role_slug": "mirnyi", "team_result": "win", "points_win": 10, "points_skill": 5.0}]'
# -> 200, scored=true, participants[...]
```

### Статистика игрока

`GET /api/players/{tg_id}/stats?from=&to=` — статистика одного игрока по его
собственным регистрациям (гости и анонимы не считаются). Окно — ISO: без
`from` всё время, без `to` текущий момент; период считается по дате записи
партии (`games.created_at`). Неизвестный `tg_id` — 404.

| Поле | Значение |
| --- | --- |
| `games`, `wins`, `win_rate` | партии игрока, победы (`team_result='win'`) и доля побед в процентах (5 из 12 → `41.7`) |
| `by_role` | `[{role_slug, title, games, wins}]`, сортировка `games DESC` |
| `rated_games` | партии с выставленными баллами (`points_win IS NOT NULL`) |
| `avg_skill_points` | средний `points_skill` по этим партиям, `null` — считать не из чего |
| `total_points` | сумма непустых `points_win + points_skill + penalty` |

```bash
curl -sS -H "X-Admin-Token: $TOKEN" \
  "http://127.0.0.1:8080/api/players/111111111/stats?from=2026-11-06T00:00:00Z&to=2026-12-06T00:00:00Z"
# -> {"tg_id":111111111,"nick":"Тестовый Игрок","from":"...","to":"...",
#     "games":2,"wins":1,"win_rate":50.0,"by_role":[...],
#     "rated_games":1,"avg_skill_points":2.5,"total_points":11.5}
```

Тело регистрации:

```json
{"player": {"tg_id": 123, "nick": "Вася"}, "kind": "registered", "arrival_time": "19:30"}
{"player": {"name": "Гость Васи"}, "kind": "guest", "guest_of_tg_id": 123, "table_no": 2}
{"player": {}, "kind": "anonymous"}
```

Повторная запись того же `tg_id` идемпотентна (200, без дубля). Ник канонизируется в
`nick_slug` (NFKC, гомоглифы, цифровые замены, транслитерация), занятый slug → 409.
Аноним получает следующий `anon_seq` в событии и подпись «Аноним N».

Ответы регистрации дополнены объектом `player` — это связка `tg_id` ↔ ник:

```json
{"id": 42, "display": "Игрок 42", "player_id": 9, "kind": "registered", "...": "...",
 "player": {"id": 9, "tg_id": 222222222, "nick": null, "display": "Игрок 42", "has_nick": false}}
```

`has_nick` — у игрока заполнены `nick_display` и `nick_slug`; у анонима `player: null`,
у гостя `tg_id: null` и `has_nick: false` (имя гостя ником не считается). Один `tg_id`
всегда указывает на одну строку `players`: явный `nick` в теле обновляет её, а не
создаёт вторую.

Любая регистрация или отмена помечает пост «участники» грязным: upsert строки
`outbox(event_id, target_id, 'players')` с `available_at = now() + 1.5 секунды`
(окно склейки). Поллер бота просыпается раз в 1 с, поэтому задержка
«регистрация → правка поста» не превышает 3 с (проверено E2E: 1.8–2.4 с).
Пять записей подряд дают одну `pending`-строку с актуальным текстом.

Тексты постов рендерятся на сервере (`app/render.py`): `players_text(event, participants)`
собирает один пост — шапку (`12.12, суббота` / `18:30-23:30` / `Полуспорт` /
`Ведущие: …`), нумерованные списки столов с пустыми местами и призыв из
`events.cta_text`. Лимит 4000 символов, при переполнении — «…и ещё N».
Эталон стиля — `tests/fixtures/club_style.txt`, golden-тест сравнивает рендер с ним.

### Контент-посты (`0007_content_posts`)

Пост свободным текстом — без шаблона и рендера: текст уходит в канал ровно таким,
каким пришёл (лимит 4000 символов). Хранится в `content_posts` (`event_id`
необязателен, `author_tg_id` фиксируется, `status` — `published`/`deleted`,
`publication_id` — строка `publications` с `kind='content'`).

| Метод | Что делает |
| --- | --- |
| `POST /api/posts` | `{target_id, text, event_id?, author_tg_id?, cover_media_id?}` → строка `content_posts` + публикация + `outbox(kind='content')`; 201 |
| `PUT /api/posts/{id}` | `{text}` → правка сообщения через `outbox` с окном склейки 0.3 с; повторные PUT до отправки схлопываются в одну строку |
| `DELETE /api/posts/{id}` | `status='deleted'` + `outbox(kind='content_delete')`; идемпотентно — повторный DELETE отдаёт 200 и второй строки не создаёт |
| `GET /api/posts?from&to&author_tg_id` | список с `author {tg_id, name}` и `link` вида `https://t.me/<username>/<message_id>` |

Одинаковые тексты — разные посты: дедупликации по содержимому нет. `author_tg_id`
можно не передавать — тогда автором становится актор из `X-Actor-Tg-Id` (или
владелец токена): это путь для инструментов, у которых параметра `author` нет
вообще. Если пост снимают до отправки, неотправленная строка `content` помечается `failed`
(«отменено: пост снят до отправки»), чтобы бот не прислал пост после снятия.
Если сообщение уже удалили в канале руками, правка не воскрешает пост: строка
закрывается. Все мутации пишут `audit_log` с `action='create'|'update'|'delete'`
и `actor_tg_id`; авторство берётся из `X-Actor-Tg-Id`/владельца токена, а без них
— из `author_tg_id` поста (иначе запись осталась бы без актора).

```bash
curl -sS -H "X-Admin-Token: $TOKEN" -H "X-Actor-Tg-Id: 111111111" \
  -H 'Content-Type: application/json' \
  -d '{"target_id":22,"text":"Пятница, 20:00 — собираемся","author_tg_id":111111111}' \
  http://127.0.0.1:8080/api/posts
# -> 201 {"id":53,"status":"published","publication_id":365,"message_id":null,...}
```

Живой замер на `@drani4ak_test_chennel`: POST → сообщение в канале за 0.7–1.2 с,
`publications.message_id` и `content_posts.publication_id` заполнены; PUT → текст
в канале 1.95 с (правило ≤3 с); DELETE → сообщение удалено, повторный DELETE 200.

### Обложки (`0009_media`)

Файл обложки лежит на диске, в БД — только метаданные: `media` (`sha256 CHAR(64)`
UNIQUE, `path` TEXT, `content_type` TEXT, `size_bytes`, `created_at`). Путь —
`MEDIA_ROOT/YYYY/MM/<sha256>.<ext>`; в `media.path` хранится относительная часть,
поэтому api и bot видят один и тот же файл через общий том `media`.

| Метод | Что делает |
| --- | --- |
| `POST /api/media` | multipart `file`; формат по магическим байтам (JPEG/PNG/WebP, иначе 415), размер `(0, MEDIA_MAX_BYTES]` — по умолчанию 10485760 байт (10 МиБ), иначе 413; ответ `MediaOut {id, sha256, content_type, size_bytes, url}` |
| `GET /api/media/{id}` | байты с `content_type` из строки и `Cache-Control: public, max-age=31536000, immutable`; 404 — нет строки или файла |
| `POST /api/events/{id}/cover` | загрузить файл и поставить обложку события (только `draft`; иначе 409) |
| `DELETE /api/events/{id}/cover` | снять обложку (только `draft`; иначе 409), идемпотентно |

Дедупликация — по `sha256`: повторная загрузка тех же байтов возвращает
существующую строку, второго файла на диске не появляется. Имя файла и
`Content-Type` запроса не учитываются: `cover.pdf` с PNG внутри примется как PNG,
а настоящий PDF под именем `cover.png` — 415.

Обложка события отдаётся в `EventOut`/`EventDetail` полем `cover: MediaOut|null`,
обложка поста — в `ContentPostOut.cover`. У события обложку можно менять только в
статусе `draft`: у опубликованного `POST`/`DELETE /api/events/{id}/cover` отвечают
409 «обложку опубликованного события не меняем» — защита от подмены картинки уже
вышедшего поста. Обе операции пишут `audit_log` (`upload_cover` / `delete_cover`,
`object_type='event'`).

При публикации (`publish_event`, правка поста «участники», контент-пост) в payload
строки outbox добавляется:

```json
"photo": {"media_id": 29, "path": "2026/12/a4bc….png"}
```

Ключ `text` не меняется. Бот читает файл как `Path(MEDIA_ROOT, path)` и выбирает
режим по длине текста:

* текст умещается в подпись Telegram (≤1024 единицы UTF-16, эмодзи считаются
  двойными) — бот отправляет **фото с подписью**, кнопка «Записаться» (для анонса)
  висит на фото;
* текст длиннее — бот отправляет **два сообщения**: фото без подписи, следом текст
  с кнопкой; правки текста идут в текстовое сообщение, фото не трогается;
* если текст вырос и больше не влезает в подпись, бот переходит из режима подписи в
  раздельный: новое фото без подписи и кнопки + новое текстовое сообщение с кнопкой,
  старое сообщение удаляется; при снятии контент-поста удаляются оба сообщения.

Номер фото-сообщения бот возвращает в `POST /api/outbox/{id}/done` полем
`photo_message_id`: оно пишется в `publications.photo_message_id` и в payload рядом
с `message_id`; при снятии контент-поста номер едет в payload `content_delete`,
чтобы бот удалил оба сообщения. Если файла обложки нет на диске, строка outbox
становится `failed` с текстом ошибки, а поллер продолжает работу.

**Обложку контент-поста правкой не меняем.** `POST /api/posts` принимает
`cover_media_id`, а `PUT /api/posts/{id}` — только текст: если в теле есть
`cover_media_id` (даже `null`), ответ 422 «обложку поста правкой не меняем:
cover_media_id задаётся только при создании поста». Так нет пути молча подменить
фото уже опубликованного поста.

```bash
docker compose exec -T api curl -sS -H "X-Admin-Token: $ADMIN_API_TOKEN" \
  -F "file=@/tmp/cover.png" http://127.0.0.1:8080/api/media
# -> 201 {"id":29,"sha256":"a4bc…","content_type":"image/png","size_bytes":70,"url":"/api/media/29"}
```

## Бот (срез A)

Сервис `bot` в compose — тот же образ, команда `python -m bot`. Переменные:
`TELEGRAM_PUBLIC_BOT_TOKEN`, `ADMIN_API_TOKEN`, `API_BASE_URL=http://api:8080`,
`APP_TZ=Europe/Minsk` (опционально `TELEGRAM_PUBLIC_BOT_USERNAME`).

* `/start` в личке — приветствие (в нём «Расписание — /games»); `/start e_<id>`
  (deep-link из поста) — карточка события с кнопкой «Записаться»;
* `/games`, `/schedule`, `/игры` в личке — расписание ближайшей недели: строка
  события (`12.12, суббота 18:30-23:30 — Полуспорт, ведущие: А, Б`), под ней
  ссылка на пост и «· вы записаны» для записавшегося игрока (без `message_id` —
  «пост готовится»); больше 10 событий — первые 10 и «…и ещё N»;
* кнопка «Записаться»: известного по `tg_id` игрока API возвращает идемпотентно
  (200) — бот отвечает «Вы уже записаны, место N». Регистрация создана, и в ответе
  `player.has_nick=true` — сразу одно подтверждение записи; `has_nick=false` (новый
  игрок или игрок с пустым ником) — один раз спрашиваем ник или имя и сохраняем его
  на `players` по `tg_id`; занятый ник (409) — просим другой. Подтверждение одно:
  «Вы записаны: 12.12, суббота 18:30-23:30, <площадка>. Если планы изменятся —
  /cancel.» (без `venue` — фраза без места, без `ends_at` — только начало). Время
  прибытия и гостей бот не спрашивает: их вносит администратор через API;
* «Не смогу» / `/cancel` — отмена регистрации через `DELETE`;
* `/stats` в личке — своя статистика за период: без аргумента 30 дней и кнопки
  «7 дней», «30 дней», «Всё время», с аргументом (`/stats 30`, `/stats 7`,
  `/stats всё`) — только текст без кнопок. `tg_id` берётся из сообщения, чужие
  профили не запрашиваются; неизвестный профиль — «Бот не знает вашего профиля:
  запишитесь на игру через анонс.», пустой период — «За этот период игр нет.»;
* outbox-цикл раз в 1 с: `players` → `sendMessage`/`editMessageText` с URL-кнопкой
  deep-link, при «message is not modified» — успех, при «not found / can't be
  edited» — новое сообщение со старым удалением; иначе
  `POST /api/outbox/{id}/fail`. Текст поста и `message_id` берутся из API,
  БД бот не читает.

Тесты бота (`tests/test_bot_*.py`) работают на respx-моках Telegram Bot API и
внутреннего API; `python -m bot` не печатает токены в лог.

## Healthcheck

`GET /health` выполняет `SELECT 1`:

* БД доступна → `200 {"status":"ok","db":"ok"}`;
* БД недоступна → `503 {"status":"degraded","db":"error"}`.

Этот же ответ использует healthcheck контейнера `api`.

## Миграции

```bash
make migrate                                   # применить
docker compose exec -T api alembic current     # текущая ревизия
docker compose exec -T api alembic downgrade -1
```

## Тесты и линт

```bash
make test    # pytest -q (нужен поднятый db: make up)
make lint    # ruff check .
```

## CI

`.github/workflows/ci.yml` поднимает postgres:16-alpine как service-контейнер и прогоняет
`ruff check .`, `alembic upgrade head`, `pytest -q`, `docker compose config -q`.
