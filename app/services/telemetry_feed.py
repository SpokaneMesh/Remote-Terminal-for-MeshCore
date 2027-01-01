"""Pull repeater telemetry broadcasts from CoreScope and decode our own radio's.

Telemetry packets (RAW_CUSTOM, see app/telemetry_broadcast.py) are sent direct
to a nearby observer, so most of them never reach our radio. CoreScope already
stores every packet the MQTT observers upload; this loop asks each configured
CoreScope instance for new RAW_CUSTOM packets and keeps the ones that decode as
telemetry.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx

from app.decoder import parse_packet
from app.repository import ContactRepository
from app.repository.broadcast_telemetry import (
    BroadcastTelemetryRepository,
    PacketMeta,
    set_keep_days,
)
from app.services import telemetry_config
from app.telemetry_broadcast import (
    DecodedTelemetry,
    TelemetrySample,
    channel_hash,
    channel_key_from_setting,
    decode_channel_telemetry,
    decode_telemetry_packet,
    is_telemetry_payload,
)

logger = logging.getLogger(__name__)

_PAGE_SIZE = 500
_MAX_PAGES_PER_POLL = 40
_OVERLAP_SECONDS = 3600
_NAME_RECHECK_SECONDS = 6 * 3600
_HTTP_TIMEOUT = httpx.Timeout(20.0, connect=5.0)


@dataclass
class FeedStatus:
    label: str
    url: str
    kind: str = "packets"
    last_poll_at: int | None = None
    last_success_at: int | None = None
    last_error: str | None = None
    packets_seen: int = 0
    packets_stored: int = 0


@dataclass
class _FeedState:
    statuses: dict[str, FeedStatus] = field(default_factory=dict)
    task: asyncio.Task | None = None
    wake: asyncio.Event | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_poll_done_at: int | None = None
    last_manual_at: int | None = None
    channel_keys: list[tuple[str, bytes, int]] = field(default_factory=list)
    backfill_task: asyncio.Task | None = None


_state = _FeedState()


def feed_statuses() -> list[FeedStatus]:
    return list(_state.statuses.values())


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


async def record_radio_packet(
    raw_bytes: bytes,
    packet_hash: str,
    heard_at: int,
    *,
    snr: float | None,
    rssi: float | None,
) -> bool:
    """Store a telemetry packet heard by our own radio. Called for RAW_CUSTOM only."""
    decoded = decode_telemetry_packet(raw_bytes)
    if decoded is None:
        return False
    info = parse_packet(raw_bytes)
    return await BroadcastTelemetryRepository.record(
        decoded,
        PacketMeta(
            packet_hash=packet_hash,
            heard_at=heard_at,
            origin="radio",
            raw_hex=raw_bytes.hex(),
            observer="this radio",
            snr=snr,
            rssi=rssi,
            hops=info.path_length if info else None,
        ),
    )


async def _store_corescope_packet(label: str, packet: dict) -> bool | None:
    """Decode and store one CoreScope packet record. None = not telemetry."""
    raw_hex = packet.get("raw_hex") or ""
    try:
        raw = bytes.fromhex(raw_hex)
    except ValueError:
        return None
    info = parse_packet(raw)
    if info is None or not is_telemetry_payload(info.payload):
        return None
    decoded = decode_telemetry_packet(raw)
    if decoded is None:
        return None
    heard_at = (
        _parse_iso(packet.get("timestamp"))
        or _parse_iso(packet.get("first_seen"))
        or int(time.time())
    )
    packet_hash = str(packet.get("hash") or raw_hex[:32]).lower()
    return await BroadcastTelemetryRepository.record(
        decoded,
        PacketMeta(
            packet_hash=f"{label}:{packet_hash}",
            heard_at=heard_at,
            origin=label,
            raw_hex=raw_hex,
            observer=packet.get("observer_name") or packet.get("observer_id"),
            snr=packet.get("snr"),
            rssi=packet.get("rssi"),
            hops=info.path_length,
        ),
    )


async def poll_corescope(client: httpx.AsyncClient, label: str, base_url: str) -> FeedStatus:
    status = _status(label, base_url, "packets")
    status.last_poll_at = int(time.time())
    newest = await BroadcastTelemetryRepository.latest_heard_at(label)
    if newest is None:
        since = int(time.time()) - telemetry_config.current().backfill_days * 86400
    else:
        since = newest - _OVERLAP_SECONDS
    try:
        offset = 0
        for _ in range(_MAX_PAGES_PER_POLL):
            response = await client.get(
                f"{base_url}/api/packets",
                params={
                    "type": 15,
                    "since": _iso(since),
                    "order": "asc",
                    "limit": _PAGE_SIZE,
                    "offset": offset,
                },
            )
            response.raise_for_status()
            packets = response.json().get("packets") or []
            for packet in packets:
                stored = await _store_corescope_packet(label, packet)
                if stored is None:
                    continue
                status.packets_seen += 1
                if stored:
                    status.packets_stored += 1
            if len(packets) < _PAGE_SIZE:
                break
            offset += _PAGE_SIZE
        status.last_success_at = int(time.time())
        status.last_error = None
    except (httpx.HTTPError, ValueError) as exc:
        status.last_error = f"{type(exc).__name__}: {exc}"[:300]
        logger.warning("Telemetry feed %s (%s) failed: %s", label, base_url, status.last_error)
    return status


# CoreScope telemetry API kinds we store, with the block marker each came from.
_API_KINDS = {
    "temperature": ("TTB1", 30),
    "battery": ("TVB1", 30),
    "external_voltage": ("IVB1", 30),
    "external_current": ("ICB1", 30),
    "noise": ("N1B1", 15),
}


def api_series_to_decoded(source_id: str, series: dict) -> DecodedTelemetry | None:
    """One CoreScope /telemetry series as a DecodedTelemetry (samples keep their
    own times; derived kinds like external_power are skipped)."""
    kind = series.get("kind")
    if kind not in _API_KINDS:
        return None
    channel = int(series.get("channel") or 0)
    marker, interval = _API_KINDS[kind]
    if kind == "noise" and channel == 2:
        marker = "N2B1"
    samples = []
    for point in series.get("samples") or []:
        try:
            t = int(point["t"])
        except (KeyError, TypeError, ValueError):
            continue
        v = point.get("v")
        samples.append(
            TelemetrySample(t, float(v) if v is not None else None, point.get("s") or "missing")
        )
    if not samples:
        return None
    samples.sort(key=lambda s: s.epoch)
    return DecodedTelemetry(
        marker=marker,
        kind=kind,
        source_id=source_id,
        first_epoch=samples[0].epoch,
        interval_minutes=interval,
        channel=channel,
        samples=samples,
    )


async def poll_corescope_api(client: httpx.AsyncClient, label: str, base_url: str) -> FeedStatus:
    """Pull decoded readings from a CoreScope telemetry API (raw and channel)."""
    status = _status(label, base_url, "api")
    status.last_poll_at = int(time.time())
    first_poll = await BroadcastTelemetryRepository.latest_heard_at(label) is None
    days = telemetry_config.current().backfill_days if first_poll else 2
    try:
        response = await client.get(
            f"{base_url}/api/telemetry/latest", params={"days": min(days, 365)}
        )
        response.raise_for_status()
        repeaters = response.json().get("repeaters") or []
        for rep in repeaters:
            public_key = str(rep.get("public_key") or "").lower()
            source_id = str(rep.get("source_id") or public_key[:16]).lower()
            if len(public_key) != 64:
                continue  # node not known to CoreScope yet; its readings come later
            detail = await client.get(
                f"{base_url}/api/nodes/{public_key}/telemetry", params={"days": min(days, 365)}
            )
            if detail.status_code == 404:
                # Listed but no per-node telemetry (yet): skip it, keep the others.
                logger.debug("Telemetry API %s: no telemetry for %s", label, public_key[:12])
                continue
            detail.raise_for_status()
            body = detail.json()
            via = ", ".join(body.get("via") or []) or "api"
            heard_at = _parse_iso(body.get("last_received")) or int(time.time())
            for series in body.get("series") or []:
                decoded = api_series_to_decoded(source_id, series)
                if decoded is None:
                    continue
                stored = await BroadcastTelemetryRepository.record(
                    decoded,
                    PacketMeta(
                        # One row per new newest sample; unchanged series are no-ops.
                        packet_hash=f"{label}:api:{source_id}:{decoded.kind}:{decoded.channel}:{decoded.last_epoch}",
                        heard_at=heard_at,
                        origin=label,
                        raw_hex="",
                        observer=f"CoreScope API ({via})",
                        snr=None,
                        rssi=None,
                        hops=None,
                    ),
                )
                status.packets_seen += 1
                if stored:
                    status.packets_stored += 1
            if rep.get("name"):
                await BroadcastTelemetryRepository.set_source_name(
                    source_id, name=rep.get("name"), public_key=public_key, lat=None, lon=None
                )
        status.last_success_at = int(time.time())
        status.last_error = None
    except (httpx.HTTPError, ValueError) as exc:
        status.last_error = f"{type(exc).__name__}: {exc}"[:300]
        logger.warning("Telemetry API %s (%s) failed: %s", label, base_url, status.last_error)
    return status


async def resolve_names(client: httpx.AsyncClient) -> None:
    """Fill in names for source IDs from our contacts, then from CoreScope."""
    pending = await BroadcastTelemetryRepository.sources_needing_names(
        int(time.time()) - _NAME_RECHECK_SECONDS
    )
    for source_id in pending:
        name = public_key = None
        lat = lon = None
        contact = await ContactRepository.get_by_key_prefix(source_id)
        if contact is not None and contact.name:
            name, public_key, lat, lon = contact.name, contact.public_key, contact.lat, contact.lon
        else:
            config = telemetry_config.current()
            for _label, base_url in config.enabled_feeds("packets") + config.enabled_feeds("api"):
                try:
                    response = await client.get(
                        f"{base_url}/api/nodes/search", params={"q": source_id}
                    )
                    response.raise_for_status()
                    nodes = [
                        n
                        for n in response.json().get("nodes") or []
                        if str(n.get("public_key", "")).lower().startswith(source_id)
                    ]
                except (httpx.HTTPError, ValueError):
                    continue
                if len(nodes) == 1:
                    node = nodes[0]
                    name = node.get("name")
                    public_key = str(node.get("public_key")).lower()
                    lat, lon = node.get("lat"), node.get("lon")
                    break
        await BroadcastTelemetryRepository.set_source_name(
            source_id, name=name, public_key=public_key, lat=lat, lon=lon
        )


def _status(label: str, url: str, kind: str) -> FeedStatus:
    status = _state.statuses.get(label)
    if status is None or status.url != url or status.kind != kind:
        status = _state.statuses[label] = FeedStatus(label=label, url=url, kind=kind)
    return status


def _sync_statuses(config: telemetry_config.TelemetryConfig) -> None:
    """Show one status per enabled feed; drop feeds that were removed or turned off."""
    wanted = {f.label: f for f in config.feeds if f.enabled}
    for label in list(_state.statuses):
        if label not in wanted:
            del _state.statuses[label]
    for feed in wanted.values():
        _status(feed.label, feed.url, feed.kind)


def _channel_label(value: str) -> str:
    return value if value.startswith("#") else f"private {value[:4]}…"


def _on_config_change(config: telemetry_config.TelemetryConfig) -> None:
    set_keep_days(config.keep_days)
    _sync_statuses(config)
    old = [k for _, k, _ in _state.channel_keys]
    keys = []
    for value in config.channels:
        key = channel_key_from_setting(value)
        keys.append((_channel_label(value), key, channel_hash(key)))
    _state.channel_keys = keys
    if [k for _, k, _ in keys] != old and keys:
        _start_backfill(config.backfill_days)
    if _state.wake is not None:
        _state.wake.set()  # poll now with the new settings


async def poll_once() -> None:
    async with _state.lock:
        await _poll_once_locked()
        _state.last_poll_done_at = int(time.time())


async def _poll_once_locked() -> None:
    config = telemetry_config.current()
    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
        for label, base_url in config.enabled_feeds("packets"):
            await poll_corescope(client, label, base_url)
        for label, base_url in config.enabled_feeds("api"):
            await poll_corescope_api(client, label, base_url)
        # Names come from our contacts first, then from any CoreScope feed.
        await resolve_names(client)


async def _loop() -> None:
    wake = _state.wake = asyncio.Event()
    while True:
        wake.clear()
        try:
            await poll_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Telemetry feed poll failed")
        try:
            async with asyncio.timeout(telemetry_config.current().poll_hours * 3600):
                await wake.wait()
        except TimeoutError:
            pass


MANUAL_REFRESH_SECONDS = 600


async def refresh_now(now: int | None = None) -> tuple[bool, str]:
    """Check the CoreScope feeds now (the page's refresh button), at most every 10 min."""
    config = telemetry_config.current()
    if not (config.enabled_feeds("packets") or config.enabled_feeds("api")):
        return False, "No CoreScope feed is set up."
    now = int(now if now is not None else time.time())
    last = max(_state.last_manual_at or 0, _state.last_poll_done_at or 0)
    wait = last + MANUAL_REFRESH_SECONDS - now
    if wait > 0:
        return False, f"Feeds were checked recently; next manual check in {max(1, wait // 60)} min."
    _state.last_manual_at = now
    await poll_once()
    return True, "Feeds checked."


async def record_radio_channel_packet(
    raw_bytes: bytes,
    payload: bytes,
    packet_hash: str,
    heard_at: int,
    *,
    snr: float | None,
    rssi: float | None,
    path_length: int | None,
) -> bool:
    """Store channel telemetry (GRP_DATA 0xFF54) heard by our own radio."""
    if not payload:
        return False
    for label, key, chash in _state.channel_keys:
        if payload[0] != chash:
            continue
        decoded = decode_channel_telemetry(payload, key)
        if decoded is None:
            continue
        return await BroadcastTelemetryRepository.record(
            decoded,
            PacketMeta(
                packet_hash=packet_hash,
                heard_at=heard_at,
                origin="radio",
                raw_hex=raw_bytes.hex(),
                observer=f"this radio ({label})",
                snr=snr,
                rssi=rssi,
                hops=path_length,
            ),
        )
    return False


async def backfill_radio_channel_telemetry(days: int) -> int:
    """Decode channel telemetry from packets the radio logged before (raw_packets)."""
    from app.decoder import PayloadType
    from app.path_utils import calculate_packet_hash

    stored = 0
    since = int(time.time()) - days * 86400
    after_id = 0
    while True:
        rows = await BroadcastTelemetryRepository.logged_packets_since(since, after_id)
        if not rows:
            break
        after_id = rows[-1][0]
        for _id, ts, data in rows:
            if not data or (data[0] >> 2) & 0x0F != PayloadType.GROUP_DATA:
                continue
            stored += await _backfill_one(data, ts, calculate_packet_hash)
        await asyncio.sleep(0)
    if stored:
        logger.info(
            "Channel telemetry: decoded %d logged packets from the last %d days", stored, days
        )
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
            await resolve_names(client)
    return stored


async def _backfill_one(data: bytes, ts: int, calculate_packet_hash) -> int:
    from app.decoder import PayloadType

    info = parse_packet(data)
    if info is None or info.payload_type != PayloadType.GROUP_DATA:
        return 0
    ok = await record_radio_channel_packet(
        data,
        info.payload,
        f"radio:{calculate_packet_hash(data).lower()}",
        ts,
        snr=None,
        rssi=None,
        path_length=info.path_length,
    )
    return 1 if ok else 0


def _start_backfill(days: int) -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    if _state.backfill_task is not None and not _state.backfill_task.done():
        return

    async def run() -> None:
        try:
            await backfill_radio_channel_telemetry(days)
        except Exception:
            logger.warning("Channel telemetry backfill failed", exc_info=True)

    _state.backfill_task = asyncio.create_task(run())


async def test_feed(url: str, kind: str) -> tuple[bool, str]:
    """Try a CoreScope address from the Settings page. Returns (ok, what was found)."""
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
            if kind == "api":
                response = await client.get(f"{url}/api/telemetry/latest", params={"days": 30})
                response.raise_for_status()
                count = len(response.json().get("repeaters") or [])
                return True, f"Telemetry API answered: {count} repeaters in the last 30 days"
            response = await client.get(
                f"{url}/api/packets", params={"type": 15, "limit": 50, "order": "desc"}
            )
            response.raise_for_status()
            body = response.json()
            count = len(body.get("packets") or []) if isinstance(body, dict) else 0
            return True, f"Packet feed answered: {count} recent custom packets"
    except httpx.HTTPStatusError as exc:
        hint = " (this CoreScope may not have the telemetry API)" if kind == "api" else ""
        return False, f"HTTP {exc.response.status_code}{hint}"
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        return False, f"{type(exc).__name__}: {exc}"[:300] or "No answer"


def start_telemetry_feed() -> None:
    telemetry_config.on_change(_on_config_change)
    _on_config_change(telemetry_config.current())
    if _state.task is None or _state.task.done():
        _state.task = asyncio.create_task(_loop())
        labels = [f.label for f in telemetry_config.current().feeds if f.enabled]
        logger.info("Started telemetry feed (%s)", ", ".join(labels) or "no CoreScope feeds yet")


async def stop_telemetry_feed() -> None:
    task = _state.task
    if task and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    _state.task = None
    _state.wake = None
