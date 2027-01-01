"""Repeater telemetry broadcasts: sources, history and feed status."""

import time

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from app.repository.broadcast_telemetry import BroadcastTelemetryRepository
from app.services import telemetry_config
from app.services.telemetry_config import TelemetryConfig, TelemetryFeed
from app.services.telemetry_feed import feed_statuses, refresh_now, test_feed

router = APIRouter(prefix="/broadcast-telemetry", tags=["broadcast-telemetry"])


class LatestReading(BaseModel):
    epoch: int
    value: float


class SeriesRef(BaseModel):
    kind: str
    channel: int


class BroadcastTelemetrySource(BaseModel):
    source_id: str
    public_key: str | None = None
    name: str | None = None
    lat: float | None = None
    lon: float | None = None
    favorite: bool = False
    packet_count: int
    first_heard_at: int
    last_heard_at: int
    last_observer: str | None = None
    last_origin: str | None = None
    last_snr: float | None = None
    last_rssi: float | None = None
    last_hops: int | None = None
    latest: dict[str, LatestReading | None]
    series: list[SeriesRef]


class FeedStatusModel(BaseModel):
    label: str
    url: str
    kind: str = "packets"
    last_poll_at: int | None = None
    last_success_at: int | None = None
    last_error: str | None = None
    packets_seen: int = 0
    packets_stored: int = 0


class TelemetryDisplay(BaseModel):
    battery_low_v: float
    battery_critical_v: float
    stale_days: int


class BroadcastTelemetrySourcesResponse(BaseModel):
    sources: list[BroadcastTelemetrySource]
    feeds: list[FeedStatusModel]
    display: TelemetryDisplay | None = None


class BroadcastTelemetrySample(BaseModel):
    kind: str
    channel: int
    epoch: int
    value: float | None
    status: str


class BroadcastTelemetryPacket(BaseModel):
    packet_hash: str
    marker: str
    kind: str
    channel: int
    first_epoch: int
    last_epoch: int
    sample_count: int
    heard_at: int
    origin: str
    observer: str | None = None
    snr: float | None = None
    rssi: float | None = None
    hops: int | None = None


class BroadcastTelemetryHistoryResponse(BaseModel):
    source_id: str
    samples: list[BroadcastTelemetrySample]
    packets: list[BroadcastTelemetryPacket]


def _normalize_source_id(source_id: str) -> str:
    sid = source_id.strip().lower()
    if len(sid) != 16 or any(c not in "0123456789abcdef" for c in sid):
        raise HTTPException(status_code=400, detail="source_id must be 16 hex characters")
    return sid


@router.get("/sources", response_model=BroadcastTelemetrySourcesResponse)
async def list_sources() -> BroadcastTelemetrySourcesResponse:
    sources = await BroadcastTelemetryRepository.list_sources()
    return BroadcastTelemetrySourcesResponse(
        sources=[BroadcastTelemetrySource(**s) for s in sources],
        feeds=[FeedStatusModel(**vars(f)) for f in feed_statuses()],
        display=_display(telemetry_config.current()),
    )


@router.get("/sources/{source_id}/history", response_model=BroadcastTelemetryHistoryResponse)
async def get_history(
    source_id: str,
    days: int = Query(default=14, ge=1, le=90),
) -> BroadcastTelemetryHistoryResponse:
    sid = _normalize_source_id(source_id)
    since = int(time.time()) - days * 86400
    samples = await BroadcastTelemetryRepository.get_history(sid, since)
    packets = await BroadcastTelemetryRepository.get_packets(sid)
    if not samples and not packets:
        raise HTTPException(status_code=404, detail="No telemetry for this source")
    return BroadcastTelemetryHistoryResponse(
        source_id=sid,
        samples=[BroadcastTelemetrySample(**s) for s in samples],
        packets=[BroadcastTelemetryPacket(**p) for p in packets],
    )


class FavoriteRequest(BaseModel):
    favorite: bool


class FavoriteResponse(BaseModel):
    source_id: str
    favorite: bool


class DeleteSourceResponse(BaseModel):
    source_id: str
    packets_removed: int


@router.put("/sources/{source_id}/favorite", response_model=FavoriteResponse)
async def set_favorite(source_id: str, body: FavoriteRequest) -> FavoriteResponse:
    """Pin a repeater to the top of the list (or unpin it)."""
    sid = _normalize_source_id(source_id)
    if not await BroadcastTelemetryRepository.set_favorite(sid, body.favorite):
        raise HTTPException(status_code=404, detail="Unknown telemetry source")
    return FavoriteResponse(source_id=sid, favorite=body.favorite)


@router.delete("/sources/{source_id}", response_model=DeleteSourceResponse)
async def delete_source(source_id: str) -> DeleteSourceResponse:
    """Remove a repeater and its stored telemetry. It comes back only if it sends again."""
    sid = _normalize_source_id(source_id)
    removed = await BroadcastTelemetryRepository.delete_source(sid)
    if removed == 0:
        raise HTTPException(status_code=404, detail="No telemetry for this source")
    return DeleteSourceResponse(source_id=sid, packets_removed=removed)


# ── Settings (Settings page → Repeater Telemetry) ───────────────────────────


def _display(config: TelemetryConfig) -> TelemetryDisplay:
    return TelemetryDisplay(
        battery_low_v=config.battery_low_v,
        battery_critical_v=config.battery_critical_v,
        stale_days=config.stale_days,
    )


class TelemetrySettingsResponse(BaseModel):
    config: TelemetryConfig
    saved: bool = Field(
        description="False while the MESHCORE_TELEMETRY_* environment variables still apply"
    )
    defaults: TelemetryConfig


class FeedTestRequest(BaseModel):
    url: str
    kind: str = "api"

    @field_validator("kind")
    @classmethod
    def _kind(cls, value: str) -> str:
        if value not in ("api", "packets"):
            raise ValueError("kind must be api or packets")
        return value


class FeedTestResponse(BaseModel):
    ok: bool
    detail: str


def _settings_response() -> TelemetrySettingsResponse:
    return TelemetrySettingsResponse(
        config=telemetry_config.current(),
        saved=telemetry_config.is_saved(),
        defaults=TelemetryConfig(),
    )


@router.get("/settings", response_model=TelemetrySettingsResponse)
async def get_settings() -> TelemetrySettingsResponse:
    return _settings_response()


@router.put("/settings", response_model=TelemetrySettingsResponse)
async def put_settings(body: TelemetryConfig) -> TelemetrySettingsResponse:
    """Save the settings; feeds are polled again right away."""
    await telemetry_config.save(body)
    return _settings_response()


@router.delete("/settings", response_model=TelemetrySettingsResponse)
async def reset_settings() -> TelemetrySettingsResponse:
    """Forget saved settings and use the server's environment variables again."""
    await telemetry_config.reset()
    return _settings_response()


@router.post("/settings/test-feed", response_model=FeedTestResponse)
async def test_feed_endpoint(body: FeedTestRequest) -> FeedTestResponse:
    try:
        url = TelemetryFeed(label="test", url=body.url, kind=body.kind).url  # type: ignore[arg-type]
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    ok, detail = await test_feed(url, body.kind)
    return FeedTestResponse(ok=ok, detail=detail)


class RefreshResponse(BaseModel):
    checked: bool
    detail: str


@router.post("/refresh", response_model=RefreshResponse)
async def refresh_feeds() -> RefreshResponse:
    """Check the CoreScope feeds now (at most every 10 minutes per install)."""
    checked, detail = await refresh_now()
    return RefreshResponse(checked=checked, detail=detail)
