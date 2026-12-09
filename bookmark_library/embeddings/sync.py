import logging
import math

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


def _validate_vector(vector) -> list[float]:
    if not isinstance(vector, list) or not vector:
        raise ValueError("Ollama returned an empty or invalid embedding vector")
    if any(not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) for v in vector):
        raise ValueError("Ollama returned an invalid embedding value")
    if not any(vector):
        raise ValueError("Ollama returned a zero embedding vector")
    return vector


def _is_fresh(state: dict | None, summary_hash: str, model: str) -> bool:
    return (
        state is not None
        and state.get("status") == "ready"
        and state.get("has_embedding") is True
        and state.get("summary_hash") == summary_hash
        and state.get("model") == model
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
        vector = _validate_vector(embed(summary, model=model))
        current = get_url_by_id(url_id)
        if current is None or current.get("summary") != summary:
            logger.info("Bookmark %s changed while embedding; skipping stale result", url_id)
            return "stale"
        upsert_ready_vector(url_id, summary_hash, model, vector)
        return "embedded"
    except Exception as exc:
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
        if force or not _is_fresh(existing_states.get(bookmark["id"]),
                                  compute_summary_hash(summary), model):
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
