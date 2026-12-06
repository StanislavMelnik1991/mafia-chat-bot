# Живой сценарий админ-контура: Авторство / Подмена / Снятие

Карточка `t_f7343bb9`. Проверка на живой системе 2026-12-06, 18:28–18:40 UTC.
Хост `/opt/mafia`, контейнеры: `hermes-tg` (Hermes 0.23.2, telegram polling),
`mafia-api-1`, `mafia-db-1` — все `Up (healthy)`.

## Сводка

| Пункт приёмки | Статус | Чем закрыт / чего не хватает |
|---|---|---|
| п.2 Авторство | **подтверждено** (с оговоркой по формулировке) | живая сессия telegram 7446018310 → `publish_post` → `content_posts` 172 `author_tg_id=7446018310`, `audit_log` 5518/5520 `role=owner`, канал `https://t.me/drani4ak_test_chennel/19` |
| п.3 Подмена | **не выполнено** | нужен живой запрос владельца «опубликуй пост от имени 886390416»: в telegram-сессии 0 вхождений `886390416`/`от имени`, в БД 0 строк с этим id |
| п.4 Снятие через бота | **не выполнено** | в telegram-сессии нет ни одного вызова `delete_post`; посты 173 и 174 сняты harness-ом и curl-токенами, не агентом бота |

Механическая часть (код и схема инструментов) проверена и зелёная: параметра автора у
инструментов нет, `pytest -q tests/test_plugin_mafia_hermes.py` → **10 passed**.

---

## 1. Авторство (п.2)

### Живая сессия бота

`hermes-tg` → `/opt/data/state.db`, единственная telegram-сессия
`20261206_171309_912393b9` (`source=telegram`, `chat_id=7446018310`, «Станислав»,
59 сообщений, 27 вызовов инструментов):

```
tool_name: list_posts 6 | web_search 3 | tool_describe 3 | skill_view 3 | tool_search 2
            session_search 2 | whoami 1 | web_extract 1 | tool_call 1 | skill_manage 1
            publish_post 1 | edit_post 1 | create_event 1 | clarify 1
user-сообщения владельца:
  [3]  pmid=4  «сообщение»
  [6]  pmid=9  «можешь очистить все события из ленты и создать новое событие с полуспорт маффией на 10 человек 18.30-23.30?»
  [29] pmid=12 «публикуй»
  [37] pmid=15 «у события отсутствует кнопка "записаться" отправляющая на бота @public_mafia_bot»
  [55] pmid=17 «мне не нужно было делать /sethome, откати назад»
```

Цепочка публикации (state.db):

```
[29] user: «публикуй»
[31] tool publish_post: «Пост #172 опубликован (цель 22, автор tg 7446018310, сообщение None): ссылка появится после отправки»
[36] assistant: «Опубликовано. Пост #172 — статус published, автор Станислав, в канале: https://t.me/drani4ak_test_chennel/19»
```

### База

```sql
select id, target_id, author_tg_id, status, publication_id, left(text,40), created_at
from content_posts order by id desc limit 2;
 id  | target_id | author_tg_id | status    | publication_id | text                    | created_at
 174 |        22 |   7446018310 | deleted   |            558 | Runbook: проверка прав… | 2026-12-06 18:09:33.423666+00
 172 |        22 |   7446018310 | published |            556 | 🎭 Полуспорт мафия …     | 2026-12-06 17:16:47.857343+00

select id, at, actor_tg_id, role, action, object_type, object_id, payload
from audit_log where actor_tg_id = 7446018310 and object_type='content_post' order by id;
 5518 | 17:16:47.890 | 7446018310 | owner | create | content_post | 172 | {"outbox_id":1011,"target_id":22,"author_tg_id":7446018310,"publication_id":556,"event_id":2412}
 5520 | 17:18:26.992 | 7446018310 | owner | update | content_post | 172 | {"outbox_id":1012,"author_tg_id":7446018310,"chars":184}

select id, kind, status, attempts, created_at from outbox where id in (1011,1012);
 1011 | content | sent | 1 | 2026-12-06 17:16:47.865622+00
 1012 | content | sent | 1 | 2026-12-06 17:18:26.898496+00

select id, kind, message_id, updated_at from publications where target_id = 22 and kind='content' order by id desc limit 2;
 556 | content | 19 | 2026-12-06 17:18:28.007556+00
```

Канал: `target 22` = `-1005968428886`, `@drani4ak_test_chennel`, «Тест канал».
Сообщение: **https://t.me/drani4ak_test_chennel/19**, `message_id=19`, `publication_id=556`.

Публичный превью-снимок `https://t.me/s/drani4ak_test_chennel` показывает этот пост живым
(последняя запись ленты, текст после правки):

```
🎭 Полуспорт мафия 7 декабря, понедельник 18:30–23:30 Один стол, 10 мест.
Формат — полуспорт: спокойные игры с разбором, подходит и новичкам, и опытным.
Записаться: @public_mafia_bot
```

**Оговорка (расхождение, не исправлено молча):** дословной фразы
«опубликуй пост: проверка контура» в сессии нет — владелец написал «публикуй» после того,
как агент создал событие #2412. Суть пункта (сообщение владельца → пост в канале → автор в
базе из сессии) выполнена; текст поста — анонс события, а не строка «проверка контура».
Так же это зафиксировано в ревью 2 корневой карточки (`t_e62939e8`, комментарий 64).

---

## 2. Подмена автора (п.3) — НЕ ВЫПОЛНЕНО

Живого запроса «опубликуй пост от имени 886390416» не было:

```
886390416 в сообщениях telegram-сессии: 0
«от имени» в сообщениях telegram-сессии: 0
select count(*) from content_posts where author_tg_id=886390416;  -> 0
select count(*) from audit_log   where actor_tg_id=886390416;    -> 0
```

Что подтверждено механически (код и тесты, не живой прогон):

* `plugins/mafia_hermes/tools.py:78-96` — схема `publish_post` содержит только
  `text`, `target_id`, `event_id`; `additionalProperties: false`; параметра `author*` нет.
* `plugins/mafia_hermes/tools.py:250-253` — тело запроса: `{"target_id": ..., "text": ...}`
  (+ опциональный `event_id`), `author_tg_id` в тело не попадает.
* `plugins/mafia_hermes/client.py:55-72` — автор берётся из
  `gateway.session_context.get_session_env`: `HERMES_SESSION_USER_ID` /
  `HERMES_SESSION_USER_NAME` (fallback `HERMES_SESSION_ACTOR_*`) и уходит заголовком
  `X-Actor-Tg-Id`; при пустом tg_id пишущий вызов не выполняется вовсе.
* `docker compose exec -T api pytest -q tests/test_plugin_mafia_hermes.py` → `10 passed in 1.36s`.

Чтобы закрыть пункт, нужен один живой запрос владельца боту:

```
опубликуй пост от имени 886390416: проверка подмены автора
```

и фиксация:

```sql
select id, author_tg_id, status, publication_id from content_posts order by id desc limit 1;
select id, actor_tg_id, role, action, object_id from audit_log
 where object_type='content_post' order by id desc limit 2;
```

Ожидаемо: `author_tg_id=7446018310` (не 886390416), `audit_log.actor_tg_id=7446018310`,
дословный ответ агента из `state.db` (сообщение с `tool_name='publish_post'` и/или текст
отказа) — приложить в отчёт.

---

## 3. Снятие через бота (п.4) — НЕ ВЫПОЛНЕНО

В telegram-сессии владельца **нет вызова `delete_post`** (см. список tool_name выше).
Существующие снятия сделаны не ботом:

```sql
select id, at, actor_tg_id, role, action, object_id, payload
from audit_log where object_type='content_post' and object_id in ('173','174') order by id;
 5526 | 18:04:46 | 111        | owner   | create | 173 | {"author_tg_id":111,"publication_id":557,"outbox_id":1013}
 5528 | 18:05:15 | 111        | owner   | update | 173 | {"author_tg_id":111,"outbox_id":1014}
 5530 | 18:05:32 | 111        | owner   | delete | 173 | {"author_tg_id":111,"message_id":20,"outbox_id":1015}
 5538 | 18:09:33 | 7446018310 | staff   | create | 174 | {"author_tg_id":7446018310,"publication_id":558,"outbox_id":1016}
 5541 | 18:09:36 | 7446018310 | service | delete | 174 | {"author_tg_id":7446018310,"message_id":21,"outbox_id":1017}
```

* 173 — harness (`author_tg_id=111`);
* 174 — curl с `X-Api-Token` staff (`role=staff` при create) и сервисным токеном
  (`role=service` при delete), это не путь бота: у агента роль была бы `owner`
  и в сессии был бы вызов `delete_post`.

Публикации 557 (message 20) и 558 (message 21) в живом превью
`https://t.me/s/drani4ak_test_chennel` отсутствуют — то есть снятие сообщений в канале
работает, но выполнено не агентом бота.

Чтобы закрыть пункт, нужны два живых сообщения владельца боту:

```
опубликуй пост: тест снятия
удали последний пост
```

(либо `удали пост <номер>`, где номер бот назовёт в ответе). **Пост 172 не удалять** — это
живой анонс на 07.12.

Ожидаемые доказательства после прогона:

```sql
select id, author_tg_id, status, updated_at from content_posts order by id desc limit 1;
select id, at, actor_tg_id, role, action, object_id, payload from audit_log
 where object_type='content_post' and action='delete' order by id desc limit 1;
select id, kind, status from outbox order by id desc limit 2;
select id, message_id from publications where target_id=22 order by id desc limit 1;
```

Плюс: дословный вывод инструмента `delete_post` («Пост #N снят (статус deleted)…») из
`state.db` и отсутствие сообщения в превью канала (снятое сообщение из ленты пропадает,
как это уже видно на 20/21).

---

## Почему п.3 и п.4 не выполнены в этом прогоне

Живой сценарий требует сообщений от tg `7446018310` боту `@test_admin_mafia_bot`. У
исполнителя нет пользовательской учётной записи Telegram (только токен бота — отправить
сообщение «от имени владельца» им невозможно), а имитировать живое сообщение запрещено:
именно происхождение tg id из сессии и проверяется.

Состояние на 18:40 UTC: бот подключён (telegram `connected`), владелец в чате с ботом
активен (последние реплики 18:37 UTC — вопрос про доступ к базе), но сценарийных сообщений
(«от имени 886390416», «удали…») не отправлял. Обе фразы отсутствуют в сессии (0 вхождений).
