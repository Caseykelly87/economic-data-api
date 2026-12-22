from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError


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


_ACCEPTED_SCHEMES = {
    "postgresql": "postgresql+psycopg2",
    "postgres": "postgresql+psycopg2",
    "postgresql+psycopg2": "postgresql+psycopg2",
}


def normalise_database_url(raw: str) -> URL:
    """Parse a DATABASE_URL and move it onto the psycopg2 driver.

    Accepts ``postgresql://``, ``postgres://`` and
    ``postgresql+psycopg2://``. The query string (``sslmode`` and the
    like) is kept as given. Errors never repeat the URL, because it holds
    the password and the host."""
    scheme = raw.split("://", 1)[0].lower() if "://" in raw else ""
    driver = _ACCEPTED_SCHEMES.get(scheme)
    if driver is None:
        raise ValueError(
            "DATABASE_URL must start with postgresql://, postgres:// or postgresql+psycopg2://"
        )
    try:
        url = make_url(driver + raw[len(scheme):])
        # The port is parsed lazily; reading it surfaces a bad one here.
        _ = url.port
    except (ArgumentError, ValueError):
        raise ValueError("DATABASE_URL could not be parsed") from None
    return url


class Settings(BaseSettings):
    # extra="ignore": a .env file may hold variables for other tools
    # (PORT, WORKERS) without failing validation.
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Database (optional). DATABASE_URL is the one connection string for
    # a deployment: the grocery landing tables and the macro tables live
    # in the same database. When it is set and grocery.store_daily_metrics
    # has rows, the grocery endpoints read the database; otherwise they
    # serve the bundled files. The DB_* fields are the older way to point
    # the macro endpoints at a database and are used only when
    # DATABASE_URL is unset. With neither, the macro endpoints answer 503
    # and /health reports the macro pipeline as not_configured.
    DATABASE_URL: SecretStr | None = None
    DB_HOST: str | None = None
    DB_PORT: int = 5432
    DB_NAME: str | None = None
    DB_USER: str | None = None
    DB_PASSWORD: str | None = None
    # Seconds to wait for a TCP connection before giving up.
    DB_CONNECT_TIMEOUT: int = 5
    # Connection pool. Cloud Run runs one small instance against a pooled
    # serverless Postgres, so the pool stays small, every checkout is
    # tested first (the server closes idle connections) and connections
    # are replaced after a few minutes.
    DB_POOL_SIZE: int = 2
    DB_MAX_OVERFLOW: int = 1
    DB_POOL_RECYCLE_SECONDS: int = 300
    # Seconds a request waits for a free pooled connection before it is
    # answered with 503. Cloud Run's per-instance concurrency (8 in the
    # deploy workflow) bounds how many requests can be waiting.
    DB_POOL_TIMEOUT: int = 10
    # After a failed database check the grocery endpoints serve the
    # bundled files and do not try the database again for this long.
    DB_RETRY_AFTER_SECONDS: int = 30

    # API
    API_TITLE: str = "Economic Data API"
    API_VERSION: str = "1.0.0"
    LOG_LEVEL: str = "INFO"
    # "json" or "console"; unset means console on a terminal, JSON otherwise.
    LOG_FORMAT: str | None = None
    # Comma-separated list of allowed origins, or "*" for any (development only).
    # Production example: "https://app.example.com,https://admin.example.com"
    CORS_ORIGINS: str = "*"

    # Exception triage (signed-in routes under /triage). Off by default:
    # with TRIAGE_ENABLED false every triage route answers 404. The routes
    # connect as the ks_app role through TRIAGE_DATABASE_URL, a separate
    # small pool, and accept a Clerk session token only when it is RS256,
    # signed by CLERK_JWT_KEY (the instance's public key as PEM) or a key
    # from the issuer's JWKS, issued by CLERK_ISSUER and minted for one of
    # CLERK_AUTHORIZED_PARTIES (comma-separated origins). None of the
    # CLERK_* values is secret.
    TRIAGE_ENABLED: bool = False
    TRIAGE_DATABASE_URL: SecretStr | None = None
    TRIAGE_POOL_SIZE: int = 1
    TRIAGE_MAX_OVERFLOW: int = 1
    # Milliseconds a triage statement may run before Postgres cancels it.
    TRIAGE_STATEMENT_TIMEOUT_MS: int = 5000
    CLERK_ISSUER: str | None = None
    CLERK_AUTHORIZED_PARTIES: str = ""
    CLERK_JWT_KEY: str | None = None
    # Seconds of clock difference allowed on exp and nbf.
    CLERK_CLOCK_SKEW_SECONDS: int = 5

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
    def clerk_authorized_parties(self) -> list[str]:
        return [p.strip() for p in self.CLERK_AUTHORIZED_PARTIES.split(",") if p.strip()]

    @property
    def triage_problem(self) -> str | None:
        """Why the triage routes cannot serve although they are enabled,
        or None. The message names settings, never their values."""
        missing = [
            name
            for name, value in (
                ("TRIAGE_DATABASE_URL",
                 self.TRIAGE_DATABASE_URL and self.TRIAGE_DATABASE_URL.get_secret_value()),
                ("CLERK_ISSUER", self.CLERK_ISSUER),
                ("CLERK_AUTHORIZED_PARTIES", self.clerk_authorized_parties),
            )
            if not value
        ]
        if missing:
            return "Triage is not configured: set " + ", ".join(missing) + "."
        assert self.TRIAGE_DATABASE_URL is not None
        try:
            normalise_database_url(self.TRIAGE_DATABASE_URL.get_secret_value())
        except ValueError as exc:
            reason = str(exc).replace("DATABASE_URL", "TRIAGE_DATABASE_URL")
            return "Triage is not configured: " + reason
        return None

    @property
    def triage_database_url(self) -> URL:
        assert self.TRIAGE_DATABASE_URL is not None
        return normalise_database_url(self.TRIAGE_DATABASE_URL.get_secret_value())

    @property
    def database_url_problem(self) -> str | None:
        """Why a DATABASE_URL that is set cannot be used, or None. The
        message never repeats the value."""
        if not (self.DATABASE_URL and self.DATABASE_URL.get_secret_value()):
            return None
        try:
            normalise_database_url(self.DATABASE_URL.get_secret_value())
        except ValueError as exc:
            return str(exc)
        return None

    @property
    def grocery_database_configured(self) -> bool:
        """True when DATABASE_URL is set and can be parsed: the grocery
        endpoints may read the database. A URL that cannot be parsed counts
        as not configured. The DB_* fields alone never switch grocery data."""
        has_url = bool(self.DATABASE_URL and self.DATABASE_URL.get_secret_value())
        return has_url and self.database_url_problem is None

    @property
    def missing_database_settings(self) -> list[str]:
        """Required DB_* variables that are unset or empty."""
        required = {"DB_HOST": self.DB_HOST, "DB_NAME": self.DB_NAME, "DB_USER": self.DB_USER}
        return [name for name, value in required.items() if not value]

    @property
    def database_configured(self) -> bool:
        """True when DATABASE_URL is set, or DB_HOST, DB_NAME and DB_USER
        are all set. DB_PASSWORD is optional because some servers
        authenticate without one."""
        return self.grocery_database_configured or not self.missing_database_settings

    @property
    def database_not_configured_reason(self) -> str:
        missing = ", ".join(self.missing_database_settings)
        problem = self.database_url_problem
        if problem is not None:
            return f"Macro database is not configured: {problem}; or set {missing}."
        return f"Macro database is not configured: set DATABASE_URL, or {missing}."

    @property
    def database_url(self) -> URL:
        """Connection URL: DATABASE_URL when set, otherwise built from the
        DB_* fields with URL.create so special characters in the password
        are escaped."""
        if self.grocery_database_configured:
            assert self.DATABASE_URL is not None
            return normalise_database_url(self.DATABASE_URL.get_secret_value())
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
    """Resolve ``from app.core.config import settings`` to the cached
    Settings instance. Python calls a module's __getattr__ for names that
    normal lookup does not find (PEP 562)."""
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
