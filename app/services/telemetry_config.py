"""Repeater Telemetry settings (SpokaneMesh fork).

Edited on the Settings page (Repeater Telemetry section) and stored in the
broadcast_telemetry_settings table. Until they are saved there once, they come
from the MESHCORE_TELEMETRY_* environment variables, so existing installs keep
working unchanged.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator, model_validator

from app.config import settings
from app.repository.broadcast_telemetry import BroadcastTelemetryRepository
from app.telemetry_broadcast import DEFAULT_TELEMETRY_CHANNEL

MAX_FEEDS = 10
_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")
_HASHTAG_RE = re.compile(r"^#[A-Za-z0-9][A-Za-z0-9_-]{0,30}$")
_SECRET_RE = re.compile(r"^[0-9a-fA-F]{32}$")
MAX_CHANNELS = 5
MIN_POLL_HOURS = 3


class TelemetryFeed(BaseModel):
    label: str = Field(description="Short name shown as the source, e.g. scope1")
    url: str = Field(description="CoreScope base URL, e.g. https://scope.inwmesh.org")
    kind: Literal["api", "packets"] = Field(
        default="api",
        description="api = decoded readings from CoreScope's telemetry API (incl. channel "
        "telemetry); packets = raw telemetry packets CoreScope stored",
    )
    enabled: bool = True

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        value = value.strip()
        if not _LABEL_RE.match(value):
            raise ValueError(
                "Name: 1-32 letters, digits, dot, dash or underscore, starting with a letter or digit"
            )
        return value

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("URL must start with http:// or https://")
        if parsed.query or parsed.fragment or parsed.username or parsed.password:
            raise ValueError("URL must be a plain address without login, ? or #")
        return value


class TelemetryConfig(BaseModel):
    feeds: list[TelemetryFeed] = Field(default_factory=list, max_length=MAX_FEEDS)
    # Channels whose telemetry datagrams this radio decodes: "#name" or a 32-hex secret.
    channels: list[str] = Field(
        default_factory=lambda: [DEFAULT_TELEMETRY_CHANNEL], max_length=MAX_CHANNELS
    )
    # Kept low on purpose: many installs polling one public CoreScope add up.
    poll_hours: int = Field(default=6, ge=MIN_POLL_HOURS, le=168)
    backfill_days: int = Field(default=60, ge=1, le=365)
    keep_days: int = Field(default=90, ge=7, le=3650)
    battery_low_v: float = Field(default=3.4, ge=2.5, le=5.0)
    battery_critical_v: float = Field(default=3.2, ge=2.5, le=5.0)
    stale_days: int = Field(default=7, ge=1, le=90)

    @field_validator("channels")
    @classmethod
    def _channels(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for value in values:
            value = value.strip()
            if not value:
                continue
            if _HASHTAG_RE.match(value) or _SECRET_RE.match(value):
                value = value.lower()
            else:
                raise ValueError(
                    "A channel is #name (letters, digits, - or _) or a 32-digit hex secret"
                )
            if value in cleaned:
                raise ValueError(f"Channel {value} is listed twice")
            cleaned.append(value)
        return cleaned

    @model_validator(mode="after")
    def _check(self) -> TelemetryConfig:
        labels = [f.label.lower() for f in self.feeds]
        if len(labels) != len(set(labels)):
            raise ValueError("Each feed needs its own name")
        if self.battery_critical_v >= self.battery_low_v:
            raise ValueError("The critical battery mark must be below the low mark")
        return self

    def enabled_feeds(self, kind: str) -> list[tuple[str, str]]:
        return [(f.label, f.url) for f in self.feeds if f.enabled and f.kind == kind]


def config_from_env() -> TelemetryConfig:
    feeds = [
        TelemetryFeed(label=label, url=url, kind="packets")
        for label, url in settings.telemetry_corescope_sources
    ] + [
        TelemetryFeed(label=label, url=url, kind="api")
        for label, url in settings.telemetry_corescope_api_sources
    ]
    return TelemetryConfig(
        feeds=feeds,
        poll_hours=max(MIN_POLL_HOURS, math.ceil(settings.telemetry_poll_seconds / 3600)),
        backfill_days=settings.telemetry_backfill_days,
    )


class _State:
    config: TelemetryConfig | None = None
    saved: bool = False
    listeners: list[Callable[[TelemetryConfig], None]] = []


_state = _State()


def on_change(listener: Callable[[TelemetryConfig], None]) -> None:
    if listener not in _state.listeners:
        _state.listeners.append(listener)


def _apply(config: TelemetryConfig, saved: bool) -> TelemetryConfig:
    _state.config, _state.saved = config, saved
    for listener in list(_state.listeners):
        listener(config)
    return config


def current() -> TelemetryConfig:
    """The settings in use (environment defaults until load() has run)."""
    return _state.config or config_from_env()


def is_saved() -> bool:
    return _state.saved


async def load() -> TelemetryConfig:
    raw = await BroadcastTelemetryRepository.get_settings_json()
    if raw is None:
        return _apply(config_from_env(), saved=False)
    try:
        return _apply(TelemetryConfig.model_validate(json.loads(raw)), saved=True)
    except ValueError:
        return _apply(config_from_env(), saved=False)


async def save(config: TelemetryConfig) -> TelemetryConfig:
    await BroadcastTelemetryRepository.save_settings_json(config.model_dump_json())
    return _apply(config, saved=True)


async def reset() -> TelemetryConfig:
    """Forget the saved settings and go back to the environment variables."""
    await BroadcastTelemetryRepository.delete_settings()
    return _apply(config_from_env(), saved=False)
