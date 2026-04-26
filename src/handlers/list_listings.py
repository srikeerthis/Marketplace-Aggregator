from typing import Any

from boto3.dynamodb.conditions import Key

from lib import responses
from lib.auth import require_seller
from lib.ddb import listings_table
from lib.handler import lambda_handler

_MAX_RESULTS = 50

@lambda_handler
def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    seller_id = require_seller(event)

    response = listings_table().query(
        IndexName="sellerId-createdAt-index",
        KeyConditionExpression=Key("sellerId").eq(seller_id),
        ScanIndexForward=False,
        Limit=_MAX_RESULTS,
    )

    items = response.get("Items", [])
    for item in items:
        if "priceCents" in item:
            item["priceCents"] = int(item["priceCents"])

    return responses.ok({
        "listings": items,
        "count": len(items),
    })