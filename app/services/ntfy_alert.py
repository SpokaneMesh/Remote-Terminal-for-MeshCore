"""Push RemoteTerm problems to the mesh ntfy topic (SpokaneMesh fork, 2026-12-11, RTERM-9).

Mesh alert rule (2026-12-01): every mesh component that can fail sends its failures to the
shared ntfy server, topic ``mesh-network``, with its own publish-only login. Configure with
``MESHCORE_NTFY_URL``, ``MESHCORE_NTFY_TOPIC``, ``MESHCORE_NTFY_USERNAME`` and
``MESHCORE_NTFY_PASSWORD``; with no URL set, alerts are only logged.

``send_alert`` never raises and never blocks the caller: the push runs in a worker thread.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import urllib.request

from app.config import settings

logger = logging.getLogger(__name__)

LEVELS = {
    "CRITICAL": (4, "rotating_light"),
    "WARNING": (3, "warning"),
    "INFO": (2, "white_check_mark"),
}

_pending: set[asyncio.Task] = set()


def _build_body(level: str, title: str, message: str) -> dict:
    prio, tag = LEVELS.get(level.upper(), (3, "warning"))
    body = {
        "topic": settings.ntfy_topic,
        "title": f"RemoteTerm · {title}",
        "message": message or " ",
        "priority": prio,
        "tags": ["satellite_antenna", tag],
        "click": settings.ntfy_click_url or "",
    }
    if settings.ntfy_icon_url:
        body["icon"] = settings.ntfy_icon_url
    return body


def _post(body: dict) -> bool:
    try:
        req = urllib.request.Request(
            settings.ntfy_url.rstrip("/") + "/",
            data=json.dumps(body).encode(),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        if settings.ntfy_username:
            token = base64.b64encode(
                f"{settings.ntfy_username}:{settings.ntfy_password}".encode()
            ).decode()
            req.add_header("Authorization", "Basic " + token)
        with urllib.request.urlopen(req, timeout=15) as r:
            ok = 200 <= r.status < 300
        if ok:
            logger.info("ntfy alert sent: %s", body.get("title"))
        else:
            logger.error("ntfy alert rejected (%s): HTTP %s", body.get("title"), r.status)
        return ok
    except Exception as e:  # never raise into the caller
        logger.error("ntfy alert failed (%s): %s", body.get("title"), e)
        return False


def send_alert(level: str, title: str, message: str) -> None:
    """Queue an alert. Logged always; pushed when ntfy is configured."""
    logger.warning("ALERT [%s] %s: %s", level, title, message)
    if not settings.ntfy_url or not settings.ntfy_topic:
        return
    body = _build_body(level, title, message)
    if not body["click"]:
        body.pop("click")
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        _post(body)
        return
    task = loop.create_task(asyncio.to_thread(_post, body))
    _pending.add(task)
    task.add_done_callback(_pending.discard)
