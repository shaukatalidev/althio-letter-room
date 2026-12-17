"""Start-over tools for the pack runner, the dev stack and tests."""

from psycopg import Connection

from letter_room.letters import seed_catalog

APP_TABLES = (
    "app.outbox",
    "app.events",
    "app.outcomes",
    "app.replies",
    "app.approvals",
    "app.tool_calls",
    "app.steps",
    "app.plan_items",
    "app.plans",
    "app.readings",
    "app.letters",
    "app.catalog",
)


def reset_app(conn: Connection, catalog: list[dict]) -> None:
    """Empty every app table and seed the catalog. TRUNCATE, because the write-once tables
    refuse row deletes. The simulators reset their own state (POST /admin/reset)."""
    with conn.transaction():
        conn.execute(f"TRUNCATE {', '.join(APP_TABLES)} RESTART IDENTITY")
        seed_catalog(conn, catalog)
