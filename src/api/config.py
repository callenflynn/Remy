from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "development"
    database_url: str = "postgresql+psycopg://remy:remy@localhost:5432/remy"
    redis_url: str = "redis://localhost:6379/0"
    cors_origins: str = "http://localhost:3000"

    omniroute_base_url: str = "http://localhost:20128/v1"
    direct_base_url: str | None = None
    provider_api_key: str | None = None
    provider_model: str | None = None

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def provider_base_url(self) -> str:
        return self.direct_base_url or self.omniroute_base_url


@lru_cache
def get_settings() -> Settings:
    return Settings()
