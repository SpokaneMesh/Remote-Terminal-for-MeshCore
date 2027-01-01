"""Radio watchdog: notice a stuck radio and recover it without an operator.

SpokaneMesh fork, 2026-12-11 (RTERM-10). On 2026-12-06 a contact download from the radio
timed out halfway; from then on every periodic radio check returned ERR_CODE_BAD_STATE and no
messages arrived for 5 days, while the UI still showed "connected". Only a radio reboot fixed it.

How it works:

- The periodic sync loop (every ``SYNC_INTERVAL``, 5 min) reports each radio check here:
  ``record_success()``, ``record_failure(reason)``, or ``record_busy()`` when the radio
  operation lock was held by something else.
- ``FAILURE_THRESHOLD`` failed checks in a row (or ``BUSY_THRESHOLD`` busy ones: a stuck
  operation that never lets go of the lock) start a recovery:
  first a radio reboot, then (still failing) a full disconnect + reconnect, alternating.
- At most ``MAX_RECOVERIES_PER_HOUR`` recoveries in any hour; after that the watchdog stops
  and raises a critical alert, so a dead radio can't be rebooted in a loop.
- Alerts (ntfy, ``app.services.ntfy_alert``): one warning when a recovery starts, one
  "resolved" when the radio answers again, one critical if it gives up. Once per outage.

The state is in ``snapshot()``, which the health endpoint includes as ``radio_watchdog``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any

from app.services import ntfy_alert
from app.services.radio_runtime import radio_runtime as radio_manager

logger = logging.getLogger(__name__)

FAILURE_THRESHOLD = 3  # failed checks in a row before recovering (3 x 5 min)
BUSY_THRESHOLD = 3  # checks skipped because the radio lock was held, in a row
MAX_RECOVERIES_PER_HOUR = 3
LOCK_TIMEOUT_SECONDS = 30.0  # waiting for the radio lock before rebooting without it
RECONNECT_TIMEOUT_SECONDS = 120.0
REBOOT_COMMAND_TIMEOUT_SECONDS = 15.0


def _now() -> float:
    return time.time()


def _ago(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min"


class RadioWatchdog:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """Forget all state (tests, and a fresh process)."""
        self.state: str = "ok"  # ok | failing | recovering | gave_up
        self.consecutive_failures: int = 0
        self.consecutive_busy: int = 0
        self.last_success_at: float | None = None
        self.last_failure_at: float | None = None
        self.last_failure_reason: str | None = None
        self.outage_started_at: float | None = None
        self.outage_recoveries: int = 0
        self.last_recovery_at: float | None = None
        self.last_recovery_action: str | None = None
        self.last_recovery_result: str | None = None
        self.total_recoveries: int = 0
        self.last_rx_at: float | None = None
        self._recovery_times: deque[float] = deque()
        self._alerted: bool = False
        self._gave_up_alerted: bool = False
        self._task: asyncio.Task | None = None

    # ── reports from the periodic check ────────────────────────────────────

    def record_success(self) -> None:
        now = _now()
        recovered = self.outage_started_at is not None
        if recovered:
            duration = now - (self.outage_started_at or now)
            logger.info(
                "Radio watchdog: radio answering again after %s (%d recovery attempt(s))",
                _ago(duration),
                self.outage_recoveries,
            )
            if self._alerted:
                ntfy_alert.send_alert(
                    "INFO",
                    "radio recovered",
                    f"The RemoteTerm radio is answering again after {_ago(duration)}"
                    + (
                        f" ({self.outage_recoveries} automatic "
                        f"{'recovery' if self.outage_recoveries == 1 else 'recoveries'},"
                        f" last: {self.last_recovery_action})."
                        if self.outage_recoveries
                        else "."
                    ),
                )
        self.state = "ok"
        self.consecutive_failures = 0
        self.consecutive_busy = 0
        self.last_success_at = now
        self.outage_started_at = None
        self.outage_recoveries = 0
        self._alerted = False
        self._gave_up_alerted = False

    def record_failure(self, reason: str) -> None:
        self.consecutive_busy = 0
        self._note_problem(reason)
        self.consecutive_failures += 1
        logger.warning(
            "Radio watchdog: check failed (%d in a row): %s", self.consecutive_failures, reason
        )
        if self.consecutive_failures >= FAILURE_THRESHOLD:
            self._start_recovery()

    def record_busy(self, holder: str | None = None) -> None:
        self.consecutive_busy += 1
        if self.consecutive_busy >= BUSY_THRESHOLD:
            reason = f"radio busy for {self.consecutive_busy} checks in a row" + (
                f" (held by {holder})" if holder else ""
            )
            self._note_problem(reason)
            logger.warning("Radio watchdog: %s", reason)
            self._start_recovery()

    def _note_problem(self, reason: str) -> None:
        now = _now()
        self.last_failure_at = now
        self.last_failure_reason = reason
        if self.outage_started_at is None:
            self.outage_started_at = now
        if self.state == "ok":
            self.state = "failing"

    # ── recovery ────────────────────────────────────────────────────────────

    def _start_recovery(self) -> None:
        if self._task is not None and not self._task.done():
            return
        try:
            self._task = asyncio.get_running_loop().create_task(self._recover())
        except RuntimeError:
            logger.error("Radio watchdog: no event loop to run recovery on")

    def _recoveries_last_hour(self, now: float) -> int:
        while self._recovery_times and now - self._recovery_times[0] > 3600:
            self._recovery_times.popleft()
        return len(self._recovery_times)

    async def _recover(self) -> None:
        now = _now()
        if self._recoveries_last_hour(now) >= MAX_RECOVERIES_PER_HOUR:
            self.state = "gave_up"
            logger.error(
                "Radio watchdog: giving up, %d recoveries in the last hour didn't fix it (%s)",
                MAX_RECOVERIES_PER_HOUR,
                self.last_failure_reason,
            )
            if not self._gave_up_alerted:
                self._gave_up_alerted = True
                self._alerted = True
                ntfy_alert.send_alert(
                    "CRITICAL",
                    "radio stuck, automatic recovery gave up",
                    f"{MAX_RECOVERIES_PER_HOUR} automatic recoveries in the last hour didn't "
                    f"fix the RemoteTerm radio. Last problem: {self.last_failure_reason}. "
                    "Unplug and replug the radio's USB, or restart the remoteterm container "
                    "on lab001.",
                )
            # keep counting; the next check after the hour window will try again
            self.consecutive_failures = 0
            self.consecutive_busy = 0
            return

        action = "reboot" if self.outage_recoveries % 2 == 0 else "reconnect"
        self.state = "recovering"
        self._recovery_times.append(now)
        self.outage_recoveries += 1
        self.total_recoveries += 1
        self.last_recovery_at = now
        self.last_recovery_action = action
        duration = now - (self.outage_started_at or now)
        logger.warning(
            "Radio watchdog: radio stuck for %s (%s); recovery %d: %s",
            _ago(duration),
            self.last_failure_reason,
            self.outage_recoveries,
            action,
        )
        if not self._alerted:
            self._alerted = True
            ntfy_alert.send_alert(
                "WARNING",
                "radio stuck, recovering",
                f"The RemoteTerm radio has failed its checks for {_ago(duration)} "
                f"({self.last_failure_reason}). Trying a radio {action}; "
                "you'll get another message when it answers again.",
            )
        try:
            if action == "reboot":
                await self._reboot_radio()
            else:
                await self._reconnect_radio()
            self.last_recovery_result = "sent"
        except Exception as e:  # never let the watchdog die
            self.last_recovery_result = f"failed: {e}"
            logger.exception("Radio watchdog: %s failed", action)
        finally:
            # Judge the result by the next checks, not by the command's return.
            self.consecutive_failures = 0
            self.consecutive_busy = 0
            if self.state == "recovering":
                self.state = "failing"

    async def _reboot_radio(self) -> None:
        """Reboot the radio. Uses the radio lock if it can get it, else sends anyway."""
        try:
            async with asyncio.timeout(LOCK_TIMEOUT_SECONDS):
                async with radio_manager.radio_operation("watchdog_reboot") as mc:
                    async with asyncio.timeout(REBOOT_COMMAND_TIMEOUT_SECONDS):
                        await mc.commands.reboot()
            logger.info("Radio watchdog: reboot command sent; the monitor reconnects")
            return
        except TimeoutError:
            logger.warning(
                "Radio watchdog: radio lock not free within %ds; sending reboot without it",
                int(LOCK_TIMEOUT_SECONDS),
            )
        mc = radio_manager.meshcore
        if mc is None:
            raise RuntimeError("radio not connected")
        async with asyncio.timeout(REBOOT_COMMAND_TIMEOUT_SECONDS):
            await mc.commands.reboot()
        logger.info("Radio watchdog: reboot command sent (without lock)")

    async def _reconnect_radio(self) -> None:
        """Close and reopen the radio connection (and rerun setup)."""
        from app.services.radio_lifecycle import reconnect_and_prepare_radio

        async with asyncio.timeout(RECONNECT_TIMEOUT_SECONDS):
            try:
                await radio_manager.disconnect()
            except Exception as e:
                logger.warning("Radio watchdog: disconnect failed (%s); reconnecting anyway", e)
            ok = await reconnect_and_prepare_radio(radio_manager, broadcast_on_success=True)
        if not ok:
            raise RuntimeError("reconnect did not succeed")
        logger.info("Radio watchdog: reconnected")

    # ── reporting ───────────────────────────────────────────────────────────

    def note_rx(self) -> None:
        """Called for every RF packet the radio hands us (RX_LOG_DATA)."""
        self.last_rx_at = _now()

    def snapshot(self) -> dict[str, Any]:
        now = _now()
        return {
            "state": self.state,
            "consecutive_failures": self.consecutive_failures,
            "consecutive_busy": self.consecutive_busy,
            "last_success_at": self.last_success_at,
            "last_failure_at": self.last_failure_at,
            "last_failure_reason": self.last_failure_reason,
            "outage_started_at": self.outage_started_at,
            "last_recovery_at": self.last_recovery_at,
            "last_recovery_action": self.last_recovery_action,
            "last_recovery_result": self.last_recovery_result,
            "recoveries_last_hour": self._recoveries_last_hour(now),
            "total_recoveries": self.total_recoveries,
            "last_rx_at": self.last_rx_at,
        }


radio_watchdog = RadioWatchdog()
