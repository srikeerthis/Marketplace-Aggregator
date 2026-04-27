"""POST /webhook — receive marketplace events and write them to the activity feed.

This endpoint is publicly exposed. Authentication is HMAC-SHA256 over
"{timestamp}.{body}" using a shared secret in SSM. Signing the timestamp
with the body prevents replay attacks: an attacker can't take a captured
request and reuse it with a fresher timestamp because the signature would
no longer match.

Idempotency: the Activity table's sort key is `eventTs#eventId`. We write
with ConditionExpression=attribute_not_exists(...) so a redelivered webhook
silently no-ops. The event arrives twice; only one row is created.
"""
import hashlib
import hmac
import json
import logging
import os
import time
from functools import lru_cache
from typing import Any

import boto3
from botocore.exceptions import ClientError

from lib import responses
from lib.ddb import activity_table
from lib.errors import InvalidInput, Unauthorized
from lib.handler import lambda_handler

log = logging.getLogger()
log.setLevel(logging.INFO)

_HMAC_SSM_PARAM = os.environ.get("WEBHOOK_HMAC_SSM_PARAM", "/moe/webhook-hmac-secret")
_REPLAY_WINDOW_SECONDS = 300  # 5 minutes


@lru_cache(maxsize=1)
def _hmac_secret() -> bytes:
    """Fetch the HMAC secret from SSM, cached per Lambda container."""
    ssm = boto3.client("ssm")
    response = ssm.get_parameter(Name=_HMAC_SSM_PARAM, WithDecryption=True)
    return response["Parameter"]["Value"].encode("utf-8")


def _verify_signature(headers: dict[str, str], body: str) -> None:
    """Verify the HMAC signature on the request.

    Raises Unauthorized with a specific reason on any verification failure.
    Returns nothing on success.
    """
    # API Gateway HTTP API lowercases header names.
    timestamp = headers.get("x-mock-timestamp", "")
    provided_sig = headers.get("x-mock-signature", "")

    if not timestamp or not provided_sig:
        raise Unauthorized("Missing signature headers")

    # Replay protection: reject if timestamp is too old or in the future.
    try:
        ts_int = int(timestamp)
    except ValueError:
        raise Unauthorized("Invalid timestamp")

    now = int(time.time())
    age = now - ts_int
    if age > _REPLAY_WINDOW_SECONDS or age < -_REPLAY_WINDOW_SECONDS:
        raise Unauthorized(f"Timestamp outside replay window (age={age}s)")

    # Recompute signature and compare in constant time.
    payload = f"{timestamp}.{body}".encode("utf-8")
    expected_sig = hmac.new(_hmac_secret(), payload, hashlib.sha256).hexdigest()

    if not hmac.compare_digest(provided_sig, expected_sig):
        raise Unauthorized("Signature mismatch")


def _validate_event(body: dict[str, Any]) -> dict[str, Any]:
    """Validate the parsed event body and return normalised fields.

    Raises InvalidInput if the payload is missing required fields.
    """
    event_id = body.get("eventId")
    event_type = body.get("eventType")
    listing_id = body.get("listingId")
    occurred_at = body.get("occurredAt")
    payload = body.get("payload") or {}

    if not event_id:
        raise InvalidInput("eventId is required")
    if event_type not in {"item_sold", "new_comment", "publish_failed", "publish_succeeded"}:
        raise InvalidInput(f"Unknown eventType: {event_type}")
    if not listing_id:
        raise InvalidInput("listingId is required")
    if not occurred_at:
        raise InvalidInput("occurredAt is required")

    return {
        "eventId": event_id,
        "eventType": event_type,
        "listingId": listing_id,
        "occurredAt": occurred_at,
        "payload": payload,
    }


@lambda_handler
def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    headers = event.get("headers") or {}
    raw_body = event.get("body") or ""

    # Verify the request is from our (mock) marketplace.
    _verify_signature(headers, raw_body)

    # Parse the JSON.
    try:
        body = json.loads(raw_body)
    except json.JSONDecodeError:
        raise InvalidInput("Body must be valid JSON")
    if not isinstance(body, dict):
        raise InvalidInput("Body must be a JSON object")

    fields = _validate_event(body)

    # Compose the sort key: occurredAt#eventId. Lexically sortable, dedupes naturally.
    sort_key = f"{fields['occurredAt']}#{fields['eventId']}"

    # Idempotent write. If the same eventId is delivered twice, the
    # conditional fails and we silently treat it as already-processed.
    try:
        activity_table().put_item(
            Item={
                "listingId": fields["listingId"],
                "eventSortKey": sort_key,
                "eventType": fields["eventType"],
                "eventId": fields["eventId"],
                "occurredAt": fields["occurredAt"],
                "payload": fields["payload"],
                "receivedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            },
            ConditionExpression="attribute_not_exists(eventSortKey)",
        )
        log.info(json.dumps({
            "msg": "activity_written",
            "listingId": fields["listingId"],
            "eventType": fields["eventType"],
            "eventId": fields["eventId"],
        }))
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            log.info(json.dumps({
                "msg": "activity_duplicate_ignored",
                "listingId": fields["listingId"],
                "eventId": fields["eventId"],
            }))
        else:
            raise

    return responses.ok({"received": True})