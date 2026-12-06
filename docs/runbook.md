# Runbook: срез A (события, участники, посты в канале)

Операционка для сервиса «Мафия»: как поднять, создать событие, посмотреть очередь,
что смотреть в логах и что делать с типовыми ошибками Telegram. Все команды ниже
выполнялись на живом стенде (`/opt/mafia`, docker compose, тестовый канал
`@drani4ak_test_chennel`, бот `@public_mafia_bot`).

## 0. Что должно быть

* Docker + docker compose, доступ к каналу у бота — администратор с правами
  «публиковать / править / удалять».
* `/opt/mafia/.env` с `TELEGRAM_PUBLIC_BOT_TOKEN`, `ADMIN_API_TOKEN`,
  `POSTGRES_*`, `SITE_TZ`, `APP_TZ`. Наружу публикуется только `127.0.0.1:8080`.
* Секреты в git не попадают; в логах токена нет (httpx на INFO заглушён,
  aiogram-ошибки редактируются).

## 1. Поднять / перезапустить

```bash
cd /opt/mafia
docker compose up -d --build          # сборка + миграции (entrypoint: alembic upgrade head)
docker compose ps                     # db, api, bot → Up (healthy)
curl -fsS http://127.0.0.1:8080/health
# {"status":"ok","db":"ok"}
```

Только перезапуск после правки кода:

```bash
docker compose build api bot
docker compose up -d
```

`api` ждёт здоровую БД, `bot` — здоровый `api`. Healthcheck бота — файл
`/tmp/bot-heartbeat`, который обновляет outbox-поллер (поэтому «бот жив» = поллер
крутится, даже если Telegram временно недоступен).

## 2. Логи и состояние

```bash
docker compose logs -f --tail=100 bot     # outbox: players/ошибки
docker compose logs -f --tail=100 api     # uvicorn, ошибки 4xx/5xx
docker compose ps                          # статус и healthcheck
docker inspect -f 'restarts={{.RestartCount}} started={{.State.StartedAt}}' mafia-bot-1
docker compose exec -T bot python -c 'import pathlib,time; p=pathlib.Path("/tmp/bot-heartbeat"); print(round(time.time()-p.stat().st_mtime,1))'
```

Полезные строки в логах бота:

* `outbox: players отправлен ... message_id=N` — пост создан;
* `outbox: players обновлён ... message_id=N` — правка прошла;
* `outbox: players без изменений ...` — Telegram ответил «message is not modified»
  (это успех, см. §8);
* `outbox: pending недоступен: ApiError` — API лежит, поллер продолжает работать;
* `outbox: строка N не отправлена: ...` — ошибка Telegram, строка помечена `failed`.

## 3. Токен для curl (не печатать в консоль)

```bash
ADM=$(grep -E '^ADMIN_API_TOKEN=' /opt/mafia/.env | cut -d= -f2-)
H=(-H "X-Admin-Token: $ADM" -H 'Content-Type: application/json')
```

## 4. Создать цель публикации (один раз на канал)

```bash
curl -sS -X POST http://127.0.0.1:8080/api/targets "${H[@]}" \
  -d '{"chat_id":-1005968428886,"type":"channel","title":"Тест канал"}'
# 201 {"id":22,...}
```

Повторный POST с тем же `chat_id` → `409`.

## 5. Создать событие

`starts_at` — с часовым поясом, строго в будущем; `ends_at` — конец (в посте
печатается `18:30-23:30`); `format` ∈ sport|semisport|city; `kind` ∈
tournament|game_day; `tables_count` — число столов, `capacity` — размер стола,
`cta_text` — призыв в конце поста. Время в постах печатается в `SITE_TZ` (по
умолчанию Europe/Moscow).

```bash
curl -sS -X POST http://127.0.0.1:8080/api/events "${H[@]}" -d '{
  "title":"Тестовый игровой день","kind":"game_day","format":"semisport",
  "starts_at":"2026-12-12T18:30:00+03:00","ends_at":"2026-12-12T23:30:00+03:00",
  "venue":"Тестовая площадка","host_name":"Шахматист, Мемолог",
  "tables_count":2,"capacity":10
}'
# 201 {"id":138,...,"status":"draft"}
```

## 5a. Записать участника (и время прибытия)

```bash
curl -sS -X POST http://127.0.0.1:8080/api/events/138/registrations "${H[@]}" \
  -d '{"player":{"tg_id":8000000001,"nick":"Мелисса"},"arrival_time":"19:30","table_no":1}'
# 201 {"id":...,"table_no":1,"arrival_time":"19:30"}
```

Шаг бота «во сколько будете?» уточняет уже созданную запись:

```bash
curl -sS -X PATCH http://127.0.0.1:8080/api/events/138/registrations/356 "${H[@]}" \
  -d '{"arrival_time":"20:00"}'
```

## 6. Опубликовать и получить ссылку

```bash
curl -sS -X POST http://127.0.0.1:8080/api/events/138/publish "${H[@]}" \
  -d '{"target_id":22}'
# 202 {"status":"published","publications":[...],"outbox":[...]}
sleep 3
curl -sS http://127.0.0.1:8080/api/events/138 "${H[@]}" \
  | jq '{id,status,posts:[.publications[]|{kind,message_id}]}'
# players message_id=8
# ссылка: https://t.me/drani4ak_test_chennel/8
```

Повторный `publish` не плодит посты: `publications`/`outbox` обновляются по
уникальному ключу `(event_id, target_id, kind)` и остаются `pending`.

## 7. Записи: игрок / гость / аноним, отмена

```bash
# игрок
curl -sS -X POST http://127.0.0.1:8080/api/events/138/registrations "${H[@]}" \
  -d '{"player":{"tg_id":111111111,"nick":"Тестовый Игрок"},"kind":"registered"}'
# гость (guest_of_tg_id — tg_id пригласившего)
curl -sS -X POST http://127.0.0.1:8080/api/events/138/registrations "${H[@]}" \
  -d '{"player":{"name":"Гость Ивана"},"kind":"guest","guest_of_tg_id":111111111}'
# аноним
curl -sS -X POST http://127.0.0.1:8080/api/events/138/registrations "${H[@]}" \
  -d '{"player":{},"kind":"anonymous"}'
# кто записан
curl -sS http://127.0.0.1:8080/api/events/138/participants "${H[@]}" | jq '.total, [.items[].display]'
# отмена: строка остаётся со статусом cancelled
curl -sS -X DELETE http://127.0.0.1:8080/api/events/138/registrations/185 "${H[@]}"
```

Повторная запись того же `tg_id` идемпотентна: `200` без дубля. `player.name` —
подсказка (имя из Telegram), `player.nick` — явный ник: подсказкой существующий
профиль не переименовывается, явный ник обновляет подпись в посте.

После любой записи/отмены пост «участники» помечается грязным: outbox-upsert с
`available_at = now() + 1.5 c`, поллер бота просыпается раз в 1 с. Фактическая
задержка «регистрация → правка поста» на стенде — 1.5–2.5 с (правило ≤3 с).

## 8. Очередь outbox

```bash
# что готово к отправке (status=pending и available_at <= now())
curl -sS 'http://127.0.0.1:8080/api/outbox/pending?limit=20' "${H[@]}" | jq '[.[]|{id,kind,status,available_at}]'

# вся очередь глазами БД
docker compose exec -T db psql -U mafia -d mafia -c \
  "select id,event_id,kind,status,attempts,available_at,left(last_error,80) from outbox order by id desc limit 10;"

# хвост публикаций: какой пост куда создан и с каким отпечатком текста
docker compose exec -T db psql -U mafia -d mafia -c \
  "select event_id,kind,message_id,left(rendered_hash,8) as hash from publications order by id desc limit 10;"
```

`attempts` сбрасывается в 0 при каждой новой постановке строки (иначе после трёх
успешных правок пост «замирал» — исправлено в E2E). `failed` — разбирать
`last_error`, после исправления причины строку можно вернуть в работу, обновив
событие/регистрацию (upsert снова ставит `pending`).

## 9. Проверить, что пост существует и актуален (без правки)

Bot API не умеет читать сообщение канала, поэтому используем идемпотентную
операцию: присылаем ровно тот же текст/markup. Ответ `message is not modified`
означает «сообщение есть и совпадает». Любой другой ответ — пост изменился
(или его нет).

```bash
TOKEN=$(grep -E '^TELEGRAM_PUBLIC_BOT_TOKEN=' /opt/mafia/.env | cut -d= -f2-)
curl -sS -X POST "https://api.telegram.org/bot$TOKEN/editMessageReplyMarkup" \
  -d chat_id=-1005968428886 -d message_id=5 \
  --data-urlencode 'reply_markup={"inline_keyboard":[[{"text":"Записаться","url":"https://t.me/public_mafia_bot?start=e_138"}]]}'
# 400 "message is not modified: ... exactly the same ..." → пост на месте, кнопка та же
```

Публичное веб-превью `https://t.me/s/<канал>` кэшируется и может показывать
старую версию отредактированного поста: для проверки правок используйте Bot API,
а не HTML-превью. Сама ссылка на пост открывается: `https://t.me/drani4ak_test_chennel/5`.

## 10. Бот при падении api

Проверено: `docker compose stop api`, 15 с, `docker compose start api`.

* бот остаётся `running`, `RestartCount=0`, heartbeat свежий;
* в логах раз в секунду `outbox: pending недоступен: ApiError` — это ожидаемо;
* после `start` бот сам догоняет очередь (в логах снова `players обновлён`).

Если docker CLI недоступен, тот же эффект даёт Engine API:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' --unix-socket /var/run/docker.sock \
  -X POST 'http://localhost/containers/mafia-api-1/stop?t=10'    # 204
curl -sS -o /dev/null -w '%{http_code}\n' --unix-socket /var/run/docker.sock \
  -X POST 'http://localhost/containers/mafia-api-1/start'        # 204
```

## 11. 401 / 403 от Telegram

| Симптом | Причина | Что делать |
| --- | --- | --- |
| `401 Unauthorized` на любом методе | токен неверный/отозван, в `.env` лишние кавычки/пробел | проверить `getMe` (§3), перевыпустить токен у @BotFather, обновить `.env`, `docker compose up -d bot` |
| `403 Forbidden: bot is not a member of the channel chat` | бота нет в канале | добавить бота в канал |
| `403 Forbidden: not enough rights to send/edit messages` | бот не админ или нет прав «публиковать/править» | выдать админку с правами post/edit/delete |
| `400 chat not found` | неверный `chat_id`/username в `targets` | сверить `getChat`, пересоздать target (нужен новый `chat_id`) |
| `400 message can't be edited` | пост старше лимита или удалён | бот сам отправит новый пост и удалит старый (в логах `players переотправлен`) |

Проверка прав:

```bash
curl -sS "https://api.telegram.org/bot$TOKEN/getChatMember?chat_id=@drani4ak_test_chennel&user_id=$(curl -sS "https://api.telegram.org/bot$TOKEN/getMe" | jq -r .result.id)" \
  | jq '{status:.result.status, post:.result.can_post_messages, edit:.result.can_edit_messages}'
```

## 12. «message is not modified»

Это не ошибка: текст и/или markup совпали с текущими. Бот трактует ответ как
успех (`POST /api/outbox/{id}/done`), в логе — `players без изменений`.

Когда это симптом проблемы:

* в логе повторяется для `players` после повторного `publish` — кто-то публикует
  то же событие ещё раз; проверьте, что нет второго воркера/дубля контейнера бота;
* для `players` при ожидаемом изменении — значит текст в БД не изменился:
  смотрите `payload->>'text'` строки outbox и `rendered_hash` публикации.

## 13. Откат

Код:

```bash
cd /opt/mafia
git log --oneline -5
git revert <bad-commit>          # или git reset --hard <good-commit> на стенде
docker compose build api bot && docker compose up -d
```

Схема БД (одна ревизия назад; данные в томе сохраняются):

```bash
docker compose exec -T api alembic current
docker compose exec -T api alembic downgrade -1
docker compose exec -T api alembic upgrade head
```

Данные (перед рискованными работами):

```bash
docker compose exec -T db pg_dump -U mafia -d mafia -Fc > /root/mafia-$(date +%F-%H%M).dump
# восстановление: pg_restore -U mafia -d mafia --clean --if-exists < dump
```

Полная остановка (том `pgdata` остаётся):

```bash
docker compose down          # контейнеры и сеть
# docker compose down -v     # ВНИМАНИЕ: удалит и данные БД
```

## 14. Тесты и линт

```bash
docker compose exec -T api pytest -q
docker compose exec -T api ruff check .
```

Тесты идут в ту же БД: уборка удаляет только события `pytest-*` и цели с
префиксом `pytest-` (реальный канал не затрагивается).

Важно: если бот в этот момент запущен, он видит `pending`-строки тестовых событий
и пытается отправить их в несуществующие тестовые чаты (`chat not found` в логах).
На результаты тестов это не влияет, но лог шумит: на живом стенде прогоняйте
`pytest` при остановленном боте (`docker compose stop bot` → `pytest` → `start bot`)
или заведите тестам отдельную БД.

## 15. Ручная проверка deep-link (владелец, из лички)

1. Открыть `https://t.me/public_mafia_bot?start=e_138` (или кнопку «Записаться»
   под постом) — бот показывает карточку события и кнопку «Записаться».
2. Нажать «Записаться» — известный игрок сразу получает одно подтверждение
   «Вы записаны: <дата, день недели> <время>, <площадка>. Если планы изменятся —
   /cancel.»; новый игрок сначала один раз отвечает ником и получает то же
   подтверждение. Время прибытия и гостей бот не спрашивает — их вносит админ
   через API (`PATCH arrival_time`, `POST kind=guest`).
3. В посте события появляется новая строка (в течение ≤3 с), кнопка «Записаться»
   в посте ведёт в личку бота.
4. Повторный клик «Записаться» → «Вы уже записаны, место N» (без дубля).
5. Отмена — `/cancel` (или `/cancel e_<id>`, «Не смогу»), запись получает статус
   `cancelled`.

## 16. Ограничения среза A

* Один канал/группа на публикацию; ветки форума (`topic_id`) поддержаны схемой, но
  не проверены на живом форуме.
* Нет планировщика: пост уходит сразу после `publish`/регистрации.
* Нет ретраев с backoff: после `attempts >= 3` строка помечается `failed`.
* `DELETE` регистрации — только статус `cancelled`, история сохраняется.
* Бот не читает БД: всё через внутренний API и `X-Admin-Token`.

## 17. Плагин мафии в контейнере hermes-tg (админ-бот)

Инструменты клуба живут в плагине Hermes `plugins/mafia_hermes/` (репозиторий), а в
контейнере — копия в `/opt/hermes-tg/data/plugins/mafia_hermes`. Это именно плагин
(не MCP): инструменты исполняются в процессе gateway и поэтому видят сессию
(`gateway.session_context`), откуда берут tg_id автора.

Эксплуатация контура — добавление сотрудника (пейринг), выпуск и отзыв токена,
публикация и откат поста, матрица прав staff/owner/service — в
[`docs/admin-contour.md`](admin-contour.md).

### 17.1. Что даёт плагин

| Инструмент | Что делает | API |
|---|---|---|
| `publish_post` | пост свободным текстом в канал; `cover_path` — с обложкой | `POST /api/media` (если фото) + `POST /api/posts` |
| `edit_post` | заменить текст поста | `PUT /api/posts/{id}` |
| `delete_post` | снять пост и удалить сообщение | `DELETE /api/posts/{id}` |
| `list_posts` | посты за окно времени | `GET /api/posts` |
| `upload_media` | загрузить фото (JPEG/PNG/WebP ≤10 МиБ) → `media_id` | `POST /api/media` |
| `create_event` | создать игровой день/турнир; `cover_path` — с обложкой | `POST /api/media` (если фото) + `POST /api/events` |
| `set_event_cover` | поставить обложку черновику события одной операцией | `POST /api/events/{id}/cover` |
| `add_registration` | записать участника | `POST /api/events/{id}/registrations` |
| `enter_results` | создать партию и внести результаты | `POST /api/events/{id}/games` + `PUT /api/games/{id}/results` |
| `whoami` | tg_id, имя и роль из `staff` | `GET /api/staff` |

Авторство: каждый пишущий инструмент читает `HERMES_SESSION_USER_ID` и
`HERMES_SESSION_USER_NAME` и отправляет `X-Actor-Tg-Id` + `X-Api-Token`.
Параметра `author`/`author_tg_id` в схемах нет вообще — промптом автора не подменить.
Тело `POST /api/posts` идёт без автора: API берёт его из заголовка.

Обложки (`upload_media`, `set_event_cover`, `cover_path` у `publish_post` и
`create_event`):

* `file_path`/`cover_path` — **локальный путь к файлу фото, которое агент получил в
  сообщении** (`«путь к файлу фото, которое ты получил в сообщении»` в описании схемы).
  Агент берёт путь из вложения сессии Hermes; URL не принимается — файл читается с
  диска контейнера и уходит multipart-полем `file`. Несуществующий путь — текст
  «Не выполнено: некорректные параметры — … файл не найден …», запроса в API нет.
* `upload_media(file_path)` → `media_id: N, url: /api/media/N`. Ответ — ровно две
  величины: `media_id` для `cover_media_id` и ссылка на файл. Повторная загрузка тех
  же байтов возвращает тот же `media_id` (дедуп по `sha256`).
* `create_event(..., cover_path)` и `publish_post(..., cover_path)` сначала вызывают
  `POST /api/media`, затем основной POST с `cover_media_id` — в API уходит два запроса.
* `set_event_cover(event_id, file_path)` — одна операция `POST /api/events/{id}/cover`
  (загрузка + привязка). Только для `draft`: у опубликованного события API отвечает
  409 «обложку опубликованного события не меняем», инструмент возвращает это текстом
  (`Не выполнено: Ошибка API 409 …`) без исключения и без трейсбека в логе gateway.

### 17.2. Окружение контейнера (`/opt/hermes-tg/data/.env`, mode 600, uid 10000)

```
MAFIA_API_TOKEN=<токен плагина>      # X-Api-Token; секрет, в git и логи не попадает
MAFIA_API_URL=http://api:8080        # сеть mafia_default
MAFIA_DEFAULT_TARGET_ID=110          # id цели из /api/targets (@drani4ak_test_chennel)
```

Токен плагина — **роль owner**: `whoami` читает справочник сотрудников, а `GET /api/staff`
доступен только owner/service (API под плагин не меняется). Авторство при этом всё равно
из сессии, а не из токена. Выпуск токена (значение печатается один раз, в консоль его
лучше не выводить):

```bash
ADM=$(grep -E '^ADMIN_API_TOKEN=' /opt/mafia/.env | cut -d= -f2-)
curl -sS -X POST http://127.0.0.1:8080/api/tokens \
  -H "X-Admin-Token: $ADM" -H 'Content-Type: application/json' \
  -d '{"role":"owner","label":"mafia-hermes-plugin"}'
# {"id":199,"role":"owner","label":"mafia-hermes-plugin",...,"token":"<один раз>"}
```

Сотрудник для `whoami` заводится один раз (tg_id должен совпадать с тем, кто пишет боту):

```bash
curl -sS -X POST http://127.0.0.1:8080/api/staff \
  -H "X-Admin-Token: $ADM" -H 'Content-Type: application/json' \
  -d '{"tg_id":111,"name":"Ира","role":"staff","active":true}'
```

### 17.3. Установка / обновление

```bash
# 1. код из репозитория → каталог плагинов контейнера
cp -r /opt/mafia/plugins/mafia_hermes /opt/hermes-tg/data/plugins/
chown -R 10000:10000 /opt/hermes-tg/data/plugins/mafia_hermes
chmod -R a+rX /opt/hermes-tg/data/plugins/mafia_hermes

# 2. включить плагин и его набор инструментов для telegram
docker exec hermes-tg hermes plugins enable mafia_hermes
docker exec hermes-tg hermes tools enable mafia_hermes --platform telegram

# 3. перезапустить контейнер (подхватит .env и плагин)
cd /opt/hermes-tg && docker compose restart gateway
# если compose-рестарт недоступен: docker exec hermes-tg /command/s6-svc -r \
#   /run/hermes-service/gateway-default
```

Правки кода плагина требуют повторного копирования (шаг 1) и рестарта: `/opt/mafia` в
контейнер не смонтирован.

### 17.4. Проверка

```bash
# плагин включён
docker exec hermes-tg hermes plugins list | grep mafia_hermes
# набор инструментов для telegram: mafia_hermes ✓, terminal ✗
docker exec hermes-tg hermes tools list --platform telegram

# живые вызовы в процессе, который видит сессию Hermes
docker cp /opt/mafia/plugins/mafia_hermes/harness.py hermes-tg:/tmp/harness_mafia_plugin.py
H="docker exec -u 10000:10000 -e HOME=/opt/data hermes-tg /opt/hermes/.venv/bin/python"
$H /tmp/harness_mafia_plugin.py publish
# post_id: N, автор в ответе — tg 111
$H /tmp/harness_mafia_plugin.py whoami

# обложки: файл сначала кладём в контейнер, затем путь передаём инструменту
docker cp /tmp/cover.png hermes-tg:/tmp/cover.png
docker exec -u 10000:10000 hermes-tg chown 10000:10000 /tmp/cover.png
$H /tmp/harness_mafia_plugin.py upload /tmp/cover.png
# upload_media: media_id: 29, url: /api/media/29
$H /tmp/harness_mafia_plugin.py create_event "Игровой день" 2026-12-12T18:30:00+03:00 /tmp/cover.png
# create_event: Событие #308 создано: «Игровой день», …, обложка media_id 29
$H /tmp/harness_mafia_plugin.py publish "Пост с обложкой" /tmp/cover.png
# publish_post: Пост #52 опубликован (…, обложка media_id 29)
$H /tmp/harness_mafia_plugin.py set_cover 308 /tmp/cover.png
# у draft — «Обложка события #308 обновлена: media_id …»;
# у опубликованного — «Не выполнено: Ошибка API 409 … обложку опубликованного события не меняем»
$H /tmp/harness_mafia_plugin.py delete N
$H /tmp/harness_mafia_plugin.py tools

# пост в базе: автор — из сессии
docker compose exec -T db psql -U mafia -d mafia -c \
  "select id, author_tg_id, status, publication_id from content_posts order by id desc limit 3;"
docker compose exec -T db psql -U mafia -d mafia -c \
  "select action, actor_tg_id, object_type, object_id from audit_log order by id desc limit 5;"

# обложки: файл, привязка к событию/посту и номер фото-сообщения в канале
docker compose exec -T db psql -U mafia -d mafia -c \
  "select id, content_type, size_bytes, path from media order by id desc limit 3;"
docker compose exec -T db psql -U mafia -d mafia -c \
  "select id, status, cover_media_id from events order by id desc limit 3;"
docker compose exec -T db psql -U mafia -d mafia -c \
  "select id, cover_media_id, publication_id from content_posts order by id desc limit 3;"
docker compose exec -T db psql -U mafia -d mafia -c \
  "select id, kind, message_id, photo_message_id from publications order by id desc limit 5;"
docker compose exec -T db psql -U mafia -d mafia -c \
  "select count(*) as failed from outbox where status='failed';"
```

Юнит-тесты плагина (без Hermes, с заменителем `gateway.session_context`):

```bash
docker compose exec -T api pytest -q tests/test_plugin_mafia_hermes.py
```

### 17.5. Типовые ошибки

* `Не выполнено: не задан MAFIA_API_TOKEN…` — переменной нет в `.env` контейнера или
  контейнер не перезапускался после правки `.env`.
* `Не выполнено: в сессии Hermes нет tg_id…` — вызов пришёл не из мессенджера (CLI/cron):
  автора взять неоткуда, инструмент в API не ходит.
* `Не выполнено: Ошибка API 401 … неизвестный или отозванный токен` — токен отозван
  (`DELETE /api/tokens/{id}`); выпустить новый и обновить `.env`.
* `Не выполнено: Ошибка API 403 …` — у токена не хватает прав (например, staff-токен на
  `GET /api/staff`); тексты ошибок не содержат токена.
* `Не выполнено: не задан target_id…` — не передан `target_id` и пуст
  `MAFIA_DEFAULT_TARGET_ID`.
* `Не выполнено: Ошибка API 409 … обложку опубликованного события не меняем` — попытка
  поставить обложку событию не в `draft` (анонс уже в канале). Это нормальный ответ,
  не сбой: обложку меняют до публикации, через `set_event_cover` у черновика.
* `Не выполнено: некорректные параметры — cover_path: файл не найден …` — агент передал
  путь, которого нет в контейнере (URL вместо локального пути или файл вложения ещё не
  скачан). Нужен локальный путь из вложения сессии Hermes.
* `Не выполнено: Ошибка API 415 …` / `413 …` — не JPEG/PNG/WebP (формат по магическим
  байтам, не по расширению) или файл больше 10 МиБ.

