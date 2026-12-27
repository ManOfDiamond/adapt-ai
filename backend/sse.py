"""Server-Sent Events formatting, shared by every streaming endpoint."""

import json


def sse_event(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


def sse_error(error: str, detail=None, **fields) -> str:
    """An error inside a running stream: the HTTP error body plus the stream's own fields."""
    return sse_event({**fields, "error": error, "detail": detail})
