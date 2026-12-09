import asyncio
import logging
import signal

from dotenv import load_dotenv

load_dotenv()

from bookmark_library.queue.background_job import run_worker_service

logger = logging.getLogger(__name__)


async def main():
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    signals = (signal.SIGTERM, signal.SIGINT)

    def request_stop(signum):
        logger.info('Received %s, shutting down bookmark worker', signum.name)
        stop.set()

    for signum in signals:
        loop.add_signal_handler(signum, request_stop, signum)
    try:
        await run_worker_service(stop)
    finally:
        for signum in signals:
            loop.remove_signal_handler(signum)


if __name__ == '__main__':
    asyncio.run(main())
