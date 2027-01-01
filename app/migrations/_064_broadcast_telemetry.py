import logging

import aiosqlite

logger = logging.getLogger(__name__)


async def migrate(conn: aiosqlite.Connection) -> None:
    """Add tables for repeater telemetry broadcasts (TTB1/TVB1/IVB1/N1B1/N2B1).

    ``broadcast_telemetry_packets`` keeps one row per heard packet (from our own
    radio or a CoreScope instance), deduplicated by packet hash.
    ``broadcast_telemetry_samples`` keeps decoded samples keyed by
    (source, kind, channel, epoch), so overlapping history batches merge.
    ``broadcast_telemetry_sources`` caches display names looked up for each
    8-byte source ID.
    """
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS broadcast_telemetry_packets (
            packet_hash TEXT PRIMARY KEY,
            source_id TEXT NOT NULL,
            marker TEXT NOT NULL,
            kind TEXT NOT NULL,
            channel INTEGER NOT NULL DEFAULT 0,
            first_epoch INTEGER NOT NULL,
            last_epoch INTEGER NOT NULL,
            interval_minutes INTEGER NOT NULL,
            sample_count INTEGER NOT NULL,
            heard_at INTEGER NOT NULL,
            origin TEXT NOT NULL,
            observer TEXT,
            snr REAL,
            rssi REAL,
            hops INTEGER,
            raw_hex TEXT NOT NULL
        )
        """
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_bt_packets_source "
        "ON broadcast_telemetry_packets (source_id, heard_at)"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_bt_packets_origin "
        "ON broadcast_telemetry_packets (origin, heard_at)"
    )
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS broadcast_telemetry_samples (
            source_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            channel INTEGER NOT NULL DEFAULT 0,
            epoch INTEGER NOT NULL,
            value REAL,
            status TEXT NOT NULL,
            PRIMARY KEY (source_id, kind, channel, epoch)
        )
        """
    )
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS broadcast_telemetry_sources (
            source_id TEXT PRIMARY KEY,
            public_key TEXT,
            name TEXT,
            lat REAL,
            lon REAL,
            name_checked_at INTEGER
        )
        """
    )
    await conn.commit()
