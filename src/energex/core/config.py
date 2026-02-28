"""Application configuration via environment variables."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ENERGEX_", env_file=".env", extra="ignore")

    # Database
    database_url: str = "sqlite:///./energex.db"

    # API
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    api_debug: bool = False

    # Telemetry quality thresholds
    # Minimum fraction of intervals with HIGH confidence before period is flagged
    min_high_confidence_fraction: float = 0.90

    # SoC warning threshold: flag if within this many percentage points of limit
    soc_warning_margin_pct: float = 5.0

    # Temperature warning threshold (°C below max)
    temp_warning_margin_c: float = 5.0


settings = Settings()
