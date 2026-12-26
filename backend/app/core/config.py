from __future__ import annotations

from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    app_name: str = "SBLOC Engine API"
    app_version: str = "0.2.0"
    environment: Literal["development", "test", "production"] = "development"
    cors_allow_origins: str = "http://localhost:3000"

    database_path: str = "data/real_estate_simulator.db"
    session_cookie_name: str = "res_session"
    session_days: int = 30
    session_cookie_secure: bool = False
    session_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    registration_enabled: bool = True

    # Platform sign-in (platform ADR 0007/0012). Off until the staging acceptance has passed.
    platform_context: str = "off"
    platform_origin: str = ""  # the one origin the edge serves, e.g. https://hearthline.example.ts.net
    platform_jwks_url: str = "http://127.0.0.1:9190/.well-known/platform-jwks.json"
    platform_portal_url: str = ""
    # Set to False after personal-mode cutover to retire local password/cookie auth cleanly.
    legacy_login_enabled: bool = True

    rate_limit_enabled: bool = True
    rate_limit_trust_proxy_headers: bool = False
    scan_lease_minutes: int = 15

    market_hub_url: str | None = None
    market_hub_timeout_seconds: float = 5.0

    smart_vault_url: str | None = None
    smart_vault_api_token: str | None = None
    smart_vault_token_owner: str | None = None
    smart_vault_timeout_seconds: float = 10.0

    fred_api_key: str | None = None
    sofr_series_id: str = "SOFR"
    effr_series_id: str = "EFFR"

    property_provider: str = "rentcast"
    rentcast_api_key: str | None = None
    scanner_result_limit: int = 24

    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from_email: str | None = None
    smtp_use_tls: bool = True


settings = Settings()
