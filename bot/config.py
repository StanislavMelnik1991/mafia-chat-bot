"""Настройки бота из переменных окружения (никаких секретов в коде)."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Конфигурация сервиса ``bot``.

    Имена полей совпадают с именами переменных окружения без учёта регистра:
    ``TELEGRAM_PUBLIC_BOT_TOKEN``, ``API_BASE_URL``, ``ADMIN_API_TOKEN``, ``APP_TZ``.
    """

    model_config = SettingsConfigDict(extra="ignore")

    telegram_public_bot_token: str = Field(min_length=1)
    telegram_public_bot_username: str = ""
    api_base_url: str = "http://api:8080"
    admin_api_token: str = ""
    app_tz: str = "Europe/Minsk"
    log_level: str = "INFO"
    outbox_interval_seconds: float = Field(default=1.0, gt=0)
    outbox_limit: int = Field(default=20, ge=1, le=100)
