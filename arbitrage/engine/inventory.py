"""
Inventory management with async balance caching and trade validation.

Tracks balances across venues, reserves capacity for in-flight orders,
and validates trade feasibility before execution.
"""
import os
import asyncio
import logging
import time
from typing import Dict, Tuple, Optional
from dataclasses import dataclass, field

from arbitrage.exchanges.base import ExchangeAdapter
from arbitrage.engine.events import InventoryEvent


logger = logging.getLogger(__name__)


@dataclass
class AssetBalance:
    """Balance information for a single asset on a venue."""
    total: float = 0.0
    available: float = 0.0
    on_hold: float = 0.0

    def can_reserve(self, amount: float) -> bool:
        """Check if amount can be reserved."""
        return self.available >= amount

    def reserve(self, amount: float) -> bool:
        """Reserve amount from available balance."""
        if self.available >= amount:
            self.available -= amount
            self.on_hold += amount
            return True
        return False

    def release(self, amount: float):
        """Release reserved amount back to available."""
        self.on_hold = max(0, self.on_hold - amount)
        self.available += amount
        # Ensure available doesn't exceed total
        self.available = min(self.available, self.total - self.on_hold)


class InventoryManager:
    """
    Manages inventory across multiple venues with async balance caching.

    Features:
    - Periodic balance refresh from exchanges
    - On-hold tracking for in-flight orders
    - Trade feasibility validation
    - Thread-safe operations
    """

    def __init__(
        self,
        adapters: Dict[str, ExchangeAdapter],
        refresh_interval_sec: float = 10.0,
        safety_buffer_pct: float = 5.0
    ):
        """
        Initialize inventory manager.

        Args:
            adapters: Dictionary of venue -> ExchangeAdapter
            refresh_interval_sec: Balance refresh interval in seconds
            safety_buffer_pct: Safety buffer percentage for fees/slippage
        """
        self.adapters = adapters
        self.refresh_interval_sec = refresh_interval_sec
        self.safety_buffer_pct = safety_buffer_pct / 100  # Convert to decimal

        # Balance cache: {venue: {asset: AssetBalance}}
        self.balances: Dict[str, Dict[str, AssetBalance]] = {}
        self._lock = asyncio.Lock()

        # Background refresh task
        self._refresh_task: Optional[asyncio.Task] = None
        self._running = False

        logger.info(
            f"Inventory manager initialized: {len(adapters)} venues, "
            f"refresh={refresh_interval_sec}s, buffer={safety_buffer_pct}%"
        )

    async def start(self):
        """Start the inventory manager and begin periodic refresh."""
        if self._running:
            return

        self._running = True

        # Initial balance fetch
        await self.refresh_all_balances()

        # Start background refresh task
        self._refresh_task = asyncio.create_task(self._refresh_loop())
        logger.info("Inventory manager started")

    async def stop(self):
        """Stop the inventory manager."""
        logger.info("Stopping inventory manager...")
        self._running = False

        if self._refresh_task:
            self._refresh_task.cancel()
            try:
                await self._refresh_task
            except asyncio.CancelledError:
                pass

        logger.info("Inventory manager stopped")

    async def _refresh_loop(self):
        """Background task for periodic balance refresh."""
        try:
            while self._running:
                await asyncio.sleep(self.refresh_interval_sec)
                await self.refresh_all_balances()
        except asyncio.CancelledError:
            logger.debug("Refresh loop cancelled")
        except Exception as e:
            logger.error(f"Refresh loop error: {e}", exc_info=True)

    async def refresh_all_balances(self):
        """Refresh balances from all venues."""
        tasks = [
            self._refresh_venue_balances(venue, adapter)
            for venue, adapter in self.adapters.items()
        ]
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _refresh_venue_balances(self, venue: str, adapter: ExchangeAdapter):
        """
        Refresh balances for a specific venue.

        Args:
            venue: Venue name
            adapter: Exchange adapter instance
        """
        try:
            # Fetch balances from exchange
            fresh_balances = await adapter.fetch_balances()

            async with self._lock:
                if venue not in self.balances:
                    self.balances[venue] = {}

                # Update balances while preserving on_hold amounts
                for asset, total_balance in fresh_balances.items():
                    if asset in self.balances[venue]:
                        # Preserve on_hold amount
                        old_on_hold = self.balances[venue][asset].on_hold
                        self.balances[venue][asset] = AssetBalance(
                            total=total_balance,
                            available=max(0, total_balance - old_on_hold),
                            on_hold=old_on_hold
                        )
                    else:
                        # New asset
                        self.balances[venue][asset] = AssetBalance(
                            total=total_balance,
                            available=total_balance,
                            on_hold=0.0
                        )

                logger.debug(f"[{venue}] Balances refreshed: {len(fresh_balances)} assets")

        except Exception as e:
            logger.error(f"[{venue}] Failed to refresh balances: {e}", exc_info=True)

    async def can_execute(
        self,
        venue: str,
        symbol: str,
        side: str,
        qty: float,
        price: float
    ) -> Tuple[bool, str]:
        """
        Check if sufficient balance exists to execute a trade.

        Args:
            venue: Venue name
            symbol: Trading pair (e.g., "BTC/USDT")
            side: Order side ("buy" or "sell")
            qty: Order quantity in base currency
            price: Order price

        Returns:
            (can_execute: bool, reason: str)
        """
        async with self._lock:
            # Parse symbol to get base and quote assets
            base_asset, quote_asset = self._parse_symbol(symbol)

            # Determine required asset and amount
            if side == "buy":
                # Buying: need quote currency (e.g., USDT for BTC/USDT)
                required_asset = quote_asset
                required_amount = qty * price * (1 + self.safety_buffer_pct)
            else:  # sell
                # Selling: need base currency (e.g., BTC for BTC/USDT)
                required_asset = base_asset
                required_amount = qty * (1 + self.safety_buffer_pct)

            # Check if venue and asset exist in cache
            if venue not in self.balances:
                return False, f"No balance data for venue {venue}"

            if required_asset not in self.balances[venue]:
                self._emit_insufficient_balance_event(venue, required_asset, required_amount, 0.0)
                return False, f"No {required_asset} balance on {venue}"

            balance = self.balances[venue][required_asset]

            # Check if sufficient balance available
            if balance.available < required_amount:
                self._emit_insufficient_balance_event(
                    venue, required_asset, required_amount, balance.available
                )
                return False, (
                    f"Insufficient {required_asset} on {venue}: "
                    f"need {required_amount:.8f}, have {balance.available:.8f}"
                )

            return True, "OK"

    async def reserve_balance(
        self,
        venue: str,
        symbol: str,
        side: str,
        qty: float,
        price: float
    ) -> bool:
        """
        Reserve balance for an order.

        Args:
            venue: Venue name
            symbol: Trading pair
            side: Order side
            qty: Order quantity
            price: Order price

        Returns:
            True if reservation successful, False otherwise
        """
        async with self._lock:
            base_asset, quote_asset = self._parse_symbol(symbol)

            if side == "buy":
                required_asset = quote_asset
                required_amount = qty * price * (1 + self.safety_buffer_pct)
            else:
                required_asset = base_asset
                required_amount = qty * (1 + self.safety_buffer_pct)

            if venue not in self.balances or required_asset not in self.balances[venue]:
                return False

            success = self.balances[venue][required_asset].reserve(required_amount)

            if success:
                logger.debug(
                    f"[{venue}] Reserved {required_amount:.8f} {required_asset} "
                    f"for {side} {qty:.8f} {symbol}"
                )
                self._emit_balance_reserved_event(
                    venue, required_asset,
                    self.balances[venue][required_asset].available,
                    self.balances[venue][required_asset].on_hold
                )
            else:
                logger.warning(
                    f"[{venue}] Failed to reserve {required_amount:.8f} {required_asset}"
                )

            return success

    async def release_balance(
        self,
        venue: str,
        symbol: str,
        side: str,
        qty: float,
        price: float
    ):
        """
        Release reserved balance after order completion.

        Args:
            venue: Venue name
            symbol: Trading pair
            side: Order side
            qty: Order quantity
            price: Order price
        """
        async with self._lock:
            base_asset, quote_asset = self._parse_symbol(symbol)

            if side == "buy":
                required_asset = quote_asset
                required_amount = qty * price * (1 + self.safety_buffer_pct)
            else:
                required_asset = base_asset
                required_amount = qty * (1 + self.safety_buffer_pct)

            if venue in self.balances and required_asset in self.balances[venue]:
                self.balances[venue][required_asset].release(required_amount)
                logger.debug(
                    f"[{venue}] Released {required_amount:.8f} {required_asset} "
                    f"for {side} {qty:.8f} {symbol}"
                )

    def _parse_symbol(self, symbol: str) -> Tuple[str, str]:
        """
        Parse symbol into base and quote assets.

        Args:
            symbol: Trading pair (e.g., "BTC/USDT")

        Returns:
            (base_asset, quote_asset)
        """
        parts = symbol.split("/")
        if len(parts) != 2:
            raise ValueError(f"Invalid symbol format: {symbol}")
        return parts[0], parts[1]

    async def get_balance(self, venue: str, asset: str) -> Optional[AssetBalance]:
        """
        Get balance for a specific asset on a venue.

        Args:
            venue: Venue name
            asset: Asset symbol

        Returns:
            AssetBalance or None if not found
        """
        async with self._lock:
            if venue in self.balances and asset in self.balances[venue]:
                balance = self.balances[venue][asset]
                # Return a copy to prevent external modifications
                return AssetBalance(
                    total=balance.total,
                    available=balance.available,
                    on_hold=balance.on_hold
                )
            return None

    def _emit_insufficient_balance_event(
        self, venue: str, asset: str, required: float, available: float
    ):
        """Emit insufficient balance event."""
        event = InventoryEvent(
            event_type="insufficient_balance",
            venue=venue,
            asset=asset,
            available=available,
            on_hold=0.0,  # Will be populated from actual balance if needed
            timestamp=int(time.time() * 1000)
        )
        logger.warning(
            f"[{venue}] Insufficient {asset}: required {required:.8f}, available {available:.8f}"
        )

    def _emit_balance_reserved_event(
        self, venue: str, asset: str, available: float, on_hold: float
    ):
        """Emit balance reserved event."""
        event = InventoryEvent(
            event_type="balance_reserved",
            venue=venue,
            asset=asset,
            available=available,
            on_hold=on_hold,
            timestamp=int(time.time() * 1000)
        )

    async def __aenter__(self):
        """Async context manager entry."""
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit."""
        await self.stop()
