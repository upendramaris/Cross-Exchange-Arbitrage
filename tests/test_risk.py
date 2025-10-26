"""
Unit tests for risk management: circuit breakers, position limits, and price sanity.
"""
import pytest
import time
from collections import deque

from arbitrage.engine.risk import (
    CircuitBreaker, CircuitState, CircuitBreakerConfig,
    RiskManager, RiskLimits
)
from arbitrage.engine.models import Opportunity, DepthInfo


def create_test_opportunity(
    symbol: str = "BTC/USDT",
    buy_venue: str = "binance",
    sell_venue: str = "coinbase",
    buy_price: float = 50000.0,
    sell_price: float = 50100.0,
    qty: float = 0.1,
    net_spread_bps: float = 10.0
) -> Opportunity:
    """Helper to create test opportunity."""
    notional = qty * buy_price
    return Opportunity(
        symbol=symbol,
        buy_venue=buy_venue,
        sell_venue=sell_venue,
        buy_price=buy_price,
        sell_price=sell_price,
        gross_spread_bps=20.0,
        net_spread_bps=net_spread_bps,
        executable_qty=qty,
        executable_notional_usd=notional,
        buy_depth=DepthInfo(level=1, price=buy_price, cumulative_qty=qty, cumulative_notional_usd=notional),
        sell_depth=DepthInfo(level=1, price=sell_price, cumulative_qty=qty, cumulative_notional_usd=notional),
        timestamp=int(time.time() * 1000)
    )


class TestCircuitBreaker:
    """Test circuit breaker functionality."""

    def test_initial_state_closed(self):
        """Test that circuit breaker starts in CLOSED state."""
        cb = CircuitBreaker("binance")
        assert cb.state == CircuitState.CLOSED
        assert cb.is_available() is True

    def test_failure_threshold_opens_circuit(self):
        """Test that circuit opens after failure threshold."""
        config = CircuitBreakerConfig(failure_threshold=3, window_sec=60)
        cb = CircuitBreaker("binance", config)

        # Record failures
        for i in range(3):
            cb.record_failure()

        assert cb.state == CircuitState.OPEN
        assert cb.is_available() is False

    def test_failures_outside_window_dont_count(self):
        """Test that old failures outside window don't count."""
        config = CircuitBreakerConfig(failure_threshold=3, window_sec=1)
        cb = CircuitBreaker("binance", config)

        # Record 2 failures
        cb.record_failure()
        cb.record_failure()

        # Wait for window to expire
        time.sleep(1.1)

        # Record 1 more failure - should not open (old ones expired)
        cb.record_failure()

        assert cb.state == CircuitState.CLOSED

    def test_success_in_half_open_closes_circuit(self):
        """Test that success in HALF_OPEN state closes circuit."""
        config = CircuitBreakerConfig(failure_threshold=2, timeout_sec=1)
        cb = CircuitBreaker("binance", config)

        # Open the circuit
        cb.record_failure()
        cb.record_failure()
        assert cb.state == CircuitState.OPEN

        # Wait for timeout
        time.sleep(1.1)

        # Check availability transitions to HALF_OPEN
        assert cb.is_available() is True
        assert cb.state == CircuitState.HALF_OPEN

        # Record success should close
        cb.record_success()
        assert cb.state == CircuitState.CLOSED

    def test_failure_in_half_open_reopens_circuit(self):
        """Test that failure in HALF_OPEN state reopens circuit."""
        config = CircuitBreakerConfig(failure_threshold=2, timeout_sec=1)
        cb = CircuitBreaker("binance", config)

        # Open the circuit
        cb.record_failure()
        cb.record_failure()

        # Wait for timeout
        time.sleep(1.1)

        # Transition to HALF_OPEN
        assert cb.is_available() is True
        assert cb.state == CircuitState.HALF_OPEN

        # Record failure should reopen
        cb.record_failure()
        assert cb.state == CircuitState.OPEN

    def test_manual_reset(self):
        """Test manual circuit breaker reset."""
        cb = CircuitBreaker("binance")

        # Open the circuit
        cb.record_failure()
        cb.record_failure()
        cb.record_failure()
        assert cb.state == CircuitState.OPEN

        # Manual reset
        cb.reset()
        assert cb.state == CircuitState.CLOSED
        assert len(cb.failures) == 0


class TestRiskManager:
    """Test risk manager functionality."""

    def test_check_trade_notional_limit(self):
        """Test trade notional limit enforcement."""
        limits = RiskLimits(max_trade_notional_usd=5000.0)
        rm = RiskManager(limits)

        # Small trade - should pass
        opp_small = create_test_opportunity(qty=0.05)  # $2500
        allowed, reason = rm.check_trade_allowed(opp_small)
        assert allowed is True

        # Large trade - should fail
        opp_large = create_test_opportunity(qty=0.2)  # $10000
        allowed, reason = rm.check_trade_allowed(opp_large)
        assert allowed is False
        assert "notional" in reason.lower()

    def test_check_total_open_risk_limit(self):
        """Test total open risk limit enforcement."""
        limits = RiskLimits(max_open_risk_usd=10000.0, max_trade_notional_usd=6000.0)
        rm = RiskManager(limits)

        # First trade - should pass
        opp1 = create_test_opportunity(qty=0.1)  # $5000
        rm.record_open_position(opp1.buy_venue, opp1.sell_venue, opp1.executable_notional_usd)

        # Second trade would exceed total limit
        opp2 = create_test_opportunity(qty=0.12)  # $6000
        allowed, reason = rm.check_trade_allowed(opp2)
        assert allowed is False
        assert "open risk" in reason.lower()

    def test_check_venue_exposure_limit(self):
        """Test per-venue exposure limit enforcement."""
        limits = RiskLimits(
            max_venue_exposure_usd=6000.0,
            max_trade_notional_usd=5000.0,
            max_open_risk_usd=20000.0
        )
        rm = RiskManager(limits)

        # First trade on binance
        opp1 = create_test_opportunity(buy_venue="binance", qty=0.08)  # $4000
        rm.record_open_position(opp1.buy_venue, opp1.sell_venue, opp1.executable_notional_usd)

        # Second trade on binance would exceed venue limit
        opp2 = create_test_opportunity(buy_venue="binance", qty=0.06)  # $3000 (total $7000)
        allowed, reason = rm.check_trade_allowed(opp2)
        assert allowed is False
        assert "binance" in reason.lower() and "exposure" in reason.lower()

    def test_circuit_breaker_blocks_trade(self):
        """Test that open circuit breaker blocks trades."""
        rm = RiskManager()

        # Open circuit breaker for binance
        cb = rm.get_circuit_breaker("binance")
        cb.record_failure()
        cb.record_failure()
        cb.record_failure()

        # Trade should be blocked
        opp = create_test_opportunity(buy_venue="binance")
        allowed, reason = rm.check_trade_allowed(opp)
        assert allowed is False
        assert "circuit breaker" in reason.lower()

    def test_price_sanity_check(self):
        """Test price sanity checking."""
        limits = RiskLimits(limit_basis_bps=100.0)  # 1% deviation limit
        rm = RiskManager(limits)

        # Build price history
        for i in range(10):
            rm.update_mid_price("BTC/USDT", 50000.0)

        # Normal price should pass
        assert rm.check_price_sanity("BTC/USDT", 50100.0) is True

        # Price with large deviation should fail
        assert rm.check_price_sanity("BTC/USDT", 55000.0) is False  # 10% deviation

    def test_price_sanity_no_history(self):
        """Test that price sanity passes when no history exists."""
        rm = RiskManager()

        # Should accept any price when no history
        assert rm.check_price_sanity("BTC/USDT", 50000.0) is True
        assert rm.check_price_sanity("BTC/USDT", 1000000.0) is True

    def test_position_tracking(self):
        """Test position recording and release."""
        rm = RiskManager()

        # Record position
        rm.record_open_position("binance", "coinbase", 5000.0)
        assert rm.total_open_risk == 5000.0
        assert rm.open_positions["binance"] == 5000.0
        assert rm.open_positions["coinbase"] == 5000.0

        # Record another position
        rm.record_open_position("binance", "kraken", 3000.0)
        assert rm.total_open_risk == 8000.0
        assert rm.open_positions["binance"] == 8000.0  # binance used twice

        # Release first position
        rm.release_position("binance", "coinbase", 5000.0)
        assert rm.total_open_risk == 3000.0
        assert rm.open_positions["binance"] == 3000.0
        assert rm.open_positions["coinbase"] == 0.0

    def test_mid_price_history_lookback(self):
        """Test that mid price history respects lookback limit."""
        limits = RiskLimits(mid_price_lookback=5)
        rm = RiskManager(limits)

        # Add more prices than lookback
        for i in range(10):
            rm.update_mid_price("BTC/USDT", 50000.0 + i * 100)

        # Should only keep last 5
        assert len(rm.mid_price_history["BTC/USDT"]) == 5


class TestRiskIntegration:
    """Integration tests for risk management."""

    def test_full_trade_lifecycle(self):
        """Test full trade lifecycle with risk management."""
        limits = RiskLimits(
            max_trade_notional_usd=10000.0,
            max_open_risk_usd=20000.0,
            max_venue_exposure_usd=15000.0
        )
        rm = RiskManager(limits)

        # Update price history
        for _ in range(5):
            rm.update_mid_price("BTC/USDT", 50000.0)

        # Create opportunity
        opp = create_test_opportunity(qty=0.1)  # $5000

        # Check if allowed
        allowed, reason = rm.check_trade_allowed(opp)
        assert allowed is True

        # Record position
        rm.record_open_position(opp.buy_venue, opp.sell_venue, opp.executable_notional_usd)

        # Try same trade again - should still be allowed (under limits)
        allowed, reason = rm.check_trade_allowed(opp)
        assert allowed is True

        # Record second position
        rm.record_open_position(opp.buy_venue, opp.sell_venue, opp.executable_notional_usd)

        # Release positions
        rm.release_position(opp.buy_venue, opp.sell_venue, opp.executable_notional_usd)
        rm.release_position(opp.buy_venue, opp.sell_venue, opp.executable_notional_usd)

        assert rm.total_open_risk == 0.0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
