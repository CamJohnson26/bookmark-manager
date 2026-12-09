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


def parse_embed_message(body: bytes) -> dict:
    """Parse an embed queue message.

    Supports:
      - {"action": "sync", "force": false}
      - {"url_id": 123, "force": false}
      - {"url": "https://...", "force": false}
      - plain URL string
    """
    raw = body if isinstance(body, str) else body.decode()

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        if raw.lstrip().startswith("{"):
            raise ValueError(f"Invalid embed message: {raw!r}") from None
        if raw.strip():
            return {"action": "embed", "url": raw.strip(), "force": False}
        raise ValueError(f"Invalid embed message: {raw!r}") from None

    if isinstance(payload, str) and payload.strip():
        return {"action": "embed", "url": payload.strip(), "force": False}

    if isinstance(payload, dict):
        force = payload.get("force", False)
        if not isinstance(force, bool):
            raise ValueError("Embed message force must be a boolean")
        action = payload.get("action")
        if action == "sync":
            return {"action": "sync", "force": force}

        url_id = payload.get("url_id")
        if isinstance(url_id, int) and not isinstance(url_id, bool):
            return {"action": "embed", "url_id": url_id, "force": force}

        url = payload.get("url")
        if isinstance(url, str) and url.strip():
            return {"action": "embed", "url": url.strip(), "force": force}

    raise ValueError(f"Invalid embed message: {raw!r}")
