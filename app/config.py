"""Application settings loaded from environment / .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Branding
    app_name: str = Field(default="Grok Credential Manager", alias="APP_NAME")
    app_version: str = Field(default="2.0.0", alias="APP_VERSION")

    # Legacy single-site env (bootstrapped into sites table on first run)
    cpa_base_url: str = Field(default="", alias="CPA_BASE_URL")
    cpa_management_key: str = Field(default="", alias="CPA_MANAGEMENT_KEY")

    host: str = Field(default="127.0.0.1", alias="HOST")
    port: int = Field(default=8787, alias="PORT")
    data_dir: Path = Field(default=ROOT / "data", alias="DATA_DIR")
    database_url: str = Field(default="", alias="DATABASE_URL")

    # Panel security
    panel_token: str = Field(default="", alias="PANEL_TOKEN")
    master_key: str = Field(default="", alias="MASTER_KEY")
    # When host is not loopback and this is true, refuse to start without PANEL_TOKEN
    require_panel_token_on_public: bool = Field(
        default=True, alias="REQUIRE_PANEL_TOKEN_ON_PUBLIC"
    )

    # Multi-site write policy: default | all_enabled
    write_sites_mode: str = Field(default="default", alias="WRITE_SITES_MODE")

    cpa_xai_path: Path = Field(
        default=Path(""),
        alias="CPA_XAI_PATH",
    )

    enable_workers: bool = Field(default=True, alias="ENABLE_WORKERS")
    health_interval_sec: int = Field(default=300, alias="HEALTH_INTERVAL_SEC")
    refresh_interval_sec: int = Field(default=900, alias="REFRESH_INTERVAL_SEC")
    refresh_before_expiry_sec: int = Field(
        default=3600, alias="REFRESH_BEFORE_EXPIRY_SEC"
    )
    auto_remint: bool = Field(default=False, alias="AUTO_REMINT")
    mint_headless: bool = Field(default=False, alias="MINT_HEADLESS")
    mint_proxy: str = Field(default="", alias="MINT_PROXY")

    # Auto-remint safety: cooldown + circuit breaker + optional quiet hours
    remint_cooldown_sec: int = Field(default=21600, alias="REMINT_COOLDOWN_SEC")  # 6h
    remint_max_failures: int = Field(default=3, alias="REMINT_MAX_FAILURES")
    remint_circuit_open_sec: int = Field(
        default=43200, alias="REMINT_CIRCUIT_OPEN_SEC"
    )  # 12h after trip
    remint_quiet_hours_enabled: bool = Field(
        default=True, alias="REMINT_QUIET_HOURS_ENABLED"
    )
    remint_quiet_start_hour: int = Field(default=0, alias="REMINT_QUIET_START_HOUR")  # 00:00
    remint_quiet_end_hour: int = Field(default=8, alias="REMINT_QUIET_END_HOUR")  # 08:00

    quota_interval_sec: int = Field(default=1800, alias="QUOTA_INTERVAL_SEC")
    enable_quota_worker: bool = Field(default=True, alias="ENABLE_QUOTA_WORKER")
    # Parallel HTTP pulls to GetGrokCreditsConfig (raise for larger pools)
    quota_parallel_workers: int = Field(default=8, alias="QUOTA_PARALLEL_WORKERS")
    # Background worker skips accounts synced more recently than this (seconds)
    quota_min_age_sec: int = Field(default=300, alias="QUOTA_MIN_AGE_SEC")
    quota_http_timeout_sec: float = Field(default=20.0, alias="QUOTA_HTTP_TIMEOUT_SEC")

    alert_warn_pct: float = Field(default=80.0, alias="ALERT_WARN_PCT")
    alert_critical_pct: float = Field(default=95.0, alias="ALERT_CRITICAL_PCT")
    enable_desktop_notify: bool = Field(default=False, alias="ENABLE_DESKTOP_NOTIFY")

    # Remote alert channels (also overridable via settings_kv / panel)
    telegram_bot_token: str = Field(default="", alias="TELEGRAM_BOT_TOKEN")
    telegram_chat_id: str = Field(default="", alias="TELEGRAM_CHAT_ID")
    alert_webhook_url: str = Field(default="", alias="ALERT_WEBHOOK_URL")

    # Auto backup: sqlite + auth_cache → data/backups/
    enable_backup_worker: bool = Field(default=True, alias="ENABLE_BACKUP_WORKER")
    backup_interval_sec: int = Field(default=86400, alias="BACKUP_INTERVAL_SEC")  # daily
    backup_keep: int = Field(default=14, alias="BACKUP_KEEP")

    # Auto free-account replenish via local grok-register CLI (CPA_XAI_PATH)
    # Trigger: usable Free (enabled + active/unknown) < min → register toward target
    enable_auto_register: bool = Field(default=False, alias="ENABLE_AUTO_REGISTER")
    auto_register_interval_sec: int = Field(default=900, alias="AUTO_REGISTER_INTERVAL_SEC")
    auto_register_min_free: int = Field(default=2, alias="AUTO_REGISTER_MIN_FREE")
    auto_register_target_free: int = Field(default=3, alias="AUTO_REGISTER_TARGET_FREE")
    auto_register_batch: int = Field(default=2, alias="AUTO_REGISTER_BATCH")
    auto_register_cooldown_sec: int = Field(default=3600, alias="AUTO_REGISTER_COOLDOWN_SEC")
    auto_register_max_daily: int = Field(default=10, alias="AUTO_REGISTER_MAX_DAILY")
    auto_register_timeout_sec: int = Field(default=1800, alias="AUTO_REGISTER_TIMEOUT_SEC")
    # Reuse remint quiet hours by default (00:00–08:00)
    auto_register_quiet_hours_enabled: bool = Field(
        default=True, alias="AUTO_REGISTER_QUIET_HOURS_ENABLED"
    )
    auto_register_quiet_start_hour: int = Field(
        default=0, alias="AUTO_REGISTER_QUIET_START_HOUR"
    )
    auto_register_quiet_end_hour: int = Field(
        default=8, alias="AUTO_REGISTER_QUIET_END_HOUR"
    )
    # After register: import email/password + auth JSON and upload to active relay
    auto_register_import: bool = Field(default=True, alias="AUTO_REGISTER_IMPORT")
    auto_register_upload: bool = Field(default=True, alias="AUTO_REGISTER_UPLOAD")

    # Runtime overrides stored in DB can shadow these for alerts/notify via settings service
    setup_completed: bool = Field(default=False, alias="SETUP_COMPLETED")

    @property
    def db_url(self) -> str:
        if self.database_url:
            return self.database_url
        db_path = (self.data_dir / "cpa_manager.db").resolve()
        return f"sqlite:///{db_path}"

    @property
    def auth_cache_dir(self) -> Path:
        return self.data_dir / "auth_cache"

    @property
    def cpa_base(self) -> str:
        return (self.cpa_base_url or "").rstrip("/")

    @property
    def is_loopback(self) -> bool:
        h = (self.host or "").strip().lower()
        return h in ("127.0.0.1", "localhost", "::1")


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    s.auth_cache_dir.mkdir(parents=True, exist_ok=True)
    return s


def reload_settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()
