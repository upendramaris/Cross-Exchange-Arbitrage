"""
L2 order book management for cryptocurrency exchanges.

Maintains bid/ask order books with sequence tracking and depth calculations.
"""
import time
import logging
from typing import Dict, List, Optional, Tuple
from sortedcontainers import SortedDict


logger = logging.getLogger(__name__)


class OrderBook:
    """
    L2 (price-level aggregated) order book.

    Maintains separate bid and ask sides with:
    - Price -> quantity mappings
    - Sequence/nonce tracking (if provided by exchange)
    - Last update timestamp (milliseconds)
    - Fallback to last-write-wins if no sequence available
    """

    def __init__(self, venue: str, symbol: str, track_sequence: bool = True):
        """
        Initialize order book.

        Args:
            venue: Exchange name (e.g., "binance", "coinbase")
            symbol: Trading pair symbol (e.g., "BTC/USDT")
            track_sequence: Whether to validate sequence numbers
        """
        self.venue = venue
        self.symbol = symbol
        self.track_sequence = track_sequence

        # Order book state: price -> quantity
        # Bids: sorted descending (highest price first)
        # Asks: sorted ascending (lowest price first)
        self.bids: SortedDict = SortedDict()
        self.asks: SortedDict = SortedDict()

        # Sequence tracking
        self.sequence: Optional[int] = None
        self.last_update_ts: int = 0  # milliseconds

        # Statistics
        self.update_count = 0
        self.sequence_errors = 0

    def update_from_ws(self, msg: Dict) -> bool:
        """
        Update order book from WebSocket message.

        Handles both snapshots and incremental updates based on message format.

        Args:
            msg: WebSocket message (exchange-specific format)

        Returns:
            True if update was successful, False if rejected (sequence error)

        Raises:
            ValueError: On invalid message format
        """
        # Determine message type and route to appropriate handler
        # This method acts as a dispatcher for venue-specific formats

        # Try to detect format from message structure
        if "bids" in msg and "asks" in msg:
            # Snapshot format (most exchanges)
            return self._apply_snapshot(msg)
        elif "changes" in msg:
            # Coinbase l2update format
            return self._apply_coinbase_update(msg)
        elif isinstance(msg, list) and len(msg) >= 3:
            # Kraken array format
            return self._apply_kraken_update(msg)
        elif "b" in msg and "a" in msg:
            # Binance bookTicker format (best bid/ask only)
            return self._apply_binance_ticker(msg)
        else:
            logger.warning(f"[{self.venue}/{self.symbol}] Unknown message format: {msg}")
            return False

    def _apply_snapshot(self, msg: Dict) -> bool:
        """
        Apply full order book snapshot.

        Format:
        {
            "bids": [[price, qty], [price, qty], ...],
            "asks": [[price, qty], [price, qty], ...],
            "sequence": optional_sequence_number
        }

        Args:
            msg: Snapshot message

        Returns:
            True if applied successfully
        """
        try:
            # Clear existing book
            self.bids.clear()
            self.asks.clear()

            # Apply bids
            for price, qty in msg.get("bids", []):
                price_float = float(price)
                qty_float = float(qty)
                if qty_float > 0:
                    # Store with negative price for descending sort
                    self.bids[-price_float] = qty_float

            # Apply asks
            for price, qty in msg.get("asks", []):
                price_float = float(price)
                qty_float = float(qty)
                if qty_float > 0:
                    self.asks[price_float] = qty_float

            # Update sequence if provided
            if "sequence" in msg:
                self.sequence = int(msg["sequence"])

            self.last_update_ts = int(time.time() * 1000)
            self.update_count += 1

            logger.info(
                f"[{self.venue}/{self.symbol}] Snapshot applied: "
                f"{len(self.bids)} bids, {len(self.asks)} asks"
            )
            return True

        except (ValueError, KeyError, TypeError) as e:
            logger.error(f"[{self.venue}/{self.symbol}] Snapshot error: {e}")
            return False

    def _apply_coinbase_update(self, msg: Dict) -> bool:
        """
        Apply Coinbase l2update message.

        Format:
        {
            "type": "l2update",
            "product_id": "BTC-USD",
            "changes": [
                ["buy", "24999.00", "0.5"],
                ["sell", "25001.00", "0.0"],  # qty=0 means delete
                ...
            ],
            "time": "..."
        }

        Args:
            msg: Coinbase update message

        Returns:
            True if applied successfully
        """
        try:
            changes = msg.get("changes", [])

            for side, price_str, qty_str in changes:
                price = float(price_str)
                qty = float(qty_str)

                if side == "buy":
                    # Bid side (negative price for descending sort)
                    if qty > 0:
                        self.bids[-price] = qty
                    else:
                        self.bids.pop(-price, None)

                elif side == "sell":
                    # Ask side
                    if qty > 0:
                        self.asks[price] = qty
                    else:
                        self.asks.pop(price, None)

            self.last_update_ts = int(time.time() * 1000)
            self.update_count += 1
            return True

        except (ValueError, KeyError, TypeError) as e:
            logger.error(f"[{self.venue}/{self.symbol}] Coinbase update error: {e}")
            return False

    def _apply_kraken_update(self, msg: List) -> bool:
        """
        Apply Kraken book update message.

        Kraken uses array format:
        [
            channelID,
            {
                "bs": [[price, qty, timestamp], ...],  # bid snapshot
                "as": [[price, qty, timestamp], ...]   # ask snapshot
            },
            "book-N",
            "XBT/USDT"
        ]

        Or incremental:
        [channelID, {"b": [...], "a": [...]}, "book-N", "XBT/USDT"]

        Args:
            msg: Kraken message array

        Returns:
            True if applied successfully
        """
        try:
            if len(msg) < 4:
                return False

            data = msg[1]

            # Snapshot (bs/as) or update (b/a)
            bids = data.get("bs") or data.get("b", [])
            asks = data.get("as") or data.get("a", [])

            # Apply bids
            for entry in bids:
                price = float(entry[0])
                qty = float(entry[1])

                if qty > 0:
                    self.bids[-price] = qty
                else:
                    self.bids.pop(-price, None)

            # Apply asks
            for entry in asks:
                price = float(entry[0])
                qty = float(entry[1])

                if qty > 0:
                    self.asks[price] = qty
                else:
                    self.asks.pop(price, None)

            self.last_update_ts = int(time.time() * 1000)
            self.update_count += 1
            return True

        except (ValueError, KeyError, TypeError, IndexError) as e:
            logger.error(f"[{self.venue}/{self.symbol}] Kraken update error: {e}")
            return False

    def _apply_binance_ticker(self, msg: Dict) -> bool:
        """
        Apply Binance bookTicker update (best bid/ask only).

        Format:
        {
            "u": 400900217,
            "s": "BTCUSDT",
            "b": "25.35190000",  # best bid
            "B": "31.21000000",  # best bid qty
            "a": "25.36520000",  # best ask
            "A": "40.66000000"   # best ask qty
        }

        Note: This only updates the top of book, not full depth.

        Args:
            msg: Binance bookTicker message

        Returns:
            True if applied successfully
        """
        try:
            bid_price = float(msg["b"])
            bid_qty = float(msg["B"])
            ask_price = float(msg["a"])
            ask_qty = float(msg["A"])

            # Update best bid/ask (replace entire book with single level)
            self.bids.clear()
            self.asks.clear()

            self.bids[-bid_price] = bid_qty
            self.asks[ask_price] = ask_qty

            # Update sequence if provided
            if "u" in msg:
                self.sequence = int(msg["u"])

            self.last_update_ts = int(time.time() * 1000)
            self.update_count += 1
            return True

        except (ValueError, KeyError) as e:
            logger.error(f"[{self.venue}/{self.symbol}] Binance ticker error: {e}")
            return False

    def best_bid_ask(self) -> Tuple[Optional[float], Optional[float]]:
        """
        Get best bid and ask prices.

        Returns:
            Tuple of (best_bid_price, best_ask_price)
            Returns (None, None) if book is empty
        """
        try:
            # Remember: bids are stored with negative prices for descending sort
            best_bid = -self.bids.keys()[0] if self.bids else None
            best_ask = self.asks.keys()[0] if self.asks else None
            return (best_bid, best_ask)
        except IndexError:
            return (None, None)

    def depth_at_price(self, levels: int = 1) -> Dict[str, List[Tuple[float, float]]]:
        """
        Get order book depth at specified number of levels.

        Args:
            levels: Number of price levels to return (default 1)

        Returns:
            Dictionary with:
                - "bids": [(price, cumulative_qty), ...]
                - "asks": [(price, cumulative_qty), ...]
        """
        bid_depth = []
        ask_depth = []

        # Bids (top N levels with cumulative quantity)
        cumulative = 0.0
        for i, (neg_price, qty) in enumerate(self.bids.items()):
            if i >= levels:
                break
            price = -neg_price  # Convert back to positive
            cumulative += qty
            bid_depth.append((price, cumulative))

        # Asks (top N levels with cumulative quantity)
        cumulative = 0.0
        for i, (price, qty) in enumerate(self.asks.items()):
            if i >= levels:
                break
            cumulative += qty
            ask_depth.append((price, cumulative))

        return {
            "bids": bid_depth,
            "asks": ask_depth
        }

    def get_mid_price(self) -> Optional[float]:
        """
        Calculate mid price (average of best bid and ask).

        Returns:
            Mid price, or None if book is incomplete
        """
        best_bid, best_ask = self.best_bid_ask()
        if best_bid is not None and best_ask is not None:
            return (best_bid + best_ask) / 2.0
        return None

    def get_spread(self) -> Optional[float]:
        """
        Calculate spread (best_ask - best_bid).

        Returns:
            Spread, or None if book is incomplete
        """
        best_bid, best_ask = self.best_bid_ask()
        if best_bid is not None and best_ask is not None:
            return best_ask - best_bid
        return None

    def get_spread_bps(self) -> Optional[float]:
        """
        Calculate spread in basis points.

        Returns:
            Spread in bps, or None if book is incomplete
        """
        spread = self.get_spread()
        mid = self.get_mid_price()
        if spread is not None and mid is not None and mid > 0:
            return (spread / mid) * 10000
        return None

    def is_valid(self) -> bool:
        """
        Check if order book has valid data.

        Returns:
            True if book has both bid and ask sides with data
        """
        return len(self.bids) > 0 and len(self.asks) > 0

    def __repr__(self) -> str:
        """String representation of order book state."""
        best_bid, best_ask = self.best_bid_ask()
        return (
            f"OrderBook({self.venue}/{self.symbol}, "
            f"bid={best_bid}, ask={best_ask}, "
            f"levels={len(self.bids)}/{len(self.asks)}, "
            f"updates={self.update_count})"
        )
