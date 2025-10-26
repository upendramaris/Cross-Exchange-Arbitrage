"""
Unit tests for inventory management: balance caching, reservation, and validation.
"""
import pytest
import asyncio

from arbitrage.engine.inventory import InventoryManager, AssetBalance
from arbitrage.exchanges.binance import BinanceAdapter


class MockAdapter:
    """Mock exchange adapter for testing."""

    def __init__(self, balances: dict):
        self.balances = balances
        self.fetch_count = 0

    async def fetch_balances(self):
        """Return mock balances."""
        self.fetch_count += 1
        return self.balances.copy()


class TestAssetBalance:
    """Test AssetBalance dataclass."""

    def test_can_reserve(self):
        """Test balance reservation check."""
        balance = AssetBalance(total=100.0, available=80.0, on_hold=20.0)

        assert balance.can_reserve(50.0) is True
        assert balance.can_reserve(80.0) is True
        assert balance.can_reserve(90.0) is False

    def test_reserve_success(self):
        """Test successful balance reservation."""
        balance = AssetBalance(total=100.0, available=80.0, on_hold=20.0)

        success = balance.reserve(50.0)
        assert success is True
        assert balance.available == 30.0
        assert balance.on_hold == 70.0

    def test_reserve_failure(self):
        """Test failed balance reservation."""
        balance = AssetBalance(total=100.0, available=30.0, on_hold=70.0)

        success = balance.reserve(50.0)
        assert success is False
        assert balance.available == 30.0  # Unchanged
        assert balance.on_hold == 70.0    # Unchanged

    def test_release(self):
        """Test balance release."""
        balance = AssetBalance(total=100.0, available=30.0, on_hold=70.0)

        balance.release(50.0)
        assert balance.available == 80.0
        assert balance.on_hold == 20.0

    def test_release_with_cap(self):
        """Test that release doesn't exceed total."""
        balance = AssetBalance(total=100.0, available=50.0, on_hold=50.0)

        # Release more than on_hold
        balance.release(100.0)
        assert balance.available == 100.0  # Capped at total
        assert balance.on_hold == 0.0


class TestInventoryManager:
    """Test InventoryManager functionality."""

    @pytest.mark.asyncio
    async def test_initial_balance_fetch(self):
        """Test initial balance fetch on start."""
        mock_binance = MockAdapter({"BTC": 1.0, "USDT": 50000.0})

        im = InventoryManager(
            adapters={"binance": mock_binance},
            refresh_interval_sec=100.0  # Long interval to prevent auto-refresh
        )

        await im.start()

        try:
            # Check balances were fetched
            assert mock_binance.fetch_count == 1
            assert "binance" in im.balances
            assert "BTC" in im.balances["binance"]
            assert im.balances["binance"]["BTC"].total == 1.0
            assert im.balances["binance"]["BTC"].available == 1.0
        finally:
            await im.stop()

    @pytest.mark.asyncio
    async def test_can_execute_buy(self):
        """Test can_execute for buy order (needs quote currency)."""
        mock_binance = MockAdapter({"BTC": 1.0, "USDT": 10000.0})

        im = InventoryManager(
            adapters={"binance": mock_binance},
            safety_buffer_pct=0.0  # No buffer for exact calculation
        )

        await im.start()

        try:
            # Buy 0.1 BTC at $50,000 = $5,000 USDT needed
            can_execute, reason = await im.can_execute(
                venue="binance",
                symbol="BTC/USDT",
                side="buy",
                qty=0.1,
                price=50000.0
            )

            assert can_execute is True

            # Buy 0.5 BTC at $50,000 = $25,000 USDT needed (insufficient)
            can_execute, reason = await im.can_execute(
                venue="binance",
                symbol="BTC/USDT",
                side="buy",
                qty=0.5,
                price=50000.0
            )

            assert can_execute is False
            assert "insufficient" in reason.lower()
        finally:
            await im.stop()

    @pytest.mark.asyncio
    async def test_can_execute_sell(self):
        """Test can_execute for sell order (needs base currency)."""
        mock_binance = MockAdapter({"BTC": 1.0, "USDT": 10000.0})

        im = InventoryManager(
            adapters={"binance": mock_binance},
            safety_buffer_pct=0.0
        )

        await im.start()

        try:
            # Sell 0.5 BTC - sufficient
            can_execute, reason = await im.can_execute(
                venue="binance",
                symbol="BTC/USDT",
                side="sell",
                qty=0.5,
                price=50000.0
            )

            assert can_execute is True

            # Sell 2.0 BTC - insufficient
            can_execute, reason = await im.can_execute(
                venue="binance",
                symbol="BTC/USDT",
                side="sell",
                qty=2.0,
                price=50000.0
            )

            assert can_execute is False
            assert "insufficient" in reason.lower()
        finally:
            await im.stop()

    @pytest.mark.asyncio
    async def test_safety_buffer(self):
        """Test that safety buffer is applied."""
        mock_binance = MockAdapter({"USDT": 10000.0})

        im = InventoryManager(
            adapters={"binance": mock_binance},
            safety_buffer_pct=10.0  # 10% buffer
        )

        await im.start()

        try:
            # Buy 0.2 BTC at $50,000 = $10,000 + 10% = $11,000 needed
            can_execute, reason = await im.can_execute(
                venue="binance",
                symbol="BTC/USDT",
                side="buy",
                qty=0.2,
                price=50000.0
            )

            # Should fail because we need $11k but only have $10k
            assert can_execute is False
        finally:
            await im.stop()

    @pytest.mark.asyncio
    async def test_reserve_and_release(self):
        """Test balance reservation and release."""
        mock_binance = MockAdapter({"USDT": 10000.0})

        im = InventoryManager(
            adapters={"binance": mock_binance},
            safety_buffer_pct=0.0
        )

        await im.start()

        try:
            # Reserve balance
            reserved = await im.reserve_balance(
                venue="binance",
                symbol="BTC/USDT",
                side="buy",
                qty=0.1,
                price=50000.0  # $5000
            )

            assert reserved is True
            assert im.balances["binance"]["USDT"].available == 5000.0
            assert im.balances["binance"]["USDT"].on_hold == 5000.0

            # Release balance
            await im.release_balance(
                venue="binance",
                symbol="BTC/USDT",
                side="buy",
                qty=0.1,
                price=50000.0
            )

            assert im.balances["binance"]["USDT"].available == 10000.0
            assert im.balances["binance"]["USDT"].on_hold == 0.0
        finally:
            await im.stop()

    @pytest.mark.asyncio
    async def test_multiple_reservations(self):
        """Test multiple concurrent reservations."""
        mock_binance = MockAdapter({"USDT": 20000.0})

        im = InventoryManager(
            adapters={"binance": mock_binance},
            safety_buffer_pct=0.0
        )

        await im.start()

        try:
            # Reserve first order
            await im.reserve_balance("binance", "BTC/USDT", "buy", 0.1, 50000.0)
            assert im.balances["binance"]["USDT"].available == 15000.0

            # Reserve second order
            await im.reserve_balance("binance", "BTC/USDT", "buy", 0.1, 50000.0)
            assert im.balances["binance"]["USDT"].available == 10000.0

            # Try third order - should fail
            reserved = await im.reserve_balance("binance", "BTC/USDT", "buy", 0.3, 50000.0)
            assert reserved is False
        finally:
            await im.stop()

    @pytest.mark.asyncio
    async def test_get_balance(self):
        """Test getting balance for specific asset."""
        mock_binance = MockAdapter({"BTC": 1.5, "USDT": 25000.0})

        im = InventoryManager(adapters={"binance": mock_binance})

        await im.start()

        try:
            # Get BTC balance
            btc_balance = await im.get_balance("binance", "BTC")
            assert btc_balance is not None
            assert btc_balance.total == 1.5
            assert btc_balance.available == 1.5

            # Get non-existent asset
            eth_balance = await im.get_balance("binance", "ETH")
            assert eth_balance is None

            # Get from non-existent venue
            balance = await im.get_balance("kraken", "BTC")
            assert balance is None
        finally:
            await im.stop()

    @pytest.mark.asyncio
    async def test_balance_refresh_preserves_on_hold(self):
        """Test that balance refresh preserves on_hold amounts."""
        mock_binance = MockAdapter({"USDT": 10000.0})

        im = InventoryManager(adapters={"binance": mock_binance})

        await im.start()

        try:
            # Reserve some balance
            await im.reserve_balance("binance", "BTC/USDT", "buy", 0.1, 50000.0)
            assert im.balances["binance"]["USDT"].on_hold == 5000.0

            # Update mock adapter balance (simulating actual balance change)
            mock_binance.balances["USDT"] = 12000.0

            # Trigger refresh
            await im.refresh_all_balances()

            # on_hold should be preserved
            assert im.balances["binance"]["USDT"].total == 12000.0
            assert im.balances["binance"]["USDT"].on_hold == 5000.0
            assert im.balances["binance"]["USDT"].available == 7000.0
        finally:
            await im.stop()

    @pytest.mark.asyncio
    async def test_parse_symbol(self):
        """Test symbol parsing."""
        im = InventoryManager(adapters={})

        base, quote = im._parse_symbol("BTC/USDT")
        assert base == "BTC"
        assert quote == "USDT"

        base, quote = im._parse_symbol("ETH/USD")
        assert base == "ETH"
        assert quote == "USD"

        # Invalid format
        with pytest.raises(ValueError):
            im._parse_symbol("BTCUSDT")


class TestInventoryIntegration:
    """Integration tests for inventory management."""

    @pytest.mark.asyncio
    async def test_multi_venue_inventory(self):
        """Test inventory management across multiple venues."""
        mock_binance = MockAdapter({"BTC": 1.0, "USDT": 50000.0})
        mock_coinbase = MockAdapter({"BTC": 0.5, "USD": 30000.0})

        im = InventoryManager(
            adapters={
                "binance": mock_binance,
                "coinbase": mock_coinbase
            },
            safety_buffer_pct=0.0
        )

        await im.start()

        try:
            # Check both venues
            can_buy_binance, _ = await im.can_execute(
                "binance", "BTC/USDT", "buy", 0.1, 50000.0
            )
            assert can_buy_binance is True

            can_sell_coinbase, _ = await im.can_execute(
                "coinbase", "BTC/USD", "sell", 0.3, 60000.0
            )
            assert can_sell_coinbase is True

            # Reserve on both
            await im.reserve_balance("binance", "BTC/USDT", "buy", 0.1, 50000.0)
            await im.reserve_balance("coinbase", "BTC/USD", "sell", 0.3, 60000.0)

            # Check updated balances
            assert im.balances["binance"]["USDT"].on_hold == 5000.0
            assert im.balances["coinbase"]["BTC"].on_hold == 0.3
        finally:
            await im.stop()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
