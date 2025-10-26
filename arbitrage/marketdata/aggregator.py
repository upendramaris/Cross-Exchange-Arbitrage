"""
Market data aggregator for multi-venue order book streaming.

Subscribes to multiple exchanges, maintains order books, and emits
normalized ticks with best bid/ask and depth information.
"""
import asyncio
import logging
from typing import Dict, List, Optional, Callable, Any, Tuple
from dataclasses import dataclass, asdict
import time

from arbitrage.exchanges.base import ExchangeAdapter
from arbitrage.exchanges.binance import BinanceAdapter
from arbitrage.exchanges.coinbase import CoinbaseAdapter
from arbitrage.exchanges.kraken import KrakenAdapter
from arbitrage.marketdata.ws_clients import AsyncWebSocketClient, VenueHeartbeatType
from arbitrage.marketdata.orderbook import OrderBook


logger = logging.getLogger(__name__)


@dataclass
class NormalizedTick:
    """
    Normalized market data tick with best bid/ask and depth.

    Attributes:
        venue: Exchange name
        symbol: Trading pair (standard format, e.g., "BTC/USDT")
        bid: Best bid price
        ask: Best ask price
        bid_qty_L1: Bid quantity at level 1
        bid_qty_L2: Cumulative bid quantity at level 2
        bid_qty_L3: Cumulative bid quantity at level 3
        ask_qty_L1: Ask quantity at level 1
        ask_qty_L2: Cumulative ask quantity at level 2
        ask_qty_L3: Cumulative ask quantity at level 3
        ts: Timestamp in milliseconds
    """
    venue: str
    symbol: str
    bid: float
    ask: float
    bid_qty_L1: float
    bid_qty_L2: float
    bid_qty_L3: float
    ask_qty_L1: float
    ask_qty_L2: float
    ask_qty_L3: float
    ts: int

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)


class MarketDataAggregator:
    """
    Multi-venue market data aggregator.

    Features:
    - Subscribe to multiple (venue, symbol) pairs
    - Maintain L2 order books per venue/symbol
    - Emit normalized ticks with configurable depth levels
    - Support async iteration and callback registration
    """

    # Venue-specific configurations
    VENUE_CONFIGS = {
        "binance": {
            "adapter_class": BinanceAdapter,
            "heartbeat_type": VenueHeartbeatType.AUTO
        },
        "coinbase": {
            "adapter_class": CoinbaseAdapter,
            "heartbeat_type": VenueHeartbeatType.PING_INTERVAL
        },
        "kraken": {
            "adapter_class": KrakenAdapter,
            "heartbeat_type": VenueHeartbeatType.PING_INTERVAL
        }
    }

    def __init__(
        self,
        venues: List[str],
        symbols: List[str],
        top_levels: int = 3,
        tick_queue_size: int = 1000
    ):
        """
        Initialize market data aggregator.

        Args:
            venues: List of exchange names (e.g., ["binance", "coinbase"])
            symbols: List of symbols in standard format (e.g., ["BTC/USDT"])
            top_levels: Number of depth levels to track (default 3)
            tick_queue_size: Maximum size of tick output queue
        """
        self.venues = venues
        self.symbols = symbols
        self.top_levels = top_levels

        # Exchange adapters (for symbol translation and WS config)
        self.adapters: Dict[str, ExchangeAdapter] = {}

        # WebSocket clients per (venue, symbol)
        self.ws_clients: Dict[Tuple[str, str], AsyncWebSocketClient] = {}

        # Order books per (venue, symbol)
        self.orderbooks: Dict[Tuple[str, str], OrderBook] = {}

        # Output tick queue
        self.tick_queue: asyncio.Queue = asyncio.Queue(maxsize=tick_queue_size)

        # Callbacks for tick notifications
        self.callbacks: List[Callable[[NormalizedTick], None]] = []

        # Background tasks
        self._processing_tasks: List[asyncio.Task] = []
        self._running = False

    async def start(self):
        """
        Start the aggregator and connect to all venues.

        This method:
        1. Initializes exchange adapters
        2. Creates WebSocket clients for each (venue, symbol) pair
        3. Starts message processing tasks
        """
        if self._running:
            logger.warning("Aggregator already running")
            return

        self._running = True
        logger.info(f"Starting MarketDataAggregator: venues={self.venues}, symbols={self.symbols}")

        # Initialize adapters
        for venue in self.venues:
            config = self.VENUE_CONFIGS.get(venue.lower())
            if not config:
                logger.warning(f"Unknown venue: {venue}, skipping")
                continue

            adapter_class = config["adapter_class"]
            self.adapters[venue] = adapter_class(paper_mode=True)  # Read-only, no trading

        # Create WebSocket clients and order books for each (venue, symbol) pair
        for venue in self.venues:
            if venue not in self.adapters:
                continue

            adapter = self.adapters[venue]
            config = self.VENUE_CONFIGS[venue.lower()]

            for symbol in self.symbols:
                # Get WebSocket URL and subscription payload from adapter
                ws_url = self._get_ws_url(adapter, symbol)
                subscription_payload = adapter.ws_subscribe_payload(symbol)

                # Create WebSocket client
                client = AsyncWebSocketClient(
                    venue=venue,
                    ws_url=ws_url,
                    subscription_payload=subscription_payload,
                    heartbeat_type=config["heartbeat_type"]
                )

                # Create order book
                orderbook = OrderBook(venue=venue, symbol=symbol)

                # Store references
                key = (venue, symbol)
                self.ws_clients[key] = client
                self.orderbooks[key] = orderbook

                # Connect and start processing
                await client.connect()
                task = asyncio.create_task(self._process_messages(venue, symbol))
                self._processing_tasks.append(task)

        logger.info(f"Aggregator started: {len(self.ws_clients)} streams active")

    async def stop(self):
        """Stop the aggregator and disconnect from all venues."""
        logger.info("Stopping MarketDataAggregator...")
        self._running = False

        # Disconnect all WebSocket clients
        for client in self.ws_clients.values():
            await client.disconnect()

        # Cancel processing tasks
        for task in self._processing_tasks:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        # Close adapters
        for adapter in self.adapters.values():
            await adapter.close()

        logger.info("Aggregator stopped")

    def _get_ws_url(self, adapter: ExchangeAdapter, symbol: str) -> str:
        """
        Get WebSocket URL for a given adapter and symbol.

        Args:
            adapter: Exchange adapter instance
            symbol: Standard format symbol

        Returns:
            WebSocket URL string
        """
        # Use adapter-specific method if available
        if hasattr(adapter, "get_ws_url"):
            if isinstance(adapter, BinanceAdapter):
                return adapter.get_ws_url(symbol)
            else:
                return adapter.get_ws_url()

        # Fallback for adapters without get_ws_url method
        if isinstance(adapter, BinanceAdapter):
            return f"{adapter.WS_BASE_URL}/{adapter.translate_symbol(symbol).lower()}@bookTicker"
        elif isinstance(adapter, CoinbaseAdapter):
            return adapter.WS_URL
        elif isinstance(adapter, KrakenAdapter):
            return adapter.WS_URL
        else:
            raise ValueError(f"Unknown adapter type: {type(adapter)}")

    async def _process_messages(self, venue: str, symbol: str):
        """
        Process WebSocket messages for a specific (venue, symbol) pair.

        This task runs continuously, updating the order book and emitting ticks.

        Args:
            venue: Exchange name
            symbol: Trading pair symbol
        """
        key = (venue, symbol)
        client = self.ws_clients[key]
        orderbook = self.orderbooks[key]

        logger.info(f"[{venue}/{symbol}] Starting message processor")

        try:
            async for msg in client.messages():
                # Update order book
                success = orderbook.update_from_ws(msg)

                if success and orderbook.is_valid():
                    # Generate and emit normalized tick
                    tick = self._generate_tick(venue, symbol, orderbook)
                    if tick:
                        # Enqueue tick
                        try:
                            self.tick_queue.put_nowait(tick)
                        except asyncio.QueueFull:
                            logger.warning(f"[{venue}/{symbol}] Tick queue full, dropping tick")

                        # Notify callbacks
                        for callback in self.callbacks:
                            try:
                                callback(tick)
                            except Exception as e:
                                logger.error(f"Callback error: {e}", exc_info=True)

        except asyncio.CancelledError:
            logger.info(f"[{venue}/{symbol}] Message processor cancelled")
        except Exception as e:
            logger.error(f"[{venue}/{symbol}] Message processor error: {e}", exc_info=True)

    def _generate_tick(self, venue: str, symbol: str, orderbook: OrderBook) -> Optional[NormalizedTick]:
        """
        Generate a normalized tick from current order book state.

        Args:
            venue: Exchange name
            symbol: Trading pair symbol
            orderbook: Order book instance

        Returns:
            NormalizedTick or None if order book is invalid
        """
        try:
            # Get best bid/ask
            best_bid, best_ask = orderbook.best_bid_ask()
            if best_bid is None or best_ask is None:
                return None

            # Get depth at configured levels
            depth = orderbook.depth_at_price(self.top_levels)
            bids = depth["bids"]
            asks = depth["asks"]

            # Extract quantities (pad with zeros if insufficient levels)
            bid_qty_L1 = bids[0][1] if len(bids) > 0 else 0.0
            bid_qty_L2 = bids[1][1] if len(bids) > 1 else 0.0
            bid_qty_L3 = bids[2][1] if len(bids) > 2 else 0.0

            ask_qty_L1 = asks[0][1] if len(asks) > 0 else 0.0
            ask_qty_L2 = asks[1][1] if len(asks) > 1 else 0.0
            ask_qty_L3 = asks[2][1] if len(asks) > 2 else 0.0

            return NormalizedTick(
                venue=venue,
                symbol=symbol,
                bid=best_bid,
                ask=best_ask,
                bid_qty_L1=bid_qty_L1,
                bid_qty_L2=bid_qty_L2,
                bid_qty_L3=bid_qty_L3,
                ask_qty_L1=ask_qty_L1,
                ask_qty_L2=ask_qty_L2,
                ask_qty_L3=ask_qty_L3,
                ts=int(time.time() * 1000)
            )

        except Exception as e:
            logger.error(f"[{venue}/{symbol}] Tick generation error: {e}", exc_info=True)
            return None

    def register_callback(self, callback: Callable[[NormalizedTick], None]):
        """
        Register a callback function to be called on each tick.

        Args:
            callback: Function that takes a NormalizedTick as argument
        """
        self.callbacks.append(callback)
        logger.info(f"Registered callback: {callback.__name__}")

    def unregister_callback(self, callback: Callable[[NormalizedTick], None]):
        """
        Unregister a callback function.

        Args:
            callback: Callback function to remove
        """
        if callback in self.callbacks:
            self.callbacks.remove(callback)
            logger.info(f"Unregistered callback: {callback.__name__}")

    async def stream(self):
        """
        Return an async iterator over normalized ticks.

        Usage:
            async for tick in aggregator.stream():
                process(tick)

        Yields:
            NormalizedTick instances
        """
        while self._running:
            try:
                tick = await self.tick_queue.get()
                yield tick
            except asyncio.CancelledError:
                break

    def get_latest(self, venue: str, symbol: str) -> Optional[NormalizedTick]:
        """
        Get latest tick for a specific (venue, symbol) pair.

        Args:
            venue: Exchange name
            symbol: Trading pair symbol

        Returns:
            Latest NormalizedTick or None if not available
        """
        key = (venue, symbol)
        orderbook = self.orderbooks.get(key)

        if orderbook and orderbook.is_valid():
            return self._generate_tick(venue, symbol, orderbook)

        return None

    def get_orderbook(self, venue: str, symbol: str) -> Optional[OrderBook]:
        """
        Get order book instance for a specific (venue, symbol) pair.

        Args:
            venue: Exchange name
            symbol: Trading pair symbol

        Returns:
            OrderBook instance or None if not found
        """
        key = (venue, symbol)
        return self.orderbooks.get(key)

    async def __aenter__(self):
        """Async context manager entry."""
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit."""
        await self.stop()
