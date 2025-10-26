"""
Unit tests for fee management and spread calculations.

Tests fee loading, environment variable overrides, and net spread calculations.
"""
import os
import json
import tempfile
import pytest
from pathlib import Path

from arbitrage.engine.fees import FeeManager, net_spread_bps, get_fee_manager
from arbitrage.engine.models import FeeConfig


class TestFeeConfig:
    """Test FeeConfig Pydantic model."""

    def test_valid_fee_config(self):
        """Test creating a valid FeeConfig."""
        config = FeeConfig(maker_fee_bps=2.0, taker_fee_bps=4.0)
        assert config.maker_fee_bps == 2.0
        assert config.taker_fee_bps == 4.0
        assert config.get_maker_fee_rate() == 0.0002
        assert config.get_taker_fee_rate() == 0.0004

    def test_fee_config_validation(self):
        """Test FeeConfig validation."""
        # Negative fees should fail
        with pytest.raises(Exception):
            FeeConfig(maker_fee_bps=-1.0, taker_fee_bps=4.0)

        # Fees > 1000 bps (10%) should fail
        with pytest.raises(Exception):
            FeeConfig(maker_fee_bps=2.0, taker_fee_bps=1001.0)

    def test_fee_config_immutable(self):
        """Test that FeeConfig is frozen (immutable)."""
        config = FeeConfig(maker_fee_bps=2.0, taker_fee_bps=4.0)
        with pytest.raises(Exception):
            config.maker_fee_bps = 5.0


class TestFeeManager:
    """Test FeeManager class."""

    def test_default_fees(self):
        """Test that default fees are loaded correctly."""
        fm = FeeManager(config_path="/nonexistent/path.json")

        # Should fall back to defaults
        assert fm.get_maker_fee_bps("binance") == 2.0
        assert fm.get_taker_fee_bps("binance") == 4.0
        assert fm.get_maker_fee_bps("coinbase") == 40.0
        assert fm.get_taker_fee_bps("coinbase") == 50.0
        assert fm.get_maker_fee_bps("kraken") == 16.0
        assert fm.get_taker_fee_bps("kraken") == 26.0

    def test_load_from_config_file(self):
        """Test loading fees from JSON config file."""
        # Create temporary config file
        with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
            config_data = {
                "binance": {"maker_fee_bps": 1.0, "taker_fee_bps": 3.0},
                "coinbase": {"maker_fee_bps": 30.0, "taker_fee_bps": 40.0}
            }
            json.dump(config_data, f)
            config_path = f.name

        try:
            fm = FeeManager(config_path=config_path)

            assert fm.get_maker_fee_bps("binance") == 1.0
            assert fm.get_taker_fee_bps("binance") == 3.0
            assert fm.get_maker_fee_bps("coinbase") == 30.0
            assert fm.get_taker_fee_bps("coinbase") == 40.0

        finally:
            os.unlink(config_path)

    def test_env_variable_override(self):
        """Test that environment variables override config file."""
        # Set environment variables
        os.environ["BINANCE_MAKER_FEE_BPS"] = "10.0"
        os.environ["BINANCE_TAKER_FEE_BPS"] = "20.0"

        try:
            fm = FeeManager(config_path="/nonexistent/path.json")

            assert fm.get_maker_fee_bps("binance") == 10.0
            assert fm.get_taker_fee_bps("binance") == 20.0

        finally:
            del os.environ["BINANCE_MAKER_FEE_BPS"]
            del os.environ["BINANCE_TAKER_FEE_BPS"]

    def test_unknown_venue(self):
        """Test that unknown venue raises KeyError."""
        fm = FeeManager(config_path="/nonexistent/path.json")

        with pytest.raises(KeyError):
            fm.get_fee_config("unknown_exchange")

    def test_case_insensitive_venue(self):
        """Test that venue names are case-insensitive."""
        fm = FeeManager(config_path="/nonexistent/path.json")

        assert fm.get_maker_fee_bps("BINANCE") == 2.0
        assert fm.get_maker_fee_bps("Binance") == 2.0
        assert fm.get_maker_fee_bps("binance") == 2.0


class TestNetSpreadCalculation:
    """Test net spread calculation logic."""

    def test_positive_spread_with_fees(self):
        """Test positive spread after fees."""
        fm = FeeManager(config_path="/nonexistent/path.json")

        # Buy at $50,000 on Binance, sell at $50,100 on Coinbase
        # Gross spread: (50100/50000 - 1) * 10000 = 20 bps
        # Binance taker: 4 bps, Coinbase taker: 50 bps, Slippage: 5*2 = 10 bps
        # Net spread: 20 - 4 - 50 - 10 = -44 bps (unprofitable)

        gross, net = fm.net_spread_bps(
            buy_venue="binance",
            sell_venue="coinbase",
            buy_price=50000.0,
            sell_price=50100.0,
            slippage_bps=5.0
        )

        assert gross == pytest.approx(20.0, abs=0.01)
        assert net == pytest.approx(-44.0, abs=0.01)

    def test_large_positive_spread(self):
        """Test large positive spread that remains profitable after fees."""
        fm = FeeManager(config_path="/nonexistent/path.json")

        # Buy at $50,000 on Binance, sell at $51,000 on Coinbase
        # Gross spread: (51000/50000 - 1) * 10000 = 200 bps
        # Fees + slippage: 4 + 50 + 10 = 64 bps
        # Net spread: 200 - 64 = 136 bps

        gross, net = fm.net_spread_bps(
            buy_venue="binance",
            sell_venue="coinbase",
            buy_price=50000.0,
            sell_price=51000.0,
            slippage_bps=5.0
        )

        assert gross == pytest.approx(200.0, abs=0.01)
        assert net == pytest.approx(136.0, abs=0.01)

    def test_zero_spread(self):
        """Test zero spread (same price on both venues)."""
        fm = FeeManager(config_path="/nonexistent/path.json")

        gross, net = fm.net_spread_bps(
            buy_venue="binance",
            sell_venue="coinbase",
            buy_price=50000.0,
            sell_price=50000.0,
            slippage_bps=5.0
        )

        assert gross == pytest.approx(0.0, abs=0.01)
        # Net will be negative due to fees
        assert net < 0

    def test_negative_spread(self):
        """Test negative spread (sell price < buy price)."""
        fm = FeeManager(config_path="/nonexistent/path.json")

        # Buy at $50,000, sell at $49,000 (obvious loss)
        gross, net = fm.net_spread_bps(
            buy_venue="binance",
            sell_venue="coinbase",
            buy_price=50000.0,
            sell_price=49000.0,
            slippage_bps=5.0
        )

        assert gross < 0
        assert net < gross  # Net is even worse due to fees

    def test_maker_vs_taker_fees(self):
        """Test difference between maker and taker fees."""
        fm = FeeManager(config_path="/nonexistent/path.json")

        gross_taker, net_taker = fm.net_spread_bps(
            buy_venue="binance",
            sell_venue="coinbase",
            buy_price=50000.0,
            sell_price=50100.0,
            slippage_bps=5.0,
            use_maker_fees=False
        )

        gross_maker, net_maker = fm.net_spread_bps(
            buy_venue="binance",
            sell_venue="coinbase",
            buy_price=50000.0,
            sell_price=50100.0,
            slippage_bps=5.0,
            use_maker_fees=True
        )

        # Gross should be the same
        assert gross_taker == gross_maker

        # Net with maker fees should be better (lower fees)
        assert net_maker > net_taker

    def test_slippage_impact(self):
        """Test impact of different slippage assumptions."""
        fm = FeeManager(config_path="/nonexistent/path.json")

        _, net_low_slippage = fm.net_spread_bps(
            buy_venue="binance",
            sell_venue="coinbase",
            buy_price=50000.0,
            sell_price=50100.0,
            slippage_bps=1.0
        )

        _, net_high_slippage = fm.net_spread_bps(
            buy_venue="binance",
            sell_venue="coinbase",
            buy_price=50000.0,
            sell_price=50100.0,
            slippage_bps=10.0
        )

        # Higher slippage should result in lower net spread
        assert net_low_slippage > net_high_slippage
        # Difference should be 2 * (10 - 1) = 18 bps
        assert abs((net_low_slippage - net_high_slippage) - 18.0) < 0.01

    def test_convenience_function(self):
        """Test the global net_spread_bps convenience function."""
        gross, net = net_spread_bps(
            buy_venue="binance",
            sell_venue="coinbase",
            buy_price=50000.0,
            sell_price=50100.0,
            slippage_bps=5.0
        )

        # Should produce same results as using FeeManager directly
        assert gross == pytest.approx(20.0, abs=0.01)
        assert net == pytest.approx(-44.0, abs=0.01)


class TestEdgeCases:
    """Test edge cases and error handling."""

    def test_very_small_prices(self):
        """Test with very small price values."""
        fm = FeeManager(config_path="/nonexistent/path.json")

        gross, net = fm.net_spread_bps(
            buy_venue="binance",
            sell_venue="coinbase",
            buy_price=0.0001,
            sell_price=0.00011,
            slippage_bps=5.0
        )

        # Spread calculation should still work correctly
        assert gross == pytest.approx(1000.0, abs=0.1)  # 10% spread

    def test_very_large_prices(self):
        """Test with very large price values."""
        fm = FeeManager(config_path="/nonexistent/path.json")

        gross, net = fm.net_spread_bps(
            buy_venue="binance",
            sell_venue="coinbase",
            buy_price=1000000.0,
            sell_price=1001000.0,
            slippage_bps=5.0
        )

        # Spread calculation should still work correctly
        assert gross == pytest.approx(100.0, abs=0.1)  # 1% spread


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
