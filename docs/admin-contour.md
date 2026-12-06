# Админ-контур клуба «Мафия»: эксплуатация

Как добавить сотрудника, выдать или отозвать доступ, опубликовать и откатить пост —
не читая код. Все команды ниже выполнялись на живом стенде 06.12.2026 (хост
`/opt/mafia`, контейнер `hermes-tg`, канал `@drani4ak_test_chennel`); ожидаемый
вывод — реальный вывод этих команд, секреты и чужие `tg_id` заменены
placeholder'ами вида `<tg_id>`, номера постов/сообщений/токенов — из прогона на
стенде (у вас будут свои).

Смежные документы: [`docs/runbook.md`](runbook.md) — API, очередь, Telegram-ошибки,
§17 — установка плагина; [`README.md`](../README.md) — что внутри и контракт API.

## 1. Карта контура

| Кто | Где живёт | Что делает | Точка входа |
| --- | --- | --- | --- |
| Админ-бот `@test_admin_mafia_bot` | контейнер `hermes-tg` (образ `nousresearch/hermes-agent:v0.23.2`, сервис `gateway`), внутри один служебный профиль `default`, данные в `/opt/hermes-tg/data` → `/opt/data` | принимает сообщения сотрудников, LLM-агент вызывает инструменты плагина `mafia_hermes` | личка с ботом в Telegram |
| Профиль `mafia-owner` | хост, `/root/.hermes/profiles/mafia-owner` | CLI владельца: `TERMINAL_CWD=/opt/mafia`, в `.env` лежит owner-токен (id 46) | `hermes -p mafia-owner` с хоста |
| API | контейнер `mafia-api-1`, `http://127.0.0.1:8080` (наружу — только localhost) | **единственная точка записи**: роли `service`/`owner`/`staff`, `content_posts`, `outbox`, `audit_log` | HTTP `/api/*` |
| Публичный бот `@public_mafia_bot` | контейнер `mafia-bot-1` | outbox-поллер раз в 1 с: отправляет, правит и удаляет сообщения в канале | Telegram Bot API |
| Канал | `@drani4ak_test_chennel`, цель публикации `target_id=22` | витрина постов | Telegram |
| БД | контейнер `mafia-db-1` (postgres:16-alpine) | `content_posts`, `publications`, `outbox`, `audit_log`, `staff`, `api_tokens` | `docker compose exec -T db psql -U mafia -d mafia` |

Ключевое: **никто не пишет в БД и не ходит в Telegram напрямую**. Сотрудник пишет
боту, бот ходит в API, в канал пишет публичный бот по очереди `outbox`. Поэтому у
любого действия есть строка в `audit_log` и строка в `outbox`.

### 1.1. Как проходит запрос

```
сотрудник → @test_admin_mafia_bot (Telegram)
  1  gateway в hermes-tg принимает сообщение, проверяет отправителя
     (allowlist TELEGRAM_ALLOWED_USERS либо approved в pairing)
  2  создаёт/возобновляет сессию telegram:<tg_id>,
     кладёт HERMES_SESSION_USER_ID / HERMES_SESSION_USER_NAME
  3  агент вызывает инструмент плагина mafia_hermes (publish_post/edit_post/…)
  4  плагин делает HTTP-запрос в API с заголовками
     X-Api-Token: <токен контейнера>  и  X-Actor-Tg-Id: <tg_id из сессии>
  5  API определяет роль по токену, пишет content_posts + publications + outbox
     (kind=content, status=pending) и строку audit_log — одной транзакцией
  6  публичный бот забирает pending из GET /api/outbox/pending (X-Admin-Token)
  7  отправляет сообщение в канал и закрывает строку POST /api/outbox/{id}/done
     с message_id → publications.message_id
  8  ответ инструмента возвращается агенту, агент отвечает сотруднику в личку
```

`X-Actor-Tg-Id` — **только авторство для аудита**: он не меняет роль и не повышает
прав (см. §5). Подменить автора промптом нельзя: параметра `author` в схемах
инструментов нет.

### 1.2. Проверить, что контур жив

```bash
cd /opt/mafia && curl -fsS http://127.0.0.1:8080/health
# {"status":"ok","db":"ok"}

docker exec hermes-tg sh -c 'curl -s http://api:8080/health'
# {"status":"ok","db":"ok"}

docker ps --format '{{.Names}}\t{{.Status}}' | grep -E 'hermes-tg|mafia-'
# hermes-tg  Up (healthy)
# mafia-api-1  Up (healthy)
# mafia-bot-1  Up (healthy)
# mafia-db-1   Up (healthy)
```

## 2. Как добавить сотрудника

Доступ в бота и права в API — **две независимые вещи**:

* **пейринг** (Hermes) пускает человека в бота: без него бот не отвечает;
* **токен** (API) даёт права на запись; **запись в `staff`** даёт имя и роль для
  `whoami`.

Новому сотруднику нужны обе: сначала пейринг (§2.1), затем токен (§3) и запись в
справочнике (§2.2, её же создаёт выпуск токена с `--tg-id`).

### 2.1. Шаг 1: пустить в бота (pairing)

1. Человек пишет `@test_admin_mafia_bot` в личку любое сообщение.

2. Бот отвечает кодом привязки (режим `unauthorized_dm_behavior: pair`, локаль
   пользователя — для русского так):

   ```
   Привет! Я вас пока не знаю, поэтому не смогу ответить, пока человек,
   запускающий этого бота, вас не одобрит.

   Ваш код сопряжения: `AB12CD34` (действителен 1 ч)

   Если этого бота запускаете вы, откройте терминал и выполните:
   `hermes pairing approve telegram AB12CD34`. Иначе отправьте эту команду
   владельцу бота. После одобрения отправьте сообщение ещё раз.
   ```

   Код — 8 символов, живёт **1 час**.

3. С хоста одобрить код:

   ```bash
   docker exec hermes-tg hermes pairing approve telegram AB12CD34
   #   Approved! User Ира (<tg_id>) on telegram can now use the bot~
   #   They'll be recognized automatically on their next message.
   ```

4. Проверить список:

   ```bash
   docker exec hermes-tg hermes pairing list
   #   No pending pairing requests.
   #
   #   Approved Users (1):
   #   Platform     User ID              Name
   #   --------     -------              ----
   #   telegram     <tg_id>         Ира
   ```

5. Человек пишет боту ещё раз — теперь бот отвечает (одобрение подхватывается на
   следующем сообщении, перезапуск не нужен).

Проверить режим приёма и allowlist:

```bash
docker exec -u 10000 hermes-tg hermes config get platforms.telegram.unauthorized_dm_behavior
# pair
docker exec hermes-tg sh -c 'grep -E "^TELEGRAM_ALLOWED_USERS=" /opt/data/.env'
# TELEGRAM_ALLOWED_USERS=7446018310
```

Строка `⚠ install out of sync (pnpm: …)` перед выводом `hermes …` — шум образа,
на результат не влияет.

### 2.2. Шаг 2: запись в справочнике сотрудников

Нужна для `whoami` (инструмент читает `GET /api/staff`) и для привязки токена к
человеку. Создаётся либо выпуском токена с `--tg-id` (§3), либо явно:

```bash
ADM=$(grep -E '^ADMIN_API_TOKEN=' /opt/mafia/.env | cut -d= -f2-)
curl -sS -X POST http://127.0.0.1:8080/api/staff \
  -H "X-Admin-Token: $ADM" -H 'Content-Type: application/json' \
  -d '{"tg_id":<tg_id>,"name":"Ира","role":"staff","active":true}'
# {"tg_id":<tg_id>,"name":"Ира","role":"staff","active":true,"created_at":"…"}
```

`role` — `staff` или `owner`. Повторный POST по тому же `tg_id` обновляет запись
(200 вместо 201). Проверка:

```bash
curl -sS -H "X-Admin-Token: $ADM" http://127.0.0.1:8080/api/staff
# [{"tg_id":<tg_id>,"name":"Ира","role":"staff","active":true,"created_at":"…"}]
```

### 2.3. Если человек не получил код

| Симптом | Причина | Что делать |
| --- | --- | --- |
| Бот молчит совсем | `unauthorized_dm_behavior` = `ignore` (а не `pair`), либо бот не запущен | `hermes config get platforms.telegram.unauthorized_dm_behavior` → `pair`; `docker exec hermes-tg hermes gateway status` |
| Кода нет, бот пишет «Сейчас слишком много запросов на сопряжение…» | лимит: 1 запрос на пользователя в 10 минут **или** уже 3 pending-кода на платформу | подождать 10 минут и написать снова; старые коды снять: `docker exec hermes-tg hermes pairing clear-pending` |
| Человек писал вчера, код «не найден или истёк» | код живёт 1 час | попросить написать боту снова — придёт новый код |
| `Pairing request or code 'XXXXXXXX' not found or expired for platform 'telegram'.` | код просрочен/опечатка | `hermes pairing list` покажет актуальные `Request ID`; можно одобрять по нему вместо кода |
| `Platform 'telegram' is locked out after too many failed approval attempts.` | 5 неудачных `approve` подряд → блокировка платформы на 1 час | подождать час; срочно — снять `_lockout:telegram` в `/opt/hermes-tg/data/platforms/pairing/_rate_limits.json` |
| Код пришёл, но `approve` пишет «not found», хотя код верный | человек успел написать ещё раз и код перегенерировался | одобрять последний код из чата или `Request ID` из `list` |
| Человек уже был в allowlist | ему код не нужен, он и так работает | сверить `TELEGRAM_ALLOWED_USERS` |

Логи шлюза, если непонятно, дошло ли сообщение:

```bash
cd /opt/hermes-tg && docker compose logs --tail=80 gateway | grep -i -E 'pairing|unauthorized|telegram'
```

Коды и одобрения лежат в `/opt/hermes-tg/data/platforms/pairing/` (uid 10000):
`telegram-pending.json`, `telegram-approved.json`, `_rate_limits.json`. Править
руками нужно только `_lockout:telegram` в `_rate_limits.json` (CLI для снятия
блокировки нет) — и только при остановленном шлюзе, иначе файл перезапишется.
Всё остальное — командами `hermes pairing`.

### 2.4. Убрать сотрудника (лишить доступа)

Доступ держится на трёх замках, снимать нужно все:

1. **API-токен** — `DELETE /api/tokens/{id}` (§3.3) или
   `docker compose exec -T api python -m app.tokens revoke --id`. Человек остаётся
   в боте, но каждый вызов инструмента возвращает 401.
2. **Справочник** — `PATCH /api/staff/{tg_id}` с `{"active":false}`: все токены,
   привязанные к этому `staff_id`, сразу получают 401 «доступ сотрудника отозван».
3. **Бот** — отозвать пейринг:

   ```bash
   docker exec hermes-tg hermes pairing revoke telegram <tg_id>
   #   Revoked access for user <tg_id> on telegram.
   ```

   Если `tg_id` не в списке одобренных: `User <tg_id> not found in approved list
   for telegram.` — значит доступ шёл через allowlist.

Если `tg_id` прописан в `TELEGRAM_ALLOWED_USERS`, отзыв пейринга его не выкинет:
уберите строку из `/opt/hermes-tg/data/.env` и перезапустите шлюз (§3.2).

Порядок: сначала API-токен (писать уже нельзя), потом пейринг. Проверка:
`hermes pairing list` — человека нет в `Approved Users`;
`docker compose exec -T api python -m app.tokens list` — его токен `отозван`;
в чате с ботом любой инструмент отвечает `Не выполнено: Ошибка API 401 …`.

## 3. Токен сотрудника

Токен — это права в API. В БД (`api_tokens`) лежит только SHA-256; открытое
значение печатается **один раз**, при выпуске.

### 3.1. Выпустить

```bash
cd /opt/mafia
docker compose exec -T api python -m app.tokens create \
  --role staff --label "Ира" --tg-id <tg_id> --name "Ира"
# stdout: <токен, 49 символов>          ← открытый токен, единственный раз
# stderr: токен #251 роль=staff label='Ира' staff_id=<tg_id>:
#         показывается один раз, в БД только SHA-256
```

* `--role` — `staff` или `owner` (только эти два; `service` — это `X-Admin-Token`).
* `--tg-id` — привязка к `staff`; запись в справочнике создаётся/обновляется
  **с ролью токена**. Осторожно: `--role staff --tg-id` с `tg_id` владельца понизит
  его до staff.
* `--label` — подпись для разбора аудита, не секрет.
* `--name` — имя сотрудника, по умолчанию равно `--label`.

Список без секретов:

```bash
docker compose exec -T api python -m app.tokens list
#  id  role    label                  staff_id  создан
#  46  owner   mafia-owner                   -  2026-12-06 14:24 активен
# 199  owner   mafia-hermes-plugin           -  2026-12-06 15:45 активен
# 251  staff   Ира                <tg_id>  2026-12-06 18:20 активен
```

Тот же выпуск через API (owner-токен):

```bash
curl -sS -X POST http://127.0.0.1:8080/api/tokens \
  -H "X-Admin-Token: $ADM" -H 'Content-Type: application/json' \
  -d '{"role":"staff","label":"Ира","staff_id":<tg_id>}'
# 201 {"id":251,"role":"staff","label":"Ира","staff_id":<tg_id>,
#      "created_at":"…","revoked_at":null,"token":"<токен>"}
```

Если роль токена не совпадает с ролью сотрудника — 422:

```
{"detail":"роль токена «owner» не совпадает с ролью сотрудника «staff»"}
```

### 3.2. Куда положить

В контейнере админ-бота токен один — `MAFIA_API_TOKEN` в
`/opt/hermes-tg/data/.env` (mode 600, uid 10000; проверено:
`stat -c '%a %u:%g %n'` → `600 10000:10000`). Плагин читает его из окружения
контейнера и отправляет как `X-Api-Token`.

```bash
# 1. значение — в переменную, не в чат и не в историю команд
TOKEN=$(docker compose exec -T api python -m app.tokens create \
  --role staff --label "Ира" --tg-id <tg_id> 2>/dev/null)

# 2. заменить строку в .env (файл принадлежит 10000:10000)
cp -p /opt/hermes-tg/data/.env /opt/hermes-tg/data/.env.bak-$(date +%F-%H%M)
sed -i "s|^MAFIA_API_TOKEN=.*|MAFIA_API_TOKEN=$TOKEN|" /opt/hermes-tg/data/.env
chown 10000:10000 /opt/hermes-tg/data/.env && chmod 600 /opt/hermes-tg/data/.env
stat -c '%a %u:%g %n' /opt/hermes-tg/data/.env
# 600 10000:10000 /opt/hermes-tg/data/.env

# 3. перезапустить шлюз — .env читается только на старте
cd /opt/hermes-tg && docker compose restart gateway
```

`sed -i` пересоздаёт файл и меняет владельца — поэтому `chown`/`chmod` обязательны
после правки. Внутри контейнера путь другой: `/opt/data/.env`.

Проверка, что плагин видит новый токен (harness вызывает инструменты тем же путём,
что и агент):

```bash
docker cp /opt/mafia/plugins/mafia_hermes/harness.py hermes-tg:/tmp/harness_mafia_plugin.py
docker exec -u 10000:10000 -e HOME=/opt/data hermes-tg \
  /opt/hermes/.venv/bin/python /tmp/harness_mafia_plugin.py whoami
# env: token=True url=http://api:8080 target=22
# whoami: tg_id <tg_id> — Ира, роль staff, активен
```

Важно: `.env` **перекрывает** переменную окружения процесса (Hermes грузит его с
override). Подменить токен разово через `docker exec -e MAFIA_API_TOKEN=…` нельзя —
проверено: с заведомо неверным значением в `-e` `whoami` всё равно отвечает старым
токеном из `.env`.

### 3.3. Отозвать

```bash
curl -sS -X DELETE -H "X-Admin-Token: $ADM" http://127.0.0.1:8080/api/tokens/251
# {"id":251,"role":"staff","label":"Ира","staff_id":<tg_id>,
#  "created_at":"…","revoked_at":"2026-12-06T18:24:10.123456Z"}
```

или изнутри контейнера api:

```bash
docker compose exec -T api python -m app.tokens revoke --id 251
# токен #251 (Ира) отозван        ← stderr
```

Строка остаётся в таблице с `revoked_at` — история и аудит сохраняются. Повторный
`DELETE` того же id идемпотентен (200, дата отзыва не меняется).

Отключить человека целиком (все токены, привязанные к его `staff_id`, сразу
перестают работать):

```bash
curl -sS -X PATCH -H "X-Admin-Token: $ADM" -H 'Content-Type: application/json' \
  -d '{"active":false}' http://127.0.0.1:8080/api/staff/<tg_id>
# {"tg_id":<tg_id>,"name":"Ира","role":"staff","active":false,…}
```

Проверка после отзыва/отключения — API отвечает 401:

```bash
curl -sS -w '\n%{http_code}\n' -H "X-Api-Token: <отозванный токен>" \
  'http://127.0.0.1:8080/api/posts?limit=1'
# {"detail":"неизвестный или отозванный токен"}
# 401
```

### 3.4. Что видит агент при 401

Плагин не роняет инструмент, а возвращает текст — сотрудник видит причину в чате:

```
Не выполнено: Ошибка API 401 (GET /api/posts): неизвестный или отозванный токен
Не выполнено: Ошибка API 401 (GET /api/staff): неизвестный или отозванный токен
```

Если отключён сам сотрудник (`staff.active=false`), текст другой:

```
Не выполнено: Ошибка API 401 (GET /api/posts): доступ сотрудника отозван
```

Порядок действий: выпустить новый токен (§3.1), положить в `.env` и перезапустить
шлюз (§3.2). Без рестарта бот продолжает носить старый токен из `.env` и получает
401 на каждом вызове.

**Осторожно:** в контейнере один токен на всех, кого пустили в бота. Отзыв токена
контейнера лишает доступа всех сотрудников сразу, а отключение одного человека в
`staff` не действует на токен с пустым `staff_id` (так устроен токен плагина).

## 4. Пост: публикация, правка, снятие

Инструменты плагина: `publish_post`, `edit_post`, `delete_post`, `list_posts`, а для
обложек — `upload_media` (см. §4.5). Автор берётся из сессии Hermes
(`X-Actor-Tg-Id`), параметра `author` нет.

### 4.1. Команды агента

| Что сказать боту | Инструмент | Ответ агента (реальный вывод) |
| --- | --- | --- |
| «Опубликуй пост: Пятница, 20:00 — собираемся» | `publish_post` | `Пост #173 опубликован (цель 22, автор tg <tg_id>, сообщение None): ссылка появится после отправки` |
| «Поправь пост 173: Пятница, 21:00» | `edit_post` | `Пост #173 обновлён (статус published): https://t.me/drani4ak_test_chennel/20` |
| «Сними пост 173» | `delete_post` | `Пост #173 снят (статус deleted), сообщение удаляется из канала` |
| «Покажи посты за сегодня» | `list_posts` | `#173 [deleted] автор <tg_id> (Ира): текст… — https://t.me/drani4ak_test_chennel/20` |

Тексты в первом столбце — пример формулировки, ответы в третьем — дословный
вывод инструментов на стенде.

`сообщение None` в ответе `publish_post` — норма: ответ собирается до отправки,
`message_id` появляется через 0.7–1.2 с (поллер outbox раз в 1 с). Правка доходит
за ≤3 с (окно склейки 0.3 с). Текст — до 4000 символов, уходит как есть, без
рендера и разметки.

Те же действия без бота (owner- или staff-токен; `ADM` — из §2.2):

```bash
# публикация: target_id=22 — канал @drani4ak_test_chennel
curl -sS -X POST http://127.0.0.1:8080/api/posts \
  -H "X-Api-Token: <токен сотрудника>" -H "X-Actor-Tg-Id: <tg_id>" \
  -H 'Content-Type: application/json' \
  -d '{"target_id":22,"text":"Runbook: проверка прав staff — будет снят"}'
# 201 {"id":174,"event_id":null,"target_id":22,"text":"Runbook: проверка прав staff — будет снят",
#      "author_tg_id":<tg_id>,"author":{"tg_id":<tg_id>,"name":"Ира"},
#      "status":"published","publication_id":558,"message_id":null,"link":null,
#      "created_at":"…","updated_at":"…"}

# правка (текст целиком)
curl -sS -X PUT http://127.0.0.1:8080/api/posts/174 \
  -H "X-Api-Token: <токен сотрудника>" -H "X-Actor-Tg-Id: <tg_id>" \
  -H 'Content-Type: application/json' -d '{"text":"Пятница, 21:00 — собираемся"}'
# 200 {"id":174,"status":"published","publication_id":558,"message_id":21,
#      "link":"https://t.me/drani4ak_test_chennel/21","…":"…"}

# снятие
curl -sS -X DELETE http://127.0.0.1:8080/api/posts/174 \
  -H "X-Api-Token: <токен сотрудника>" -H "X-Actor-Tg-Id: <tg_id>"
# 200 {"id":174,"status":"deleted","publication_id":558,"message_id":21,
#      "link":"https://t.me/drani4ak_test_chennel/21","…":"…"}
```

### 4.2. Проверки в БД

```bash
cd /opt/mafia
docker compose exec -T db psql -U mafia -d mafia -c \
  "select id, status, author_tg_id, publication_id, left(text,40) as text from content_posts order by id desc limit 5;"
#  id  |  status   | author_tg_id | publication_id | text
# -----+-----------+--------------+----------------+-----------------------------------
#  174 | deleted   |   7446018310 |            558 | Runbook: проверка прав staff — буде
#  173 | deleted   | <tg_id>      |            557 | Runbook: проверка контура — правка
#  172 | published |   7446018310 |            556 | 🎭 Полуспорт мафия…
```

`status` — `published` или `deleted`; `publication_id` — строка `publications`,
откуда берётся `message_id` и ссылка.

```bash
# очередь: одна строка на отправку/правку, одна на удаление
docker compose exec -T db psql -U mafia -d mafia -c \
  "select id, kind, status, attempts, payload->>'message_id' as message_id from outbox where payload->>'post_id'='173' order by id;"
#  id   |      kind      | status | attempts | message_id
# ------+----------------+--------+----------+------------
#  1013 | content        | sent   |        1 |         20
#  1014 | content        | sent   |        1 |         20
#  1015 | content_delete | sent   |        1 |         20
```

Две строки `content` — публикация и правка; после отправки обе `sent` с одним
`message_id` (правится то же сообщение). `content_delete` появляется только при
снятии.

```bash
# аудит: кто что сделал (actor_tg_id — отправитель из сессии, role — роль токена)
docker compose exec -T db psql -U mafia -d mafia -c \
  "select at, actor_tg_id, role, action, object_type, object_id from audit_log where object_type='content_post' and object_id='173' order by id;"
#               at               | actor_tg_id | role  | action | object_type  | object_id
# -------------------------------+-------------+-------+--------+--------------+-----------
#  2026-12-06 18:04:46.304+00    | <tg_id>     | owner | create | content_post | 173
#  2026-12-06 18:05:15.983+00    | <tg_id>     | owner | update | content_post | 173
#  2026-12-06 18:05:32.854+00    | <tg_id>     | owner | delete | content_post | 173
```

`role` в аудите — роль токена (в этом прогоне — токен плагина, `owner`), а не роль
сотрудника из справочника: `X-Actor-Tg-Id` даёт только авторство. Если действие
делает сервисный токен (`X-Admin-Token`) без `X-Actor-Tg-Id`, в аудите
`role=service`, а `actor_tg_id` подставляется из автора поста — так снятие поста 174
записано как `service` / `7446018310`.

### 4.3. Откат: снять пост

1. В чате с ботом: «Сними пост 173» → `delete_post`. Или
   `DELETE /api/posts/173` (§4.1).
2. Проверить, что сообщение ушло из канала: ссылка `https://t.me/drani4ak_test_chennel/20`
   открывается как «сообщение не найдено»; в БД — `content_posts.status='deleted'`
   и строка `outbox(kind=content_delete, status=sent)` (§4.2).
3. Повторный `DELETE` безопасен: 200, `status` уже `deleted`, новой строки `outbox`
   и новой записи аудита не появляется (проверено: по посту 173 после двух DELETE —
   `content` ×2, `content_delete` ×1).

Если пост сняли до отправки (строка `content` ещё `pending`), она помечается
`failed` с текстом «отменено: пост снят до отправки» — бот не пришлёт пост после
снятия.

Команда целиком и проверка результата:

```bash
curl -sS -X DELETE http://127.0.0.1:8080/api/posts/173 \
  -H "X-Api-Token: <токен сотрудника>" -H "X-Actor-Tg-Id: <tg_id>"
# 200 {"id":173,"status":"deleted","publication_id":557,"message_id":20,
#      "link":"https://t.me/drani4ak_test_chennel/20","…":"…"}

docker compose exec -T db psql -U mafia -d mafia -c \
  "select kind, status from outbox where payload->>'post_id'='173' and kind='content_delete';"
#      kind      | status
# ---------------+--------
#  content_delete | sent
```

### 4.4. Сообщение в канале осталось

`content_posts.status='deleted'` — источник истины: в клубе пост снят. Сообщение в
канале удаляет публичный бот по строке `outbox(kind=content_delete)`. Если оно
осталось:

| Что видно | Причина | Что делать |
| --- | --- | --- |
| строка `content_delete` в `pending`, в канале пост есть | бот не запущен/не успел (поллер раз в 1 с) | `docker compose ps bot`; `docker compose logs --tail=50 bot \| grep content_delete`; подождать и проверить снова |
| строка `failed`, `last_error` = `Forbidden: not enough rights…` / `bot is not a member…` | у публичного бота нет прав на удаление | выдать права (§11 runbook), затем вернуть строку в работу (ниже) |
| `failed`, `last_error` = `Bad Request: message to delete not found` | сообщение уже удалили руками | ничего: бот закрывает такую строку как успех, если ответ пришёл при обработке |
| `content_delete` нет вовсе, `publication_id`/`message_id` пусты | сообщение ещё не отправлялось | удалять нечего, пост не появится |

Найти строку и вернуть её в работу после устранения причины:

```bash
docker compose exec -T db psql -U mafia -d mafia -c \
  "select id, kind, status, attempts, left(last_error,120) as last_error from outbox where kind='content_delete' order by id desc limit 5;"

docker compose exec -T db psql -U mafia -d mafia -c \
  "update outbox set status='pending', attempts=0, available_at=now(), last_error=null where id=1015 and kind='content_delete';"
# UPDATE 1
```

Через ~1 с в логе бота `outbox: content удалён строка=1015 message_id=20 chat=…`.
SQL проверен в транзакции с `ROLLBACK` (строка переходит в `pending`, `attempts=0`);
`UPDATE` выполнять только для строк `kind='content_delete'` — иначе бот повторно
опубликует пост.

Если удалить через бота нельзя вообще (например, сообщение старше лимита прав),
удалите его вручную в Telegram от имени администратора канала: `content_posts` уже
`deleted`, на учёт это не влияет. Строку `outbox` после ручного удаления можно
оставить `failed` — она больше ничего не делает, но и не мешает: поллер берёт
только `pending`.

Правка руками удалённого в канале сообщения пост не воскрешает: бот получает
`message to edit not found` / `message can't be edited` и закрывает строку как
успех (в логе `outbox: content сообщение … не отредактировать (удалено в канале)`).

### 4.5. Обложка: приложить фото к событию и посту

Фото сотрудник присылает боту вложением; агент берёт путь вложения из сессии Hermes
и передаёт его инструменту. **URL не принимается** — файл читается с диска
контейнера (поэтому путь должен существовать внутри `hermes-tg`).

| Что сказать боту (фото вложением) | Инструмент | Ответ агента (реальный вывод) |
| --- | --- | --- |
| «Загрузи это фото» | `upload_media` | `media_id: 29, url: /api/media/29` |
| «Создай событие 12.12 в 18:30 с этой обложкой» | `create_event` (`cover_path`) | `Событие #308 создано: «Игровой день», начало …, статус draft (анонс публикуется отдельно), обложка media_id 29` |
| «Поставь эту обложку событию 308» | `set_event_cover` | `Обложка события #308 обновлена: media_id 29, url /api/media/29` |
| «Опубликуй пост с этим фото: …» | `publish_post` (`cover_path`) | `Пост #52 опубликован (цель <target_id>, автор tg <tg_id>, сообщение None, обложка media_id 29): ссылка появится после отправки` |

Правила обложек:

* форматы JPEG/PNG/WebP (по магическим байтам, не по расширению), размер до 10 МиБ;
  чужой формат — 415, больше лимита — 413; повторная загрузка тех же байтов даёт тот
  же `media_id` (дедуп по `sha256`);
* обложку события меняют только у черновика (`draft`). У опубликованного события
  `set_event_cover` возвращает агенту текст `Не выполнено: Ошибка API 409 …
  обложку опубликованного события не меняем` — это нормальный отказ, не сбой;
* у контент-поста обложка задаётся только при создании: `POST /api/posts` с
  `cover_media_id`; `PUT /api/posts/{id}` с `cover_media_id` (даже `null`) — 422;
* текст до 1024 единиц UTF-16 уходит подписью к фото (у анонса кнопка «Записаться» —
  на фото); длиннее — фото отдельным сообщением, затем текст с кнопкой.

Те же операции без бота (owner- или staff-токен; `<id>` — из `MAFIA_DEFAULT_TARGET_ID`):

```bash
# 1. загрузить файл и получить media_id
curl -sS -X POST http://127.0.0.1:8080/api/media \
  -H "X-Api-Token: ***" -H "X-Actor-Tg-Id: <tg_id>" -F "file=@/tmp/cover.png"
# 201 {"id":29,"sha256":"a4bc…","content_type":"image/png","size_bytes":70,"url":"/api/media/29"}

# 2. пост с обложкой (cover_media_id — из шага 1)
curl -sS -X POST http://127.0.0.1:8080/api/posts \
  -H "X-Api-Token: ***" -H "X-Actor-Tg-Id: <tg_id>" -H 'Content-Type: application/json' \
  -d '{"target_id":<id>,"text":"Пост с обложкой","cover_media_id":29}'

# 3. событие с обложкой или обложка существующему черновику
curl -sS -X POST http://127.0.0.1:8080/api/events \
  -H "X-Api-Token: ***" -H "X-Actor-Tg-Id: <tg_id>" -H 'Content-Type: application/json' \
  -d '{"title":"Игровой день","kind":"game_day","format":"semisport","starts_at":"2026-12-12T18:30:00+03:00","cover_media_id":29}'
curl -sS -X POST http://127.0.0.1:8080/api/events/308/cover \
  -H "X-Api-Token: ***" -H "X-Actor-Tg-Id: <tg_id>" -F "file=@/tmp/cover.png"
```

Проверки: `EventOut.cover` в ответе `GET /api/events/{id}` не пустой; в БД заполнены
`events.cover_media_id`, `content_posts.cover_media_id`, `publications.photo_message_id`
(номер фото-сообщения в канале), `outbox` без `failed`, файл лежит по `media.path`:

```bash
docker compose exec -T db psql -U mafia -d mafia -c \
  "select id, content_type, size_bytes from media order by id desc limit 3;"
docker compose exec -T db psql -U mafia -d mafia -c \
  "select id, cover_media_id, publication_id from content_posts order by id desc limit 3;"
docker compose exec -T db psql -U mafia -d mafia -c \
  "select id, kind, message_id, photo_message_id from publications order by id desc limit 5;"
docker compose exec -T db psql -U mafia -d mafia -c \
  "select count(*) as failed from outbox where status='failed';"
```

## 5. Права

Права даёт **только токен**. Три роли:

* `service` — `X-Admin-Token` (`ADMIN_API_TOKEN` в `/opt/mafia/.env`); им ходят
  публичный бот и тесты, в аудите `actor_tg_id = NULL`;
* `owner` — токен человека из `api_tokens`;
* `staff` — токен сотрудника из `api_tokens`.

| Право | `service` | `owner` | `staff` |
| --- | --- | --- | --- |
| события, записи, гости, партии, результаты, баллы, статистика, роли | да | да | да |
| посты: `POST/PUT/DELETE/GET /api/posts` | да | да | да |
| `/api/targets` (создать/править/список) | да | да | **403** |
| `/api/staff` (справочник и `whoami`) | да | да | **403** |
| `/api/tokens` (выпуск, список, отзыв) | да | да | **403** |
| `/api/outbox/*` (очередь, `done`, `fail`) | да | да | **403** |

Проверено живыми запросами со staff-токеном: `GET /api/posts` → 200,
`POST /api/posts` → 201, `GET /api/staff` → 403, `POST /api/staff` → 403,
`POST /api/targets` → 403.

Как это выглядит в ответе агента (инструмент `whoami` со staff-токеном в `.env`
контейнера):

```
Не выполнено: Ошибка API 403 (GET /api/staff): роль «staff» не имеет доступа к GET /api/staff: нужна роль «owner»
```

То же для целей:

```
Не выполнено: Ошибка API 403 (POST /api/targets): роль «staff» не имеет доступа к POST /api/targets: нужна роль «owner»
```

Отказ тоже попадает в аудит — видно, кто и куда не смог:

```bash
docker compose exec -T db psql -U mafia -d mafia -c \
  "select at, actor_tg_id, role, action, object_id, payload->>'min_role' as min_role from audit_log where action='access.denied' order by id desc limit 3;"
#               at               | actor_tg_id  | role  |     action     |     object_id     | min_role
# -------------------------------+--------------+-------+----------------+-------------------+----------
#  2026-12-06 18:03:34.328+00    | 7446018310   | staff | access.denied  | GET /api/staff    | owner
#  2026-12-06 18:03:34.328+00    |              | staff | access.denied  | POST /api/targets | owner
```

Как менять роль: `PATCH /api/staff/{tg_id}` с `{"role":"owner"}`, затем выпустить
токен с той же ролью (при `staff_id` роли токена и сотрудника обязаны совпадать,
иначе 422). Роль `service` человеку не выдаётся — это токен бота.

Чего у контура **нет**:

* гранулярных прав на человека в боте: все, кого пустили, действуют токеном
  контейнера (см. §7);
* отдельного права «только посты» — staff может всё, кроме targets/staff/tokens/outbox;
* веб-админки: сотрудники работают через бота, владелец — через CLI/curl.

## 6. Чек-лист после любых работ

```bash
cd /opt/mafia
curl -fsS http://127.0.0.1:8080/health                       # {"status":"ok","db":"ok"}
docker exec hermes-tg hermes pairing list                    # approved/pending
docker compose exec -T api python -m app.tokens list          # нет лишних активных токенов
docker exec -u 10000:10000 -e HOME=/opt/data hermes-tg \
  /opt/hermes/.venv/bin/python /tmp/harness_mafia_plugin.py whoami
# whoami: tg_id <tg_id> — <Имя>, роль <role>, активен
cd /opt/hermes-tg && docker compose ps                       # hermes-tg Up (healthy)
cd /opt/mafia && docker compose ps                            # db, api, bot — Up (healthy)
```

## 7. Известные расхождения и ограничения

Зафиксированы по факту проверки 06.12.2026; код под них не менялся.

1. **Один токен на контейнер.** `MAFIA_API_TOKEN` — один на всех, кто прошёл
   пейринг. Значит права в API у всех сотрудников одинаковые (сейчас `owner`),
   а запись в `staff` влияет только на `whoami`. Разделить права по людям можно
   только отдельными контейнерами/токенами — в текущем контуре этого нет.
2. **`whoami` требует `owner`.** `GET /api/staff` доступен только `owner`/`service`,
   поэтому если положить в контейнер staff-токен, `whoami` будет отвечать 403
   (остальные инструменты продолжат работать). Поэтому токен плагина — `owner`.
3. **`.env` перекрывает окружение.** Подменить токен разово через
   `docker exec -e MAFIA_API_TOKEN=…` нельзя: Hermes грузит `.env` с override.
   Любая смена токена = правка `.env` + `docker compose restart gateway`.
4. **Пейринг и `staff` — разные списки.** Одобрение в боте не создаёт запись в
   `staff`, а запись в `staff` не пускает в бота. Для полного доступа нужны обе.
5. **Код привязки локализован.** Текст с кодом приходит на языке пользователя
   Telegram; в документе приведён русский вариант.
6. **Нет отложенной публикации и ретраев с backoff** — см. §16 runbook: после
   трёх неудачных попыток строка `outbox` уходит в `failed` и ждёт ручного разбора
   (§4.4).
