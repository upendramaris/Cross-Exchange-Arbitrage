"""
Generic async WebSocket client for cryptocurrency exchange feeds.

Provides connection management, heartbeat handling, reconnection logic,
and normalized message emission via async queues.
"""
import asyncio
import json
import logging
from typing import Any, Dict, Optional, Callable
from enum import Enum

import websockets
from websockets.exceptions import WebSocketException


logger = logging.getLogger(__name__)


class VenueHeartbeatType(Enum):
    """Heartbeat/ping handling strategy per venue."""
    AUTO = "auto"  # Binance - handled by server
    PING_INTERVAL = "ping_interval"  # Coinbase, Kraken - client must ping
    NONE = "none"  # No heartbeat needed


class AsyncWebSocketClient:
    """
    Generic async WebSocket client with connection lifecycle management.

    Features:
    - Auto-connect with exponential backoff reconnection
    - Venue-specific subscription handling (resubscribe on reconnect)
    - Ping/heartbeat support (configurable per venue)
    - Message emission via asyncio.Queue
    - Graceful shutdown and cleanup
    """

    def __init__(
        self,
        venue: str,
        ws_url: str,
        subscription_payload: Optional[Dict[str, Any]] = None,
        heartbeat_type: VenueHeartbeatType = VenueHeartbeatType.AUTO,
        heartbeat_interval: float = 30.0,
        reconnect_initial_delay: float = 0.5,
        reconnect_max_delay: float = 5.0,
        message_queue_size: int = 1000
    ):
        """
        Initialize WebSocket client.

        Args:
            venue: Exchange name (e.g., "binance", "coinbase", "kraken")
            ws_url: WebSocket URL to connect to
            subscription_payload: Optional subscription message to send after connect
            heartbeat_type: Heartbeat strategy for this venue
            heartbeat_interval: Interval between heartbeats (seconds)
            reconnect_initial_delay: Initial reconnection delay (seconds)
            reconnect_max_delay: Maximum reconnection delay cap (seconds)
            message_queue_size: Maximum size of message queue
        """
        self.venue = venue
        self.ws_url = ws_url
        self.subscription_payload = subscription_payload
        self.heartbeat_type = heartbeat_type
        self.heartbeat_interval = heartbeat_interval
        self.reconnect_initial_delay = reconnect_initial_delay
        self.reconnect_max_delay = reconnect_max_delay

        # Connection state
        self.ws: Optional[websockets.WebSocketClientProtocol] = None
        self.connected = False
        self.running = False

        # Message queue for downstream consumers
        self.message_queue: asyncio.Queue = asyncio.Queue(maxsize=message_queue_size)

        # Background tasks
        self._receive_task: Optional[asyncio.Task] = None
        self._heartbeat_task: Optional[asyncio.Task] = None
        self._reconnect_task: Optional[asyncio.Task] = None

    async def connect(self):
        """
        Connect to WebSocket and start background tasks.

        This method is idempotent - safe to call multiple times.
        """
        if self.running:
            logger.warning(f"[{self.venue}] Already running")
            return

        self.running = True
        logger.info(f"[{self.venue}] Starting WebSocket client: {self.ws_url}")

        # Start reconnection loop
        self._reconnect_task = asyncio.create_task(self._reconnect_loop())

    async def disconnect(self):
        """Gracefully disconnect and cleanup resources."""
        logger.info(f"[{self.venue}] Disconnecting...")
        self.running = False

        # Cancel background tasks
        if self._reconnect_task:
            self._reconnect_task.cancel()
            try:
                await self._reconnect_task
            except asyncio.CancelledError:
                pass

        if self._receive_task:
            self._receive_task.cancel()
            try:
                await self._receive_task
            except asyncio.CancelledError:
                pass

        if self._heartbeat_task:
            self._heartbeat_task.cancel()
            try:
                await self._heartbeat_task
            except asyncio.CancelledError:
                pass

        # Close WebSocket connection
        if self.ws:
            await self.ws.close()
            self.ws = None

        self.connected = False
        logger.info(f"[{self.venue}] Disconnected")

    async def send_message(self, payload: Dict[str, Any]):
        """
        Send a message through the WebSocket connection.

        Args:
            payload: Dictionary to send as JSON

        Raises:
            ConnectionError: If not connected
        """
        if not self.connected or not self.ws:
            raise ConnectionError(f"[{self.venue}] Not connected")

        message = json.dumps(payload)
        await self.ws.send(message)
        logger.debug(f"[{self.venue}] Sent: {message}")

    async def get_message(self) -> Dict[str, Any]:
        """
        Get next message from the queue (async).

        Returns:
            Parsed JSON message as dictionary

        Raises:
            asyncio.QueueEmpty: If queue is empty (when using get_nowait)
        """
        return await self.message_queue.get()

    def messages(self):
        """
        Return an async iterator over incoming messages.

        Usage:
            async for msg in client.messages():
                process(msg)
        """
        return _MessageIterator(self)

    async def _reconnect_loop(self):
        """
        Reconnection loop with exponential backoff.

        Attempts to maintain connection, reconnecting on failures.
        """
        backoff = self.reconnect_initial_delay

        while self.running:
            try:
                # Establish connection
                self.ws = await websockets.connect(self.ws_url)
                self.connected = True
                logger.info(f"[{self.venue}] Connected to {self.ws_url}")

                # Reset backoff on successful connection
                backoff = self.reconnect_initial_delay

                # Send subscription payload if provided
                if self.subscription_payload:
                    await self.send_message(self.subscription_payload)
                    logger.info(f"[{self.venue}] Subscribed: {self.subscription_payload}")

                # Start background tasks
                self._receive_task = asyncio.create_task(self._receive_loop())
                if self.heartbeat_type == VenueHeartbeatType.PING_INTERVAL:
                    self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())

                # Wait for receive task to complete (on disconnect/error)
                await self._receive_task

            except (WebSocketException, ConnectionError, OSError) as e:
                logger.warning(f"[{self.venue}] Connection error: {e}")
                self.connected = False

                if self.running:
                    logger.info(f"[{self.venue}] Reconnecting in {backoff:.1f}s...")
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, self.reconnect_max_delay)

            except Exception as e:
                logger.error(f"[{self.venue}] Unexpected error: {e}", exc_info=True)
                self.connected = False

                if self.running:
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, self.reconnect_max_delay)

    async def _receive_loop(self):
        """
        Receive messages from WebSocket and enqueue them.

        Runs until connection is closed or error occurs.
        """
        try:
            async for message in self.ws:
                try:
                    # Parse JSON message
                    data = json.loads(message)

                    # Filter out heartbeat/ping/pong messages
                    if self._is_heartbeat_message(data):
                        logger.debug(f"[{self.venue}] Heartbeat received")
                        continue

                    # Enqueue message for consumers
                    try:
                        self.message_queue.put_nowait(data)
                    except asyncio.QueueFull:
                        logger.warning(f"[{self.venue}] Message queue full, dropping message")

                except json.JSONDecodeError as e:
                    logger.warning(f"[{self.venue}] Failed to parse message: {e}")
                except Exception as e:
                    logger.error(f"[{self.venue}] Error processing message: {e}", exc_info=True)

        except websockets.exceptions.ConnectionClosed:
            logger.info(f"[{self.venue}] Connection closed")
        except Exception as e:
            logger.error(f"[{self.venue}] Receive loop error: {e}", exc_info=True)
        finally:
            self.connected = False

    async def _heartbeat_loop(self):
        """
        Send periodic ping messages to keep connection alive.

        Only runs for venues that require client-side heartbeats.
        """
        logger.info(f"[{self.venue}] Starting heartbeat loop (interval={self.heartbeat_interval}s)")

        try:
            while self.connected and self.running:
                await asyncio.sleep(self.heartbeat_interval)

                if self.connected and self.ws:
                    try:
                        # Send ping (websockets library handles pong automatically)
                        pong_waiter = await self.ws.ping()
                        await asyncio.wait_for(pong_waiter, timeout=10)
                        logger.debug(f"[{self.venue}] Ping successful")
                    except asyncio.TimeoutError:
                        logger.warning(f"[{self.venue}] Ping timeout")
                        # Close connection to trigger reconnect
                        await self.ws.close()
                        break
                    except Exception as e:
                        logger.warning(f"[{self.venue}] Ping error: {e}")

        except asyncio.CancelledError:
            logger.debug(f"[{self.venue}] Heartbeat loop cancelled")
        except Exception as e:
            logger.error(f"[{self.venue}] Heartbeat loop error: {e}", exc_info=True)

    def _is_heartbeat_message(self, data: Dict[str, Any]) -> bool:
        """
        Check if message is a heartbeat/ping/pong message.

        Args:
            data: Parsed message data

        Returns:
            True if heartbeat message, False otherwise
        """
        # Coinbase heartbeat
        if data.get("type") == "heartbeat":
            return True

        # Kraken heartbeat
        if isinstance(data, dict) and data.get("event") == "heartbeat":
            return True

        # Binance doesn't send explicit heartbeats (handled by server)

        return False

    async def __aenter__(self):
        """Async context manager entry."""
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit."""
        await self.disconnect()


class _MessageIterator:
    """Helper class to enable async iteration over messages."""

    def __init__(self, client: AsyncWebSocketClient):
        self.client = client

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.client.running:
            raise StopAsyncIteration
        return await self.client.get_message()
