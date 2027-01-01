"""Radio watchdog (SpokaneMesh fork, RTERM-10): stuck-radio detection and recovery."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from meshcore import EventType

from app.services import radio_watchdog as wd_module
from app.services.radio_watchdog import (
    BUSY_THRESHOLD,
    FAILURE_THRESHOLD,
    MAX_RECOVERIES_PER_HOUR,
    RadioWatchdog,
)


class FakeManager:
    """Minimal radio manager: a lock-guarded operation yielding a fake MeshCore."""

    def __init__(self):
        self.mc = MagicMock()
        self.mc.commands.reboot = AsyncMock()
        self.lock = asyncio.Lock()
        self.disconnect = AsyncMock()
        self.meshcore = self.mc

    @asynccontextmanager
    async def radio_operation(self, name, **_kw):
        async with self.lock:
            yield self.mc


@pytest.fixture
def setup():
    wd = RadioWatchdog()
    mgr = FakeManager()
    alerts = []
    with (
        patch.object(wd_module, "radio_manager", mgr),
        patch.object(
            wd_module.ntfy_alert,
            "send_alert",
            side_effect=lambda level, title, msg: alerts.append((level, title, msg)),
        ),
    ):
        yield wd, mgr, alerts


async def _drain(wd):
    if wd._task is not None:
        await wd._task


async def test_no_recovery_below_threshold(setup):
    wd, mgr, alerts = setup
    for _ in range(FAILURE_THRESHOLD - 1):
        wd.record_failure("contact check: ERR_CODE_BAD_STATE")
    await _drain(wd)
    assert wd.state == "failing"
    mgr.mc.commands.reboot.assert_not_awaited()
    assert alerts == []


async def test_reboots_after_threshold_and_alerts_once(setup):
    wd, mgr, alerts = setup
    for _ in range(FAILURE_THRESHOLD):
        wd.record_failure("contact check: ERR_CODE_BAD_STATE")
    await _drain(wd)
    mgr.mc.commands.reboot.assert_awaited_once()
    assert wd.last_recovery_action == "reboot"
    assert wd.consecutive_failures == 0
    assert [a[0] for a in alerts] == ["WARNING"]
    assert "ERR_CODE_BAD_STATE" in alerts[0][2]


async def test_success_after_recovery_sends_resolved_and_resets(setup):
    wd, mgr, alerts = setup
    for _ in range(FAILURE_THRESHOLD):
        wd.record_failure("x")
    await _drain(wd)
    wd.record_success()
    assert wd.state == "ok"
    assert wd.outage_started_at is None
    assert [a[0] for a in alerts] == ["WARNING", "INFO"]
    # a single later failure starts a fresh count, no alert
    wd.record_failure("x")
    assert wd.consecutive_failures == 1
    assert len(alerts) == 2


async def test_success_without_alert_is_quiet(setup):
    wd, mgr, alerts = setup
    wd.record_failure("x")
    wd.record_success()
    assert alerts == []
    assert wd.state == "ok"


async def test_second_recovery_in_outage_reconnects(setup):
    wd, mgr, alerts = setup
    with patch(
        "app.services.radio_lifecycle.reconnect_and_prepare_radio",
        new=AsyncMock(return_value=True),
    ) as reconnect:
        for _ in range(FAILURE_THRESHOLD):
            wd.record_failure("x")
        await _drain(wd)
        for _ in range(FAILURE_THRESHOLD):
            wd.record_failure("x")
        await _drain(wd)
    assert wd.last_recovery_action == "reconnect"
    mgr.disconnect.assert_awaited_once()
    reconnect.assert_awaited_once()
    assert [a[0] for a in alerts] == ["WARNING"]  # still one alert for the outage


async def test_gives_up_after_hourly_cap_with_one_critical_alert(setup):
    wd, mgr, alerts = setup
    with patch(
        "app.services.radio_lifecycle.reconnect_and_prepare_radio",
        new=AsyncMock(return_value=True),
    ):
        for _ in range(MAX_RECOVERIES_PER_HOUR + 2):
            for _ in range(FAILURE_THRESHOLD):
                wd.record_failure("x")
            await _drain(wd)
    assert wd.state == "gave_up"
    assert wd.total_recoveries == MAX_RECOVERIES_PER_HOUR
    assert [a[0] for a in alerts] == ["WARNING", "CRITICAL"]


async def test_hourly_cap_window_expires(setup):
    wd, mgr, alerts = setup
    t = [1000.0]
    with (
        patch.object(wd_module, "_now", side_effect=lambda: t[0]),
        patch(
            "app.services.radio_lifecycle.reconnect_and_prepare_radio",
            new=AsyncMock(return_value=True),
        ),
    ):
        for _ in range(MAX_RECOVERIES_PER_HOUR):
            for _ in range(FAILURE_THRESHOLD):
                wd.record_failure("x")
            await _drain(wd)
        t[0] += 3601
        for _ in range(FAILURE_THRESHOLD):
            wd.record_failure("x")
        await _drain(wd)
    assert wd.total_recoveries == MAX_RECOVERIES_PER_HOUR + 1
    assert wd.state != "gave_up"


async def test_busy_lock_triggers_recovery_and_reboots_without_lock(setup):
    wd, mgr, alerts = setup
    await mgr.lock.acquire()  # something is stuck holding the radio lock
    try:
        with patch.object(wd_module, "LOCK_TIMEOUT_SECONDS", 0.05):
            for _ in range(BUSY_THRESHOLD):
                wd.record_busy("stuck_op")
            await _drain(wd)
    finally:
        mgr.lock.release()
    mgr.mc.commands.reboot.assert_awaited_once()
    assert "stuck_op" in (wd.last_failure_reason or "")


async def test_reboot_failure_does_not_kill_watchdog(setup):
    wd, mgr, alerts = setup
    mgr.mc.commands.reboot = AsyncMock(side_effect=RuntimeError("serial gone"))
    for _ in range(FAILURE_THRESHOLD):
        wd.record_failure("x")
    await _drain(wd)
    assert wd.last_recovery_result.startswith("failed")
    assert wd.state == "failing"


async def test_snapshot_fields(setup):
    wd, mgr, alerts = setup
    wd.note_rx()
    snap = wd.snapshot()
    assert snap["state"] == "ok"
    assert snap["last_rx_at"] is not None
    assert snap["recoveries_last_hour"] == 0


async def test_occupancy_check_reports_to_watchdog(test_db):
    from app.radio_sync import should_run_full_periodic_sync

    mock_mc = MagicMock()
    err = MagicMock()
    err.type = EventType.ERROR
    err.payload = {"error_code": 4, "code_string": "ERR_CODE_BAD_STATE"}
    mock_mc.commands.get_contacts = AsyncMock(return_value=err)
    with patch("app.radio_sync.radio_watchdog") as wd:
        assert await should_run_full_periodic_sync(mock_mc) is False
        wd.record_failure.assert_called_once_with("contact check: ERR_CODE_BAD_STATE")

    ok = MagicMock()
    ok.type = EventType.NEW_CONTACT
    ok.payload = {}
    mock_mc.commands.get_contacts = AsyncMock(return_value=ok)
    with patch("app.radio_sync.radio_watchdog") as wd:
        await should_run_full_periodic_sync(mock_mc)
        wd.record_success.assert_called_once()


def test_ntfy_disabled_without_url():
    from app.services import ntfy_alert

    with (
        patch.object(ntfy_alert.settings, "ntfy_url", ""),
        patch.object(ntfy_alert, "_post") as post,
    ):
        ntfy_alert.send_alert("WARNING", "t", "m")
    post.assert_not_called()


def test_ntfy_body_format():
    from app.services import ntfy_alert

    with (
        patch.object(ntfy_alert.settings, "ntfy_url", "https://ntfy.example"),
        patch.object(ntfy_alert.settings, "ntfy_topic", "mesh-network"),
        patch.object(ntfy_alert, "_post") as post,
    ):
        ntfy_alert.send_alert("CRITICAL", "radio stuck", "msg")
    body = post.call_args.args[0]
    assert body["topic"] == "mesh-network"
    assert body["title"] == "RemoteTerm · radio stuck"
    assert body["priority"] == 4
    assert "click" not in body


def test_ntfy_icon_only_when_configured(monkeypatch):
    from app.config import settings
    from app.services import ntfy_alert

    monkeypatch.setattr(settings, "ntfy_icon_url", "")
    assert "icon" not in ntfy_alert._build_body("WARNING", "t", "m")
    monkeypatch.setattr(settings, "ntfy_icon_url", "https://example.org/mesh.png")
    assert ntfy_alert._build_body("WARNING", "t", "m")["icon"] == "https://example.org/mesh.png"
