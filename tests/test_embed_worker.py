import json
import threading
import unittest
from contextlib import nullcontext
from unittest.mock import patch

import psycopg2.pool

with patch.object(psycopg2.pool, "ThreadedConnectionPool"):
    from bookmark_library.embeddings import sync
    from bookmark_library.queue.messages import parse_embed_message
    from bookmark_library.queue.workers import embed_url_queue
    from bookmark_library.vector_db.db_actions import compute_summary_hash


class FakeMessage:
    def __init__(self, body: bytes):
        self.body = body
        self.acked = False
        self.rejected = None

    async def ack(self):
        self.acked = True

    async def reject(self, requeue=False):
        self.rejected = requeue


class EmbedMessageTests(unittest.TestCase):
    def test_parses_sync_and_url_id_messages(self):
        self.assertEqual(
            parse_embed_message(b'{"action": "sync", "force": true}'),
            {"action": "sync", "force": True},
        )
        self.assertEqual(
            parse_embed_message(b'{"url_id": 42}'),
            {"action": "embed", "url_id": 42, "force": False},
        )
        self.assertEqual(
            parse_embed_message(b"https://example.com"),
            {"action": "embed", "url": "https://example.com", "force": False},
        )

    def test_rejects_invalid_embed_messages(self):
        with self.assertRaises(ValueError):
            parse_embed_message(b"{bad")
        with self.assertRaises(ValueError):
            parse_embed_message(b'{"url_id": true}')
        with self.assertRaises(ValueError):
            parse_embed_message(b'{"action": "sync", "force": "false"}')


class EmbedSyncAndWorkerTests(unittest.IsolatedAsyncioTestCase):
    def test_embed_skips_fresh_vector(self):
        summary = "Already embedded"
        fresh = {
            "url_id": 10,
            "summary_hash": compute_summary_hash(summary),
            "model": sync.DEFAULT_EMBEDDING_MODEL,
            "status": "ready",
            "has_embedding": True,
        }
        with patch.object(sync, "get_url_by_id", return_value={"id": 10, "summary": summary}), \
                patch.object(sync, "get_vector_state", return_value=fresh), \
                patch.object(sync, "bookmark_embedding_lock", side_effect=lambda _: nullcontext()), \
                patch.object(sync, "embed") as embed_fn:
            result = sync.embed_bookmark_by_id(10)

        self.assertEqual(result, "skipped")
        embed_fn.assert_not_called()

    def test_embed_recalculates_on_hash_mismatch_and_records_error_on_failure(self):
        with patch.object(sync, "get_url_by_id", return_value={"id": 10, "summary": "New text"}), \
                patch.object(sync, "get_vector_state", return_value={
                    "url_id": 10,
                    "summary_hash": "old-hash",
                    "model": sync.DEFAULT_EMBEDDING_MODEL,
                    "status": "ready",
                    "has_embedding": True,
                }), \
                patch.object(sync, "bookmark_embedding_lock", side_effect=lambda _: nullcontext()), \
                patch.object(sync, "embed", side_effect=RuntimeError("Ollama down")), \
                patch.object(sync, "upsert_error_vector") as record_error:
            with self.assertRaises(RuntimeError):
                sync.embed_bookmark_by_id(10)

        record_error.assert_called_once_with(10, sync.DEFAULT_EMBEDDING_MODEL, "Ollama down")

    def test_changed_summary_is_not_written_after_embedding(self):
        vector = [0.25] * 1536
        with patch.object(sync, 'get_vector_state', return_value=None), \
                patch.object(sync, 'get_url_by_id', return_value={'id': 1, 'summary': 'changed'}), \
                patch.object(sync, 'embed', return_value=vector), \
                patch.object(sync, 'upsert_ready_vector') as save:
            self.assertEqual(sync.embed_bookmark_summary(1, 'original'), 'stale')
            save.assert_not_called()

    def test_sync_keeps_existing_vectors_and_embeds_stale_only(self):
        bookmarks = [
            {"id": 1, "url": "https://a", "title": "A", "summary": "Same"},
            {"id": 2, "url": "https://b", "title": "B", "summary": "Changed"},
            {"id": 3, "url": "https://c", "title": "C", "summary": None},
        ]
        existing = {
            1: {
                "url_id": 1,
                "summary_hash": compute_summary_hash("Same"),
                "model": sync.DEFAULT_EMBEDDING_MODEL,
                "status": "ready",
                "has_embedding": True,
            },
            2: {
                "url_id": 2,
                "summary_hash": compute_summary_hash("Old"),
                "model": sync.DEFAULT_EMBEDDING_MODEL,
                "status": "ready",
                "has_embedding": True,
            },
            3: {
                "url_id": 3,
                "summary_hash": "x",
                "model": sync.DEFAULT_EMBEDDING_MODEL,
                "status": "ready",
                "has_embedding": True,
            },
            99: {
                "url_id": 99,
                "summary_hash": "x",
                "model": sync.DEFAULT_EMBEDDING_MODEL,
                "status": "ready",
                "has_embedding": True,
            },
        }
        fake_vec = [0.25] * 1536
        with patch.object(sync, "get_all_urls_for_embedding", return_value=bookmarks), \
                patch.object(sync, "get_vector_states", return_value=existing), \
                patch.object(sync, "bookmark_embedding_lock", side_effect=lambda _: nullcontext()), \
                patch.object(sync, "get_url_by_id", side_effect=lambda url_id: next((b for b in bookmarks if b['id'] == url_id), None)), \
                patch.object(sync, "bookmark_embedding_lock", side_effect=lambda _: nullcontext()), \
                patch.object(sync, "get_vector_state", return_value=existing[2]), \
                patch.object(sync, "embed", return_value=fake_vec) as embed_fn, \
                patch.object(sync, "upsert_ready_vector") as upsert_fn:
            counts = sync.sync_bookmark_embeddings()

        self.assertEqual(counts["embedded"], 1)
        self.assertEqual(counts["skipped"], 1)
        self.assertEqual(counts["failed"], 0)
        self.assertEqual(counts["pruned"], 0)
        embed_fn.assert_called_once()
        upsert_fn.assert_called_once_with(
            2, compute_summary_hash("Changed"), sync.DEFAULT_EMBEDDING_MODEL, fake_vec,
            embedding_policy=sync.SINGLE_EMBEDDING_POLICY,
        )

    async def test_embed_worker_schedules_sync_off_loop_before_ack(self):
        message = FakeMessage(json.dumps({"action": "sync", "force": False}).encode())
        event_loop_thread = threading.get_ident()

        def schedule(*, force, stopped):
            self.assertFalse(force)
            self.assertFalse(stopped.is_set())
            self.assertFalse(message.acked)
            self.assertNotEqual(threading.get_ident(), event_loop_thread)

        with patch.object(embed_url_queue, "schedule_embedding_sync", side_effect=schedule) as scheduler:
            await embed_url_queue.bookmark_manager_embed_url_callback(message)
        self.assertTrue(message.acked)
        scheduler.assert_called_once()

    async def test_embed_worker_acks_and_rejects(self):
        ok_msg = FakeMessage(json.dumps({"url_id": 5, "force": False}).encode())
        with patch.object(embed_url_queue, "embed_bookmark_by_id", return_value="embedded") as fn:
            await embed_url_queue.bookmark_manager_embed_url_callback(ok_msg)
        self.assertTrue(ok_msg.acked)
        self.assertIsNone(ok_msg.rejected)
        fn.assert_called_once_with(5, force=False)

        bad_msg = FakeMessage(json.dumps({"action": "sync", "force": False}).encode())
        with patch.object(embed_url_queue, "schedule_embedding_sync",
                          side_effect=RuntimeError("database offline")):
            await embed_url_queue.bookmark_manager_embed_url_callback(bad_msg)
        self.assertFalse(bad_msg.acked)
        self.assertFalse(bad_msg.rejected)


if __name__ == "__main__":
    unittest.main()
