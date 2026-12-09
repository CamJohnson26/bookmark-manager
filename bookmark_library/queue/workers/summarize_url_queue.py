"""This module contains the queue name and callback function
"""

import asyncio
import json
import logging
import aio_pika

from bookmark_library.get_url_base_fields import get_url_base_fields
from bookmark_library.get_url_summary_fields import get_url_summary_fields
from bookmark_library.library_db.db_actions import get_url, update_record
from bookmark_library.queue.messages import parse_summarize_message
from bookmark_library.queue.queue_names import (
    EMBED_URL_QUEUE_NAME,
    INGEST_URL_QUEUE_NAME,
    SUMMARIZE_URL_QUEUE_NAME,
)
from bookmark_library.queue.rabbitmq import publish_message

# Configure logging
logger = logging.getLogger(__name__)


async def bookmark_manager_summarize_url_callback(message: aio_pika.IncomingMessage):
    """Callback function for the queue

    This function will be called when a message is received from the queue."""
    try:
        payload = parse_summarize_message(message.body)
        url = payload["url"]
        force = payload["force"]
        logger.info(f"Summarize received: {url}{' (force)' if force else ''}")

        # Get URL from database
        url_obj = get_url(url)

        if url_obj is None:
            # URL not found, send it to the ingest queue
            logger.info(f"URL '{url}' not found in database. Sending to ingest queue.")
            publish_message(url, INGEST_URL_QUEUE_NAME)
        else:
            # Process URL in two steps
            try:
                # Step 1: Get base fields
                logger.debug(f"Getting base fields for {url}")
                new_urls = await asyncio.to_thread(get_url_base_fields, [url_obj])
                url_obj = new_urls[0]
                update_record(url_obj)

                if force:
                    # Clear the summary in memory only. The old summary stays in
                    # the database until the new one is generated successfully.
                    url_obj["summary"] = None

                # Step 2: Get summary fields
                logger.debug(f"Getting summary fields for {url}")
                new_urls = await asyncio.to_thread(get_url_summary_fields, [url_obj])
                url_obj = new_urls[0]
                update_record(url_obj)

                if url_obj.get("summary") and url_obj.get("id") is not None:
                    try:
                        publish_message(
                            json.dumps({"url_id": url_obj["id"], "force": False}),
                            EMBED_URL_QUEUE_NAME,
                        )
                    except Exception as embed_pub_error:
                        logger.warning(
                            f"Saved summary for {url}, but failed queueing embedding: {embed_pub_error}"
                        )

                logger.info(f"Successfully updated summary info for {url}")
            except Exception as processing_error:
                logger.error(f"Error processing URL {url}: {processing_error}")
                raise  # Re-raise to be caught by outer try/except

        # Acknowledge message
        await message.ack()
        logger.debug(f"Message for {url} acknowledged")

    except Exception as e:
        logger.error(f"Error in summarize callback for {message.body.decode() if message.body else 'unknown'}: {e}")
        # Reject message and send to dead letter queue
        await message.reject(requeue=False)
        logger.info(f"Message rejected and sent to dead letter queue")


def get_bookmark_manager_summarize_url_queue() -> tuple[str, callable]:
    """Get the queue name and callback function

    This function will return the queue name and callback function."""
    return SUMMARIZE_URL_QUEUE_NAME, bookmark_manager_summarize_url_callback
