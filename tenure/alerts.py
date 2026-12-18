"""Alerts, deduped by key. Posted to a Slack-style webhook if one is set, else logged."""

import logging

import httpx

from .config import settings

log = logging.getLogger("tenure.alerts")
REPEAT_AFTER = "1 hour"


def raise_alert(conn, key: str, message: str) -> bool:
    row = conn.execute(
        f"""
        INSERT INTO alerts (key, message) VALUES (%s, %s)
        ON CONFLICT (key) DO UPDATE SET message = excluded.message,
          last_sent = CASE WHEN alerts.resolved_at IS NOT NULL
                             OR alerts.last_sent < now() - interval '{REPEAT_AFTER}'
                           THEN now() ELSE alerts.last_sent END,
          first_at = CASE WHEN alerts.resolved_at IS NOT NULL THEN now() ELSE alerts.first_at END,
          resolved_at = NULL
        RETURNING (xmax = 0 OR last_sent = now()) AS fresh
        """,
        (key, message),
    ).fetchone()
    if row["fresh"]:
        _post(message)
    return row["fresh"]


def resolve(conn, key: str) -> None:
    conn.execute(
        "UPDATE alerts SET resolved_at = now() WHERE key = %s AND resolved_at IS NULL", (key,)
    )


def _post(message: str) -> None:
    log.warning("ALERT %s", message)
    if not settings.alert_webhook:
        return
    try:
        httpx.post(settings.alert_webhook, json={"text": message}, timeout=5)
    except httpx.HTTPError as e:
        log.error("alert webhook failed: %s", e)
