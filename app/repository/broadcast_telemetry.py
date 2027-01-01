"""Storage for repeater telemetry broadcasts (see app/telemetry_broadcast.py)."""

from __future__ import annotations

import time
from dataclasses import dataclass

from app.database import db
from app.telemetry_broadcast import BATTERY, NOISE, TEMPERATURE, DecodedTelemetry

# Samples older than this are pruned when new packets arrive.
# History kept (Settings → Repeater Telemetry, "keep_days"); set by telemetry_config.
_MAX_SAMPLE_AGE_SECONDS = 90 * 86400


def set_keep_days(days: int) -> None:
    global _MAX_SAMPLE_AGE_SECONDS
    _MAX_SAMPLE_AGE_SECONDS = int(days) * 86400


@dataclass(frozen=True)
class PacketMeta:
    packet_hash: str
    heard_at: int
    origin: str  # "radio" or a CoreScope label such as "scope4"
    raw_hex: str
    observer: str | None = None
    snr: float | None = None
    rssi: float | None = None
    hops: int | None = None


class BroadcastTelemetryRepository:
    @staticmethod
    async def record(decoded: DecodedTelemetry, meta: PacketMeta) -> bool:
        """Store one heard packet and merge its samples.

        Returns True if the packet hash was new. Packets from a deleted source
        heard at or before its deletion are ignored (a feed offering them again).
        """
        async with db.tx() as conn:
            async with conn.execute(
                "SELECT hidden_before FROM broadcast_telemetry_sources WHERE source_id = ?",
                (decoded.source_id,),
            ) as cursor:
                row = await cursor.fetchone()
            hidden_before = row["hidden_before"] if row else None
            if hidden_before is not None and meta.heard_at <= hidden_before:
                return False
            async with conn.execute(
                """
                INSERT OR IGNORE INTO broadcast_telemetry_packets (
                    packet_hash, source_id, marker, kind, channel, first_epoch,
                    last_epoch, interval_minutes, sample_count, heard_at, origin,
                    observer, snr, rssi, hops, raw_hex
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    meta.packet_hash,
                    decoded.source_id,
                    decoded.marker,
                    decoded.kind,
                    decoded.channel,
                    decoded.first_epoch,
                    decoded.last_epoch,
                    decoded.interval_minutes,
                    len(decoded.samples),
                    meta.heard_at,
                    meta.origin,
                    meta.observer,
                    meta.snr,
                    meta.rssi,
                    meta.hops,
                    meta.raw_hex.lower(),
                ),
            ) as cursor:
                is_new = cursor.rowcount > 0
            if not is_new:
                return False

            async with conn.executemany(
                """
                INSERT INTO broadcast_telemetry_samples
                    (source_id, kind, channel, epoch, value, status)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (source_id, kind, channel, epoch) DO UPDATE SET
                    value = COALESCE(excluded.value, broadcast_telemetry_samples.value),
                    status = CASE WHEN excluded.value IS NOT NULL
                        THEN excluded.status ELSE broadcast_telemetry_samples.status END
                """,
                [
                    (decoded.source_id, decoded.kind, decoded.channel, s.epoch, s.value, s.status)
                    for s in decoded.samples
                    if hidden_before is None or s.epoch > hidden_before
                ],
            ):
                pass
            async with conn.execute(
                "INSERT OR IGNORE INTO broadcast_telemetry_sources (source_id) VALUES (?)",
                (decoded.source_id,),
            ):
                pass
            async with conn.execute(
                "DELETE FROM broadcast_telemetry_samples WHERE source_id = ? AND epoch < ?",
                (decoded.source_id, int(time.time()) - _MAX_SAMPLE_AGE_SECONDS),
            ):
                pass
        return True

    @staticmethod
    async def latest_heard_at(origin: str) -> int | None:
        async with db.readonly() as conn:
            async with conn.execute(
                "SELECT MAX(heard_at) AS m FROM broadcast_telemetry_packets WHERE origin = ?",
                (origin,),
            ) as cursor:
                row = await cursor.fetchone()
        return row["m"] if row and row["m"] is not None else None

    @staticmethod
    async def set_source_name(
        source_id: str,
        *,
        name: str | None,
        public_key: str | None,
        lat: float | None,
        lon: float | None,
    ) -> None:
        async with db.tx() as conn:
            async with conn.execute(
                """
                INSERT INTO broadcast_telemetry_sources
                    (source_id, public_key, name, lat, lon, name_checked_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (source_id) DO UPDATE SET
                    public_key = COALESCE(excluded.public_key, public_key),
                    name = COALESCE(excluded.name, name),
                    lat = COALESCE(excluded.lat, lat),
                    lon = COALESCE(excluded.lon, lon),
                    name_checked_at = excluded.name_checked_at
                """,
                (source_id, public_key, name, lat, lon, int(time.time())),
            ):
                pass

    @staticmethod
    async def sources_needing_names(older_than: int) -> list[str]:
        async with db.readonly() as conn:
            async with conn.execute(
                """
                SELECT source_id FROM broadcast_telemetry_sources
                WHERE name IS NULL AND (name_checked_at IS NULL OR name_checked_at < ?)
                """,
                (older_than,),
            ) as cursor:
                rows = await cursor.fetchall()
        return [row["source_id"] for row in rows]

    @staticmethod
    async def list_sources() -> list[dict]:
        """One summary row per source: name, last heard, newest readings."""
        async with db.readonly() as conn:
            async with conn.execute(
                """
                SELECT s.source_id, s.public_key, s.name, s.lat, s.lon,
                       s.favorite AS favorite,
                       COUNT(p.packet_hash) AS packet_count,
                       MAX(p.heard_at) AS last_heard_at,
                       MIN(p.heard_at) AS first_heard_at
                FROM broadcast_telemetry_sources s
                JOIN broadcast_telemetry_packets p ON p.source_id = s.source_id
                GROUP BY s.source_id
                ORDER BY s.favorite DESC, last_heard_at DESC
                """
            ) as cursor:
                sources = [dict(row) for row in await cursor.fetchall()]

            for source in sources:
                sid = source["source_id"]
                source["favorite"] = bool(source["favorite"])
                async with conn.execute(
                    """
                    SELECT observer, origin, snr, rssi, hops FROM broadcast_telemetry_packets
                    WHERE source_id = ? ORDER BY heard_at DESC LIMIT 1
                    """,
                    (sid,),
                ) as cursor:
                    last = await cursor.fetchone()
                source.update(
                    last_observer=last["observer"] if last else None,
                    last_origin=last["origin"] if last else None,
                    last_snr=last["snr"] if last else None,
                    last_rssi=last["rssi"] if last else None,
                    last_hops=last["hops"] if last else None,
                )
                latest: dict[str, dict | None] = {}
                for kind, channel in ((BATTERY, 0), (TEMPERATURE, 0), (NOISE, 1)):
                    async with conn.execute(
                        """
                        SELECT epoch, value FROM broadcast_telemetry_samples
                        WHERE source_id = ? AND kind = ? AND channel = ? AND value IS NOT NULL
                        ORDER BY epoch DESC LIMIT 1
                        """,
                        (sid, kind, channel),
                    ) as cursor:
                        row = await cursor.fetchone()
                    latest[kind] = {"epoch": row["epoch"], "value": row["value"]} if row else None
                source["latest"] = latest
                async with conn.execute(
                    """
                    SELECT DISTINCT kind, channel FROM broadcast_telemetry_samples
                    WHERE source_id = ? ORDER BY kind, channel
                    """,
                    (sid,),
                ) as cursor:
                    source["series"] = [
                        {"kind": r["kind"], "channel": r["channel"]}
                        for r in await cursor.fetchall()
                    ]
        return sources

    @staticmethod
    async def get_history(source_id: str, since_epoch: int) -> list[dict]:
        async with db.readonly() as conn:
            async with conn.execute(
                """
                SELECT kind, channel, epoch, value, status
                FROM broadcast_telemetry_samples
                WHERE source_id = ? AND epoch >= ?
                ORDER BY epoch ASC
                """,
                (source_id.lower(), since_epoch),
            ) as cursor:
                rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    async def get_packets(source_id: str, limit: int = 50) -> list[dict]:
        async with db.readonly() as conn:
            async with conn.execute(
                """
                SELECT packet_hash, marker, kind, channel, first_epoch, last_epoch,
                       sample_count, heard_at, origin, observer, snr, rssi, hops
                FROM broadcast_telemetry_packets
                WHERE source_id = ? ORDER BY heard_at DESC LIMIT ?
                """,
                (source_id.lower(), limit),
            ) as cursor:
                rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    async def set_favorite(source_id: str, favorite: bool) -> bool:
        """Pin or unpin a source. Returns False if the source is unknown."""
        async with db.tx() as conn:
            async with conn.execute(
                "UPDATE broadcast_telemetry_sources SET favorite = ? WHERE source_id = ?",
                (1 if favorite else 0, source_id.lower()),
            ) as cursor:
                return cursor.rowcount > 0

    @staticmethod
    async def delete_source(source_id: str, now: int | None = None) -> int:
        """Remove a source's packets and samples and hide what was heard until now.

        The source row stays (name cache, hidden_before) with its favourite cleared.
        Returns the number of packets removed; 0 means nothing was stored for it.
        """
        sid = source_id.lower()
        cutoff = int(now if now is not None else time.time())
        async with db.tx() as conn:
            async with conn.execute(
                "DELETE FROM broadcast_telemetry_packets WHERE source_id = ?", (sid,)
            ) as cursor:
                removed = cursor.rowcount
            async with conn.execute(
                "DELETE FROM broadcast_telemetry_samples WHERE source_id = ?", (sid,)
            ):
                pass
            async with conn.execute(
                """
                INSERT INTO broadcast_telemetry_sources (source_id, favorite, hidden_before)
                VALUES (?, 0, ?)
                ON CONFLICT (source_id) DO UPDATE SET
                    favorite = 0, hidden_before = excluded.hidden_before
                """,
                (sid, cutoff),
            ):
                pass
        return removed

    # ── Settings row (Settings page → Repeater Telemetry) ──────────────────

    @staticmethod
    async def get_settings_json() -> str | None:
        async with db.readonly() as conn:
            async with conn.execute(
                "SELECT config FROM broadcast_telemetry_settings WHERE id = 1"
            ) as cursor:
                row = await cursor.fetchone()
        return row["config"] if row else None

    @staticmethod
    async def save_settings_json(config_json: str) -> None:
        async with db.tx() as conn:
            await conn.execute(
                """
                INSERT INTO broadcast_telemetry_settings (id, config, updated_at) VALUES (1, ?, ?)
                ON CONFLICT (id) DO UPDATE SET
                    config = excluded.config, updated_at = excluded.updated_at
                """,
                (config_json, int(time.time())),
            )

    @staticmethod
    async def delete_settings() -> None:
        async with db.tx() as conn:
            await conn.execute("DELETE FROM broadcast_telemetry_settings WHERE id = 1")

    @staticmethod
    async def logged_packets_since(
        since: int, after_id: int = 0, limit: int = 2000
    ) -> list[tuple[int, int, bytes]]:
        """(id, timestamp, data) of raw packets our radio logged, oldest id first."""
        async with db.readonly() as conn:
            async with conn.execute(
                "SELECT id, timestamp, data FROM raw_packets WHERE timestamp >= ? AND id > ?"
                " ORDER BY id LIMIT ?",
                (since, after_id, limit),
            ) as cursor:
                return [(r[0], r[1], bytes(r[2])) for r in await cursor.fetchall()]
