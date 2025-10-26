"""
Unit tests for order execution: concurrent fills, unwinding, and PnL tracking.
"""
import pytest
import asyncio
import time

from arbitrage.engine.executor import OrderExecutor, ExecutionMode
from arbitrage.engine.risk import RiskManager
from arbitrage.engine.inventory import InventoryManager
from arbitrage.engine.models import Opportunity, DepthInfo


class MockAdapter:
    """Mock exchange adapter for testing."""

    def __init__(self, venue: str, should_fill: bool = True, fill_delay: float = 0.1):
        self.venue = venue
        self.should_fill = should_fill
        self.fill_delay = fill_delay
        self.orders_placed = []

    async def place_order(self, side, std_symbol, qty, order_type="market", price=None, client_id=None):
        """Mock order placement."""
        await asyncio.sleep(self.fill_delay)

        order = {
            "venue": self.venue,
            "side": side,
            "symbol": std_symbol,
            "qty": qty,
            "order_type": order_type,
            "price": price,
            "client_id": client_id
        }
        self.orders_placed.append(order)

        if self.should_fill:
            return {
                "order_id": f"{self.venue}_{len(self.orders_placed)}",
                "status": "filled"
            }
        else:
            raise Exception(f"Order failed on {self.venue}")

    async def fetch_balances(self):
        """Mock balance fetch."""
        return {
            "BTC": 10.0,
            "USDT": 500000.0,
            "USD": 500000.0
        }


def create_test_opportunity(
    symbol: str = "BTC/USDT",
    buy_venue: str = "binance",
    sell_venue: str = "coinbase",
    qty: float = 0.1
) -> Opportunity:
    """Helper to create test opportunity."""
    buy_price = 50000.0
    sell_price = 50100.0
    notional = qty * buy_price

    return Opportunity(
        symbol=symbol,
        buy_venue=buy_venue,
        sell_venue=sell_venue,
        buy_price=buy_price,
        sell_price=sell_price,
        gross_spread_bps=20.0,
        net_spread_bps=10.0,
        executable_qty=qty,
        executable_notional_usd=notional,
        buy_depth=DepthInfo(level=1, price=buy_price, cumulative_qty=qty, cumulative_notional_usd=notional),
        sell_depth=DepthInfo(level=1, price=sell_price, cumulative_qty=qty, cumulative_notional_usd=notional),
        timestamp=int(time.time() * 1000)
    )


class TestOrderExecutor:
    """Test OrderExecutor functionality."""

    @pytest.mark.asyncio
    async def test_successful_execution(self):
        """Test successful execution of both legs."""
        mock_binance = MockAdapter("binance", should_fill=True)
        mock_coinbase = MockAdapter("coinbase", should_fill=True)

        adapters = {"binance": mock_binance, "coinbase": mock_coinbase}
        rm = RiskManager()
        im = InventoryManager(adapters)

        await im.start()

        try:
            executor = OrderExecutor(
                adapters=adapters,
                risk_manager=rm,
                inventory_manager=im
            )

            opp = create_test_opportunity()
            result = await executor.execute_spread(opp)

            # Check execution success
            assert result.status == "success"
            assert result.buy_leg is not None
            assert result.sell_leg is not None
            assert result.buy_leg.status == "filled"
            assert result.sell_leg.status == "filled"
            assert result.unwound is False

            # Check PnL is positive
            assert result.realized_pnl_usd > 0

            # Check orders were placed
            assert len(mock_binance.orders_placed) == 1
            assert len(mock_coinbase.orders_placed) == 1
            assert mock_binance.orders_placed[0]["side"] == "buy"
            assert mock_coinbase.orders_placed[0]["side"] == "sell"
        finally:
            await im.stop()

    @pytest.mark.asyncio
    async def test_buy_fills_sell_fails_unwind(self):
        """Test unwinding when buy fills but sell fails."""
        mock_binance = MockAdapter("binance", should_fill=True)
        mock_coinbase = MockAdapter("coinbase", should_fill=False)  # Will fail

        adapters = {"binance": mock_binance, "coinbase": mock_coinbase}
        rm = RiskManager()
        im = InventoryManager(adapters)

        await im.start()

        try:
            executor = OrderExecutor(
                adapters=adapters,
                risk_manager=rm,
                inventory_manager=im
            )

            opp = create_test_opportunity()
            result = await executor.execute_spread(opp)

            # Should be unwound
            assert result.status == "unwound"
            assert result.unwound is True
            assert "buy filled but sell failed" in result.unwind_details.lower()

            # Buy leg filled
            assert result.buy_leg is not None
            assert result.buy_leg.status == "filled"

            # Sell leg failed
            assert result.sell_leg is None

            # Should have placed unwind order on binance (sell to unwind buy)
            # Total: 1 buy + 1 unwind sell = 2 orders on binance
            assert len(mock_binance.orders_placed) == 2
            assert mock_binance.orders_placed[0]["side"] == "buy"
            assert mock_binance.orders_placed[1]["side"] == "sell"  # Unwind

            # PnL should be negative (fees only)
            assert result.realized_pnl_usd < 0
        finally:
            await im.stop()

    @pytest.mark.asyncio
    async def test_sell_fills_buy_fails_unwind(self):
        """Test unwinding when sell fills but buy fails."""
        mock_binance = MockAdapter("binance", should_fill=False)  # Will fail
        mock_coinbase = MockAdapter("coinbase", should_fill=True)

        adapters = {"binance": mock_binance, "coinbase": mock_coinbase}
        rm = RiskManager()
        im = InventoryManager(adapters)

        await im.start()

        try:
            executor = OrderExecutor(
                adapters=adapters,
                risk_manager=rm,
                inventory_manager=im
            )

            opp = create_test_opportunity()
            result = await executor.execute_spread(opp)

            # Should be unwound
            assert result.status == "unwound"
            assert result.unwound is True
            assert "sell filled but buy failed" in result.unwind_details.lower()

            # Sell leg filled
            assert result.sell_leg is not None
            assert result.sell_leg.status == "filled"

            # Buy leg failed
            assert result.buy_leg is None

            # Should have placed unwind order on coinbase (buy to unwind sell)
            assert len(mock_coinbase.orders_placed) == 2
            assert mock_coinbase.orders_placed[0]["side"] == "sell"
            assert mock_coinbase.orders_placed[1]["side"] == "buy"  # Unwind
        finally:
            await im.stop()

    @pytest.mark.asyncio
    async def test_both_legs_fail(self):
        """Test when both legs fail."""
        mock_binance = MockAdapter("binance", should_fill=False)
        mock_coinbase = MockAdapter("coinbase", should_fill=False)

        adapters = {"binance": mock_binance, "coinbase": mock_coinbase}
        rm = RiskManager()
        im = InventoryManager(adapters)

        await im.start()

        try:
            executor = OrderExecutor(
                adapters=adapters,
                risk_manager=rm,
                inventory_manager=im
            )

            opp = create_test_opportunity()
            result = await executor.execute_spread(opp)

            # Both failed
            assert result.status == "failed"
            assert result.buy_leg is None
            assert result.sell_leg is None
            assert result.unwound is False
            assert result.realized_pnl_usd == 0.0
            assert result.total_fees_usd == 0.0
        finally:
            await im.stop()

    @pytest.mark.asyncio
    async def test_concurrent_execution(self):
        """Test that both legs are executed concurrently."""
        # Use delays to verify concurrency
        mock_binance = MockAdapter("binance", fill_delay=0.5)
        mock_coinbase = MockAdapter("coinbase", fill_delay=0.5)

        adapters = {"binance": mock_binance, "coinbase": mock_coinbase}
        rm = RiskManager()
        im = InventoryManager(adapters)

        await im.start()

        try:
            executor = OrderExecutor(
                adapters=adapters,
                risk_manager=rm,
                inventory_manager=im,
                order_timeout_sec=10.0
            )

            opp = create_test_opportunity()

            start_time = time.time()
            result = await executor.execute_spread(opp)
            elapsed = time.time() - start_time

            # Should complete in ~0.5s (concurrent), not ~1.0s (sequential)
            assert elapsed < 0.8  # Allow some overhead
            assert result.status == "success"
        finally:
            await im.stop()

    @pytest.mark.asyncio
    async def test_idempotency_keys(self):
        """Test that client order IDs are generated correctly."""
        mock_binance = MockAdapter("binance")
        mock_coinbase = MockAdapter("coinbase")

        adapters = {"binance": mock_binance, "coinbase": mock_coinbase}
        rm = RiskManager()
        im = InventoryManager(adapters)

        await im.start()

        try:
            executor = OrderExecutor(
                adapters=adapters,
                risk_manager=rm,
                inventory_manager=im
            )

            opp = create_test_opportunity()
            result = await executor.execute_spread(opp)

            # Check client order IDs
            buy_order = mock_binance.orders_placed[0]
            sell_order = mock_coinbase.orders_placed[0]

            assert buy_order["client_id"] is not None
            assert sell_order["client_id"] is not None
            assert "_0_buy" in buy_order["client_id"]  # attempt 0, buy leg
            assert "_0_sell" in sell_order["client_id"]  # attempt 0, sell leg
        finally:
            await im.stop()

    @pytest.mark.asyncio
    async def test_execution_modes(self):
        """Test different execution modes."""
        mock_binance = MockAdapter("binance")
        mock_coinbase = MockAdapter("coinbase")

        adapters = {"binance": mock_binance, "coinbase": mock_coinbase}
        rm = RiskManager()
        im = InventoryManager(adapters)

        await im.start()

        try:
            # Test market mode
            executor_market = OrderExecutor(
                adapters=adapters,
                risk_manager=rm,
                inventory_manager=im,
                execution_mode=ExecutionMode.MARKET
            )

            opp = create_test_opportunity()
            await executor_market.execute_spread(opp)

            # Market orders should have no price
            assert mock_binance.orders_placed[0]["order_type"] == "market"
            assert mock_binance.orders_placed[0]["price"] is None

            # Clear orders
            mock_binance.orders_placed.clear()
            mock_coinbase.orders_placed.clear()

            # Test aggressive limit mode
            executor_limit = OrderExecutor(
                adapters=adapters,
                risk_manager=rm,
                inventory_manager=im,
                execution_mode=ExecutionMode.AGGRESSIVE_LIMIT,
                tick_size_usd=1.0
            )

            await executor_limit.execute_spread(opp)

            # Limit orders should have price
            assert mock_binance.orders_placed[0]["order_type"] == "limit"
            assert mock_binance.orders_placed[0]["price"] is not None
            # Buy should add tick, sell should subtract tick
            assert mock_binance.orders_placed[0]["price"] == 50001.0  # buy_price + tick
            assert mock_coinbase.orders_placed[0]["price"] == 50099.0  # sell_price - tick
        finally:
            await im.stop()

    @pytest.mark.asyncio
    async def test_risk_check_blocks_execution(self):
        """Test that failing risk checks prevent execution."""
        mock_binance = MockAdapter("binance")
        mock_coinbase = MockAdapter("coinbase")

        adapters = {"binance": mock_binance, "coinbase": mock_coinbase}

        # Set very low trade limit
        from arbitrage.engine.risk import RiskLimits
        limits = RiskLimits(max_trade_notional_usd=1000.0)
        rm = RiskManager(limits)

        im = InventoryManager(adapters)
        await im.start()

        try:
            executor = OrderExecutor(
                adapters=adapters,
                risk_manager=rm,
                inventory_manager=im
            )

            # Create opportunity above limit ($5000)
            opp = create_test_opportunity(qty=0.1)
            result = await executor.execute_spread(opp)

            # Should fail pre-flight checks
            assert result.status == "failed"
            assert result.buy_leg is None
            assert result.sell_leg is None

            # No orders should be placed
            assert len(mock_binance.orders_placed) == 0
            assert len(mock_coinbase.orders_placed) == 0
        finally:
            await im.stop()

    @pytest.mark.asyncio
    async def test_balance_reservation_lifecycle(self):
        """Test that balances are reserved and released correctly."""
        mock_binance = MockAdapter("binance")
        mock_coinbase = MockAdapter("coinbase")

        adapters = {"binance": mock_binance, "coinbase": mock_coinbase}
        rm = RiskManager()
        im = InventoryManager(adapters, safety_buffer_pct=0.0)

        await im.start()

        try:
            executor = OrderExecutor(
                adapters=adapters,
                risk_manager=rm,
                inventory_manager=im
            )

            # Check initial balances
            initial_usdt = await im.get_balance("binance", "USDT")
            initial_btc = await im.get_balance("coinbase", "BTC")

            opp = create_test_opportunity()
            result = await executor.execute_spread(opp)

            # After execution, balances should be released
            final_usdt = await im.get_balance("binance", "USDT")
            final_btc = await im.get_balance("coinbase", "BTC")

            # All balances should be available (nothing on hold)
            assert final_usdt.on_hold == 0.0
            assert final_btc.on_hold == 0.0
        finally:
            await im.stop()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
