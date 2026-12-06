"""FastAPI-приложение: healthcheck и внутренний доменный API."""

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app import db
from app.api import router

app = FastAPI(title="mafia-chat-bot", version="0.2.0")
app.include_router(router)


@app.get("/health")
async def health() -> JSONResponse:
    """Проверка живости сервиса и доступности БД."""
    if await db.check_db():
        return JSONResponse({"status": "ok", "db": "ok"})
    return JSONResponse({"status": "degraded", "db": "error"}, status_code=503)
