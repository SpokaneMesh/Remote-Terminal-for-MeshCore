import aiosqlite


async def migrate(conn: aiosqlite.Connection) -> None:
    """Repeater Telemetry settings edited in the app (SpokaneMesh fork).

    One row (id = 1) holding the settings as JSON: CoreScope feeds, poll interval,
    history kept, battery colour marks. Until it is first saved, the
    MESHCORE_TELEMETRY_* environment variables apply.
    """
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS broadcast_telemetry_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            config TEXT NOT NULL,
            updated_at INTEGER NOT NULL
        )
        """
    )
    await conn.commit()
