"""
Fake exchange adapters for testing.

Provides controllable mock adapters that simulate:
- Normal fills
- Partial fills (then full on retry)
- Timeouts
- Rate limiting (429 errors with backoff)
- Balance tracking
- Order history
"""

import asyncio
import uuid
from enum import Enum
from typing import Dict, Any, Optional, List
from datetime import datetime


class AdapterBehavior(Enum):
    """Behavior modes for fake adapter."""

    NORMAL = "normal"  # Always succeeds immediately
    PARTIAL_THEN_FULL = "partial_then_full"  # First call partial, second call fills rest
    TIMEOUT = "timeout"  # Always times out
    RATE_LIMIT = "rate_limit"  # Returns 429, requires backoff


class FakeAdapter:
    """
    Fake exchange adapter for testing.

    Can be configured to simulate various exchange behaviors including
    normal fills, partial fills, timeouts, and rate limiting.
    """

    def __init__(
        self,
        venue: str,
        behavior: AdapterBehavior = AdapterBehavior.NORMAL,
        paper_mode: bool = True,
    ):
        self.venue = venue
        self.behavior = behavior
        self.paper_mode = paper_mode

        # State tracking
        self.balances: Dict[str, float] = {}
        self.order_history: List[Dict[str, Any]] = []
        self.pending_orders: Dict[str, Dict[str, Any]] = {}

        # Behavior configuration
        self.partial_fill_ratio = 0.5  # Default 50% fill for partial mode
        self.rate_limit_retries_needed = 2  # Succeed after N retries
        self.retry_count = 0
        self.timeout_duration_sec = 999.0  # Very long timeout

        # Per-side behavior overrides
        self.side_behaviors: Dict[str, AdapterBehavior] = {}

        # Set default balances
        self._set_default_balances()

    def _set_default_balances(self):
        """Set realistic default balances."""
        if "binance" in self.venue.lower():
            self.balances = {
                "BTC": 1.0,
                "ETH": 10.0,
                "USDT": 100000.0,
                "USD": 100000.0,
            }
        elif "coinbase" in self.venue.lower():
            self.balances = {
                "BTC": 1.0,
                "ETH": 10.0,
                "USD": 100000.0,
                "USDT": 100000.0,
            }
        elif "kraken" in self.venue.lower():
            self.balances = {
                "XBT": 1.0,  # Kraken uses XBT
                "ETH": 10.0,
                "USD": 100000.0,
                "USDT": 100000.0,
            }
        else:
            self.balances = {"BTC": 1.0, "ETH": 10.0, "USDT": 100000.0}

    # Configuration methods
    def set_behavior(self, behavior: AdapterBehavior):
        """Change adapter behavior."""
        self.behavior = behavior
        self.retry_count = 0

    def set_behavior_for_side(self, side: str, behavior: AdapterBehavior):
        """Set behavior for specific side (buy/sell)."""
        self.side_behaviors[side] = behavior

    def set_partial_fill_ratio(self, ratio: float):
        """Set what fraction fills on first attempt in PARTIAL_THEN_FULL mode."""
        assert 0.0 < ratio < 1.0
        self.partial_fill_ratio = ratio

    def set_rate_limit_retries(self, num_retries: int):
        """Set how many retries needed before rate limit clears."""
        self.rate_limit_retries_needed = num_retries

    def set_balance(self, asset: str, amount: float):
        """Set balance for an asset."""
        self.balances[asset] = amount

    def get_balance(self, asset: str) -> float:
        """Get balance for an asset."""
        return self.balances.get(asset, 0.0)

    # Exchange adapter interface
    async def place_order(
        self,
        side: str,
        std_symbol: str,
        qty: float,
        order_type: str = "market",
        price: Optional[float] = None,
        client_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Place order with configurable behavior.

        Returns order result similar to real exchange adapters.
        """
        # Generate client ID if not provided
        if client_id is None:
            client_id = f"{self.venue}_{uuid.uuid4().hex[:8]}"

        # Check for side-specific behavior override
        effective_behavior = self.side_behaviors.get(side, self.behavior)

        # Record order attempt
        order_record = {
            "venue": self.venue,
            "side": side,
            "symbol": std_symbol,
            "qty": qty,
            "order_type": order_type,
            "price": price,
            "client_id": client_id,
            "timestamp": datetime.utcnow().isoformat(),
        }
        self.order_history.append(order_record)

        # Simulate behavior
        if effective_behavior == AdapterBehavior.TIMEOUT:
            await asyncio.sleep(0.1)  # Small delay to simulate timeout start
            raise TimeoutError(f"Order timeout on {self.venue}")

        elif effective_behavior == AdapterBehavior.RATE_LIMIT:
            self.retry_count += 1
            if self.retry_count <= self.rate_limit_retries_needed:
                await asyncio.sleep(0.05)
                raise Exception(f"Rate limit exceeded (429) on {self.venue}")
            # After enough retries, fall through to normal execution
            effective_behavior = AdapterBehavior.NORMAL

        elif effective_behavior == AdapterBehavior.PARTIAL_THEN_FULL:
            # Check if this is a retry of same client_id
            if client_id in self.pending_orders:
                # Second attempt - fill remaining
                pending = self.pending_orders[client_id]
                remaining_qty = pending["remaining_qty"]
                filled_qty = pending["filled_qty"] + remaining_qty

                # Update balances
                self._update_balances(side, std_symbol, remaining_qty, price)

                # Remove from pending
                del self.pending_orders[client_id]

                return {
                    "order_id": pending["order_id"],
                    "client_order_id": client_id,
                    "status": "filled",
                    "filled_qty": filled_qty,
                    "avg_fill_price": price or 0.0,
                    "timestamp": datetime.utcnow().isoformat(),
                }
            else:
                # First attempt - partial fill
                filled_qty = qty * self.partial_fill_ratio
                remaining_qty = qty - filled_qty

                order_id = f"{self.venue}_order_{uuid.uuid4().hex[:8]}"

                # Store pending order
                self.pending_orders[client_id] = {
                    "order_id": order_id,
                    "filled_qty": filled_qty,
                    "remaining_qty": remaining_qty,
                    "side": side,
                    "symbol": std_symbol,
                    "price": price,
                }

                # Update balances for partial fill
                self._update_balances(side, std_symbol, filled_qty, price)

                return {
                    "order_id": order_id,
                    "client_order_id": client_id,
                    "status": "partial",
                    "filled_qty": filled_qty,
                    "remaining_qty": remaining_qty,
                    "avg_fill_price": price or 0.0,
                    "timestamp": datetime.utcnow().isoformat(),
                }

        # NORMAL behavior - immediate full fill
        order_id = f"{self.venue}_order_{uuid.uuid4().hex[:8]}"

        # Update balances
        self._update_balances(side, std_symbol, qty, price)

        await asyncio.sleep(0.01)  # Small delay to simulate network latency

        return {
            "order_id": order_id,
            "client_order_id": client_id,
            "status": "filled",
            "filled_qty": qty,
            "avg_fill_price": price or 0.0,
            "timestamp": datetime.utcnow().isoformat(),
        }

    def _update_balances(
        self, side: str, std_symbol: str, qty: float, price: Optional[float]
    ):
        """Update balances after a trade."""
        # Parse symbol (e.g., "BTC/USDT" -> base="BTC", quote="USDT")
        if "/" in std_symbol:
            base, quote = std_symbol.split("/")
        elif "-" in std_symbol:
            base, quote = std_symbol.split("-")
        else:
            # Assume format like BTCUSDT
            if "USDT" in std_symbol:
                base = std_symbol.replace("USDT", "")
                quote = "USDT"
            elif "USD" in std_symbol:
                base = std_symbol.replace("USD", "")
                quote = "USD"
            else:
                return  # Can't parse

        # Kraken symbol mapping
        if base == "BTC" and self.venue.lower() == "kraken":
            base = "XBT"

        # Use price or estimate
        fill_price = price or 50000.0

        if side == "buy":
            # Buying base asset, spending quote asset
            self.balances[base] = self.balances.get(base, 0.0) + qty
            self.balances[quote] = self.balances.get(quote, 0.0) - (qty * fill_price)
        elif side == "sell":
            # Selling base asset, receiving quote asset
            self.balances[base] = self.balances.get(base, 0.0) - qty
            self.balances[quote] = self.balances.get(quote, 0.0) + (qty * fill_price)

    async def fetch_balances(self) -> Dict[str, float]:
        """Fetch account balances."""
        await asyncio.sleep(0.01)  # Simulate network delay
        return self.balances.copy()

    async def fetch_order_status(self, order_id: str) -> Dict[str, Any]:
        """Fetch order status by ID."""
        # Search order history
        for order in reversed(self.order_history):
            if order.get("order_id") == order_id or order.get("client_id") == order_id:
                return {
                    "order_id": order_id,
                    "status": "filled",
                    "filled_qty": order["qty"],
                }

        raise ValueError(f"Order {order_id} not found")

    async def cancel_order(self, order_id: str) -> Dict[str, Any]:
        """Cancel an order."""
        if order_id in self.pending_orders:
            del self.pending_orders[order_id]

        return {"order_id": order_id, "status": "cancelled"}

    def subscribe_orderbook(
        self, std_symbol: str, callback: Any, exchange_symbol: Optional[str] = None
    ) -> None:
        """Subscribe to order book updates (no-op for fake adapter)."""
        pass

    async def close(self):
        """Close adapter (no-op for fake adapter)."""
        pass

    # Test utilities
    def reset(self):
        """Reset adapter state."""
        self.order_history.clear()
        self.pending_orders.clear()
        self.retry_count = 0
        self._set_default_balances()

    def get_order_count(self, side: Optional[str] = None) -> int:
        """Get count of orders placed."""
        if side is None:
            return len(self.order_history)
        return len([o for o in self.order_history if o["side"] == side])

    def get_last_order(self) -> Optional[Dict[str, Any]]:
        """Get most recent order."""
        if not self.order_history:
            return None
        return self.order_history[-1]


# Factory functions for common test scenarios
def create_normal_adapter(venue: str) -> FakeAdapter:
    """Create adapter with normal fill behavior."""
    return FakeAdapter(venue=venue, behavior=AdapterBehavior.NORMAL)


def create_partial_fill_adapter(
    venue: str, fill_ratio: float = 0.5
) -> FakeAdapter:
    """Create adapter that partially fills then completes."""
    adapter = FakeAdapter(venue=venue, behavior=AdapterBehavior.PARTIAL_THEN_FULL)
    adapter.set_partial_fill_ratio(fill_ratio)
    return adapter


def create_timeout_adapter(venue: str) -> FakeAdapter:
    """Create adapter that always times out."""
    return FakeAdapter(venue=venue, behavior=AdapterBehavior.TIMEOUT)


def create_rate_limited_adapter(venue: str, retries_needed: int = 2) -> FakeAdapter:
    """Create adapter that hits rate limits."""
    adapter = FakeAdapter(venue=venue, behavior=AdapterBehavior.RATE_LIMIT)
    adapter.set_rate_limit_retries(retries_needed)
    return adapter


# Adapter set factory
def create_adapter_set(
    binance_behavior: AdapterBehavior = AdapterBehavior.NORMAL,
    coinbase_behavior: AdapterBehavior = AdapterBehavior.NORMAL,
    kraken_behavior: AdapterBehavior = AdapterBehavior.NORMAL,
) -> Dict[str, FakeAdapter]:
    """Create a complete set of fake adapters for testing."""
    return {
        "binance": FakeAdapter(venue="binance", behavior=binance_behavior),
        "coinbase": FakeAdapter(venue="coinbase", behavior=coinbase_behavior),
        "kraken": FakeAdapter(venue="kraken", behavior=kraken_behavior),
    }
