import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

import psycopg2.pool

with patch.object(psycopg2.pool, 'ThreadedConnectionPool'):
    from bookmark_library.queue import background_job, rabbitmq


class WorkerShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def start_worker(self, callback):
        self.stop = asyncio.Event()
        self.connection = Mock(close=AsyncMock())
        ready = asyncio.get_running_loop().create_future()

        async def setup(queues):
            ready.set_result(queues[0][1])
            return self.connection, None

        for patcher in (
            patch.object(background_job, 'get_worker_queues', return_value=[('test', callback)]),
            patch.object(background_job, 'setup_rabbitmq', side_effect=setup),
            patch.object(background_job, 'get_healthcheck_task', side_effect=asyncio.Event().wait),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        self.worker = asyncio.create_task(background_job.run_worker_service(self.stop))
        return await asyncio.wait_for(ready, 1)

    async def test_idle_worker_closes_connection_and_exits(self):
        await self.start_worker(AsyncMock())
        self.stop.set()
        await asyncio.wait_for(self.worker, 1)
        self.connection.close.assert_awaited_once()

    async def test_active_job_can_finish_but_new_jobs_are_not_started(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def handle(message):
            started.set()
            await release.wait()
            await message.ack()

        consume = await self.start_worker(handle)
        message = Mock(ack=AsyncMock())
        job = asyncio.create_task(consume(message))
        await asyncio.wait_for(started.wait(), 1)
        self.stop.set()
        later = Mock(ack=AsyncMock())
        await consume(later)
        later.ack.assert_not_awaited()
        self.connection.close.assert_not_awaited()
        release.set()
        await asyncio.wait_for(self.worker, 1)
        await job
        message.ack.assert_awaited_once()
        self.connection.close.assert_awaited_once()

    async def test_overdue_job_is_cancelled_without_ack(self):
        started = asyncio.Event()

        async def handle(message):
            started.set()
            await asyncio.Event().wait()
            await message.ack()

        consume = await self.start_worker(handle)
        message = Mock(ack=AsyncMock())
        job = asyncio.create_task(consume(message))
        await asyncio.wait_for(started.wait(), 1)
        with patch.object(background_job, 'DRAIN_TIMEOUT_SECONDS', 0):
            self.stop.set()
            await asyncio.wait_for(self.worker, 1)
        with self.assertRaises(asyncio.CancelledError):
            await job
        message.ack.assert_not_awaited()
        self.connection.close.assert_awaited_once()

    async def test_stopping_during_setup_closes_partially_open_connection(self):
        declaring = asyncio.Event()
        connection = AsyncMock()

        async def setup_consumers(channel, queues):
            declaring.set()
            await asyncio.Event().wait()

        stop = asyncio.Event()
        with patch.object(rabbitmq.aio_pika, 'connect_robust', return_value=connection), \
                patch.object(rabbitmq, 'setup_consumers', side_effect=setup_consumers):
            worker = asyncio.create_task(background_job.run_worker_service(stop))
            await asyncio.wait_for(declaring.wait(), 1)
            stop.set()
            await asyncio.wait_for(worker, 1)
        connection.close.assert_awaited_once()
