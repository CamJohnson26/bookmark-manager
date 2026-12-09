"""Schedule embedding syncs without blocking the RabbitMQ consumer connection."""

import json
import logging
from threading import Event

import pika

from bookmark_library.embeddings.sync import get_embedding_candidate_ids
from bookmark_library.queue.queue_names import EMBED_URL_QUEUE_NAME
from bookmark_library.queue.rabbitmq import RABBITMQ_PASSWORD, RABBITMQ_PORT, RABBITMQ_URL, RABBITMQ_USERNAME
from bookmark_library.vector_db.db_actions import DEFAULT_EMBEDDING_MODEL, claim_bulk_embedding_jobs

logger = logging.getLogger(__name__)
BATCH_SIZE = 25


def schedule_embedding_sync(*, force: bool, stopped: Event) -> int:
    candidates = sorted(set(get_embedding_candidate_ids(force=force)))
    if not candidates or stopped.is_set():
        return 0

    # Pika connections are thread-affine. Own this one entirely in the worker
    # thread instead of sharing the normal synchronous publisher's connection.
    with pika.BlockingConnection(pika.ConnectionParameters(
        host=RABBITMQ_URL,
        port=RABBITMQ_PORT,
        credentials=pika.PlainCredentials(RABBITMQ_USERNAME, RABBITMQ_PASSWORD),
        heartbeat=60,
        blocked_connection_timeout=30,
        stack_timeout=30,
    )) as connection:
        channel = connection.channel()
        channel.confirm_delivery()
        properties = pika.BasicProperties(delivery_mode=2)
        queued = 0
        for offset in range(0, len(candidates), BATCH_SIZE):
            if stopped.is_set():
                break
            batch = candidates[offset:offset + BATCH_SIZE]
            # The transaction rolls back on a failed/ambiguous publish. Some
            # jobs in that batch may still arrive, but earlier confirmed batches
            # remain claimed. Don't abandon unsent jobs as pending.
            with claim_bulk_embedding_jobs(batch, DEFAULT_EMBEDDING_MODEL) as claimed:
                for url_id in claimed:
                    channel.basic_publish(
                        exchange='', routing_key=EMBED_URL_QUEUE_NAME,
                        body=json.dumps({'url_id': url_id, 'force': force}),
                        properties=properties, mandatory=True,
                    )
            queued += len(claimed)
    logger.info('Embedding sync confirmed %s new job(s) from %s candidate(s)', queued, len(candidates))
    return queued
