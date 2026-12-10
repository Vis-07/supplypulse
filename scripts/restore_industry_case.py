"""Build the single-source valve case in a local demonstration database."""
import json

from supplypulse.config import get_settings
from supplypulse.data_gen.industry_case import reproduce
from supplypulse.db import get_engine


if __name__ == "__main__":
    settings = get_settings()
    if settings.environment == "production" or not settings.postgres_db.startswith("supplypulse_demo_"):
        raise SystemExit("Choose a local demo database named supplypulse_demo_<name>.")
    with get_engine().begin() as connection:
        result = reproduce(connection)
    print(json.dumps(result, indent=2))
