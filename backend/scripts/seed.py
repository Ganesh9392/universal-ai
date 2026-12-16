"""Create tables (SQLite) and seed demo data: `python scripts/seed.py`. Idempotent.

For PostgreSQL run `alembic upgrade head` first. All seeded content is SYNTHETIC.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.persistence.database import Base, db_session, get_engine  # noqa: E402
from app.seed import seed_all  # noqa: E402

if get_settings().is_sqlite:
    Base.metadata.create_all(get_engine())
with db_session() as db:
    print(json.dumps(seed_all(db), indent=2, default=str))
