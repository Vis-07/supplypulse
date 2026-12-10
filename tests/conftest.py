import os
import sys
from pathlib import Path

import pytest

_src = Path(__file__).resolve().parent.parent / "src"
if str(_src) not in sys.path:
    sys.path.insert(0, str(_src))


def _db_has_data() -> bool:
    try:
        from sqlalchemy import text

        from supplypulse.db import get_engine
        with get_engine().connect() as c:
            return c.execute(text("SELECT count(*) FROM serving.risk_scores_supplier")).scalar_one() > 0
    except Exception:
        return False


@pytest.fixture(scope="session")
def db_ready():
    """Integration tests need a database that went through the full pipeline; otherwise they are skipped."""
    if not _db_has_data():
        if os.getenv("SUPPLYPULSE_REQUIRE_DB_TESTS", "false").lower() == "true":
            pytest.fail("Integration database unavailable or unpopulated; required DB checks cannot be skipped")
        pytest.skip("database not populated (run: python -m supplypulse.pipeline run --all)")
    return True
