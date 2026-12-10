"""Central configuration. Everything comes from environment variables / .env."""
from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv
from sqlalchemy.engine import URL

load_dotenv()


def _f(name: str, default: float) -> float:
    return float(os.getenv(name, default))


@dataclass(frozen=True)
class Settings:
    postgres_user: str
    postgres_password: str
    postgres_db: str
    postgres_host: str
    postgres_port: int
    random_seed: int
    wb_publication_lag_days: int
    # alert tuning parameters (never hard-code these in the risk engine)
    alert_raise_score: float
    alert_clear_score: float
    alert_persistence_days: int
    alert_cooldown_days: int
    alert_min_signals: int
    supplier_alert_raise_score: float
    supplier_alert_clear_score: float
    supplier_alert_persistence_days: int = 2
    supplier_alert_cooldown_days: int = 7
    supplier_alert_min_signals: int = 2
    # environment and security
    environment: str = "demo"
    api_token: str = ""
    # financial impact assumptions (money-based prioritization in INR)
    profit_margin_pct: float = 0.25
    air_expedite_premium_per_unit: float = 1200.0
    production_stop_penalty_per_day: float = 400000.0
    planner_investigation_cost: float = 4000.0
    missed_stockout_penalty: float = 160000.0
    # data freshness SLAs (days)
    sla_weather_days: int = 2
    sla_portwatch_days: int = 5
    sla_indicators_days: int = 45
    sla_erp_days: int = 1
    # live API settings
    open_meteo_archive_url: str = "https://archive-api.open-meteo.com/v1/archive"
    open_meteo_forecast_url: str = "https://api.open-meteo.com/v1/forecast"
    worldbank_api_url: str = "https://api.worldbank.org/v2"

    @property
    def database_url(self) -> URL:
        driver = "postgresql+psycopg"
        try:
            import psycopg2  # noqa: F401
            driver = "postgresql+psycopg2"
        except ImportError:
            pass
        return URL.create(driver, username=self.postgres_user, password=self.postgres_password,
                          host=self.postgres_host, port=self.postgres_port, database=self.postgres_db)


def get_settings() -> Settings:
    return Settings(
        postgres_user=os.getenv("POSTGRES_USER", "supplypulse"),
        postgres_password=os.getenv("POSTGRES_PASSWORD", "supplypulse123"),
        postgres_db=os.getenv("POSTGRES_DB", "supplypulse"),
        postgres_host=os.getenv("POSTGRES_HOST", "localhost"),
        postgres_port=int(os.getenv("POSTGRES_PORT", 5432)),
        random_seed=int(os.getenv("RANDOM_SEED", 42)),
        wb_publication_lag_days=int(os.getenv("WB_PUBLICATION_LAG_DAYS", 45)),
        alert_raise_score=_f("ALERT_RAISE_SCORE", 65),
        alert_clear_score=_f("ALERT_CLEAR_SCORE", 50),
        alert_persistence_days=int(os.getenv("ALERT_PERSISTENCE_DAYS", 2)),
        alert_cooldown_days=int(os.getenv("ALERT_COOLDOWN_DAYS", 5)),
        alert_min_signals=int(os.getenv("ALERT_MIN_SIGNALS", 2)),
        supplier_alert_raise_score=_f("SUPPLIER_ALERT_RAISE_SCORE", 52),
        supplier_alert_clear_score=_f("SUPPLIER_ALERT_CLEAR_SCORE", 40),
        supplier_alert_persistence_days=int(os.getenv("SUPPLIER_ALERT_PERSISTENCE_DAYS", 2)),
        supplier_alert_cooldown_days=int(os.getenv("SUPPLIER_ALERT_COOLDOWN_DAYS", 7)),
        supplier_alert_min_signals=int(os.getenv("SUPPLIER_ALERT_MIN_SIGNALS", 2)),
        environment=os.getenv("ENVIRONMENT", "demo").lower(),
        api_token=os.getenv("API_TOKEN", ""),
        profit_margin_pct=_f("PROFIT_MARGIN_PCT", 0.25),
        air_expedite_premium_per_unit=_f("AIR_EXPEDITE_PREMIUM_PER_UNIT", 1200.0),
        production_stop_penalty_per_day=_f("PRODUCTION_STOP_PENALTY_PER_DAY", 400000.0),
        planner_investigation_cost=_f("PLANNER_INVESTIGATION_COST", 4000.0),
        missed_stockout_penalty=_f("MISSED_STOCKOUT_PENALTY", 160000.0),
        sla_weather_days=int(os.getenv("SLA_WEATHER_DAYS", 2)),
        sla_portwatch_days=int(os.getenv("SLA_PORTWATCH_DAYS", 5)),
        sla_indicators_days=int(os.getenv("SLA_INDICATORS_DAYS", 45)),
        sla_erp_days=int(os.getenv("SLA_ERP_DAYS", 1)),
        open_meteo_archive_url=os.getenv("OPEN_METEO_ARCHIVE_URL", "https://archive-api.open-meteo.com/v1/archive"),
        open_meteo_forecast_url=os.getenv("OPEN_METEO_FORECAST_URL", "https://api.open-meteo.com/v1/forecast"),
        worldbank_api_url=os.getenv("WORLDBANK_API_URL", "https://api.worldbank.org/v2"),
    )


def allow_demo_auth() -> bool:
    """Return True only when explicit demo credentials/tokens are opted into in non-production."""
    if get_settings().environment == "production":
        return False
    return os.getenv("ALLOW_DEMO_AUTH", "false").lower() in ("true", "1", "yes")


def validate_security(s: Settings | None = None) -> None:
    """Security check: fail loudly if default passwords or missing tokens are used in production."""
    s = s or get_settings()
    if s.environment == "production":
        insecure_passwords = {"supplypulse", "supplypulse123", "postgres", "admin", "password"}
        if s.postgres_password in insecure_passwords:
            raise ValueError(
                "SECURITY ERROR: Default/weak PostgreSQL password detected in production environment. "
                "Set a secure POSTGRES_PASSWORD in your environment or secrets manager."
            )
        if not s.api_token or len(s.api_token) < 16:
            raise ValueError(
                "SECURITY ERROR: API_TOKEN is required and must be at least 16 characters in production. "
                "Generate a cryptographically secure token (e.g. `openssl rand -hex 32`)."
            )
        # Production employee identity is the database directory. JSON accounts are
        # development fixtures only and never shadow approved employees.


# ---- alert signal confirmation thresholds (now centrally configurable) ----
SIGNAL_THRESHOLDS = {
    "leadtime": dict(lt_pct_change=25.0, late_pct=60.0, delay_max=7.0),
    "inventory": dict(inv_vs_safety=1.0, cover_vs_lt=0.4),
    "overdue": dict(days=3),
    "external": dict(wx_severe=2.0, event_sev=6.0, choke_pct=-25.0),
    "ml": dict(p=0.30),
    "anomaly": dict(score=0.97),
}
CRIT_WEIGHT = {3: 1.0, 2: 0.7, 1: 0.4}


# ---- risk scoring settings (tuned on the validation period; documented in docs/RISK_METHODOLOGY.md) ----
RISK_BANDS = (25.0, 50.0, 75.0)          # low < 25 <= medium < 50 <= high < 75 <= critical
SUPPLIER_WEIGHTS = {                      # transparent weights of the supplier risk score (sum to 1)
    "reliability": 0.18, "leadtime": 0.20, "inventory": 0.18, "financial": 0.08, "weather": 0.05,
    "country": 0.04, "event": 0.07, "port": 0.08, "dependency": 0.12,
}
SUPPLIER_ML_WEIGHT = 0.30                 # share of the final supplier score that comes from the ML probability
SUPPLIER_P_REF = 0.60                     # ML probability that already maps to a full 100 points
STOCKPOINT_ML_WEIGHT = 0.50
STOCKPOINT_P_REF = 0.50
STOCKPOINT_RULE_WEIGHTS = {"inventory": 0.35, "cover": 0.25, "overdue": 0.20, "supplier": 0.20}
