import json
import unittest
from unittest.mock import patch

import psycopg2.pool

with patch.object(psycopg2.pool, "ThreadedConnectionPool"):
    from bookmark_library.queue.workers import summarize_url_queue


class FakeMessage:
    def __init__(self, body: bytes):
        self.body = body
        self.acked = False
        self.rejected = None

    async def ack(self):
        self.acked = True

    async def reject(self, requeue=False):
        self.rejected = requeue


class SummarizeWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_force_resummarize_preserves_old_summary_until_update(self):
        url_obj = {
            "id": 1,
            "created_at": None,
            "url": "https://example.com",
            "title": "Example",
            "summary": "old summary",
            "dirty": False,
        }
        updates = []

        def record_update(record):
            updates.append(dict(record))

        def regenerate_summary(urls):
            self.assertIsNone(urls[0]["summary"])
            urls[0]["summary"] = "new summary"
            urls[0]["dirty"] = True
            return urls

        message = FakeMessage(
            json.dumps({"url": "https://example.com", "force": True}).encode()
        )

        with patch.object(summarize_url_queue, "get_url", return_value=url_obj), \
                patch.object(summarize_url_queue, "get_url_base_fields", side_effect=lambda urls: urls), \
                patch.object(summarize_url_queue, "get_url_summary_fields", side_effect=regenerate_summary), \
                patch.object(summarize_url_queue, "update_record", side_effect=record_update), \
                patch.object(summarize_url_queue, "publish_message") as publish:
            await summarize_url_queue.bookmark_manager_summarize_url_callback(message)

        self.assertTrue(message.acked)
        self.assertIsNone(message.rejected)
        publish.assert_called_once_with(
            json.dumps({"url_id": 1, "force": False}),
            "bookmark_manager_embed_url",
        )
        self.assertEqual(updates[0]["summary"], "old summary")
        self.assertEqual(updates[-1]["summary"], "new summary")

    async def test_plain_url_still_works(self):
        url_obj = {
            "id": 1,
            "created_at": None,
            "url": "https://example.com",
            "title": "Example",
            "summary": "old summary",
            "dirty": False,
        }
        message = FakeMessage(b"https://example.com")

        with patch.object(summarize_url_queue, "get_url", return_value=url_obj), \
                patch.object(summarize_url_queue, "get_url_base_fields", side_effect=lambda urls: urls), \
                patch.object(summarize_url_queue, "get_url_summary_fields", side_effect=lambda urls: urls), \
                patch.object(summarize_url_queue, "update_record"), \
                patch.object(summarize_url_queue, "publish_message") as publish:
            await summarize_url_queue.bookmark_manager_summarize_url_callback(message)

        self.assertTrue(message.acked)
        self.assertIsNone(message.rejected)
        publish.assert_called_once_with(
            json.dumps({"url_id": 1, "force": False}),
            "bookmark_manager_embed_url",
        )


if __name__ == "__main__":
    unittest.main()
