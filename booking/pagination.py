import base64
import binascii
from datetime import datetime
from uuid import UUID

from fastapi import HTTPException


def decode_cursor(cursor):
    if cursor is None:
        return {"before": None, "before_id": None}
    try:
        timestamp, key = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode().split("/")
        when = datetime.fromisoformat(timestamp)
        if when.utcoffset() is None:
            raise ValueError
        return {"before": when, "before_id": UUID(key)}
    except (ValueError, binascii.Error):
        raise HTTPException(422, "Invalid pagination cursor") from None


def page(items, limit):
    if len(items) <= limit:
        return items, None
    first = items[:limit]
    tail = first[-1]
    cursor = base64.urlsafe_b64encode(f"{tail['created_at'].isoformat()}/{tail['id']}".encode())
    return first, cursor.decode().rstrip("=")
