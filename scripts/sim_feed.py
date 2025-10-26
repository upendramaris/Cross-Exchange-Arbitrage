"""
Synthetic tick feed generator for testing.

Generates realistic market data ticks for multiple venues and symbols
without requiring live WebSocket connections. Useful for:
- Offline testing of signal detection
- Backtesting strategies
- Load testing the aggregator
- Simulating various market conditions
"""

import asyncio
import random
import time
from typing import List, Dict, Optional, Callable
from dataclasses import dataclass
from enum import Enum


class MarketCondition(Enum):
    """Market condition presets."""

    NORMAL = "normal"  # Normal spread, reasonable volatility
    TIGHT = "tight"  # Very tight spreads (< 5 bps)
    WIDE = "wide"  # Wide spreads (> 50 bps)
    VOLATILE = "volatile"  # High volatility, spreads change rapidly
    ARBITRAGE = "arbitrage"  # Frequent cross-venue arbitrage opportunities
    STALE = "stale"  # Occasional stale/stuck prices


@dataclass
class TickConfig:
    """Configuration for tick generation."""

    symbol: str
    base_price: float
    volatility_bps: float = 5.0  # Price volatility (basis points per tick)
    spread_bps: float = 10.0  # Bid-ask spread (basis points)
    depth_L1: float = 1.0  # Quantity at L1 (BTC)
    depth_L2: float = 2.0
    depth_L3: float = 3.0
    venue_drift_bps: float = 2.0  # How much venues drift from each other


class SyntheticFeedGenerator:
    """
    Generate synthetic market data ticks.

    Simulates realistic order book data with configurable market conditions.
    """

    def __init__(
        self,
        venues: List[str],
        symbols: List[str],
        tick_interval_ms: int = 200,
        condition: MarketCondition = MarketCondition.NORMAL,
    ):
        """
        Initialize feed generator.

        Args:
            venues: List of venue names (e.g., ["binance", "coinbase", "kraken"])
            symbols: List of symbols (e.g., ["BTC/USDT", "ETH/USDT"])
            tick_interval_ms: Milliseconds between ticks
            condition: Market condition preset
        """
        self.venues = venues
        self.symbols = symbols
        self.tick_interval_ms = tick_interval_ms
        self.condition = condition

        # State: current prices per venue-symbol
        self.current_prices: Dict[str, Dict[str, float]] = {}

        # Tick configurations
        self.configs: Dict[str, TickConfig] = {}

        # Callbacks
        self.callbacks: List[Callable] = []

        # Initialize prices and configs
        self._initialize()

    def _initialize(self):
        """Initialize prices and configurations."""
        # Default base prices
        base_prices = {
            "BTC/USDT": 50000.0,
            "BTC-USD": 50000.0,
            "ETH/USDT": 3000.0,
            "ETH-USD": 3000.0,
        }

        for symbol in self.symbols:
            # Get base price
            base_price = base_prices.get(symbol, 50000.0)

            # Create config based on market condition
            config = self._create_config(symbol, base_price)
            self.configs[symbol] = config

            # Initialize prices for each venue
            for venue in self.venues:
                if venue not in self.current_prices:
                    self.current_prices[venue] = {}

                # Each venue starts at slightly different price (simulating drift)
                venue_offset_bps = random.uniform(
                    -config.venue_drift_bps, config.venue_drift_bps
                )
                venue_offset = base_price * (venue_offset_bps / 10000.0)
                self.current_prices[venue][symbol] = base_price + venue_offset

    def _create_config(self, symbol: str, base_price: float) -> TickConfig:
        """Create tick config based on market condition."""
        if self.condition == MarketCondition.NORMAL:
            return TickConfig(
                symbol=symbol,
                base_price=base_price,
                volatility_bps=5.0,
                spread_bps=10.0,
                venue_drift_bps=2.0,
            )

        elif self.condition == MarketCondition.TIGHT:
            return TickConfig(
                symbol=symbol,
                base_price=base_price,
                volatility_bps=2.0,
                spread_bps=2.0,
                venue_drift_bps=0.5,
            )

        elif self.condition == MarketCondition.WIDE:
            return TickConfig(
                symbol=symbol,
                base_price=base_price,
                volatility_bps=20.0,
                spread_bps=50.0,
                venue_drift_bps=10.0,
            )

        elif self.condition == MarketCondition.VOLATILE:
            return TickConfig(
                symbol=symbol,
                base_price=base_price,
                volatility_bps=50.0,
                spread_bps=30.0,
                venue_drift_bps=15.0,
            )

        elif self.condition == MarketCondition.ARBITRAGE:
            # Wide venue drift creates frequent arbitrage opportunities
            return TickConfig(
                symbol=symbol,
                base_price=base_price,
                volatility_bps=10.0,
                spread_bps=5.0,
                venue_drift_bps=20.0,  # Large drift
            )

        else:  # STALE
            return TickConfig(
                symbol=symbol,
                base_price=base_price,
                volatility_bps=5.0,
                spread_bps=10.0,
                venue_drift_bps=2.0,
            )

    def register_callback(self, callback: Callable):
        """Register callback to receive ticks."""
        self.callbacks.append(callback)

    def _generate_tick(self, venue: str, symbol: str) -> Dict:
        """
        Generate single tick for venue-symbol.

        Returns dict compatible with Tick model.
        """
        config = self.configs[symbol]

        # Get current mid price for this venue-symbol
        current_mid = self.current_prices[venue][symbol]

        # Random walk the mid price
        volatility = config.volatility_bps / 10000.0
        price_change = current_mid * volatility * random.uniform(-1.0, 1.0)
        new_mid = current_mid + price_change

        # Update stored price
        self.current_prices[venue][symbol] = new_mid

        # Calculate bid/ask from mid
        spread = new_mid * (config.spread_bps / 10000.0)
        half_spread = spread / 2.0

        bid = new_mid - half_spread
        ask = new_mid + half_spread

        # Generate depth quantities with some randomness
        bid_qty_L1 = config.depth_L1 * random.uniform(0.8, 1.2)
        bid_qty_L2 = config.depth_L2 * random.uniform(0.8, 1.2)
        bid_qty_L3 = config.depth_L3 * random.uniform(0.8, 1.2)

        ask_qty_L1 = config.depth_L1 * random.uniform(0.8, 1.2)
        ask_qty_L2 = config.depth_L2 * random.uniform(0.8, 1.2)
        ask_qty_L3 = config.depth_L3 * random.uniform(0.8, 1.2)

        # Stale condition: occasionally freeze prices
        if self.condition == MarketCondition.STALE:
            if random.random() < 0.1:  # 10% chance of stale tick
                # Don't update price, use old values
                self.current_prices[venue][symbol] = current_mid

        # Create tick dict
        tick = {
            "venue": venue,
            "symbol": symbol,
            "bid": round(bid, 2),
            "ask": round(ask, 2),
            "bid_qty_L1": round(bid_qty_L1, 4),
            "bid_qty_L2": round(bid_qty_L2, 4),
            "bid_qty_L3": round(bid_qty_L3, 4),
            "ask_qty_L1": round(ask_qty_L1, 4),
            "ask_qty_L2": round(ask_qty_L2, 4),
            "ask_qty_L3": round(ask_qty_L3, 4),
            "timestamp": time.time(),
        }

        return tick

    async def run(self, duration_sec: Optional[float] = None):
        """
        Run the feed generator.

        Args:
            duration_sec: How long to run (None = forever)
        """
        start_time = time.time()

        while True:
            # Check duration limit
            if duration_sec is not None:
                if time.time() - start_time >= duration_sec:
                    break

            # Generate ticks for all venue-symbol combinations
            for venue in self.venues:
                for symbol in self.symbols:
                    tick = self._generate_tick(venue, symbol)

                    # Call all registered callbacks
                    for callback in self.callbacks:
                        if asyncio.iscoroutinefunction(callback):
                            await callback(tick)
                        else:
                            callback(tick)

            # Wait until next tick
            await asyncio.sleep(self.tick_interval_ms / 1000.0)

    def run_sync(self, num_ticks: int) -> List[Dict]:
        """
        Generate ticks synchronously (for testing).

        Args:
            num_ticks: Number of ticks to generate

        Returns:
            List of tick dicts
        """
        ticks = []

        for _ in range(num_ticks):
            for venue in self.venues:
                for symbol in self.symbols:
                    tick = self._generate_tick(venue, symbol)
                    ticks.append(tick)

        return ticks


# Example usage functions
async def example_basic():
    """Basic example: generate ticks and print."""
    venues = ["binance", "coinbase", "kraken"]
    symbols = ["BTC/USDT"]

    generator = SyntheticFeedGenerator(
        venues=venues,
        symbols=symbols,
        tick_interval_ms=200,
        condition=MarketCondition.NORMAL,
    )

    def print_tick(tick):
        print(
            f"{tick['venue']:10} {tick['symbol']:10} "
            f"Bid: ${tick['bid']:8.2f} x {tick['bid_qty_L1']:.3f}  "
            f"Ask: ${tick['ask']:8.2f} x {tick['ask_qty_L1']:.3f}"
        )

    generator.register_callback(print_tick)

    await generator.run(duration_sec=5.0)


async def example_with_aggregator():
    """Example: feed ticks into market data aggregator."""
    from arbitrage.marketdata.aggregator import MarketDataAggregator

    venues = ["binance", "coinbase"]
    symbols = ["BTC/USDT"]

    # Create aggregator
    aggregator = MarketDataAggregator(venues=venues, symbols=symbols)

    # Create feed generator
    generator = SyntheticFeedGenerator(
        venues=venues, symbols=symbols, tick_interval_ms=200
    )

    # Register aggregator's on_tick method
    async def on_tick(tick_dict):
        # Convert to Tick model if needed, then pass to aggregator
        # For now, assume aggregator can handle dict
        print(f"Tick: {tick_dict['venue']} {tick_dict['symbol']} @ {tick_dict['bid']}")

    generator.register_callback(on_tick)

    await generator.run(duration_sec=10.0)


async def example_arbitrage_detection():
    """Example: generate ticks and detect arbitrage opportunities."""
    from arbitrage.engine.signals import find_opportunities
    from arbitrage.engine.fees import FeeManager
    from arbitrage.engine.models import Tick, FeeConfig

    venues = ["binance", "coinbase", "kraken"]
    symbols = ["BTC/USDT"]

    # Fee manager
    fees = {
        "binance": FeeConfig(maker_fee_bps=2.0, taker_fee_bps=4.0),
        "coinbase": FeeConfig(maker_fee_bps=40.0, taker_fee_bps=50.0),
        "kraken": FeeConfig(maker_fee_bps=16.0, taker_fee_bps=26.0),
    }
    fee_mgr = FeeManager(fees)

    # Create generator with arbitrage-friendly conditions
    generator = SyntheticFeedGenerator(
        venues=venues,
        symbols=symbols,
        tick_interval_ms=200,
        condition=MarketCondition.ARBITRAGE,
    )

    # Collect ticks in batches
    tick_batch: List[Tick] = []

    async def on_tick(tick_dict):
        # Convert dict to Tick model
        tick = Tick(**tick_dict)
        tick_batch.append(tick)

        # Every 10 ticks, check for opportunities
        if len(tick_batch) >= 10:
            opps = find_opportunities(
                ticks=tick_batch,
                fee_manager=fee_mgr,
                min_net_spread_bps=5.0,
                target_notional_usd=10000.0,
                slippage_bps=5.0,
            )

            if opps:
                print(f"\n🎯 Found {len(opps)} opportunities:")
                for opp in opps[:3]:  # Show top 3
                    print(
                        f"  {opp.symbol}: Buy {opp.buy_venue} @ ${opp.buy_price:.2f}, "
                        f"Sell {opp.sell_venue} @ ${opp.sell_price:.2f} "
                        f"(Net: {opp.net_spread_bps:.2f} bps)"
                    )

            tick_batch.clear()

    generator.register_callback(on_tick)

    print("Generating synthetic ticks and detecting arbitrage...\n")
    await generator.run(duration_sec=30.0)


async def example_market_conditions():
    """Demonstrate different market conditions."""
    venues = ["binance", "coinbase"]
    symbols = ["BTC/USDT"]

    conditions = [
        MarketCondition.NORMAL,
        MarketCondition.TIGHT,
        MarketCondition.WIDE,
        MarketCondition.VOLATILE,
        MarketCondition.ARBITRAGE,
    ]

    for condition in conditions:
        print(f"\n{'='*60}")
        print(f"Market Condition: {condition.value.upper()}")
        print(f"{'='*60}\n")

        generator = SyntheticFeedGenerator(
            venues=venues,
            symbols=symbols,
            tick_interval_ms=200,
            condition=condition,
        )

        def print_tick(tick):
            spread_bps = ((tick["ask"] - tick["bid"]) / tick["bid"]) * 10000
            print(
                f"{tick['venue']:10} Bid: ${tick['bid']:8.2f}  "
                f"Ask: ${tick['ask']:8.2f}  Spread: {spread_bps:5.2f} bps"
            )

        generator.register_callback(print_tick)

        await generator.run(duration_sec=3.0)


# CLI interface
if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1:
        mode = sys.argv[1]

        if mode == "basic":
            asyncio.run(example_basic())
        elif mode == "arbitrage":
            asyncio.run(example_arbitrage_detection())
        elif mode == "conditions":
            asyncio.run(example_market_conditions())
        else:
            print(f"Unknown mode: {mode}")
            print("Usage: python sim_feed.py [basic|arbitrage|conditions]")
    else:
        print("Synthetic Feed Generator")
        print("\nUsage:")
        print("  python sim_feed.py basic        - Basic tick generation")
        print("  python sim_feed.py arbitrage    - Arbitrage detection demo")
        print("  python sim_feed.py conditions   - Market condition demo")
        print("\nRun with --help for more options")
