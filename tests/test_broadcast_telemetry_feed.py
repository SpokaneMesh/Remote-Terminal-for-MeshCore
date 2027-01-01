"""Storage, CoreScope feed and API for repeater telemetry broadcasts."""

import asyncio
import time
from unittest.mock import patch

import httpx
import pytest

from app.models import CONTACT_TYPE_REPEATER
from app.repository import ContactRepository
from app.repository.broadcast_telemetry import BroadcastTelemetryRepository, PacketMeta
from app.services import telemetry_config, telemetry_feed
from app.services.telemetry_config import TelemetryConfig, TelemetryFeed
from app.telemetry_broadcast import decode_telemetry_payload

SOURCE = "744f7c7f27327fdf"


def _payload(marker: bytes, first_epoch: int, codes: list[int], interval: int = 30) -> bytes:
    return (
        marker
        + bytes.fromhex(SOURCE)
        + first_epoch.to_bytes(4, "little")
        + interval.to_bytes(2, "little")
        + bytes([len(codes)])
        + bytes(codes)
    )


def _packet(payload: bytes) -> bytes:
    # Direct route, RAW_CUSTOM, one 1-byte hop.
    return bytes([0x3E, 0x01, 0xD0]) + payload


def _recent_epoch(hours_ago: int) -> int:
    now = int(time.time())
    return now - now % 1800 - hours_ago * 3600


def _corescope_record(raw: bytes, packet_hash: str, ts: int) -> dict:
    from datetime import UTC, datetime

    iso = datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "hash": packet_hash,
        "raw_hex": raw.hex().upper(),
        "timestamp": iso,
        "first_seen": iso,
        "observer_name": "N7JMV-RAVENS-RP",
        "snr": 10,
        "rssi": -87,
        "payload_type": 15,
    }


@pytest.fixture(autouse=True)
def _reset_feed_state():
    telemetry_feed._state.statuses.clear()
    yield
    telemetry_feed._state.statuses.clear()


async def test_record_dedupes_and_merges_overlapping_batches(test_db):
    start = _recent_epoch(4)
    first = decode_telemetry_payload(_payload(b"TVB1", start, [200, 210, 220]))
    second = decode_telemetry_payload(_payload(b"TVB1", start + 1800, [0, 230, 240]))
    meta = PacketMeta(packet_hash="scope4:aa", heard_at=start + 9000, origin="scope4", raw_hex="00")

    assert await BroadcastTelemetryRepository.record(first, meta)
    assert not await BroadcastTelemetryRepository.record(first, meta)  # same hash
    assert await BroadcastTelemetryRepository.record(
        second,
        PacketMeta(packet_hash="scope4:bb", heard_at=start + 9900, origin="scope4", raw_hex="00"),
    )

    history = await BroadcastTelemetryRepository.get_history(SOURCE, start - 1)
    by_epoch = {row["epoch"]: row for row in history}
    assert len(by_epoch) == 4
    # A later "missing" sample must not wipe out an earlier real reading.
    assert by_epoch[start + 1800]["value"] == pytest.approx(1.88 + 2.08)
    assert by_epoch[start + 5400]["value"] == pytest.approx(1.88 + 2.38)

    sources = await BroadcastTelemetryRepository.list_sources()
    assert len(sources) == 1
    assert sources[0]["packet_count"] == 2
    assert sources[0]["latest"]["battery"]["value"] == pytest.approx(4.26)
    assert sources[0]["latest"]["temperature"] is None
    assert sources[0]["last_observer"] is None


async def test_poll_corescope_stores_only_telemetry_and_is_idempotent(test_db):
    start = _recent_epoch(6)
    telemetry = _packet(_payload(b"TTB1", start, [53, 60, 63]))
    other = _packet(b"NOT TELEMETRY AT ALL")
    seen_params = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/packets":
            seen_params.append(dict(request.url.params))
            return httpx.Response(
                200,
                json={
                    "packets": [
                        _corescope_record(telemetry, "6bc6ce8ed4569ac3", start + 7200),
                        _corescope_record(other, "1111111111111111", start + 7300),
                    ]
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        status = await telemetry_feed.poll_corescope(client, "scope4", "http://scope4")
        assert status.last_error is None
        assert status.packets_seen == 1
        assert status.packets_stored == 1
        status = await telemetry_feed.poll_corescope(client, "scope4", "http://scope4")
        assert status.packets_stored == 1  # second poll found nothing new

    assert seen_params[0]["type"] == "15"
    assert seen_params[0]["order"] == "asc"
    # Second poll resumes an hour before the newest packet instead of backfilling.
    assert seen_params[1]["since"] == telemetry_feed._iso(start + 7200 - 3600)

    sources = await BroadcastTelemetryRepository.list_sources()
    assert sources[0]["last_observer"] == "N7JMV-RAVENS-RP"
    assert sources[0]["last_origin"] == "scope4"
    assert sources[0]["latest"]["temperature"]["value"] == 10.0


async def test_poll_corescope_records_errors(test_db):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        status = await telemetry_feed.poll_corescope(client, "scope4", "http://scope4")
    assert status.last_error and "502" in status.last_error
    assert status.last_success_at is None


async def test_resolve_names_prefers_contacts_then_corescope(test_db):
    start = _recent_epoch(2)
    other_source = "1122334455667788"
    for sid, h in ((SOURCE, "a"), (other_source, "b")):
        payload = _payload(b"TVB1", start, [200])
        payload = payload[:4] + bytes.fromhex(sid) + payload[12:]
        await BroadcastTelemetryRepository.record(
            decode_telemetry_payload(payload),
            PacketMeta(packet_hash=h, heard_at=start, origin="scope4", raw_hex="00"),
        )
    await ContactRepository.upsert(
        {
            "public_key": SOURCE + "00" * 24,
            "name": "Mount Catherine",
            "type": CONTACT_TYPE_REPEATER,
            "flags": 0,
            "direct_path": None,
            "direct_path_len": -1,
            "direct_path_hash_mode": -1,
            "last_advert": None,
            "lat": 47.36,
            "lon": -121.36,
            "last_seen": None,
            "on_radio": False,
            "last_contacted": None,
            "first_seen": None,
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["q"] == other_source
        return httpx.Response(
            200, json={"nodes": [{"public_key": other_source + "ab" * 24, "name": "Far Away"}]}
        )

    with patch.object(
        telemetry_config._state,
        "config",
        TelemetryConfig(feeds=[TelemetryFeed(label="scope4", url="http://scope4", kind="packets")]),
    ):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await telemetry_feed.resolve_names(client)

    names = {s["source_id"]: s["name"] for s in await BroadcastTelemetryRepository.list_sources()}
    assert names == {SOURCE: "Mount Catherine", other_source: "Far Away"}


async def test_radio_packets_are_decoded_by_the_packet_processor(test_db):
    from app.packet_processor import process_raw_packet

    start = _recent_epoch(3)
    raw = _packet(_payload(b"TVB1", start, [220, 221]))
    with patch("app.packet_processor.broadcast_event", lambda *a, **k: None):
        await process_raw_packet(raw, timestamp=start + 3600, snr=7.5, rssi=-90)

    sources = await BroadcastTelemetryRepository.list_sources()
    assert len(sources) == 1
    assert sources[0]["last_origin"] == "radio"
    assert sources[0]["last_snr"] == 7.5
    assert sources[0]["last_hops"] == 1


async def test_api_lists_sources_and_history(test_db, client):
    start = _recent_epoch(5)
    await BroadcastTelemetryRepository.record(
        decode_telemetry_payload(_payload(b"TTB1", start, [55, 56])),
        PacketMeta(
            packet_hash="x", heard_at=start + 3600, origin="scope4", raw_hex="00", observer="obs"
        ),
    )
    async with client:
        response = await client.get("/api/broadcast-telemetry/sources")
        assert response.status_code == 200
        body = response.json()
        assert body["sources"][0]["source_id"] == SOURCE
        assert body["sources"][0]["latest"]["temperature"]["value"] == 3.0

        response = await client.get(f"/api/broadcast-telemetry/sources/{SOURCE}/history?days=7")
        assert response.status_code == 200
        body = response.json()
        assert [s["value"] for s in body["samples"]] == [2.0, 3.0]
        assert body["packets"][0]["observer"] == "obs"

        assert (await client.get("/api/broadcast-telemetry/sources/zz/history")).status_code == 400
        missing = await client.get("/api/broadcast-telemetry/sources/0000000000000000/history")
        assert missing.status_code == 404


# ── Favourites and delete (SpokaneMesh fork) ────────────────────────────────

OTHER = "0123456789abcdef"


def _payload_for(source: str, marker: bytes, first_epoch: int, codes: list[int]) -> bytes:
    return (
        marker
        + bytes.fromhex(source)
        + first_epoch.to_bytes(4, "little")
        + (30).to_bytes(2, "little")
        + bytes([len(codes)])
        + bytes(codes)
    )


async def _store(source: str, heard_at: int, packet_hash: str, first_epoch: int | None = None):
    first = first_epoch if first_epoch is not None else heard_at - 3600
    return await BroadcastTelemetryRepository.record(
        decode_telemetry_payload(_payload_for(source, b"TTB1", first, [55, 56])),
        PacketMeta(packet_hash=packet_hash, heard_at=heard_at, origin="scope4", raw_hex="00"),
    )


async def test_favorites_sort_first_and_survive_new_packets(test_db):
    start = _recent_epoch(6)
    await _store(SOURCE, start, "a")  # older
    await _store(OTHER, start + 3600, "b")  # newer: first by default
    assert [s["source_id"] for s in await BroadcastTelemetryRepository.list_sources()] == [
        OTHER,
        SOURCE,
    ]
    assert await BroadcastTelemetryRepository.set_favorite(SOURCE, True)
    sources = await BroadcastTelemetryRepository.list_sources()
    assert [s["source_id"] for s in sources] == [SOURCE, OTHER]
    assert sources[0]["favorite"] is True and sources[1]["favorite"] is False
    await _store(SOURCE, start + 100, "c")
    assert (await BroadcastTelemetryRepository.list_sources())[0]["favorite"] is True
    assert not await BroadcastTelemetryRepository.set_favorite("ffffffffffffffff", True)


async def test_delete_removes_source_and_ignores_replays_until_it_sends_again(test_db):
    start = _recent_epoch(8)
    await _store(SOURCE, start, "a")
    await _store(OTHER, start, "b")
    await BroadcastTelemetryRepository.set_favorite(SOURCE, True)

    deleted_at = start + 7200
    assert await BroadcastTelemetryRepository.delete_source(SOURCE, now=deleted_at) == 1
    assert [s["source_id"] for s in await BroadcastTelemetryRepository.list_sources()] == [OTHER]
    assert await BroadcastTelemetryRepository.get_history(SOURCE, 0) == []

    # A CoreScope poll offering the old packet (or any heard before the delete) is ignored.
    assert not await _store(SOURCE, start, "a")
    assert not await _store(SOURCE, deleted_at, "late-dup")
    assert [s["source_id"] for s in await BroadcastTelemetryRepository.list_sources()] == [OTHER]

    # Heard after the delete: it is sending again and comes back, without old samples
    # and without its old favourite.
    assert await _store(SOURCE, deleted_at + 1800, "new", first_epoch=deleted_at - 900)
    sources = await BroadcastTelemetryRepository.list_sources()
    back = next(s for s in sources if s["source_id"] == SOURCE)
    assert back["favorite"] is False and back["packet_count"] == 1
    epochs = [row["epoch"] for row in await BroadcastTelemetryRepository.get_history(SOURCE, 0)]
    assert epochs == [deleted_at + 900]  # deleted_at - 900 was before the delete: dropped
    assert await BroadcastTelemetryRepository.delete_source("ffffffffffffffff") == 0


async def test_api_favorite_and_delete(test_db, client):
    start = _recent_epoch(5)
    await _store(SOURCE, start, "x")
    async with client:
        response = await client.put(
            f"/api/broadcast-telemetry/sources/{SOURCE.upper()}/favorite", json={"favorite": True}
        )
        assert response.status_code == 200
        assert response.json() == {"source_id": SOURCE, "favorite": True}
        body = (await client.get("/api/broadcast-telemetry/sources")).json()
        assert body["sources"][0]["favorite"] is True

        missing = await client.put(
            "/api/broadcast-telemetry/sources/ffffffffffffffff/favorite", json={"favorite": True}
        )
        assert missing.status_code == 404
        bad = await client.put("/api/broadcast-telemetry/sources/zz/favorite", json={"favorite": 1})
        assert bad.status_code in (400, 422)

        response = await client.delete(f"/api/broadcast-telemetry/sources/{SOURCE}")
        assert response.status_code == 200
        assert response.json() == {"source_id": SOURCE, "packets_removed": 1}
        assert (await client.get("/api/broadcast-telemetry/sources")).json()["sources"] == []
        again = await client.delete(f"/api/broadcast-telemetry/sources/{SOURCE}")
        assert again.status_code == 404


# ── Settings (SpokaneMesh fork) ─────────────────────────────────────────────


@pytest.fixture
def fresh_config():
    saved = (telemetry_config._state.config, telemetry_config._state.saved)
    telemetry_config._state.config, telemetry_config._state.saved = None, False
    yield
    telemetry_config._state.config, telemetry_config._state.saved = saved


async def test_settings_default_to_env_until_saved(test_db, fresh_config):
    with (
        patch.object(telemetry_config.settings, "telemetry_corescope_urls", "scope4=http://s4/"),
        patch.object(telemetry_config.settings, "telemetry_corescope_api_urls", "scope3=http://s3"),
        patch.object(telemetry_config.settings, "telemetry_poll_seconds", 90),
    ):
        config = await telemetry_config.load()
        assert not telemetry_config.is_saved()
        assert [(f.label, f.url, f.kind) for f in config.feeds] == [
            ("scope4", "http://s4", "packets"),
            ("scope3", "http://s3", "api"),
        ]
        assert config.poll_hours == 3  # never below the 3-hour floor

        await telemetry_config.save(
            TelemetryConfig(
                feeds=[TelemetryFeed(label="inwmesh", url="https://scope.inwmesh.org")],
                keep_days=30,
            )
        )
        reloaded = await telemetry_config.load()
        assert telemetry_config.is_saved()
        assert reloaded.enabled_feeds("api") == [("inwmesh", "https://scope.inwmesh.org")]
        assert reloaded.keep_days == 30

        await telemetry_config.reset()
        assert not telemetry_config.is_saved()
        assert telemetry_config.current().feeds[0].label == "scope4"


def test_settings_validation():
    with pytest.raises(ValueError, match="own name"):
        TelemetryConfig(
            feeds=[
                TelemetryFeed(label="a", url="http://x"),
                TelemetryFeed(label="A", url="http://y", kind="packets"),
            ]
        )
    with pytest.raises(ValueError, match="below the low mark"):
        TelemetryConfig(battery_low_v=3.3, battery_critical_v=3.3)
    with pytest.raises(ValueError, match="http"):
        TelemetryFeed(label="a", url="ftp://x")
    with pytest.raises(ValueError, match="plain address"):
        TelemetryFeed(label="a", url="https://user:pw@x")
    with pytest.raises(ValueError, match="Name"):
        TelemetryFeed(label="bad name", url="http://x")
    assert TelemetryFeed(label="x", url=" https://x/ ").url == "https://x"


async def test_disabled_and_removed_feeds_are_not_polled(test_db, fresh_config):
    polled = []

    def handler(request: httpx.Request) -> httpx.Response:
        polled.append(request.url.host)
        return httpx.Response(200, json={"packets": [], "repeaters": []})

    await telemetry_config.save(
        TelemetryConfig(
            feeds=[
                TelemetryFeed(label="on", url="http://on", kind="packets"),
                TelemetryFeed(label="off", url="http://off", kind="api", enabled=False),
            ]
        )
    )
    telemetry_feed._on_config_change(telemetry_config.current())
    real_client = httpx.AsyncClient
    with patch.object(
        telemetry_feed.httpx,
        "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    ):
        await telemetry_feed.poll_once()
    assert polled == ["on"]
    assert [s.label for s in telemetry_feed.feed_statuses()] == ["on"]


async def test_api_settings_endpoints(test_db, client, fresh_config):
    async with client:
        body = (await client.get("/api/broadcast-telemetry/settings")).json()
        assert body["saved"] is False
        assert body["defaults"]["battery_low_v"] == 3.4

        new = {
            "feeds": [{"label": "inwmesh", "url": "https://scope.inwmesh.org/", "kind": "api"}],
            "poll_hours": 6,
            "backfill_days": 30,
            "keep_days": 120,
            "battery_low_v": 3.5,
            "battery_critical_v": 3.3,
            "stale_days": 3,
        }
        response = await client.put("/api/broadcast-telemetry/settings", json=new)
        assert response.status_code == 200
        body = response.json()
        assert body["saved"] is True
        assert body["config"]["feeds"][0]["url"] == "https://scope.inwmesh.org"
        assert body["config"]["feeds"][0]["enabled"] is True

        sources = (await client.get("/api/broadcast-telemetry/sources")).json()
        assert sources["display"] == {
            "battery_low_v": 3.5,
            "battery_critical_v": 3.3,
            "stale_days": 3,
        }

        bad = await client.put(
            "/api/broadcast-telemetry/settings", json={**new, "battery_critical_v": 3.6}
        )
        assert bad.status_code == 422

        response = await client.delete("/api/broadcast-telemetry/settings")
        assert response.json()["saved"] is False

        bad_url = await client.post(
            "/api/broadcast-telemetry/settings/test-feed", json={"url": "file:///etc/passwd"}
        )
        assert bad_url.status_code == 400


async def test_test_feed_reports_answers_and_errors():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/telemetry/latest":
            return httpx.Response(200, json={"repeaters": [{}, {}]})
        return httpx.Response(404)

    real_client = httpx.AsyncClient
    with patch.object(
        telemetry_feed.httpx,
        "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    ):
        assert await telemetry_feed.test_feed("http://x", "api") == (
            True,
            "Telemetry API answered: 2 repeaters in the last 30 days",
        )
        ok, detail = await telemetry_feed.test_feed("http://x", "packets")
        assert not ok and detail == "HTTP 404"


async def test_api_feed_skips_a_repeater_without_node_telemetry(test_db):
    now = int(time.time())
    key_missing = "aa" * 32
    key_ok = "bb" * 32
    series = {
        "kind": "battery",
        "channel": 1,
        "samples": [{"t": now - 600, "v": 4.1, "s": "value"}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/telemetry/latest":
            return httpx.Response(
                200, json={"repeaters": [{"public_key": key_missing}, {"public_key": key_ok}]}
            )
        if key_missing in request.url.path:
            return httpx.Response(404, json={"error": "not found"})
        return httpx.Response(
            200, json={"series": [series], "last_received": telemetry_feed._iso(now - 600)}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        status = await telemetry_feed.poll_corescope_api(client, "pub", "http://pub")
    assert status.last_error is None
    ids = [s["source_id"] for s in await BroadcastTelemetryRepository.list_sources()]
    assert ids == [key_ok[:16]]


# ── Channel telemetry heard by our radio (SpokaneMesh fork) ─────────────────


def _channel_packet(block: bytes, channel: str = "#inwm-telemetry", data_type: int = 0xFF54):
    import hashlib
    import hmac

    from Crypto.Cipher import AES

    from app.telemetry_broadcast import channel_key_from_setting

    key = channel_key_from_setting(channel)
    inner = data_type.to_bytes(2, "little") + bytes([len(block)]) + block
    inner += bytes(-len(inner) % 16)
    ct = AES.new(key, AES.MODE_ECB).encrypt(inner)
    mac = hmac.new(key + bytes(16), ct, hashlib.sha256).digest()[:2]
    payload = bytes([hashlib.sha256(key).digest()[0]]) + mac + ct
    # 0x18 = GRP_DATA, transport flood; 4 transport-code bytes; path_len 0
    raw = bytes([0x18, 0xB9, 0x21, 0x00, 0x00, 0x00]) + payload
    return raw, payload


def test_channel_telemetry_decodes_and_rejects_other_keys_and_types():
    from app.telemetry_broadcast import channel_key_from_setting, decode_channel_telemetry

    start = _recent_epoch(4)
    block = _payload(b"TVB1", start, [200, 210])
    _raw, payload = _channel_packet(block)
    key = channel_key_from_setting("#inwm-telemetry")
    decoded = decode_channel_telemetry(payload, key)
    assert decoded is not None and decoded.source_id == SOURCE and decoded.kind == "battery"
    assert decode_channel_telemetry(payload, channel_key_from_setting("#other")) is None
    _raw, other_type = _channel_packet(block, data_type=0xFF00)
    assert decode_channel_telemetry(other_type, key) is None
    secret = "00112233445566778899aabbccddeeff"
    _raw, private = _channel_packet(block, channel=secret)
    assert decode_channel_telemetry(private, channel_key_from_setting(secret)) is not None


async def test_radio_channel_telemetry_is_stored_for_configured_channels(test_db, fresh_config):
    start = _recent_epoch(4)
    raw, payload = _channel_packet(_payload(b"TVB1", start, [200, 210]))
    await telemetry_config.save(TelemetryConfig())  # default: #inwm-telemetry
    telemetry_feed._on_config_change(telemetry_config.current())
    assert await telemetry_feed.record_radio_channel_packet(
        raw, payload, "radio:abc", start + 4000, snr=5.0, rssi=-90, path_length=2
    )
    sources = await BroadcastTelemetryRepository.list_sources()
    assert sources[0]["last_origin"] == "radio"
    assert sources[0]["last_observer"] == "this radio (#inwm-telemetry)"

    await telemetry_config.save(TelemetryConfig(channels=[]))
    telemetry_feed._on_config_change(telemetry_config.current())
    raw2, payload2 = _channel_packet(_payload(b"TTB1", start, [55, 56]))
    assert not await telemetry_feed.record_radio_channel_packet(
        raw2, payload2, "radio:def", start + 4000, snr=None, rssi=None, path_length=0
    )


async def test_backfill_decodes_packets_the_radio_logged(test_db, fresh_config):
    from app.repository.raw_packets import RawPacketRepository

    start = _recent_epoch(4)
    raw, _ = _channel_packet(_payload(b"TVB1", start, [200, 210]))
    await RawPacketRepository.create(raw, start + 3600)
    await RawPacketRepository.create(bytes([0x11, 0x00]) + b"not telemetry", start + 3600)
    await telemetry_config.save(TelemetryConfig())
    telemetry_feed._on_config_change(telemetry_config.current())
    if telemetry_feed._state.backfill_task:
        await telemetry_feed._state.backfill_task
    assert await telemetry_feed.backfill_radio_channel_telemetry(30) == 0  # already done
    sources = await BroadcastTelemetryRepository.list_sources()
    assert [s["source_id"] for s in sources] == [SOURCE]


def test_channel_setting_validation():
    assert TelemetryConfig(channels=[" #INWM-Telemetry ", ""]).channels == ["#inwm-telemetry"]
    with pytest.raises(ValueError, match="32-digit hex"):
        TelemetryConfig(channels=["inwm-telemetry"])
    with pytest.raises(ValueError, match="twice"):
        TelemetryConfig(channels=["#a", "#A"])
    with pytest.raises(ValueError):
        TelemetryConfig(poll_hours=2)


async def test_manual_refresh_is_limited_to_every_10_minutes(test_db, fresh_config):
    calls = []

    async def fake_poll():
        calls.append(1)
        telemetry_feed._state.last_poll_done_at = now

    now = 1_800_000_000
    telemetry_feed._state.last_manual_at = None
    telemetry_feed._state.last_poll_done_at = None
    assert (await telemetry_feed.refresh_now(now))[0] is False  # no feed set up
    await telemetry_config.save(
        TelemetryConfig(feeds=[TelemetryFeed(label="pub", url="http://pub")])
    )
    with patch.object(telemetry_feed, "poll_once", fake_poll):
        assert await telemetry_feed.refresh_now(now) == (True, "Feeds checked.")
        checked, detail = await telemetry_feed.refresh_now(now + 60)
        assert not checked and "9 min" in detail
        assert (await telemetry_feed.refresh_now(now + 601))[0] is True
    assert len(calls) == 2


async def test_loop_waits_the_configured_hours_and_wakes_on_change(test_db, fresh_config):
    polls = []

    async def fake_poll():
        polls.append(1)

    await telemetry_config.save(TelemetryConfig(poll_hours=6))
    slept = []
    real_timeout = asyncio.timeout

    def spy_timeout(seconds):
        slept.append(seconds)
        return real_timeout(0.05)

    with (
        patch.object(telemetry_feed, "poll_once", fake_poll),
        patch.object(telemetry_feed.asyncio, "timeout", spy_timeout),
    ):
        task = asyncio.create_task(telemetry_feed._loop())
        await asyncio.sleep(0.12)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert slept and slept[0] == 6 * 3600
    assert len(polls) >= 2
