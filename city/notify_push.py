"""Best effort Web Push delivery. VAPID material lives in city_state."""
from __future__ import annotations

import asyncio
import base64
import json
import logging

log = logging.getLogger(__name__)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


async def vapid_keys(records) -> dict[str, str]:
    keys = await records.state_get("webpush_vapid")
    if keys and keys.get("private") and keys.get("public"):
        return {"private": keys["private"], "public": keys["public"]}
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    private = ec.generate_private_key(ec.SECP256R1())
    private_bytes = private.private_numbers().private_value.to_bytes(32, "big")
    public_bytes = private.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    keys = {"private": _b64(private_bytes), "public": _b64(public_bytes)}
    await records.state_set("webpush_vapid", keys)
    return keys


def _send(subscription: dict, payload: str, private_key: str) -> None:
    from pywebpush import webpush

    subscription_info = {
        "endpoint": subscription["endpoint"],
        "keys": {"p256dh": subscription["p256dh"], "auth": subscription["auth"]},
    }
    webpush(subscription_info=subscription_info, data=payload, vapid_private_key=private_key,
            vapid_claims={"sub": "mailto:admin@localhost"}, timeout=10)


async def push_all(records, title: str, body: str, url: str) -> dict:
    """Send to every saved endpoint. Delivery failures never escape this helper.
    Returns {"phones": n, "sent": n, "failed": n, "error": last error or None}."""
    result = {"phones": 0, "sent": 0, "failed": 0, "error": None}
    try:
        subscriptions = await records.push_subscriptions()
        result["phones"] = len(subscriptions)
        if not subscriptions:
            return result
        keys = await vapid_keys(records)
        payload = json.dumps({"title": title, "body": body, "url": url})
        for sub in subscriptions:
            try:
                await asyncio.to_thread(_send, sub, payload, keys["private"])
                result["sent"] += 1
            except Exception as exc:  # noqa: BLE001
                result["failed"] += 1
                result["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status in (404, 410):
                    try:
                        await records.push_subscription_delete(sub["endpoint"])
                    except Exception:
                        log.exception("could not remove expired Web Push subscription")
                else:
                    log.warning("Web Push delivery failed: %s: %s", type(exc).__name__, exc)
    except Exception as exc:  # noqa: BLE001
        log.exception("Web Push notifications failed")
        result["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    return result
