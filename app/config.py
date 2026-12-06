"""Настройки приложения из переменных окружения."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Конфигурация читается из окружения (в контейнере — из env compose-файла)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "postgresql+asyncpg://mafia:mafia@db:5432/mafia"
    api_host: str = "0.0.0.0"
    api_port: int = 8080
    log_level: str = "info"
    admin_api_token: str = ""
    site_tz: str = "Europe/Moscow"
    # Медиа-хранилище: корень на диске (общий том api и bot) и предел размера файла.
    media_root: str = "/data/media"
    media_max_bytes: int = 10485760


settings = Settings()
