"""RabbitMQ worker for bookmark summary embeddings."""

import asyncio
import json
import logging
import aio_pika

from bookmark_library.embeddings.sync import (
    embed_bookmark_by_id,
    embed_bookmark_by_url,
    get_embedding_candidate_ids,
)
from bookmark_library.queue.messages import parse_embed_message
from bookmark_library.queue.queue_names import EMBED_URL_QUEUE_NAME
from bookmark_library.queue.rabbitmq import publish_message
from bookmark_library.vector_db.db_actions import DEFAULT_EMBEDDING_MODEL, mark_vectors_pending

logger = logging.getLogger(__name__)


async def bookmark_manager_embed_url_callback(message: aio_pika.IncomingMessage):
    try:
        payload = parse_embed_message(message.body)
        action = payload["action"]
        force = payload["force"]

        if action == "sync":
            logger.info(f"Embedding sync requested (force={force})")
            candidate_ids = await asyncio.to_thread(
                get_embedding_candidate_ids, force=force
            )
            if candidate_ids:
                mark_vectors_pending(candidate_ids, DEFAULT_EMBEDDING_MODEL)
            for url_id in candidate_ids:
                publish_message(
                    json.dumps({"url_id": url_id, "force": force}),
                    EMBED_URL_QUEUE_NAME,
                )
            logger.info(f"Embedding sync queued {len(candidate_ids)} bookmark(s)")
        elif "url_id" in payload:
            url_id = payload["url_id"]
            logger.info(f"Embedding received for url_id={url_id} (force={force})")
            result = await asyncio.to_thread(embed_bookmark_by_id, url_id, force=force)
            logger.info(f"Embedding {result} for url_id={url_id}")
        else:
            url = payload["url"]
            logger.info(f"Embedding received for url={url} (force={force})")
            result = await asyncio.to_thread(embed_bookmark_by_url, url, force=force)
            logger.info(f"Embedding {result} for url={url}")

        await message.ack()
    except Exception as e:
        raw = message.body.decode() if message.body else "unknown"
        logger.error(f"Error in embed callback for {raw}: {e}")
        await message.reject(requeue=False)
        logger.info("Embed message rejected and sent to dead letter queue")


def get_bookmark_manager_embed_url_queue() -> tuple[str, callable]:
    return EMBED_URL_QUEUE_NAME, bookmark_manager_embed_url_callback
