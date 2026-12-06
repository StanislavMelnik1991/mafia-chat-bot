"""FastAPI-приложение каркаса."""

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app import db

app = FastAPI(title="mafia-chat-bot", version="0.1.0")


@app.get("/health")
async def health() -> JSONResponse:
    """Проверка живости сервиса и доступности БД."""
    if await db.check_db():
        return JSONResponse({"status": "ok", "db": "ok"})
    return JSONResponse({"status": "degraded", "db": "error"}, status_code=503)
