"""Cleanup shared by isolated search integration tests and benchmarks."""
from contextlib import AsyncExitStack
import os

from app.search import index_alias, sync_queue
from app.search_sync import invalid_queue_name


async def _drop_queues(queue_name):
    import aio_pika
    broker = await aio_pika.connect_robust(os.environ['RABBITMQ_URL'], timeout=5)
    try:
        for name in (queue_name, invalid_queue_name(queue_name)):
            # A missing queue closes the channel used for the passive check.
            channel = await broker.channel()
            try:
                queue = await channel.declare_queue(name, durable=True, passive=True)
                await queue.delete(if_empty=False, if_unused=False)
            except aio_pika.exceptions.ChannelNotFoundEntity:
                continue
    finally:
        await broker.close()


async def drop_sync_resources(path):
    from elasticsearch import AsyncElasticsearch
    async with AsyncExitStack() as cleanup:
        cleanup.push_async_callback(_drop_queues, sync_queue(path))
        es = AsyncElasticsearch(os.environ['ELASTICSEARCH_URL'], request_timeout=10)
        cleanup.push_async_callback(es.close)
        # Include interrupted builds without an alias. Delete only concrete names.
        prefix = index_alias(path) + '-'
        indices = await es.indices.get_alias(index=prefix + '*', allow_no_indices=True)
        for name in indices.keys():
            if name.startswith(prefix):
                await es.indices.delete(index=name, ignore_unavailable=True)
