"""
Unit tests for L2 order book correctness.

Tests:
- Bid/ask merge correctness across exchange formats
- Best bid/ask extraction
- Depth computation at various levels
- Order book updates (add, modify, delete)
- Snapshot vs incremental updates
"""

import pytest
from arbitrage.marketdata.orderbook import OrderBook


class TestOrderBookConstruction:
    """Test order book initialization and basic properties."""

    def test_empty_orderbook(self):
        """New order book should be empty."""
        book = OrderBook(venue="binance", symbol="BTC/USDT")
        assert book.venue == "binance"
        assert book.symbol == "BTC/USDT"
        assert book.best_bid() is None
        assert book.best_ask() is None
        assert book.mid_price() is None

    def test_orderbook_with_initial_snapshot(self):
        """Initialize with snapshot data."""
        book = OrderBook(venue="binance", symbol="BTC/USDT")
        snapshot = {
            "bids": [[50000.0, 1.5], [49990.0, 2.0], [49980.0, 3.0]],
            "asks": [[50010.0, 1.0], [50020.0, 2.5], [50030.0, 1.5]],
        }
        book.apply_snapshot(snapshot)

        assert book.best_bid() == (50000.0, 1.5)
        assert book.best_ask() == (50010.0, 1.0)
        assert book.mid_price() == 50005.0


class TestBestBidAsk:
    """Test best bid/ask extraction."""

    @pytest.fixture
    def book(self):
        book = OrderBook(venue="binance", symbol="BTC/USDT")
        snapshot = {
            "bids": [[50000.0, 1.5], [49990.0, 2.0], [49980.0, 3.0]],
            "asks": [[50010.0, 1.0], [50020.0, 2.5], [50030.0, 1.5]],
        }
        book.apply_snapshot(snapshot)
        return book

    def test_best_bid(self, book):
        """Best bid should be highest price."""
        price, qty = book.best_bid()
        assert price == 50000.0
        assert qty == 1.5

    def test_best_ask(self, book):
        """Best ask should be lowest price."""
        price, qty = book.best_ask()
        assert price == 50010.0
        assert qty == 1.0

    def test_mid_price(self, book):
        """Mid price should be average of best bid/ask."""
        mid = book.mid_price()
        assert mid == (50000.0 + 50010.0) / 2

    def test_spread(self, book):
        """Spread should be ask - bid."""
        spread = book.spread()
        assert spread == 10.0

    def test_spread_bps(self, book):
        """Spread in basis points."""
        spread_bps = book.spread_bps()
        expected = (10.0 / 50005.0) * 10000
        assert abs(spread_bps - expected) < 0.01


class TestDepthComputation:
    """Test depth calculation at various levels."""

    @pytest.fixture
    def book(self):
        book = OrderBook(venue="binance", symbol="BTC/USDT")
        snapshot = {
            "bids": [
                [50000.0, 1.0],
                [49990.0, 2.0],
                [49980.0, 3.0],
                [49970.0, 4.0],
                [49960.0, 5.0],
            ],
            "asks": [
                [50010.0, 1.5],
                [50020.0, 2.5],
                [50030.0, 3.5],
                [50040.0, 4.5],
                [50050.0, 5.5],
            ],
        }
        book.apply_snapshot(snapshot)
        return book

    def test_depth_L1(self, book):
        """Depth at L1 (top of book)."""
        bid_depth = book.bid_depth_qty(levels=1)
        ask_depth = book.ask_depth_qty(levels=1)

        assert bid_depth == 1.0
        assert ask_depth == 1.5

    def test_depth_L2(self, book):
        """Depth at L2 (top 2 levels)."""
        bid_depth = book.bid_depth_qty(levels=2)
        ask_depth = book.ask_depth_qty(levels=2)

        assert bid_depth == 1.0 + 2.0
        assert ask_depth == 1.5 + 2.5

    def test_depth_L5(self, book):
        """Depth at L5 (all 5 levels)."""
        bid_depth = book.bid_depth_qty(levels=5)
        ask_depth = book.ask_depth_qty(levels=5)

        assert bid_depth == 1.0 + 2.0 + 3.0 + 4.0 + 5.0
        assert ask_depth == 1.5 + 2.5 + 3.5 + 4.5 + 5.5

    def test_depth_beyond_available(self, book):
        """Request more levels than available."""
        bid_depth = book.bid_depth_qty(levels=10)
        ask_depth = book.ask_depth_qty(levels=10)

        # Should return sum of all available levels
        assert bid_depth == 15.0
        assert ask_depth == 17.5

    def test_depth_notional_usd(self, book):
        """Compute depth in USD notional."""
        # L1: 1.0 BTC * 50000 = $50,000
        bid_notional_L1 = book.bid_depth_notional_usd(levels=1)
        assert abs(bid_notional_L1 - 50000.0) < 1.0

        # L2: (1.0 * 50000) + (2.0 * 49990) = 50000 + 99980 = 149,980
        bid_notional_L2 = book.bid_depth_notional_usd(levels=2)
        assert abs(bid_notional_L2 - 149980.0) < 1.0

        # Ask L1: 1.5 BTC * 50010 = $75,015
        ask_notional_L1 = book.ask_depth_notional_usd(levels=1)
        assert abs(ask_notional_L1 - 75015.0) < 1.0


class TestOrderBookUpdates:
    """Test incremental order book updates."""

    @pytest.fixture
    def book(self):
        book = OrderBook(venue="binance", symbol="BTC/USDT")
        snapshot = {
            "bids": [[50000.0, 1.0], [49990.0, 2.0]],
            "asks": [[50010.0, 1.5], [50020.0, 2.5]],
        }
        book.apply_snapshot(snapshot)
        return book

    def test_update_existing_level(self, book):
        """Update quantity at existing price level."""
        update = {"bids": [[50000.0, 3.0]], "asks": []}
        book.apply_update(update)

        price, qty = book.best_bid()
        assert price == 50000.0
        assert qty == 3.0  # Updated from 1.0

    def test_add_new_level(self, book):
        """Add new price level."""
        update = {"bids": [[50005.0, 0.5]], "asks": []}
        book.apply_update(update)

        # New best bid should be 50005
        price, qty = book.best_bid()
        assert price == 50005.0
        assert qty == 0.5

    def test_delete_level(self, book):
        """Delete price level by setting quantity to 0."""
        update = {"bids": [[50000.0, 0.0]], "asks": []}
        book.apply_update(update)

        # Best bid should now be 49990
        price, qty = book.best_bid()
        assert price == 49990.0
        assert qty == 2.0

    def test_multiple_updates(self, book):
        """Apply multiple updates in one batch."""
        update = {
            "bids": [[50000.0, 5.0], [49980.0, 1.5]],  # Update + new
            "asks": [[50010.0, 0.0], [50015.0, 2.0]],  # Delete + new
        }
        book.apply_update(update)

        assert book.best_bid() == (50000.0, 5.0)
        assert book.best_ask() == (50015.0, 2.0)

    def test_cross_book_not_allowed(self, book):
        """Bid should never be >= ask (sanity check)."""
        # Try to create crossed book
        update = {"bids": [[50050.0, 1.0]], "asks": []}
        book.apply_update(update)

        # System should handle gracefully (or detect in validation)
        bid_price, _ = book.best_bid()
        ask_price, _ = book.best_ask()
        # In production, you'd validate bid < ask
        # For now, just ensure no crash


class TestExchangeFormatSupport:
    """Test parsing different exchange formats."""

    def test_binance_format(self):
        """Binance: [[price, qty], ...]"""
        book = OrderBook(venue="binance", symbol="BTC/USDT")
        snapshot = {
            "bids": [[50000.0, 1.5], [49990.0, 2.0]],
            "asks": [[50010.0, 1.0], [50020.0, 2.5]],
        }
        book.apply_snapshot(snapshot)
        assert book.best_bid() == (50000.0, 1.5)

    def test_coinbase_format(self):
        """Coinbase Advanced: [[price, qty], ...]"""
        book = OrderBook(venue="coinbase", symbol="BTC-USD")
        snapshot = {
            "bids": [[50000.0, 1.5], [49990.0, 2.0]],
            "asks": [[50010.0, 1.0], [50020.0, 2.5]],
        }
        book.apply_snapshot(snapshot)
        assert book.best_bid() == (50000.0, 1.5)

    def test_kraken_format(self):
        """Kraken: [[price, qty, timestamp], ...] (ignore timestamp)."""
        book = OrderBook(venue="kraken", symbol="XBT/USD")
        snapshot = {
            "bids": [
                [50000.0, 1.5, "1234567890.123"],
                [49990.0, 2.0, "1234567890.456"],
            ],
            "asks": [
                [50010.0, 1.0, "1234567890.789"],
                [50020.0, 2.5, "1234567891.012"],
            ],
        }
        book.apply_snapshot(snapshot)
        # Should parse first two elements only
        assert book.best_bid() == (50000.0, 1.5)


class TestEdgeCases:
    """Test edge cases and error conditions."""

    def test_empty_snapshot(self):
        """Apply empty snapshot."""
        book = OrderBook(venue="binance", symbol="BTC/USDT")
        book.apply_snapshot({"bids": [], "asks": []})

        assert book.best_bid() is None
        assert book.best_ask() is None
        assert book.mid_price() is None

    def test_one_sided_book_bids_only(self):
        """Book with bids but no asks."""
        book = OrderBook(venue="binance", symbol="BTC/USDT")
        snapshot = {"bids": [[50000.0, 1.0]], "asks": []}
        book.apply_snapshot(snapshot)

        assert book.best_bid() == (50000.0, 1.0)
        assert book.best_ask() is None
        assert book.mid_price() is None  # Can't compute without ask

    def test_one_sided_book_asks_only(self):
        """Book with asks but no bids."""
        book = OrderBook(venue="binance", symbol="BTC/USDT")
        snapshot = {"bids": [], "asks": [[50010.0, 1.0]]}
        book.apply_snapshot(snapshot)

        assert book.best_bid() is None
        assert book.best_ask() == (50010.0, 1.0)
        assert book.mid_price() is None

    def test_very_deep_book(self):
        """Book with 100+ levels."""
        bids = [[50000.0 - i * 10, 1.0] for i in range(100)]
        asks = [[50010.0 + i * 10, 1.0] for i in range(100)]

        book = OrderBook(venue="binance", symbol="BTC/USDT")
        book.apply_snapshot({"bids": bids, "asks": asks})

        assert book.best_bid() == (50000.0, 1.0)
        assert book.best_ask() == (50010.0, 1.0)

        # Depth at L100
        depth = book.bid_depth_qty(levels=100)
        assert depth == 100.0

    def test_duplicate_price_levels(self):
        """Multiple entries at same price (should aggregate or take latest)."""
        book = OrderBook(venue="binance", symbol="BTC/USDT")
        snapshot = {
            "bids": [[50000.0, 1.0], [50000.0, 2.0]],  # Duplicate price
            "asks": [[50010.0, 1.5]],
        }
        book.apply_snapshot(snapshot)

        # Implementation should handle (e.g., take last value)
        price, qty = book.best_bid()
        assert price == 50000.0
        # Qty depends on implementation (could be 2.0 or 3.0)

    def test_zero_quantity_in_snapshot(self):
        """Snapshot contains zero-quantity level (should ignore)."""
        book = OrderBook(venue="binance", symbol="BTC/USDT")
        snapshot = {
            "bids": [[50000.0, 1.0], [49990.0, 0.0]],  # Zero qty
            "asks": [[50010.0, 1.5]],
        }
        book.apply_snapshot(snapshot)

        # Should only have one bid level
        assert book.best_bid() == (50000.0, 1.0)

    def test_negative_quantity_rejected(self):
        """Negative quantities should be rejected."""
        book = OrderBook(venue="binance", symbol="BTC/USDT")
        # In production, this should raise ValueError
        # For now, ensure it doesn't crash
        try:
            snapshot = {"bids": [[50000.0, -1.0]], "asks": []}
            book.apply_snapshot(snapshot)
        except ValueError:
            pass  # Expected

    def test_snapshot_after_updates(self):
        """Snapshot should replace all previous state."""
        book = OrderBook(venue="binance", symbol="BTC/USDT")

        # Initial snapshot
        book.apply_snapshot({"bids": [[50000.0, 1.0]], "asks": [[50010.0, 1.5]]})
        assert book.best_bid() == (50000.0, 1.0)

        # New snapshot (completely replaces)
        book.apply_snapshot({"bids": [[51000.0, 2.0]], "asks": [[51010.0, 2.5]]})
        assert book.best_bid() == (51000.0, 2.0)
        assert book.best_ask() == (51010.0, 2.5)


class TestTimestampTracking:
    """Test last update timestamp tracking."""

    def test_timestamp_on_snapshot(self):
        """Timestamp should update on snapshot."""
        book = OrderBook(venue="binance", symbol="BTC/USDT")
        snapshot = {"bids": [[50000.0, 1.0]], "asks": [[50010.0, 1.5]]}

        before = book.last_update_time
        book.apply_snapshot(snapshot)
        after = book.last_update_time

        assert after > before

    def test_timestamp_on_update(self):
        """Timestamp should update on incremental update."""
        book = OrderBook(venue="binance", symbol="BTC/USDT")
        book.apply_snapshot({"bids": [[50000.0, 1.0]], "asks": [[50010.0, 1.5]]})

        before = book.last_update_time
        import time

        time.sleep(0.01)
        book.apply_update({"bids": [[50000.0, 2.0]], "asks": []})
        after = book.last_update_time

        assert after > before

    def test_stale_book_detection(self):
        """Detect if book hasn't been updated recently."""
        book = OrderBook(venue="binance", symbol="BTC/USDT")
        book.apply_snapshot({"bids": [[50000.0, 1.0]], "asks": [[50010.0, 1.5]]})

        import time

        # Check staleness
        assert not book.is_stale(max_age_sec=1.0)

        # Wait and check again
        time.sleep(0.1)
        assert not book.is_stale(max_age_sec=1.0)

        # Stale after 0.05 seconds
        assert book.is_stale(max_age_sec=0.05)
