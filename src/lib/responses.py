import json
from typing import Any

_BASE_HEADERS: dict[str,str] = {
    "Content-Type":"application/json",
    "Access-Control-Allow-Origin":"*",
    "Access-Control-Allow-Headers":"Content-Type,Authorization,X-Seller-Id",
    "Access-Control-Allow-Methods":"GET,POST,OPTIONS",
}

def ok(body: Any, status: int = 200) -> dict[str,Any]:
    return {
        "statusCode": status,
        "headers": _BASE_HEADERS,
        "body": json.dumps(body,default=str)
    }

def error(status:int, message:str, code:str|None=None) -> dict[str,Any]:
    body: dict[str,Any] = {"error": message}
    if code:
        body['code'] = code
    return {
        "statusCode": status,
        "headers": _BASE_HEADERS,
        'body': json.dumps(body)
    }
