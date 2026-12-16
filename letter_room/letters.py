"""Letters coming in: seed the catalog, store a letter, start its run."""

from psycopg import Connection

from letter_room.workflows.models import LetterInput


def seed_catalog(conn: Connection, items: list[dict]) -> None:
    for item in items:
        conn.execute(
            """INSERT INTO app.catalog (sku, name) VALUES (%(sku)s, %(name)s)
               ON CONFLICT (sku) DO UPDATE SET name = EXCLUDED.name""",
            item,
        )


def store_letter(
    conn: Connection, case_ref: str, child_name: str, body: str, source: str = "api"
) -> bool:
    """True if the letter is new. A letter already on file is left exactly as it was."""
    row = conn.execute(
        """INSERT INTO app.letters (case_ref, child_name, body, source)
           VALUES (%s, %s, %s, %s) ON CONFLICT (case_ref) DO NOTHING RETURNING case_ref""",
        (case_ref, child_name, body, source),
    ).fetchone()
    if row:
        conn.execute(
            """INSERT INTO app.events (case_ref, type, actor, payload)
               VALUES (%s, 'letter.received', 'system', '{}')""",
            (case_ref,),
        )
    return row is not None


def letter_input(conn: Connection, case_ref: str) -> LetterInput:
    row = conn.execute(
        "SELECT case_ref, child_name, body, source FROM app.letters WHERE case_ref = %s",
        (case_ref,),
    ).fetchone()
    return LetterInput(**row)
