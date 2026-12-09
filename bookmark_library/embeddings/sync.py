import json
import logging
import math
import time

from bookmark_library.library_db.db_actions import (
    get_all_urls_for_embedding,
    get_url,
    get_url_by_id,
)
from bookmark_library.vector_db.db_actions import (
    DEFAULT_EMBEDDING_MODEL,
    bookmark_embedding_lock,
    compute_summary_hash,
    get_vector_state,
    get_vector_states,
    upsert_error_vector,
    upsert_ready_vector,
)
from ollama_apis.run_prompt import embed

logger = logging.getLogger(__name__)

# Bounds include failed overflow requests, not just successfully embedded leaves.
MAX_EMBED_REQUESTS = 127
MAX_SPLIT_DEPTH = 16
EMBED_TIME_BUDGET_SECONDS = 600
_OVERFLOW_MESSAGE = "the input length exceeds the context length"
# Bump the chunk policy when splitting or aggregation changes. Single-vector
# results are intentionally independent and compatible with pre-policy rows.
SINGLE_EMBEDDING_POLICY = "single-v1"
CHUNKED_EMBEDDING_POLICY = "chunked-v1"


def _validate_vector(vector) -> list[float]:
    if not isinstance(vector, list) or not vector:
        raise ValueError("Ollama returned an empty or invalid embedding vector")
    try:
        invalid = any(not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) for v in vector)
    except OverflowError:
        invalid = True
    if invalid:
        raise ValueError("Ollama returned an invalid embedding value")
    if not any(vector):
        raise ValueError("Ollama returned a zero embedding vector")
    return vector


def _is_context_overflow(exc: Exception) -> bool:
    """Recognize the specific HTTP 400 produced by the shared embed API wrapper."""
    if not isinstance(exc, RuntimeError):
        return False
    prefix = "Ollama embed failed (400): "
    message = str(exc)
    if not message.startswith(prefix):
        return False
    body = message[len(prefix):].strip()
    try:
        payload = json.loads(body)
    except (TypeError, ValueError):
        return body == _OVERFLOW_MESSAGE
    return isinstance(payload, dict) and payload.get("error") == _OVERFLOW_MESSAGE


def _split_summary(text: str) -> tuple[str, str]:
    """Split near the midpoint at a paragraph or word boundary when possible."""
    midpoint = len(text) // 2
    low, high = max(1, len(text) // 4), min(len(text) - 1, 3 * len(text) // 4)
    for separator in ('\n', ' '):
        before = text.rfind(separator, low - 1, midpoint)
        after = text.find(separator, midpoint, high)
        candidates = [pos + 1 for pos in (before, after) if pos >= 0 and low <= pos + 1 <= high]
        if candidates:
            midpoint = min(candidates, key=lambda pos: abs(pos - midpoint))
            break
    return text[:midpoint], text[midpoint:]


def _embed_full_summary(summary: str, model: str) -> tuple[list[float], str]:
    """Try the full text first, splitting only on a confirmed context overflow.

    Splits preserve every character in order. Leaf embeddings are weighted by
    character count and the resulting weighted mean is L2-normalized. The
    shared embed wrapper always sends truncate=false.
    """
    requests = 0
    leaves = []
    dimension = None
    deadline = time.monotonic() + EMBED_TIME_BUDGET_SECONDS

    def check_time() -> None:
        if time.monotonic() >= deadline:
            raise TimeoutError("Summary embedding exceeded its total time budget")

    def visit(text: str, depth: int) -> None:
        nonlocal requests, dimension
        check_time()
        if requests >= MAX_EMBED_REQUESTS:
            raise RuntimeError("Summary embedding exceeded the request limit")
        requests += 1
        try:
            vector = _validate_vector(embed(text, model=model))
        except Exception as exc:
            if not _is_context_overflow(exc):
                raise
            if depth >= MAX_SPLIT_DEPTH or len(text) < 2:
                raise RuntimeError("Summary embedding exceeded the split depth or cannot be split further") from exc
            left, right = _split_summary(text)
            visit(left, depth + 1)
            visit(right, depth + 1)
            return
        check_time()
        if dimension is None:
            dimension = len(vector)
        elif len(vector) != dimension:
            raise ValueError("Ollama returned inconsistent embedding dimensions")
        leaves.append((len(text), vector))

    visit(summary, 0)
    # Keep the original vector unchanged when the full summary fits.
    if len(leaves) == 1:
        return leaves[0][1], SINGLE_EMBEDDING_POLICY
    try:
        vector = [math.fsum((weight / len(summary)) * values[i] for weight, values in leaves)
                  for i in range(dimension)]
        _validate_vector(vector)
        norm = math.hypot(*vector)
        if not math.isfinite(norm) or norm == 0:
            raise ValueError("Invalid aggregate embedding norm")
        vector = _validate_vector([value / norm for value in vector])
    except OverflowError as exc:
        raise ValueError("Invalid aggregate embedding value") from exc
    check_time()
    logger.info("Embedded oversized summary in %s chunks (%s requests)", len(leaves), requests)
    return vector, CHUNKED_EMBEDDING_POLICY


def _is_fresh(state: dict | None, summary_hash: str, model: str) -> bool:
    # NULL denotes the pre-policy single-vector implementation, which also
    # embedded with truncate=false. Unknown versions must be regenerated.
    return (
        state is not None
        and state.get("status") == "ready"
        and state.get("has_embedding") is True
        and state.get("summary_hash") == summary_hash
        and state.get("model") == model
        and state.get("embedding_policy") in (None, SINGLE_EMBEDDING_POLICY, CHUNKED_EMBEDDING_POLICY)
    )


def embed_bookmark_summary(url_id: int, summary: str, *, force: bool = False, model: str = DEFAULT_EMBEDDING_MODEL) -> str:
    """Embed an already-loaded summary. Callers must hold bookmark_embedding_lock."""
    if not summary or not summary.strip():
        raise ValueError("Bookmark has no summary")

    summary_hash = compute_summary_hash(summary)
    if not force:
        existing = get_vector_state(url_id)
        if _is_fresh(existing, summary_hash, model):
            return "skipped"

    try:
        vector, policy = _embed_full_summary(summary, model)
        current = get_url_by_id(url_id)
        if current is None or current.get("summary") != summary:
            logger.info("Bookmark %s changed while embedding; skipping stale result", url_id)
            return "stale"
        upsert_ready_vector(url_id, summary_hash, model, vector, embedding_policy=policy)
        return "embedded"
    except Exception as exc:
        # A failed request for an obsolete summary must not mark the current
        # bookmark as failed. Retry it through the normal stale-result path.
        try:
            current = get_url_by_id(url_id)
        except Exception:
            current = {"summary": summary}  # Preserve the original failure.
        if current is None or current.get("summary") != summary:
            logger.info("Bookmark %s changed while embedding; skipping stale error", url_id)
            return "stale"
        logger.error(f"Failed embedding bookmark {url_id}: {exc}")
        try:
            upsert_error_vector(url_id, model, str(exc))
        except Exception as db_exc:
            logger.error(f"Failed recording embedding error for bookmark {url_id}: {db_exc}")
        raise


def embed_bookmark_by_id(url_id: int, *, force: bool = False, model: str = DEFAULT_EMBEDDING_MODEL) -> str:
    with bookmark_embedding_lock(url_id):
        for _ in range(3):
            record = get_url_by_id(url_id)
            if record is None or not record.get("summary") or not record["summary"].strip():
                error = "Bookmark not found or has no summary"
                upsert_error_vector(url_id, model, error)
                raise ValueError(error)
            result = embed_bookmark_summary(record["id"], record["summary"], force=force, model=model)
            if result != "stale":
                return result
        error = "Bookmark summary kept changing while generating its embedding"
        upsert_error_vector(url_id, model, error)
        raise RuntimeError(error)


def embed_bookmark_by_url(url: str, *, force: bool = False, model: str = DEFAULT_EMBEDDING_MODEL) -> str:
    record = get_url(url)
    if record is None:
        raise ValueError(f"Bookmark not found for URL: {url}")
    return embed_bookmark_by_id(record["id"], force=force, model=model)


def get_embedding_candidate_ids(*, force: bool = False, model: str = DEFAULT_EMBEDDING_MODEL) -> list[int]:
    bookmarks = get_all_urls_for_embedding()
    existing_states = get_vector_states()
    candidates = []
    for bookmark in bookmarks:
        summary = bookmark.get("summary")
        if not summary or not summary.strip():
            continue
        state = existing_states.get(bookmark["id"])
        if state and state.get("status") == "pending" and state.get("bulk_job_enqueued"):
            continue  # The existing job will read the current summary at execution time.
        if force or not _is_fresh(state, compute_summary_hash(summary), model):
            candidates.append(bookmark["id"])
    return candidates


def sync_bookmark_embeddings(
    *,
    force: bool = False,
    limit: int | None = None,
    batch_size: int = 50,
    dry_run: bool = False,
    model: str = DEFAULT_EMBEDDING_MODEL,
) -> dict:
    bookmarks = get_all_urls_for_embedding()
    existing_states = get_vector_states()

    # Never prune against a different database snapshot automatically. An
    # incorrect DATABASE_URL or a temporarily empty source must not delete
    # existing vectors from the shared vector database.

    candidates = []
    skipped = 0
    for bookmark in bookmarks:
        summary = bookmark.get("summary")
        if not summary or not summary.strip():
            continue
        summary_hash = compute_summary_hash(summary)
        state = existing_states.get(bookmark["id"])
        if not force and _is_fresh(state, summary_hash, model):
            skipped += 1
        else:
            candidates.append((bookmark["id"], summary, summary_hash))

    if limit is not None:
        candidates = candidates[:limit]

    if dry_run:
        return {
            "embedded": 0,
            "skipped": skipped,
            "failed": 0,
            "pruned": 0,
            "would_embed": len(candidates),
        }

    pruned = 0

    embedded = 0
    failed = 0
    for idx, (url_id, _summary, _summary_hash) in enumerate(candidates, start=1):
        try:
            result = embed_bookmark_by_id(url_id, force=force, model=model)
            if result == "embedded":
                embedded += 1
            elif result == "skipped":
                skipped += 1
            else:
                logger.warning("Bookmark %s changed during embedding; run sync again", url_id)
        except Exception as exc:
            failed += 1
            logger.error(f"Failed embedding bookmark {url_id}: {exc}")
        if idx % batch_size == 0:
            logger.info(
                f"Embedding sync progress {idx}/{len(candidates)} "
                f"(embedded={embedded}, failed={failed})"
            )

    return {
        "embedded": embedded,
        "skipped": skipped,
        "failed": failed,
        "pruned": pruned,
        "would_embed": len(candidates),
    }
