import os
from functools import lru_cache

import boto3

_LISTING_TABLE_NAME = os.environ["LISTINGS_TABLE"]
_ACTIVITY_TABLE_NAME = os.environ["ACTIVITY_TABLE"]

@lru_cache(maxsize=1)
def _resource():
    return boto3.resource('dynamodb')

def listings_table():
    return _resource().Table(_LISTING_TABLE_NAME)

def activity_table():
    return _resource().Table(_ACTIVITY_TABLE_NAME)

