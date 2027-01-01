import aiosqlite


async def migrate(conn: aiosqlite.Connection) -> None:
    """Repeater Telemetry page: favourites and deleted sources (SpokaneMesh fork).

    "favorite" pins a source to the top of the list. "hidden_before" is set
    when a source is deleted: its packets and samples are removed, and anything
    heard at or before that time is ignored if a CoreScope feed offers it again.
    A packet heard later brings the source back (it is sending again).
    """
    async with conn.execute("PRAGMA table_info(broadcast_telemetry_sources)") as cursor:
        columns = {row[1] for row in await cursor.fetchall()}
    if "favorite" not in columns:
        await conn.execute(
            "ALTER TABLE broadcast_telemetry_sources ADD COLUMN favorite INTEGER NOT NULL DEFAULT 0"
        )
    if "hidden_before" not in columns:
        await conn.execute(
            "ALTER TABLE broadcast_telemetry_sources ADD COLUMN hidden_before INTEGER"
        )
    await conn.commit()
