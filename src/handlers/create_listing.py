"""
1. Authenticate (bearer token+ sellerId from headers)
2. Parse and validate the JSON body.
3. Generate a listingId (UUID).
4. Write to DynamoDB with idempotency on clientRequestId.
5. Enqueue a publish job to SQS.
6. Return the created listing.
"""

import json
import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError

from lib import responses
from lib.auth import require_seller
from lib.ddb import listings_table
from lib.errors import InvalidInput
from lib.handler import lambda_handler

_PUBLISH_QUEUE_URL = os.environ.get("PUBLISH_QUEUE_URL", "")
_sqs = boto3.client("sqs") if _PUBLISH_QUEUE_URL else None

def _validate_and_extract(body: dict[str,Any]) -> dict[str,Any]:
    title = (body.get('title') or "").strip()
    description = (body.get("description") or "").strip()
    price_cents = body.get("priceCents")
    client_request_id = (body.get("clientRequestId") or "").strip()

    if not title or len(title) > 200:
        raise InvalidInput("title is required and must be 1-200 characters")
    if len(description) > 5000:
        raise InvalidInput("description must be 5000 characters or fewer")
    if not isinstance(price_cents, int) or price_cents < 0 or price_cents > 100_000_00:
        raise InvalidInput("priceCents must be an integer between 0 and 10,000,000")
    if not client_request_id:
        raise InvalidInput("clientRequestId is required (UUID string)")
    
    return {
        "title":title,
        "description":description,
        "priceCents":price_cents,
        "clientRequestId":client_request_id
    }

@lambda_handler
def handler(event:dict[str,Any],context:Any)->dict[str,Any]:
    seller_id = require_seller(event)

    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        raise InvalidInput("Body must be valid json")
    if not isinstance(body,dict):
        raise InvalidInput("Body must be JSON object")
    
    fields = _validate_and_extract(body)
    listing_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00","Z")

    item = {
        "listingId":listing_id,
        "sellerId":seller_id,
        "createdAt":now,
        "title": fields['title'],
        "description": fields["description"],
        "priceCents":Decimal(fields['priceCents']),
        "status":"publishing",
        "clientRequestId": fields["clientRequestId"],
    }

    try:
        listings_table().put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(listingIds)"
        )
    except ClientError as e:
        if e.response['Error']['Code'] == "ConditionalCheckFailedException":
            raise InvalidInput("Listing ID collision. Please retry")
        raise

    if _sqs and _PUBLISH_QUEUE_URL:
        _sqs.send_message(
            QueueUrl=_PUBLISH_QUEUE_URL,
            MessageBody=json.dumps({
                "listingId": listing_id,
                "sellerId": seller_id,
                "title": fields["title"],
                "description": fields["description"],
                "priceCents": fields["priceCents"],
            }),

            MessageAttributes={
                "listingId": {"StringValue": listing_id, "DataType": "String"},
            },
        )
    item['priceCents'] = int(item["priceCents"])
    return responses.ok(item,status=201)

