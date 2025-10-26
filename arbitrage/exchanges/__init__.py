"""
Exchange adapters for normalized trading across multiple venues.
"""
from arbitrage.exchanges.base import ExchangeAdapter
from arbitrage.exchanges.binance import BinanceAdapter
from arbitrage.exchanges.coinbase import CoinbaseAdapter
from arbitrage.exchanges.kraken import KrakenAdapter

__all__ = ["ExchangeAdapter", "BinanceAdapter", "CoinbaseAdapter", "KrakenAdapter"]
