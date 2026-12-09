import json


def parse_summarize_message(body: bytes) -> dict:
    """Parse a summarize queue message.

    Plain URL bodies are still accepted for backwards compatibility. New
    callers can send {"url": "...", "force": true}.
    """
    raw = body if isinstance(body, str) else body.decode()

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        # A malformed JSON object is not a URL; let it go to the dead letter queue.
        if raw.lstrip().startswith("{"):
            raise ValueError(f"Invalid summarize message: {raw!r}") from None
        return {"url": raw, "force": False}

    if isinstance(payload, str):
        return {"url": payload, "force": False}

    if isinstance(payload, dict):
        url = payload.get("url")
        if isinstance(url, str) and url:
            return {"url": url, "force": bool(payload.get("force", False))}

    raise ValueError(f"Invalid summarize message: {raw!r}")
