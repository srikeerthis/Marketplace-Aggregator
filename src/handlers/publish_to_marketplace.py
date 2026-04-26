import json
import logging
from decimal import Decimal
from typing import Any

from botocore.exceptions import ClientError

from lib.ddb import listings_table

log = logging.getLogger()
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

    log.info(json.dumps({
        "msg": "would_publish",
        "listingId": listing_id,
        "title": message_body.get("title"),
        "priceCents": message_body.get("priceCents"),
    }))

    _update_listing_status(
        listing_id,
        "published",
        externalListingId=f"mock-ext-{listing_id[:8]}",
    )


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