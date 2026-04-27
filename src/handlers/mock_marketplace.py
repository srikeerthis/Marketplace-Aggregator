"""
Mock marketplace — pretends to be eBay.

It simulates the flakiness of a real third party so we can prove our retry
and idempotency story works. Behaviour:

  - 15% of POST /publish requests return 500. 
  - Burst protection: more than 10 requests in 10 seconds returns 429.
  - Idempotent on externalListingId: a repeat publish returns the same
    response without creating a "second" listing or firing webhooks again.
  - On success, asynchronously (within the same invocation) fires two
    webhooks back at the configured WEBHOOK_URL: one new_comment, one
    item_sold. Each is HMAC-signed.

State is in-memory: a dict of seen externalListingIds and a small ring
buffer of recent request timestamps. 
"""
import hashlib
import hmac
import json
import logging
import os
import random
import time
import urllib.request
import uuid
from collections import deque
from functools import lru_cache
from typing import Any

import boto3

log = logging.getLogger()
log.setLevel(logging.INFO)

_WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "")
_FAILURE_RATE = float(os.environ.get("FAILURE_RATE", "0.15"))
_HMAC_SSM_PARAM = os.environ.get("WEBHOOK_HMAC_SSM_PARAM", "/moe/webhook-hmac-secret")

_seen: dict[str, dict[str, Any]] = {}

_recent_requests: deque[float] = deque(maxlen=20)
_RATE_WINDOW_SECONDS = 10
_RATE_LIMIT = 10  # requests in the window before we 429

@lru_cache(maxsize=1)
def _hmac_secret() -> bytes:
    """Fetch the HMAC secret from SSM and cache it. Returned as bytes for hmac.new()."""
    ssm = boto3.client("ssm")
    response = ssm.get_parameter(Name=_HMAC_SSM_PARAM, WithDecryption=True)
    return response["Parameter"]["Value"].encode("utf-8")


def _sign(timestamp: str, body: str) -> str:
    """Produce an HMAC-SHA256 hex signature over `{timestamp}.{body}`.

    Stripe/GitHub-style. Signing the timestamp WITH the body prevents
    replay: an attacker can't take a captured request and reuse it with
    a fresher timestamp because the signature wouldn't match.
    """
    payload = f"{timestamp}.{body}".encode("utf-8")
    return hmac.new(_hmac_secret(), payload, hashlib.sha256).hexdigest()


def _send_webhook(event_type: str, listing_id: str, external_id: str) -> None:
    """Fire a webhook back at WEBHOOK_URL."""
    if not _WEBHOOK_URL:
        log.warning(json.dumps({"msg": "no_webhook_url_configured"}))
        return

    body_dict = {
        "eventId": str(uuid.uuid4()),
        "eventType": event_type,
        "externalListingId": external_id,
        "listingId": listing_id,
        "occurredAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "payload": _payload_for(event_type),
    }
    body = json.dumps(body_dict)
    timestamp = str(int(time.time()))
    signature = _sign(timestamp, body)

    request = urllib.request.Request(
        _WEBHOOK_URL,
        data=body.encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-Mock-Timestamp": timestamp,
            "X-Mock-Signature": signature,
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            log.info(json.dumps({
                "msg": "webhook_sent",
                "eventType": event_type,
                "listingId": listing_id,
                "status": response.status,
            }))
    except Exception as e:
        log.warning(json.dumps({
            "msg": "webhook_send_failed",
            "eventType": event_type,
            "listingId": listing_id,
            "error": str(e),
        }))


def _payload_for(event_type: str) -> dict[str, Any]:
    """Generate plausible event-specific payload data."""
    if event_type == "item_sold":
        return {
            "buyerHandle": f"buyer_{random.randint(1000, 9999)}",
            "salePriceCents": random.randint(1000, 20000),
            "currency": "USD",
        }
    if event_type == "new_comment":
        sample_comments = [
            "Is this still available?",
            "Will you take $50?",
            "Can you ship internationally?",
            "What are the dimensions?",
            "Any signs of wear?",
        ]
        return {
            "commenterHandle": f"buyer_{random.randint(1000, 9999)}",
            "comment": random.choice(sample_comments),
        }
    return {}


def _is_rate_limited() -> bool:
    """Returns True if more than _RATE_LIMIT requests have come in the
    last _RATE_WINDOW_SECONDS. Side-effect: appends now() to the buffer.
    """
    now = time.time()
    _recent_requests.append(now)
    cutoff = now - _RATE_WINDOW_SECONDS
    recent_in_window = sum(1 for t in _recent_requests if t >= cutoff)
    return recent_in_window > _RATE_LIMIT


def _response(status: int, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """POST /publish — accept a listing, maybe fail, fire async webhooks."""
    log.info(json.dumps({"msg": "mock_invoked", "routeKey": event.get("routeKey")}))

    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _response(400, {"error": "Invalid JSON"})

    external_id = body.get("externalListingId")
    listing_id = body.get("listingId") or external_id
    if not external_id:
        return _response(400, {"error": "externalListingId is required"})

    if external_id in _seen:
        log.info(json.dumps({"msg": "idempotent_replay", "externalListingId": external_id}))
        return _response(200, _seen[external_id])

    if _is_rate_limited():
        return _response(429, {"error": "Rate limited", "retryAfter": _RATE_WINDOW_SECONDS})

    if random.random() < _FAILURE_RATE:
        log.info(json.dumps({"msg": "synthetic_failure", "externalListingId": external_id}))
        return _response(500, {"error": "Marketplace internal error (simulated)"})

    response_body = {
        "externalListingId": external_id,
        "marketplaceUrl": f"https://mock-marketplace.example.com/items/{external_id}",
        "status": "accepted",
    }
    _seen[external_id] = response_body

    time.sleep(random.uniform(1, 3))
    _send_webhook("new_comment", listing_id, external_id)
    time.sleep(random.uniform(1, 3))
    _send_webhook("item_sold", listing_id, external_id)

    return _response(202, response_body)