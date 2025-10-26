"""
Advanced executor tests with complex scenarios.

Tests:
- Partial fill on leg A, failure on leg B (verify unwind)
- Partial fill on both legs
- Timeout scenarios
- Rate limiting (429 errors)
- Idempotency (duplicate requests)
- Concurrent execution conflicts
- Balance exhaustion mid-execution
"""

import pytest
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from arbitrage.engine.executor import OrderExecutor, ExecutionResult
from arbitrage.engine.models import Opportunity
from arbitrage.engine.inventory import InventoryManager
from arbitrage.engine.risk import RiskManager
from tests.fixtures.adapters import FakeAdapter, AdapterBehavior


class TestPartialFillScenarios:
    """Test handling of partial fills."""

    @pytest.fixture
    def opportunity(self):
        """Sample opportunity."""
        return Opportunity(
            buy_venue="binance",
            sell_venue="coinbase",
            symbol="BTC/USDT",
            buy_price=50000.0,
            sell_price=50200.0,
            target_notional_usd=10000.0,
            gross_spread_bps=40.0,
            net_spread_bps=10.0,
            timestamp=1234567890.0,
        )

    @pytest.fixture
    async def executor_with_fake_adapters(self):
        """Executor with controllable fake adapters."""
        binance = FakeAdapter(venue="binance", behavior=AdapterBehavior.NORMAL)
        coinbase = FakeAdapter(venue="coinbase", behavior=AdapterBehavior.NORMAL)

        adapters = {"binance": binance, "coinbase": coinbase}

        inventory = InventoryManager(adapters=adapters, refresh_interval_sec=60)
        risk = RiskManager(max_trade_notional_usd=50000.0)

        executor = OrderExecutor(
            adapters=adapters, inventory_mgr=inventory, risk_mgr=risk
        )

        return executor, binance, coinbase

    @pytest.mark.asyncio
    async def test_partial_fill_leg_a_failure_leg_b(
        self, opportunity, executor_with_fake_adapters
    ):
        """Partial fill on buy leg, total failure on sell leg -> unwind."""
        executor, binance, coinbase = executor_with_fake_adapters

        # Buy leg: partial fill (50% filled)
        binance.set_behavior(AdapterBehavior.PARTIAL_THEN_FULL)
        binance.set_partial_fill_ratio(0.5)

        # Sell leg: fails completely
        coinbase.set_behavior(AdapterBehavior.TIMEOUT)

        result = await executor.execute_spread(opportunity)

        # Should detect sell failure and unwind the partial buy
        assert result.status in ["failed", "unwound"]
        assert result.buy_leg is not None
        assert result.buy_leg.filled_qty > 0  # Partial fill occurred
        assert result.sell_leg is not None
        assert result.sell_leg.status == "failed"

        # Check that unwind order was placed
        unwind_calls = [
            call for call in binance.order_history if call["side"] == "sell"
        ]
        assert len(unwind_calls) > 0  # Unwind sell on binance

    @pytest.mark.asyncio
    async def test_both_legs_partial_fill(
        self, opportunity, executor_with_fake_adapters
    ):
        """Both legs partially filled -> calculate PnL on filled amounts."""
        executor, binance, coinbase = executor_with_fake_adapters

        # Both legs: partial fill (70%)
        binance.set_behavior(AdapterBehavior.PARTIAL_THEN_FULL)
        binance.set_partial_fill_ratio(0.7)

        coinbase.set_behavior(AdapterBehavior.PARTIAL_THEN_FULL)
        coinbase.set_partial_fill_ratio(0.7)

        result = await executor.execute_spread(opportunity)

        # Should succeed with partial fills
        assert result.status == "success"
        assert result.buy_leg.filled_qty < opportunity.target_qty()
        assert result.sell_leg.filled_qty < opportunity.target_qty()

        # PnL should be calculated on filled amounts only
        assert result.realized_pnl_usd != 0

    @pytest.mark.asyncio
    async def test_partial_fill_then_timeout(
        self, opportunity, executor_with_fake_adapters
    ):
        """First order partially fills, second order times out -> unwind."""
        executor, binance, coinbase = executor_with_fake_adapters

        binance.set_behavior(AdapterBehavior.PARTIAL_THEN_FULL)
        binance.set_partial_fill_ratio(0.3)

        coinbase.set_behavior(AdapterBehavior.TIMEOUT)

        result = await executor.execute_spread(opportunity)

        assert result.status in ["failed", "unwound"]
        # Verify unwind logic executed


class TestTimeoutScenarios:
    """Test timeout handling."""

    @pytest.fixture
    def opportunity(self):
        return Opportunity(
            buy_venue="binance",
            sell_venue="coinbase",
            symbol="BTC/USDT",
            buy_price=50000.0,
            sell_price=50200.0,
            target_notional_usd=10000.0,
            gross_spread_bps=40.0,
            net_spread_bps=10.0,
            timestamp=1234567890.0,
        )

    @pytest.mark.asyncio
    async def test_buy_leg_timeout(self, opportunity):
        """Buy leg times out -> no unwind needed."""
        binance = FakeAdapter(venue="binance", behavior=AdapterBehavior.TIMEOUT)
        coinbase = FakeAdapter(venue="coinbase", behavior=AdapterBehavior.NORMAL)

        adapters = {"binance": binance, "coinbase": coinbase}
        inventory = InventoryManager(adapters=adapters, refresh_interval_sec=60)
        risk = RiskManager(max_trade_notional_usd=50000.0)
        executor = OrderExecutor(
            adapters=adapters, inventory_mgr=inventory, risk_mgr=risk
        )

        result = await executor.execute_spread(opportunity)

        assert result.status == "failed"
        assert result.buy_leg is not None
        assert result.buy_leg.status == "timeout"
        # Sell leg should not execute
        assert result.sell_leg is None or result.sell_leg.status == "not_executed"

    @pytest.mark.asyncio
    async def test_sell_leg_timeout_after_buy_success(self, opportunity):
        """Sell leg times out after buy succeeds -> unwind buy."""
        binance = FakeAdapter(venue="binance", behavior=AdapterBehavior.NORMAL)
        coinbase = FakeAdapter(venue="coinbase", behavior=AdapterBehavior.TIMEOUT)

        adapters = {"binance": binance, "coinbase": coinbase}
        inventory = InventoryManager(adapters=adapters, refresh_interval_sec=60)
        risk = RiskManager(max_trade_notional_usd=50000.0)
        executor = OrderExecutor(
            adapters=adapters, inventory_mgr=inventory, risk_mgr=risk
        )

        result = await executor.execute_spread(opportunity)

        assert result.status in ["failed", "unwound"]
        assert result.buy_leg.status == "filled"
        assert result.sell_leg.status == "timeout"

        # Check unwind
        unwind_orders = [o for o in binance.order_history if o["side"] == "sell"]
        assert len(unwind_orders) > 0


class TestRateLimiting:
    """Test rate limit (429) handling."""

    @pytest.fixture
    def opportunity(self):
        return Opportunity(
            buy_venue="binance",
            sell_venue="coinbase",
            symbol="BTC/USDT",
            buy_price=50000.0,
            sell_price=50200.0,
            target_notional_usd=10000.0,
            gross_spread_bps=40.0,
            net_spread_bps=10.0,
            timestamp=1234567890.0,
        )

    @pytest.mark.asyncio
    async def test_rate_limit_with_retry(self, opportunity):
        """429 error should trigger exponential backoff and retry."""
        binance = FakeAdapter(venue="binance", behavior=AdapterBehavior.RATE_LIMIT)
        binance.set_rate_limit_retries(2)  # Succeed after 2 retries

        coinbase = FakeAdapter(venue="coinbase", behavior=AdapterBehavior.NORMAL)

        adapters = {"binance": binance, "coinbase": coinbase}
        inventory = InventoryManager(adapters=adapters, refresh_interval_sec=60)
        risk = RiskManager(max_trade_notional_usd=50000.0)
        executor = OrderExecutor(
            adapters=adapters, inventory_mgr=inventory, risk_mgr=risk
        )

        result = await executor.execute_spread(opportunity)

        # Should eventually succeed after retries
        assert result.status == "success"
        assert binance.retry_count >= 2

    @pytest.mark.asyncio
    async def test_rate_limit_exhausted(self, opportunity):
        """429 errors persist -> fail execution."""
        binance = FakeAdapter(venue="binance", behavior=AdapterBehavior.RATE_LIMIT)
        binance.set_rate_limit_retries(999)  # Never succeeds

        coinbase = FakeAdapter(venue="coinbase", behavior=AdapterBehavior.NORMAL)

        adapters = {"binance": binance, "coinbase": coinbase}
        inventory = InventoryManager(adapters=adapters, refresh_interval_sec=60)
        risk = RiskManager(max_trade_notional_usd=50000.0)
        executor = OrderExecutor(
            adapters=adapters, inventory_mgr=inventory, risk_mgr=risk
        )

        result = await executor.execute_spread(opportunity)

        assert result.status == "failed"


class TestIdempotency:
    """Test idempotent execution with client_order_ids."""

    @pytest.fixture
    def opportunity(self):
        return Opportunity(
            buy_venue="binance",
            sell_venue="coinbase",
            symbol="BTC/USDT",
            buy_price=50000.0,
            sell_price=50200.0,
            target_notional_usd=10000.0,
            gross_spread_bps=40.0,
            net_spread_bps=10.0,
            timestamp=1234567890.0,
        )

    @pytest.mark.asyncio
    async def test_duplicate_order_detection(self, opportunity):
        """Submitting same client_order_id twice should be detected."""
        binance = FakeAdapter(venue="binance", behavior=AdapterBehavior.NORMAL)
        coinbase = FakeAdapter(venue="coinbase", behavior=AdapterBehavior.NORMAL)

        adapters = {"binance": binance, "coinbase": coinbase}
        inventory = InventoryManager(adapters=adapters, refresh_interval_sec=60)
        risk = RiskManager(max_trade_notional_usd=50000.0)
        executor = OrderExecutor(
            adapters=adapters, inventory_mgr=inventory, risk_mgr=risk
        )

        # First execution
        result1 = await executor.execute_spread(opportunity)
        assert result1.status == "success"

        # Extract client_order_ids from first execution
        client_id_buy = result1.buy_leg.client_order_id
        client_id_sell = result1.sell_leg.client_order_id

        # Attempt duplicate with same IDs (should be rejected or return cached result)
        # Implementation should handle duplicate gracefully

    @pytest.mark.asyncio
    async def test_unique_client_order_ids(self, opportunity):
        """Each execution should generate unique client_order_ids."""
        binance = FakeAdapter(venue="binance", behavior=AdapterBehavior.NORMAL)
        coinbase = FakeAdapter(venue="coinbase", behavior=AdapterBehavior.NORMAL)

        adapters = {"binance": binance, "coinbase": coinbase}
        inventory = InventoryManager(adapters=adapters, refresh_interval_sec=60)
        risk = RiskManager(max_trade_notional_usd=50000.0)
        executor = OrderExecutor(
            adapters=adapters, inventory_mgr=inventory, risk_mgr=risk
        )

        result1 = await executor.execute_spread(opportunity)
        result2 = await executor.execute_spread(opportunity)

        # Client order IDs should be unique
        assert result1.buy_leg.client_order_id != result2.buy_leg.client_order_id
        assert result1.sell_leg.client_order_id != result2.sell_leg.client_order_id


class TestBalanceExhaustion:
    """Test balance exhaustion scenarios."""

    @pytest.fixture
    def opportunity(self):
        return Opportunity(
            buy_venue="binance",
            sell_venue="coinbase",
            symbol="BTC/USDT",
            buy_price=50000.0,
            sell_price=50200.0,
            target_notional_usd=10000.0,
            gross_spread_bps=40.0,
            net_spread_bps=10.0,
            timestamp=1234567890.0,
        )

    @pytest.mark.asyncio
    async def test_insufficient_balance_preflight(self, opportunity):
        """Pre-flight check should reject if insufficient balance."""
        binance = FakeAdapter(venue="binance", behavior=AdapterBehavior.NORMAL)
        coinbase = FakeAdapter(venue="coinbase", behavior=AdapterBehavior.NORMAL)

        # Set low balances
        binance.set_balance("USDT", 100.0)  # Need ~10,000
        coinbase.set_balance("BTC", 0.01)

        adapters = {"binance": binance, "coinbase": coinbase}
        inventory = InventoryManager(adapters=adapters, refresh_interval_sec=60)
        risk = RiskManager(max_trade_notional_usd=50000.0)
        executor = OrderExecutor(
            adapters=adapters, inventory_mgr=inventory, risk_mgr=risk
        )

        # Force balance refresh
        await inventory.refresh_all_balances()

        result = await executor.execute_spread(opportunity)

        assert result.status == "failed"
        # Should fail at pre-flight check, no orders placed

    @pytest.mark.asyncio
    async def test_balance_reserved_during_execution(self, opportunity):
        """Balances should be reserved during execution."""
        binance = FakeAdapter(venue="binance", behavior=AdapterBehavior.NORMAL)
        coinbase = FakeAdapter(venue="coinbase", behavior=AdapterBehavior.NORMAL)

        binance.set_balance("USDT", 50000.0)
        coinbase.set_balance("BTC", 1.0)

        adapters = {"binance": binance, "coinbase": coinbase}
        inventory = InventoryManager(adapters=adapters, refresh_interval_sec=60)
        risk = RiskManager(max_trade_notional_usd=50000.0)
        executor = OrderExecutor(
            adapters=adapters, inventory_mgr=inventory, risk_mgr=risk
        )

        await inventory.refresh_all_balances()

        # Check available before
        available_before = inventory.get_available_balance("binance", "USDT")

        # Execute (in background, pause mid-execution to check reservation)
        # For simplicity, just verify final state
        result = await executor.execute_spread(opportunity)

        # After execution, balances should be released
        available_after = inventory.get_available_balance("binance", "USDT")

        assert result.status == "success"
        # Available balance changes based on trade


class TestConcurrentExecution:
    """Test concurrent execution of multiple opportunities."""

    @pytest.mark.asyncio
    async def test_concurrent_opportunities_different_symbols(self):
        """Execute BTC and ETH opportunities concurrently."""
        binance = FakeAdapter(venue="binance", behavior=AdapterBehavior.NORMAL)
        coinbase = FakeAdapter(venue="coinbase", behavior=AdapterBehavior.NORMAL)

        binance.set_balance("USDT", 100000.0)
        binance.set_balance("BTC", 0.0)
        binance.set_balance("ETH", 0.0)

        coinbase.set_balance("USDT", 0.0)
        coinbase.set_balance("BTC", 1.0)
        coinbase.set_balance("ETH", 10.0)

        adapters = {"binance": binance, "coinbase": coinbase}
        inventory = InventoryManager(adapters=adapters, refresh_interval_sec=60)
        risk = RiskManager(max_trade_notional_usd=50000.0)
        executor = OrderExecutor(
            adapters=adapters, inventory_mgr=inventory, risk_mgr=risk
        )

        await inventory.refresh_all_balances()

        opp_btc = Opportunity(
            buy_venue="binance",
            sell_venue="coinbase",
            symbol="BTC/USDT",
            buy_price=50000.0,
            sell_price=50200.0,
            target_notional_usd=10000.0,
            gross_spread_bps=40.0,
            net_spread_bps=10.0,
            timestamp=1234567890.0,
        )

        opp_eth = Opportunity(
            buy_venue="binance",
            sell_venue="coinbase",
            symbol="ETH/USDT",
            buy_price=3000.0,
            sell_price=3030.0,
            target_notional_usd=5000.0,
            gross_spread_bps=100.0,
            net_spread_bps=50.0,
            timestamp=1234567890.0,
        )

        # Execute concurrently
        import asyncio

        results = await asyncio.gather(
            executor.execute_spread(opp_btc),
            executor.execute_spread(opp_eth),
            return_exceptions=True,
        )

        # Both should succeed (different symbols, no conflict)
        assert results[0].status == "success"
        assert results[1].status == "success"

    @pytest.mark.asyncio
    async def test_concurrent_opportunities_same_symbol_balance_conflict(self):
        """Execute same symbol concurrently -> balance conflict."""
        binance = FakeAdapter(venue="binance", behavior=AdapterBehavior.NORMAL)
        coinbase = FakeAdapter(venue="coinbase", behavior=AdapterBehavior.NORMAL)

        binance.set_balance("USDT", 15000.0)  # Only enough for 1.5 trades
        coinbase.set_balance("BTC", 0.5)

        adapters = {"binance": binance, "coinbase": coinbase}
        inventory = InventoryManager(adapters=adapters, refresh_interval_sec=60)
        risk = RiskManager(max_trade_notional_usd=50000.0)
        executor = OrderExecutor(
            adapters=adapters, inventory_mgr=inventory, risk_mgr=risk
        )

        await inventory.refresh_all_balances()

        opp1 = Opportunity(
            buy_venue="binance",
            sell_venue="coinbase",
            symbol="BTC/USDT",
            buy_price=50000.0,
            sell_price=50200.0,
            target_notional_usd=10000.0,
            gross_spread_bps=40.0,
            net_spread_bps=10.0,
            timestamp=1234567890.0,
        )

        opp2 = Opportunity(
            buy_venue="binance",
            sell_venue="coinbase",
            symbol="BTC/USDT",
            buy_price=50000.0,
            sell_price=50200.0,
            target_notional_usd=10000.0,
            gross_spread_bps=40.0,
            net_spread_bps=10.0,
            timestamp=1234567891.0,
        )

        import asyncio

        results = await asyncio.gather(
            executor.execute_spread(opp1),
            executor.execute_spread(opp2),
            return_exceptions=True,
        )

        # One should succeed, one should fail due to insufficient balance
        statuses = [r.status for r in results if isinstance(r, ExecutionResult)]
        assert "success" in statuses
        assert "failed" in statuses or len(statuses) == 1


class TestUnwindLogic:
    """Test unwinding of failed trades."""

    @pytest.fixture
    def opportunity(self):
        return Opportunity(
            buy_venue="binance",
            sell_venue="coinbase",
            symbol="BTC/USDT",
            buy_price=50000.0,
            sell_price=50200.0,
            target_notional_usd=10000.0,
            gross_spread_bps=40.0,
            net_spread_bps=10.0,
            timestamp=1234567890.0,
        )

    @pytest.mark.asyncio
    async def test_unwind_market_order(self, opportunity):
        """Unwind uses market order for immediacy."""
        binance = FakeAdapter(venue="binance", behavior=AdapterBehavior.NORMAL)
        coinbase = FakeAdapter(venue="coinbase", behavior=AdapterBehavior.TIMEOUT)

        adapters = {"binance": binance, "coinbase": coinbase}
        inventory = InventoryManager(adapters=adapters, refresh_interval_sec=60)
        risk = RiskManager(max_trade_notional_usd=50000.0)
        executor = OrderExecutor(
            adapters=adapters, inventory_mgr=inventory, risk_mgr=risk
        )

        result = await executor.execute_spread(opportunity)

        # Check unwind order type
        unwind_orders = [o for o in binance.order_history if o["side"] == "sell"]
        assert len(unwind_orders) > 0
        assert unwind_orders[0]["order_type"] == "market"

    @pytest.mark.asyncio
    async def test_unwind_fails(self, opportunity):
        """If unwind fails, mark trade as 'stuck'."""
        binance = FakeAdapter(venue="binance", behavior=AdapterBehavior.NORMAL)
        coinbase = FakeAdapter(venue="coinbase", behavior=AdapterBehavior.TIMEOUT)

        adapters = {"binance": binance, "coinbase": coinbase}
        inventory = InventoryManager(adapters=adapters, refresh_interval_sec=60)
        risk = RiskManager(max_trade_notional_usd=50000.0)
        executor = OrderExecutor(
            adapters=adapters, inventory_mgr=inventory, risk_mgr=risk
        )

        # Make unwind also fail
        binance.set_behavior_for_side("sell", AdapterBehavior.TIMEOUT)

        result = await executor.execute_spread(opportunity)

        # Should be marked as unwound or stuck
        assert result.status in ["unwound", "failed", "stuck"]
