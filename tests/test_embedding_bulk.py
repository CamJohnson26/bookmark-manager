import json
import unittest
from contextlib import contextmanager
from threading import Event
from unittest.mock import AsyncMock, patch

import psycopg2.pool

with patch.object(psycopg2.pool, 'ThreadedConnectionPool'):
    from bookmark_library.embeddings import sync
    from bookmark_library.queue import embedding_bulk, rabbitmq


class BulkEmbeddingTests(unittest.TestCase):
    def setUp(self):
        self.pending = set()
        self.publish_patch = patch.object(embedding_bulk.pika, 'BlockingConnection')
        self.connection = self.publish_patch.start()
        self.addCleanup(self.publish_patch.stop)
        self.channel = self.connection.return_value.__enter__.return_value.channel.return_value

        @contextmanager
        def claim(ids, model):
            claimed = [url_id for url_id in ids if url_id not in self.pending]
            yield claimed  # Like the DB transaction, commit only on success.
            self.pending.update(claimed)

        claim_patch = patch.object(embedding_bulk, 'claim_bulk_embedding_jobs', side_effect=claim)
        claim_patch.start()
        self.addCleanup(claim_patch.stop)

    def test_candidate_scan_skips_confirmed_pending_jobs_even_on_force(self):
        bookmarks = [{'id': n, 'summary': 'Example'} for n in (1, 2, 3)]
        states = {1: {'status': 'pending', 'bulk_job_enqueued': True},
                  2: {'status': 'pending', 'bulk_job_enqueued': False}}
        with patch.object(sync, 'get_all_urls_for_embedding', return_value=bookmarks), \
                patch.object(sync, 'get_vector_states', return_value=states):
            self.assertEqual(sync.get_embedding_candidate_ids(force=True), [2, 3])

    def test_repeated_5000_bookmark_syncs_publish_only_one_batch_of_jobs(self):
        with patch.object(embedding_bulk, 'get_embedding_candidate_ids', return_value=list(range(1, 5001))):
            for count in (5000, 0, 0):
                self.assertEqual(embedding_bulk.schedule_embedding_sync(force=False, stopped=Event()), count)
        self.assertEqual(self.channel.basic_publish.call_count, 5000)
        self.assertEqual(self.channel.confirm_delivery.call_count, 3)
        for call in self.channel.basic_publish.call_args_list:
            self.assertTrue(call.kwargs['mandatory'])
            self.assertEqual(call.kwargs['properties'].delivery_mode, 2)

    def test_failed_batch_is_replayable_without_republishing_completed_batches(self):
        with patch.object(embedding_bulk, 'BATCH_SIZE', 2), \
                patch.object(embedding_bulk, 'get_embedding_candidate_ids', return_value=[1, 2, 3, 4, 5]):
            self.channel.basic_publish.side_effect = [None, None, None, RuntimeError('confirmation lost')]
            with self.assertRaisesRegex(RuntimeError, 'confirmation lost'):
                embedding_bulk.schedule_embedding_sync(force=True, stopped=Event())
            self.assertEqual(self.pending, {1, 2})
            self.channel.basic_publish.reset_mock(side_effect=True)
            self.assertEqual(embedding_bulk.schedule_embedding_sync(force=True, stopped=Event()), 3)
        bodies = [json.loads(call.kwargs['body']) for call in self.channel.basic_publish.call_args_list]
        self.assertEqual(bodies, [{'url_id': n, 'force': True} for n in (3, 4, 5)])

    def test_cancellation_stops_before_next_batch(self):
        stop = Event()
        self.channel.basic_publish.side_effect = lambda **kwargs: stop.set()
        with patch.object(embedding_bulk, 'BATCH_SIZE', 2), \
                patch.object(embedding_bulk, 'get_embedding_candidate_ids', return_value=[1, 2, 3]):
            self.assertEqual(embedding_bulk.schedule_embedding_sync(force=False, stopped=stop), 2)
        self.assertEqual(self.pending, {1, 2})


class RabbitReconnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_reconnect_does_not_register_second_set_of_consumers(self):
        connection = AsyncMock()
        with patch.object(rabbitmq, 'setup_consumers') as setup:
            await rabbitmq.on_reconnect(connection)
        setup.assert_not_called()
        connection.channel.assert_not_called()
