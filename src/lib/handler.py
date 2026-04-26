import json
import logging
import traceback
from functools import wraps
from typing import Any, Callable

from lib import responses
from lib.errors import AppError

log = logging.getLogger()
log.setLevel(logging.INFO)

def lambda_handler(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    @wraps(fn)
    def wrapper(event: dict[str, Any], context: Any) -> dict[str, Any]:
        route_key = event.get("routeKey", "?")
        request_id = (event.get("requestContext") or {}).get("requestId", "?")
        log.info(json.dumps({
            "msg": "request_received",
            "routeKey": route_key,
            "requestId": request_id,
        }))

        try:
            return fn(event, context)
        except AppError as e:
            # Expected error — log at INFO, return its specific status and code.
            log.info(json.dumps({
                "msg": "app_error",
                "code": e.code,
                "status": e.status,
                "detail": str(e),
                "requestId": request_id,
            }))
            return responses.error(e.status, str(e) or e.code, e.code)
        except Exception as e:
            # Unexpected — log at ERROR with traceback, return generic 500.
            log.error(json.dumps({
                "msg": "unhandled_exception",
                "type": type(e).__name__,
                "detail": str(e),
                "traceback": traceback.format_exc(),
                "requestId": request_id,
            }))
            return responses.error(500, "Internal server error", "INTERNAL_ERROR")

    return wrapper

