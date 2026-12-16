"""Apply numbered SQL migrations from letter_room/db/migrations/.

Usage: python -m letter_room.db.migrate

Every service runs this at startup. An advisory lock serialises the services
that race to migrate. Each file is applied in its own transaction and recorded
with a checksum. If an applied file is edited later, startup fails rather than
silently drifting.
"""

import hashlib
import sys
from pathlib import Path

from letter_room.db.conn import connect

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
LOCK_ID = 7_413_800_001  # arbitrary, constant across services


def _checksum(sql: str) -> str:
    return hashlib.sha256(sql.encode()).hexdigest()


def migrate(url: str | None = None) -> list[str]:
    """Apply pending migrations. Returns the versions applied in this call."""
    applied_now: list[str] = []
    with connect(url, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_ID,))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS public.schema_migrations (
                    version    text PRIMARY KEY,
                    checksum   text NOT NULL,
                    applied_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
            done = {
                r["version"]: r["checksum"]
                for r in conn.execute("SELECT version, checksum FROM public.schema_migrations")
            }
            for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
                sql = path.read_text()
                version, checksum = path.stem, _checksum(sql)
                if version in done:
                    if done[version] != checksum:
                        raise RuntimeError(
                            f"migration {version} was edited after it was applied; "
                            "add a new migration instead"
                        )
                    continue
                with conn.transaction():
                    conn.execute(sql)
                    conn.execute(
                        "INSERT INTO public.schema_migrations (version, checksum) VALUES (%s, %s)",
                        (version, checksum),
                    )
                applied_now.append(version)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_ID,))
    return applied_now


def main() -> int:
    applied = migrate()
    print("applied: " + ", ".join(applied) if applied else "up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
