import hmac
import os
from functools import lru_cache
from typing import Any

import boto3
from lib.errors import Unauthorized

_SSM_PARAM_NAME = os.environ.get("API_TOKEN_SSM_PARAM", "/moe/api-shared-token")

@lru_cache(maxsize=1)
def _get_expected_token() -> str:
    """Fetch the shared token from SSM, cached for the Lambda container's lifetime."""
    ssm = boto3.client("ssm")
    response = ssm.get_parameter(Name=_SSM_PARAM_NAME, WithDecryption=True)
    return response["Parameter"]["Value"]


def require_seller(event: dict[str, Any]) -> str:
    """Extract and verify the caller's identity.

    Returns the authenticated sellerId.
    Raises Unauthorized if the bearer token is missing/wrong or sellerId is absent.
    """
    headers = event.get("headers") or {}
    auth_header = headers.get("authorization", "")
    seller_id = headers.get("x-seller-id", "").strip()

    if not auth_header.startswith("Bearer "):
        raise Unauthorized("Missing or malformed Authorization header")

    provided = auth_header[len("Bearer "):].strip()
    expected = _get_expected_token()

    if not hmac.compare_digest(provided, expected):
        raise Unauthorized("Invalid token")

    if not seller_id:
        raise Unauthorized("Missing X-Seller-Id header")

    return seller_id