"""
Market data infrastructure for cross-exchange arbitrage.

Provides WebSocket clients, order book management, and multi-venue aggregation.
"""
from arbitrage.marketdata.ws_clients import AsyncWebSocketClient
from arbitrage.marketdata.orderbook import OrderBook
from arbitrage.marketdata.aggregator import MarketDataAggregator

__all__ = ["AsyncWebSocketClient", "OrderBook", "MarketDataAggregator"]
