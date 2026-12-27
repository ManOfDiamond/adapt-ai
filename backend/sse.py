"""Server-Sent Events formatting, shared by every streaming endpoint."""

import json


def sse_event(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"
