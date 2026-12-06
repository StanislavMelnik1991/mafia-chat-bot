# mafia-chat-bot

Каркас сервиса для чат-бота игры «Мафия»: FastAPI + PostgreSQL 16 + Alembic.
Пока только инфраструктура — Telegram-бот и доменные таблицы появятся в следующих задачах.

## Что внутри

| Путь | Назначение |
| --- | --- |
| `docker-compose.yml` | сервисы `db` (postgres:16-alpine) и `api` (python:3.13-slim), healthcheck'и |
| `Dockerfile`, `docker-entrypoint.sh` | сборка api, `alembic upgrade head` перед стартом uvicorn |
| `app/main.py` | FastAPI-приложение, `GET /health` (проверяет БД) |
| `app/db.py` | async-движок SQLAlchemy 2 + asyncpg, `Base`, `check_db()` |
| `app/config.py` | настройки из переменных окружения (pydantic-settings) |
| `migrations/` | Alembic, одна пустая ревизия `0001_initial` |
| `tests/` | pytest: `/health` при живой и при недоступной БД |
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
