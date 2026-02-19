import json
import asyncio
import logging
from typing import Callable, Any
import aio_pika
from aio_pika import connect_robust, Message, ExchangeType

logger = logging.getLogger(__name__)


class MessageBroker:
    """Async RabbitMQ wrapper using aio_pika."""

    def __init__(self, url: str):
        self.url = url
        self.connection = None
        self.channel = None
        self.exchange = None

    async def connect(self):
        self.connection = await connect_robust(self.url)
        self.channel = await self.connection.channel()
        self.exchange = await self.channel.declare_exchange(
            "ecommerce_events", ExchangeType.TOPIC, durable=True
        )
        logger.info("Connected to RabbitMQ")

    async def publish(self, routing_key: str, data: dict):
        if not self.exchange:
            await self.connect()
        message = Message(
            body=json.dumps(data).encode(),
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        )
        await self.exchange.publish(message, routing_key=routing_key)
        logger.info(f"Published event: {routing_key}")

    async def subscribe(self, routing_key: str, queue_name: str, callback: Callable):
        if not self.channel:
            await self.connect()
        queue = await self.channel.declare_queue(queue_name, durable=True)
        await queue.bind(self.exchange, routing_key=routing_key)

        async def on_message(message: aio_pika.IncomingMessage):
            async with message.process():
                data = json.loads(message.body.decode())
                await callback(data)

        await queue.consume(on_message)
        logger.info(f"Subscribed to: {routing_key}")

    async def close(self):
        if self.connection:
            await self.connection.close()