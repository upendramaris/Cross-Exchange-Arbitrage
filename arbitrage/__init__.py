"""
Arbitrage package for cross-exchange cryptocurrency trading.
"""
from arbitrage.exchanges import ExchangeAdapter, BinanceAdapter, CoinbaseAdapter, KrakenAdapter

__all__ = ["ExchangeAdapter", "BinanceAdapter", "CoinbaseAdapter", "KrakenAdapter"]
