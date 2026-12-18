from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "development"
    database_url: str = "sqlite+aiosqlite:///./remy.db"
    redis_url: str = "redis://localhost:6379/0"
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # These credentials come from a deployment secret store, never source control.
    # Missing owner authentication is an unavailable service, not anonymous access.
    remy_owner_subject_id: str = "owner"
    remy_owner_token: str | None = None
    remy_public_subject_id: str = "public"
    remy_public_token: str | None = None
    remy_trusted_tokens_json: str = "[]"

    omniroute_base_url: str = "http://localhost:20128/v1"
    direct_base_url: str | None = None
    provider_api_key: str | None = None
    provider_model: str | None = None
    approval_ttl_seconds: int = 900
    image_provider_api_key: str | None = None
    image_provider_base_url: str | None = None
    image_provider_model: str | None = None
    image_provider_timeout_seconds: float = 60.0
    artifact_storage_dir: str = ".remy-artifacts"

    # Password login and browser sessions. The owner bootstrap credential is only
    # created when REMY_OWNER_PASSWORD is set; it is never written to logs or audit.
    remy_agent_name: str = "Remy"
    remy_owner_username: str = "owner"
    remy_owner_password: str | None = None
    remy_session_cookie_name: str = "remy_session"
    remy_session_ttl_seconds: int = 7 * 24 * 60 * 60
    remy_cookie_secure: bool = False

    # Hermes agent runtime.
    hermes_enabled: bool = True
    hermes_home: str = ".remy-hermes"
    hermes_max_iterations: int = 8
    hermes_request_timeout_seconds: float = 60.0

    # Worker cron polling interval.
    cron_poll_interval_seconds: int = 60

    # Network exposure. Defaults to loopback-only. Enabling network exposure
    # requires a one-time setup token so an arbitrary network user cannot claim
    # the owner account during first-run setup.
    remy_api_host: str = "127.0.0.1"
    remy_api_port: int = 8000
    remy_network_exposure: bool = False
    remy_setup_token: str | None = None
    # Explicitly allowed HTTP Host values when network exposure is enabled.
    # Comma-separated list of hostnames/IPs (no port). When empty and network
    # exposure is enabled, only loopback hosts are accepted — never "*".
    remy_allowed_hosts: str = ""
    # Trusted reverse proxies. When set, the direct peer must be one of these
    # IPs for X-Forwarded-For to be honored for client IP determination.
    # Comma-separated list of IPs/CIDRs. Empty means never trust forwarded headers.
    remy_trusted_proxies: str = ""

    # VM execution boundary (Incus). Empty instance leaves the bridge unavailable.
    incus_binary: str = "incus"
    incus_instance: str | None = None

    # Server-side connector credentials and optional test endpoints.
    discord_bot_token: str | None = None
    telegram_bot_token: str | None = None
    discord_api_base_url: str = "https://discord.com/api/v10"
    telegram_api_base_url: str = "https://api.telegram.org"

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
