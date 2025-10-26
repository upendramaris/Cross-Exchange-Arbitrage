"""
Unit tests for arbitrage opportunity detection.

Tests opportunity finding, filtering, depth validation, and edge cases.
"""
import pytest
import time

from arbitrage.engine.models import Tick, Opportunity
from arbitrage.engine.signals import find_opportunities, filter_opportunities_by_risk
from arbitrage.engine.fees import FeeManager


def create_test_tick(
    venue: str,
    symbol: str = "BTC/USDT",
    bid: float = 50000.0,
    ask: float = 50001.0,
    qty: float = 1.0,
    ts_offset_ms: int = 0
) -> Tick:
    """Helper to create a test tick."""
    return Tick(
        venue=venue,
        symbol=symbol,
        bid=bid,
        ask=ask,
        bid_qty_L1=qty,
        bid_qty_L2=qty * 2,
        bid_qty_L3=qty * 3,
        ask_qty_L1=qty,
        ask_qty_L2=qty * 2,
        ask_qty_L3=qty * 3,
        ts=int(time.time() * 1000) + ts_offset_ms
    )


class TestBasicOpportunityDetection:
    """Test basic opportunity detection scenarios."""

    def test_no_opportunities_single_venue(self):
        """Test that no opportunities are found with a single venue."""
        ticks = {
            "BTC/USDT": [
                create_test_tick(venue="binance", bid=50000, ask=50001)
            ]
        }

        opportunities = find_opportunities(ticks)
        assert len(opportunities) == 0

    def test_no_opportunities_same_prices(self):
        """Test that no opportunities found when prices are identical."""
        ticks = {
            "BTC/USDT": [
                create_test_tick(venue="binance", bid=50000, ask=50001),
                create_test_tick(venue="coinbase", bid=50000, ask=50001)
            ]
        }

        opportunities = find_opportunities(ticks, min_net_spread_bps=5.0)
        assert len(opportunities) == 0

    def test_simple_opportunity(self):
        """Test detecting a simple profitable opportunity."""
        ticks = {
            "BTC/USDT": [
                # Binance: cheaper to buy
                create_test_tick(venue="binance", bid=50000, ask=50001, qty=2.0),
                # Coinbase: higher to sell
                create_test_tick(venue="coinbase", bid=50500, ask=50501, qty=2.0)
            ]
        }

        # With large spread, should find opportunity: buy Binance, sell Coinbase
        opportunities = find_opportunities(
            ticks,
            target_notional_usd=1000.0,
            min_gross_spread_bps=50.0,
            min_net_spread_bps=10.0
        )

        assert len(opportunities) >= 1

        # Check the top opportunity
        opp = opportunities[0]
        assert opp.buy_venue == "binance"
        assert opp.sell_venue == "coinbase"
        assert opp.buy_price == 50001.0  # Buy at ask
        assert opp.sell_price == 50500.0  # Sell at bid
        assert opp.gross_spread_bps > 50.0
        assert opp.net_spread_bps > 0

    def test_multiple_symbols(self):
        """Test detecting opportunities across multiple symbols."""
        ticks = {
            "BTC/USDT": [
                create_test_tick(venue="binance", symbol="BTC/USDT", bid=50000, ask=50001, qty=2.0),
                create_test_tick(venue="coinbase", symbol="BTC/USDT", bid=50500, ask=50501, qty=2.0)
            ],
            "ETH/USDT": [
                create_test_tick(venue="binance", symbol="ETH/USDT", bid=3000, ask=3001, qty=10.0),
                create_test_tick(venue="coinbase", symbol="ETH/USDT", bid=3050, ask=3051, qty=10.0)
            ]
        }

        opportunities = find_opportunities(
            ticks,
            min_gross_spread_bps=50.0,
            min_net_spread_bps=10.0
        )

        # Should find opportunities for both symbols
        assert len(opportunities) >= 2
        symbols_found = {opp.symbol for opp in opportunities}
        assert "BTC/USDT" in symbols_found
        assert "ETH/USDT" in symbols_found


class TestSpreadFiltering:
    """Test spread threshold filtering."""

    def test_min_gross_spread_filter(self):
        """Test that opportunities below min_gross_spread are filtered."""
        ticks = {
            "BTC/USDT": [
                create_test_tick(venue="binance", bid=50000, ask=50001, qty=2.0),
                # Very small spread (only 0.02% = 2 bps gross)
                create_test_tick(venue="coinbase", bid=50010, ask=50011, qty=2.0)
            ]
        }

        # Require min 50 bps gross spread - should find nothing
        opportunities = find_opportunities(
            ticks,
            min_gross_spread_bps=50.0,
            min_net_spread_bps=5.0
        )

        assert len(opportunities) == 0

    def test_min_net_spread_filter(self):
        """Test that opportunities below min_net_spread are filtered."""
        ticks = {
            "BTC/USDT": [
                create_test_tick(venue="binance", bid=50000, ask=50001, qty=2.0),
                # Small spread that becomes negative after fees
                create_test_tick(venue="coinbase", bid=50030, ask=50031, qty=2.0)
            ]
        }

        # Gross spread ~6 bps, but net will be negative due to fees (Coinbase 50bps)
        opportunities = find_opportunities(
            ticks,
            min_gross_spread_bps=5.0,
            min_net_spread_bps=5.0
        )

        assert len(opportunities) == 0


class TestDepthValidation:
    """Test depth checking and quantity calculations."""

    def test_insufficient_depth(self):
        """Test that insufficient depth prevents opportunity creation."""
        ticks = {
            "BTC/USDT": [
                # Very small quantity available
                create_test_tick(venue="binance", bid=50000, ask=50001, qty=0.001),
                create_test_tick(venue="coinbase", bid=50500, ask=50501, qty=0.001)
            ]
        }

        # Request $10,000 notional - insufficient depth
        opportunities = find_opportunities(
            ticks,
            target_notional_usd=10000.0,
            min_gross_spread_bps=50.0,
            min_net_spread_bps=10.0
        )

        assert len(opportunities) == 0

    def test_depth_level_selection(self):
        """Test that correct depth level is selected."""
        ticks = {
            "BTC/USDT": [
                create_test_tick(venue="binance", bid=50000, ask=50001, qty=0.1),
                create_test_tick(venue="coinbase", bid=50500, ask=50501, qty=0.1)
            ]
        }

        # Target $1000 = 0.02 BTC at $50,001 - should use L1
        # L1 = 0.1, L2 = 0.2, L3 = 0.3
        opportunities = find_opportunities(
            ticks,
            target_notional_usd=1000.0,
            min_gross_spread_bps=50.0,
            min_net_spread_bps=10.0
        )

        if len(opportunities) > 0:
            opp = opportunities[0]
            assert opp.buy_depth.level == 1
            assert opp.sell_depth.level == 1

    def test_executable_quantity_calculation(self):
        """Test that executable quantity is correctly calculated."""
        ticks = {
            "BTC/USDT": [
                create_test_tick(venue="binance", bid=50000, ask=50001, qty=5.0),
                create_test_tick(venue="coinbase", bid=50500, ask=50501, qty=5.0)
            ]
        }

        opportunities = find_opportunities(
            ticks,
            target_notional_usd=50000.0,  # ~1 BTC
            min_gross_spread_bps=50.0,
            min_net_spread_bps=10.0
        )

        if len(opportunities) > 0:
            opp = opportunities[0]
            # Should have meaningful executable quantity
            assert opp.executable_qty > 0
            assert opp.executable_notional_usd > 0
            # Quantity should not exceed available depth
            assert opp.executable_qty <= 5.0  # L1 depth


class TestStaleTickFiltering:
    """Test filtering of stale ticks."""

    def test_stale_ticks_filtered(self):
        """Test that stale ticks are filtered out."""
        ticks = {
            "BTC/USDT": [
                # Fresh tick
                create_test_tick(venue="binance", bid=50000, ask=50001, qty=2.0, ts_offset_ms=0),
                # Stale tick (10 seconds old)
                create_test_tick(venue="coinbase", bid=50500, ask=50501, qty=2.0, ts_offset_ms=-10000)
            ]
        }

        # Default stale threshold is 5000ms
        opportunities = find_opportunities(ticks, stale_threshold_ms=5000)

        # Should find no opportunities because one tick is stale
        assert len(opportunities) == 0

    def test_fresh_ticks_accepted(self):
        """Test that fresh ticks are accepted."""
        ticks = {
            "BTC/USDT": [
                create_test_tick(venue="binance", bid=50000, ask=50001, qty=2.0, ts_offset_ms=-1000),
                create_test_tick(venue="coinbase", bid=50500, ask=50501, qty=2.0, ts_offset_ms=-1000)
            ]
        }

        opportunities = find_opportunities(
            ticks,
            stale_threshold_ms=5000,
            min_gross_spread_bps=50.0,
            min_net_spread_bps=10.0
        )

        # Should find opportunities with fresh ticks
        assert len(opportunities) >= 1


class TestOpportunitySorting:
    """Test opportunity sorting and limiting."""

    def test_sorted_by_net_spread(self):
        """Test that opportunities are sorted by net_spread_bps descending."""
        ticks = {
            "BTC/USDT": [
                create_test_tick(venue="binance", bid=50000, ask=50001, qty=5.0),
                create_test_tick(venue="coinbase", bid=50300, ask=50301, qty=5.0),  # Medium spread
                create_test_tick(venue="kraken", bid=50600, ask=50601, qty=5.0)     # Large spread
            ]
        }

        opportunities = find_opportunities(
            ticks,
            min_gross_spread_bps=10.0,
            min_net_spread_bps=1.0
        )

        # Should be sorted by net spread descending
        for i in range(len(opportunities) - 1):
            assert opportunities[i].net_spread_bps >= opportunities[i + 1].net_spread_bps

    def test_max_opportunities_limit(self):
        """Test that max_opportunities parameter works."""
        # Create many venue pairs
        venues = ["binance", "coinbase", "kraken", "venue4", "venue5"]
        ticks = {
            "BTC/USDT": [
                create_test_tick(venue=venue, bid=50000 + i*100, ask=50001 + i*100, qty=5.0)
                for i, venue in enumerate(venues)
            ]
        }

        opportunities = find_opportunities(
            ticks,
            max_opportunities=3,
            min_gross_spread_bps=1.0,
            min_net_spread_bps=-100.0  # Accept all to test limiting
        )

        # Should limit to max_opportunities
        assert len(opportunities) <= 3


class TestRiskFiltering:
    """Test risk-based filtering of opportunities."""

    def test_circuit_breaker_for_extreme_spreads(self):
        """Test that unrealistic spreads are filtered out."""
        opportunities = [
            Opportunity(
                symbol="BTC/USDT",
                buy_venue="binance",
                sell_venue="coinbase",
                buy_price=50000.0,
                sell_price=55000.0,  # 10% spread - unrealistic
                gross_spread_bps=1000.0,
                net_spread_bps=900.0,
                executable_qty=1.0,
                executable_notional_usd=50000.0,
                buy_depth=pytest.mock.ANY,
                sell_depth=pytest.mock.ANY,
                timestamp=int(time.time() * 1000)
            )
        ]

        # Filter with circuit breaker at 500 bps (5%)
        filtered = filter_opportunities_by_risk(
            opportunities,
            max_spread_circuit_breaker_bps=500.0
        )

        # Should filter out the extreme spread
        assert len(filtered) == 0

    def test_venue_exposure_limits(self):
        """Test that venue exposure limits are enforced."""
        # Create two opportunities on the same venue
        opportunities = [
            Opportunity(
                symbol="BTC/USDT",
                buy_venue="binance",
                sell_venue="coinbase",
                buy_price=50000.0,
                sell_price=50100.0,
                gross_spread_bps=20.0,
                net_spread_bps=10.0,
                executable_qty=0.2,
                executable_notional_usd=10000.0,
                buy_depth=pytest.mock.ANY,
                sell_depth=pytest.mock.ANY,
                timestamp=int(time.time() * 1000)
            ),
            Opportunity(
                symbol="ETH/USDT",
                buy_venue="binance",  # Same buy venue
                sell_venue="kraken",
                buy_price=3000.0,
                sell_price=3030.0,
                gross_spread_bps=100.0,
                net_spread_bps=50.0,
                executable_qty=3.0,
                executable_notional_usd=9000.0,
                buy_depth=pytest.mock.ANY,
                sell_depth=pytest.mock.ANY,
                timestamp=int(time.time() * 1000)
            )
        ]

        # Both opportunities use Binance for buying (total $19k)
        # Set limit to $10k per venue
        filtered = filter_opportunities_by_risk(
            opportunities,
            max_notional_per_venue=10000.0
        )

        # Should only accept the first one (better net spread would go first if sorted)
        assert len(filtered) == 1


class TestEdgeCases:
    """Test edge cases and error handling."""

    def test_empty_ticks(self):
        """Test with empty tick dictionary."""
        opportunities = find_opportunities({})
        assert len(opportunities) == 0

    def test_missing_symbol_in_ticks(self):
        """Test with symbol that has no ticks."""
        ticks = {"BTC/USDT": []}
        opportunities = find_opportunities(ticks)
        assert len(opportunities) == 0

    def test_inverted_market_rejected(self):
        """Test that inverted markets (bid > ask) are rejected by Tick model."""
        with pytest.raises(Exception):
            # This should fail validation
            create_test_tick(venue="binance", bid=50001, ask=50000)

    def test_negative_quantities_rejected(self):
        """Test that negative quantities are rejected by Tick model."""
        with pytest.raises(Exception):
            Tick(
                venue="binance",
                symbol="BTC/USDT",
                bid=50000.0,
                ask=50001.0,
                bid_qty_L1=-1.0,  # Invalid
                bid_qty_L2=2.0,
                bid_qty_L3=3.0,
                ask_qty_L1=1.0,
                ask_qty_L2=2.0,
                ask_qty_L3=3.0,
                ts=int(time.time() * 1000)
            )

    def test_cumulative_depth_validation(self):
        """Test that cumulative depth must be monotonically increasing."""
        with pytest.raises(Exception):
            # L2 < L1 should fail validation
            Tick(
                venue="binance",
                symbol="BTC/USDT",
                bid=50000.0,
                ask=50001.0,
                bid_qty_L1=2.0,
                bid_qty_L2=1.0,  # Invalid: L2 should be >= L1
                bid_qty_L3=3.0,
                ask_qty_L1=1.0,
                ask_qty_L2=2.0,
                ask_qty_L3=3.0,
                ts=int(time.time() * 1000)
            )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
