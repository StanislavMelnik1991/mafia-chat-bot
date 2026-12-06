.PHONY: help up down logs ps test lint migrate revision

help:
	@echo "make up       - собрать и поднять db + api"
	@echo "make down     - остановить и удалить контейнеры"
	@echo "make logs     - логи в реальном времени"
	@echo "make ps       - статус контейнеров"
	@echo "make test     - pytest внутри контейнера api"
	@echo "make lint     - ruff внутри контейнера api"
	@echo "make migrate  - alembic upgrade head"
	@echo "make revision - новая пустая ревизия (m=\"сообщение\")"

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f --tail=100

ps:
	docker compose ps

test:
	docker compose exec -T api pytest -q

lint:
	docker compose exec -T api ruff check .

migrate:
	docker compose exec -T api alembic upgrade head

revision:
	docker compose exec -T api alembic revision -m "$(m)"
