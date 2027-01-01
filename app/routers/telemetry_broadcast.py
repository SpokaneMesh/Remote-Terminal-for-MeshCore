"""Repeater telemetry broadcasts: sources, history and feed status."""

import time

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from app.repository.broadcast_telemetry import BroadcastTelemetryRepository
from app.services.telemetry_feed import feed_statuses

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
    last_poll_at: int | None = None
    last_success_at: int | None = None
    last_error: str | None = None
    packets_seen: int = 0
    packets_stored: int = 0


class BroadcastTelemetrySourcesResponse(BaseModel):
    sources: list[BroadcastTelemetrySource]
    feeds: list[FeedStatusModel]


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
