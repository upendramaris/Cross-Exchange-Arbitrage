"""
Unit tests for spread calculation with fees and slippage.

Tests cover boundary cases:
- Zero spread
- Spread exactly equal to fees
- Spread exactly equal to fees + slippage
- Negative spread after fees
- Very small spreads (precision)
- Very large spreads
- Asymmetric fees
"""

import pytest
from decimal import Decimal
from arbitrage.engine.fees import FeeManager
from arbitrage.engine.models import FeeConfig


class TestGrossSpread:
    """Test gross spread calculation (before fees/slippage)."""

    def test_zero_spread(self):
        """When bid == ask, gross spread should be 0."""
        buy_price = 50000.0
        sell_price = 50000.0
        gross_spread_bps = ((sell_price - buy_price) / buy_price) * 10000
        assert gross_spread_bps == 0.0

    def test_positive_spread(self):
        """Normal arbitrage opportunity."""
        buy_price = 50000.0
        sell_price = 50100.0  # $100 spread
        gross_spread_bps = ((sell_price - buy_price) / buy_price) * 10000
        assert abs(gross_spread_bps - 20.0) < 0.01  # 20 bps = 0.2%

    def test_negative_spread(self):
        """When buy > sell (no opportunity)."""
        buy_price = 50100.0
        sell_price = 50000.0
        gross_spread_bps = ((sell_price - buy_price) / buy_price) * 10000
        assert gross_spread_bps < 0

    def test_small_spread_precision(self):
        """Test with very small spreads (1 cent on $50k)."""
        buy_price = 50000.00
        sell_price = 50000.01
        gross_spread_bps = ((sell_price - buy_price) / buy_price) * 10000
        expected_bps = (0.01 / 50000.0) * 10000
        assert abs(gross_spread_bps - expected_bps) < 0.0001

    def test_large_spread(self):
        """Test with unrealistically large spread."""
        buy_price = 50000.0
        sell_price = 51000.0  # $1000 spread (2%)
        gross_spread_bps = ((sell_price - buy_price) / buy_price) * 10000
        assert abs(gross_spread_bps - 200.0) < 0.01


class TestNetSpread:
    """Test net spread after fees and slippage."""

    @pytest.fixture
    def fee_manager(self):
        """FeeManager with known fees."""
        fees = {
            "binance": FeeConfig(maker_fee_bps=2.0, taker_fee_bps=4.0),
            "coinbase": FeeConfig(maker_fee_bps=40.0, taker_fee_bps=50.0),
            "kraken": FeeConfig(maker_fee_bps=16.0, taker_fee_bps=26.0),
        }
        return FeeManager(fees)

    def test_spread_exactly_equal_to_fees(self, fee_manager):
        """When gross spread == total fees, net spread should be ~0."""
        # Binance: 4 bps taker, Coinbase: 50 bps taker = 54 bps total
        buy_price = 50000.0
        sell_price = 50270.0  # 54 bps spread

        gross_spread_bps = ((sell_price - buy_price) / buy_price) * 10000
        assert abs(gross_spread_bps - 54.0) < 0.1

        net = fee_manager.compute_net_spread_bps(
            buy_price=buy_price,
            sell_price=sell_price,
            buy_venue="binance",
            sell_venue="coinbase",
            buy_side_is_taker=True,
            sell_side_is_taker=True,
            slippage_bps=0.0,
        )
        assert abs(net) < 0.1  # Near zero

    def test_spread_below_fees(self, fee_manager):
        """When gross spread < fees, net should be negative."""
        buy_price = 50000.0
        sell_price = 50100.0  # 20 bps

        net = fee_manager.compute_net_spread_bps(
            buy_price=buy_price,
            sell_price=sell_price,
            buy_venue="binance",
            sell_venue="coinbase",
            buy_side_is_taker=True,
            sell_side_is_taker=True,
            slippage_bps=0.0,
        )
        # Gross: 20 bps, Fees: 54 bps -> Net: -34 bps
        assert net < 0
        assert abs(net - (-34.0)) < 0.1

    def test_spread_with_slippage(self, fee_manager):
        """Include slippage in calculation."""
        buy_price = 50000.0
        sell_price = 50400.0  # 80 bps gross

        net = fee_manager.compute_net_spread_bps(
            buy_price=buy_price,
            sell_price=sell_price,
            buy_venue="binance",
            sell_venue="coinbase",
            buy_side_is_taker=True,
            sell_side_is_taker=True,
            slippage_bps=5.0,  # 5 bps per side
        )
        # Gross: 80 bps
        # Fees: 4 + 50 = 54 bps
        # Slippage: 5 + 5 = 10 bps
        # Net: 80 - 54 - 10 = 16 bps
        assert abs(net - 16.0) < 0.5

    def test_asymmetric_fees(self, fee_manager):
        """Different fee structures between venues."""
        buy_price = 50000.0
        sell_price = 50150.0  # 30 bps

        # Binance (low fee) -> Kraken (medium fee)
        net1 = fee_manager.compute_net_spread_bps(
            buy_price=buy_price,
            sell_price=sell_price,
            buy_venue="binance",
            sell_venue="kraken",
            buy_side_is_taker=True,
            sell_side_is_taker=True,
            slippage_bps=0.0,
        )
        # Fees: 4 + 26 = 30 bps -> Net ≈ 0

        # Coinbase (high fee) -> Binance (low fee)
        net2 = fee_manager.compute_net_spread_bps(
            buy_price=buy_price,
            sell_price=sell_price,
            buy_venue="coinbase",
            sell_venue="binance",
            buy_side_is_taker=True,
            sell_side_is_taker=True,
            slippage_bps=0.0,
        )
        # Fees: 50 + 4 = 54 bps -> Net ≈ -24 bps

        assert net1 > net2  # Lower fee path is more profitable
        assert abs(net1) < 1.0
        assert net2 < -20.0

    def test_maker_vs_taker_fees(self, fee_manager):
        """Maker fees should result in higher net spread."""
        buy_price = 50000.0
        sell_price = 50150.0

        # Both taker
        net_taker = fee_manager.compute_net_spread_bps(
            buy_price=buy_price,
            sell_price=sell_price,
            buy_venue="binance",
            sell_venue="kraken",
            buy_side_is_taker=True,
            sell_side_is_taker=True,
            slippage_bps=0.0,
        )

        # Both maker
        net_maker = fee_manager.compute_net_spread_bps(
            buy_price=buy_price,
            sell_price=sell_price,
            buy_venue="binance",
            sell_venue="kraken",
            buy_side_is_taker=False,
            sell_side_is_taker=False,
            slippage_bps=0.0,
        )

        assert net_maker > net_taker

    def test_boundary_at_minimum_threshold(self, fee_manager):
        """Test spread exactly at common minimum threshold (5 bps)."""
        # Need gross spread of: 5 bps (target) + 54 bps (fees) = 59 bps
        buy_price = 50000.0
        sell_price = 50295.0

        net = fee_manager.compute_net_spread_bps(
            buy_price=buy_price,
            sell_price=sell_price,
            buy_venue="binance",
            sell_venue="coinbase",
            buy_side_is_taker=True,
            sell_side_is_taker=True,
            slippage_bps=0.0,
        )
        assert abs(net - 5.0) < 0.5


class TestPrecisionAndEdgeCases:
    """Test numerical precision and edge cases."""

    @pytest.fixture
    def fee_manager(self):
        fees = {
            "binance": FeeConfig(maker_fee_bps=2.0, taker_fee_bps=4.0),
        }
        return FeeManager(fees)

    def test_very_small_prices(self, fee_manager):
        """Test with very small cryptocurrency prices (e.g., meme coins)."""
        buy_price = 0.0001
        sell_price = 0.00011

        gross_spread_bps = ((sell_price - buy_price) / buy_price) * 10000
        assert gross_spread_bps > 0

        net = fee_manager.compute_net_spread_bps(
            buy_price=buy_price,
            sell_price=sell_price,
            buy_venue="binance",
            sell_venue="binance",
            buy_side_is_taker=True,
            sell_side_is_taker=True,
            slippage_bps=0.0,
        )
        # Should handle small numbers without precision loss
        assert isinstance(net, float)

    def test_very_large_prices(self, fee_manager):
        """Test with very large prices (e.g., BTC in distant future)."""
        buy_price = 1_000_000.0
        sell_price = 1_001_000.0

        net = fee_manager.compute_net_spread_bps(
            buy_price=buy_price,
            sell_price=sell_price,
            buy_venue="binance",
            sell_venue="binance",
            buy_side_is_taker=True,
            sell_side_is_taker=True,
            slippage_bps=0.0,
        )
        # Gross: 100 bps, Fees: 8 bps -> Net: 92 bps
        assert abs(net - 92.0) < 1.0

    def test_floating_point_edge_case(self, fee_manager):
        """Test case that could trigger floating-point precision issues."""
        buy_price = 50000.123456789
        sell_price = 50150.987654321

        net = fee_manager.compute_net_spread_bps(
            buy_price=buy_price,
            sell_price=sell_price,
            buy_venue="binance",
            sell_venue="binance",
            buy_side_is_taker=True,
            sell_side_is_taker=True,
            slippage_bps=0.0,
        )
        # Should compute without overflow/underflow
        assert -1000 < net < 1000

    def test_zero_slippage(self, fee_manager):
        """Explicitly test zero slippage (default case)."""
        buy_price = 50000.0
        sell_price = 50100.0

        net_no_slippage = fee_manager.compute_net_spread_bps(
            buy_price=buy_price,
            sell_price=sell_price,
            buy_venue="binance",
            sell_venue="binance",
            buy_side_is_taker=True,
            sell_side_is_taker=True,
            slippage_bps=0.0,
        )

        net_with_slippage = fee_manager.compute_net_spread_bps(
            buy_price=buy_price,
            sell_price=sell_price,
            buy_venue="binance",
            sell_venue="binance",
            buy_side_is_taker=True,
            sell_side_is_taker=True,
            slippage_bps=5.0,
        )

        assert net_no_slippage > net_with_slippage
        assert abs((net_no_slippage - net_with_slippage) - 10.0) < 0.1


class TestFeeConfigValidation:
    """Test FeeConfig model validation."""

    def test_negative_fees_rejected(self):
        """Pydantic should reject negative fees."""
        with pytest.raises(ValueError):
            FeeConfig(maker_fee_bps=-1.0, taker_fee_bps=4.0)

    def test_zero_fees_allowed(self):
        """Zero fees should be valid (promotional tiers)."""
        fee = FeeConfig(maker_fee_bps=0.0, taker_fee_bps=0.0)
        assert fee.maker_fee_bps == 0.0

    def test_very_high_fees(self):
        """Test with unrealistically high fees (e.g., 10%)."""
        fee = FeeConfig(maker_fee_bps=1000.0, taker_fee_bps=1000.0)
        assert fee.taker_fee_bps == 1000.0

    def test_maker_higher_than_taker(self):
        """Unusual but valid: maker fee > taker fee."""
        fee = FeeConfig(maker_fee_bps=10.0, taker_fee_bps=5.0)
        assert fee.maker_fee_bps > fee.taker_fee_bps
