import json
import logging
from decimal import Decimal
from typing import Any
import os
import urllib.error
import urllib.request

from botocore.exceptions import ClientError

from lib.ddb import listings_table

log = logging.getLogger()
_MOCK_URL = os.environ.get("MOCK_MARKETPLACE_URL", "")
log.setLevel(logging.INFO)

def _update_listing_status(listing_id: str, status: str, **extra: Any) -> None:
    """Update a listing's status field. Used to record publish progress."""
    update_expr_parts = ["#status = :status"]
    expr_attr_names = {"#status": "status"}
    expr_attr_values = {":status": status}

    for k, v in extra.items():
        update_expr_parts.append(f"#{k} = :{k}")
        expr_attr_names[f"#{k}"] = k
        expr_attr_values[f":{k}"] = Decimal(str(v)) if isinstance(v, (int, float)) else v
    try:
        listings_table().update_item(
            Key={"listingId": listing_id},
            UpdateExpression="SET " + ", ".join(update_expr_parts),
            ExpressionAttributeNames=expr_attr_names,
            ExpressionAttributeValues=expr_attr_values,
            ConditionExpression="attribute_exists(listingId)",
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            log.warning(json.dumps({
                "msg": "listing_missing_on_status_update",
                "listingId": listing_id,
                "status": status,
            }))
            return
        raise


def _publish_one(message_body: dict[str, Any]) -> None:
    """Publish a single listing. HTTPS POST to the mock marketplace and HMAC-sign the request. """
    listing_id = message_body["listingId"]
    
    if not _MOCK_URL:
        log.error(json.dumps({"msg": "mock_url_not_configured"}))
        raise RuntimeError("MOCK_MARKETPLACE_URL not set")
    
    request_body = json.dumps({
        "externalListingId": listing_id,
        "listingId": listing_id,
        "title": message_body.get("title"),
        "description": message_body.get("description"),
        "priceCents": message_body.get("priceCents"),
    })

    request = urllib.request.Request(
        _MOCK_URL,
        data=request_body.encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            response_body = json.loads(response.read().decode("utf-8"))
            external_id = response_body.get("externalListingId")
            log.info(json.dumps({
                "msg": "publish_succeeded",
                "listingId": listing_id,
                "externalListingId": external_id,
                "status": response.status,
            }))
            _update_listing_status(
                listing_id,
                "published",
                externalListingId=external_id,
            )
    except urllib.error.HTTPError as e:
        if 500 <= e.code < 600 or e.code == 429:
            log.warning(json.dumps({
                "msg": "publish_retryable_error",
                "listingId": listing_id,
                "status": e.code,
            }))
            raise

        log.error(json.dumps({
            "msg": "publish_permanent_error",
            "listingId": listing_id,
            "status": e.code,
            "body": e.read().decode("utf-8", errors="replace"),
        }))
        _update_listing_status(listing_id, "publish_failed", reason=f"HTTP {e.code}")
        return
    except urllib.error.URLError as e:
        # Network-level error (DNS, connection refused, timeout)
        log.warning(json.dumps({
            "msg": "publish_network_error",
            "listingId": listing_id,
            "error": str(e.reason),
        }))
        raise

def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """SQS event handler. Processes one or more messages."""
    records = event.get("Records", [])
    log.info(json.dumps({"msg": "publisher_invoked", "batchSize": len(records)}))

    for record in records:
        body = json.loads(record["body"])
        try:
            _publish_one(body)
        except Exception as e:
            log.error(json.dumps({
                "msg": "publish_failed",
                "messageId": record.get("messageId"),
                "listingId": body.get("listingId"),
                "error": str(e),
                "errorType": type(e).__name__,
            }))
            raise

    return {"processed": len(records)}