import hashlib
import os
from contextlib import contextmanager
from threading import Lock

from dotenv import load_dotenv
from psycopg2 import pool

load_dotenv()

DEFAULT_EMBEDDING_MODEL = os.getenv("BOOKMARK_EMBEDDING_MODEL", "embeddinggemma")

_vector_connection_pool = None
_pool_lock = Lock()


def get_vector_connection_pool():
    global _vector_connection_pool
    with _pool_lock:
        if _vector_connection_pool is None:
            vector_database_url = os.getenv("VECTOR_DATABASE_URL") or os.getenv("TEXT_VECTOR_DATABASE_URL")
            if not vector_database_url:
                raise RuntimeError("VECTOR_DATABASE_URL is not configured")
            _vector_connection_pool = pool.ThreadedConnectionPool(1, 5, vector_database_url)
        return _vector_connection_pool


@contextmanager
def bookmark_embedding_lock(url_id: int):
    """Serialize embedding jobs for one bookmark across processes and threads."""
    connection_pool = get_vector_connection_pool()
    conn = connection_pool.getconn()
    locked = False
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(%s, %s)", [1196247371, int(url_id)])
            locked = True
        conn.commit()
        yield
    finally:
        if locked:
            try:
                conn.rollback()
                with conn.cursor() as cursor:
                    cursor.execute("SELECT pg_advisory_unlock(%s, %s)", [1196247371, int(url_id)])
                conn.commit()
            except Exception:
                connection_pool.putconn(conn, close=True)
                raise
        connection_pool.putconn(conn)


def compute_summary_hash(summary: str) -> str:
    return hashlib.sha256(summary.encode("utf-8")).hexdigest()


def format_vector_literal(embedding: list[float]) -> str:
    return "[" + ",".join(repr(float(v)) for v in embedding) + "]"


def get_vector_state(url_id: int) -> dict | None:
    connection_pool = get_vector_connection_pool()
    conn = None
    try:
        conn = connection_pool.getconn()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT url_id, summary_hash, model, status, embedding IS NOT NULL, last_error, embedding_policy
            FROM bookmark_summary_vectors
            WHERE url_id = %s
            """,
            [int(url_id)],
        )
        row = cursor.fetchone()
        cursor.close()
        if row is None:
            return None
        return {
            "url_id": row[0],
            "summary_hash": row[1],
            "model": row[2],
            "status": row[3],
            "has_embedding": bool(row[4]),
            "last_error": row[5],
            "embedding_policy": row[6],
        }
    finally:
        if conn:
            connection_pool.putconn(conn)


def get_vector_states() -> dict[int, dict]:
    connection_pool = get_vector_connection_pool()
    conn = None
    try:
        conn = connection_pool.getconn()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT url_id, summary_hash, model, status, embedding IS NOT NULL, embedding_policy, bulk_job_enqueued
            FROM bookmark_summary_vectors
            """
        )
        rows = cursor.fetchall()
        cursor.close()
        return {
            row[0]: {
                "url_id": row[0],
                "summary_hash": row[1],
                "model": row[2],
                "status": row[3],
                "has_embedding": bool(row[4]),
                "embedding_policy": row[5],
                "bulk_job_enqueued": row[6],
            }
            for row in rows
        }
    finally:
        if conn:
            connection_pool.putconn(conn)


def upsert_ready_vector(
    url_id: int, summary_hash: str, model: str, embedding: list[float], *, embedding_policy: str
) -> None:
    connection_pool = get_vector_connection_pool()
    conn = None
    vector_literal = format_vector_literal(embedding)
    try:
        conn = connection_pool.getconn()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO bookmark_summary_vectors (
                url_id, summary_hash, model, status, embedding, last_error, embedded_at, embedding_policy
            )
            VALUES (%s, %s, %s, 'ready', %s::vector, NULL, now(), %s)
            ON CONFLICT (url_id) DO UPDATE SET
                summary_hash = EXCLUDED.summary_hash,
                model = EXCLUDED.model,
                status = 'ready',
                embedding = EXCLUDED.embedding,
                embedding_policy = EXCLUDED.embedding_policy,
                bulk_job_enqueued = FALSE,
                last_error = NULL,
                embedded_at = now()
            """,
            [int(url_id), summary_hash, model, vector_literal, embedding_policy],
        )
        conn.commit()
        cursor.close()
    except Exception:
        if conn:
            conn.rollback()
        raise
    finally:
        if conn:
            connection_pool.putconn(conn)


def upsert_error_vector(url_id: int, model: str, error_message: str) -> None:
    connection_pool = get_vector_connection_pool()
    conn = None
    try:
        conn = connection_pool.getconn()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO bookmark_summary_vectors (
                url_id, model, status, last_error, requested_at
            )
            VALUES (%s, %s, 'error', %s, now())
            ON CONFLICT (url_id) DO UPDATE SET
                model = EXCLUDED.model,
                status = 'error',
                bulk_job_enqueued = FALSE,
                last_error = EXCLUDED.last_error
            """,
            [int(url_id), model, error_message[:1000]],
        )
        conn.commit()
        cursor.close()
    except Exception:
        if conn:
            conn.rollback()
        raise
    finally:
        if conn:
            connection_pool.putconn(conn)


@contextmanager
def claim_bulk_embedding_jobs(url_ids: list[int], model: str):
    """Commit pending rows only after the caller confirms publishing the batch."""
    connection_pool = get_vector_connection_pool()
    conn = connection_pool.getconn()
    try:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO bookmark_summary_vectors (
                        url_id, model, status, requested_at, bulk_job_enqueued
                    )
                    SELECT url_id, %s, 'pending', now(), TRUE
                    FROM unnest(%s::int[]) AS candidate(url_id)
                    ORDER BY url_id
                    ON CONFLICT (url_id) DO UPDATE SET
                        model = EXCLUDED.model,
                        status = 'pending',
                        last_error = NULL,
                        requested_at = now(),
                        bulk_job_enqueued = TRUE
                    WHERE bookmark_summary_vectors.status <> 'pending'
                       OR (NOT bookmark_summary_vectors.bulk_job_enqueued AND (
                           bookmark_summary_vectors.requested_at IS NULL OR
                           bookmark_summary_vectors.requested_at < now() - interval '10 minutes'
                       ))
                    RETURNING url_id
                    """,
                    [model, url_ids],
                )
                claimed_ids = [row[0] for row in cursor.fetchall()]
            yield claimed_ids
    finally:
        connection_pool.putconn(conn)


def delete_vectors(url_ids: list[int]) -> int:
    if not url_ids:
        return 0
    connection_pool = get_vector_connection_pool()
    conn = None
    try:
        conn = connection_pool.getconn()
        cursor = conn.cursor()
        cursor.execute(
            "DELETE FROM bookmark_summary_vectors WHERE url_id = ANY(%s)",
            [list(map(int, url_ids))],
        )
        deleted = cursor.rowcount
        conn.commit()
        cursor.close()
        return deleted
    except Exception:
        if conn:
            conn.rollback()
        raise
    finally:
        if conn:
            connection_pool.putconn(conn)
