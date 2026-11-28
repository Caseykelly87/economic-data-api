from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


class GroceryFile(NamedTuple):
    setting: str
    filename: str


# The grocery files the API serves, keyed by the name /health reports.
# ``setting`` is the env var holding the live path; ``filename`` is the
# bundled copy under GROCERY_FIXTURES_DIR.
GROCERY_FILES: dict[str, GroceryFile] = {
    "store_daily_metrics": GroceryFile("STORE_METRICS_PATH", "store_daily_metrics.parquet"),
    "department_daily_metrics": GroceryFile(
        "DEPARTMENT_METRICS_PATH", "department_daily_metrics.parquet"
    ),
    "anomaly_flags": GroceryFile("ANOMALY_FLAGS_PATH", "anomaly_flags.parquet"),
    "dim_stores": GroceryFile("DIM_STORES_PATH", "dim_stores.parquet"),
    "detection_quality": GroceryFile("DETECTION_QUALITY_PATH", "detection_quality.json"),
}


class Settings(BaseSettings):
    # extra="ignore": a .env file may hold variables for other tools
    # (LOG_FORMAT, PORT, WORKERS) without failing validation.
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Macro database (optional). The grocery endpoints never touch it, so
    # a grocery-only deployment leaves these unset; the macro endpoints
    # then answer 503 and /health reports the macro pipeline as
    # not_configured.
    DB_HOST: str | None = None
    DB_PORT: int = 5432
    DB_NAME: str | None = None
    DB_USER: str | None = None
    DB_PASSWORD: str | None = None
    # Seconds to wait for a TCP connection before giving up.
    DB_CONNECT_TIMEOUT: int = 3

    # API
    API_TITLE: str = "Economic Data API"
    API_VERSION: str = "1.0.0"
    LOG_LEVEL: str = "INFO"
    # Comma-separated list of allowed origins, or "*" for any (development only).
    # Production example: "https://app.example.com,https://admin.example.com"
    CORS_ORIGINS: str = "*"

    # Grocery data sources
    STORE_METRICS_PATH: str | None = None
    ANOMALY_FLAGS_PATH: str | None = None
    DEPARTMENT_METRICS_PATH: str | None = None
    DIM_STORES_PATH: str | None = None
    DETECTION_QUALITY_PATH: str | None = None
    GROCERY_FIXTURES_DIR: str = "app/fixtures"

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def missing_database_settings(self) -> list[str]:
        """Required database variables that are unset or empty."""
        required = {"DB_HOST": self.DB_HOST, "DB_NAME": self.DB_NAME, "DB_USER": self.DB_USER}
        return [name for name, value in required.items() if not value]

    @property
    def database_configured(self) -> bool:
        """True when DB_HOST, DB_NAME and DB_USER are all set. DB_PASSWORD
        is optional because some servers authenticate without one."""
        return not self.missing_database_settings

    @property
    def database_not_configured_reason(self) -> str:
        missing = ", ".join(self.missing_database_settings)
        return f"Macro database is not configured: set {missing}."

    @property
    def database_url(self) -> URL:
        """Connection URL. Built with URL.create so special characters in
        the password are escaped."""
        return URL.create(
            "postgresql+psycopg2",
            username=self.DB_USER,
            password=self.DB_PASSWORD or None,
            host=self.DB_HOST,
            port=self.DB_PORT,
            database=self.DB_NAME,
        )

    def grocery_file(self, name: str) -> tuple[str, str]:
        """(path, source) for one grocery file. Each file resolves on its
        own: the configured live path if it points at an existing file
        (source "live"), otherwise the bundled fixture (source "fixture")."""
        spec = GROCERY_FILES[name]
        live = getattr(self, spec.setting)
        if live and Path(live).is_file():
            return live, "live"
        return f"{self.GROCERY_FIXTURES_DIR}/{spec.filename}", "fixture"

    @property
    def resolved_store_metrics_path(self) -> str:
        return self.grocery_file("store_daily_metrics")[0]

    @property
    def resolved_anomaly_flags_path(self) -> str:
        return self.grocery_file("anomaly_flags")[0]

    @property
    def resolved_department_metrics_path(self) -> str:
        return self.grocery_file("department_daily_metrics")[0]

    @property
    def resolved_dim_stores_path(self) -> str:
        return self.grocery_file("dim_stores")[0]

    @property
    def resolved_detection_quality_path(self) -> str:
        return self.grocery_file("detection_quality")[0]

    @property
    def grocery_data_source(self) -> str:
        """Overall grocery mode across all five files: "live" when every
        file comes from its live path, "fixture" when every file is the
        bundled copy, "mixed" otherwise."""
        sources = {self.grocery_file(name)[1] for name in GROCERY_FILES}
        return sources.pop() if len(sources) == 1 else "mixed"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide Settings instance, constructed lazily on
    first call and memoized thereafter."""
    return Settings()


def __getattr__(name: str):
    """Module-level shim so ``from app.core.config import settings``
    continues to work after the move to lazy instantiation. Python invokes
    this when a module attribute is not found by normal lookup; here it
    resolves ``settings`` to the cached Settings instance on first
    access."""
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
