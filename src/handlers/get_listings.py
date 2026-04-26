"""
Two reads:
  1. Listings table: get the listing itself.
  2. Activity table: get all events for this listing, newest first.
"""

from typing import Any

from boto3.dynamodb.conditions import Key

from lib import responses
from lib.auth import require_seller
from lib.ddb import activity_table, listings_table
from lib.errors import Forbidden, NotFound
from lib.handler import lambda_handler

_MAX_ACTIVITY = 100


@lambda_handler
def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    seller_id = require_seller(event)

    # API Gateway HTTP API path parameters appear here.
    path_params = event.get("pathParameters") or {}
    listing_id = path_params.get("id", "").strip()
    if not listing_id:
        raise NotFound("Listing not found")

    # Fetch the listing.
    listing_response = listings_table().get_item(Key={"listingId": listing_id})
    listing = listing_response.get("Item")
    if not listing:
        raise NotFound("Listing not found")

    if listing.get("sellerId") != seller_id:
        raise NotFound("Listing not found")

    if "priceCents" in listing:
        listing["priceCents"] = int(listing["priceCents"])
    
    activity_response = activity_table().query(
        KeyConditionExpression=Key("listingId").eq(listing_id),
        ScanIndexForward=False,
        Limit=_MAX_ACTIVITY,
    )

    return responses.ok({
        "listing": listing,
        "activity": activity_response.get("Items", []),
    })
