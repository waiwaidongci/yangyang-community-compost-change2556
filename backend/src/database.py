"""Shared connection pool and transactional, versioned schema installation."""
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from src.config import settings


pool = ConnectionPool(
    settings.database_url, min_size=1, max_size=6, timeout=8,
    kwargs={"row_factory": dict_row}, open=False,
)


def migrate() -> None:
    migrations = Path(__file__).resolve().parents[1] / "migrations"
    with pool.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(71928)")
        conn.execute("CREATE TABLE IF NOT EXISTS schema_version (filename text PRIMARY KEY)")
        completed = {row["filename"] for row in conn.execute("SELECT filename FROM schema_version")}
        for migration in sorted(migrations.glob("*.sql")):
            if migration.name not in completed:
                conn.execute(migration.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_version VALUES (%s)", (migration.name,))
