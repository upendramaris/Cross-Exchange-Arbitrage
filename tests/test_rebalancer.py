"""
Unit tests for inventory rebalancing.

Tests:
- Drift calculation across venues
- Threshold detection (above/below)
- Natural rebalancing opportunity detection
- Manual transfer recommendations
- Drift persistence tracking
- Cost-aware recommendations
"""

import pytest
import time
from unittest.mock import Mock, AsyncMock
from arbitrage.engine.rebalancer import InventoryRebalancer, DriftState
from arbitrage.engine.inventory import InventoryManager, AssetBalance
from arbitrage.engine.models import (
    Opportunity,
    DepthInfo,
    VenueAssetDrift,
    RebalanceStrategy,
)


class TestDriftCalculation:
    """Test drift calculation logic."""

    @pytest.fixture
    def inventory_mgr(self):
        """Mock inventory manager with balances."""
        mgr = Mock(spec=InventoryManager)
        mgr.balances = {
            "binance": {
                "BTC": AssetBalance(total=1.0, available=1.0, on_hold=0.0),
                "USDT": AssetBalance(total=100000.0, available=100000.0, on_hold=0.0),
            },
            "coinbase": {
                "BTC": AssetBalance(total=1.0, available=1.0, on_hold=0.0),
                "USDT": AssetBalance(total=100000.0, available=100000.0, on_hold=0.0),
            },
            "kraken": {
                "XBT": AssetBalance(total=1.0, available=1.0, on_hold=0.0),
                "USDT": AssetBalance(total=100000.0, available=100000.0, on_hold=0.0),
            },
        }
        return mgr

    def test_equal_distribution_no_drift(self, inventory_mgr):
        """Equal distribution across venues should show no drift."""
        rebalancer = InventoryRebalancer(
            inventory_mgr=inventory_mgr,
            lower_threshold_pct=20.0,
            upper_threshold_pct=50.0,
        )

        drift_by_asset = rebalancer.calculate_drift()

        # Check BTC drift (should be minimal)
        btc_drifts = drift_by_asset.get("BTC", [])
        assert len(btc_drifts) == 2  # Only Binance and Coinbase (XBT mapped separately)

        for drift in btc_drifts:
            # Ideal is 50% each (2 venues)
            assert abs(drift.drift_pct) < 1.0  # Very small drift

        # Check USDT drift
        usdt_drifts = drift_by_asset.get("USDT", [])
        assert len(usdt_drifts) == 3

        for drift in usdt_drifts:
            # Ideal is 33.33% each (3 venues)
            assert abs(drift.drift_pct) < 1.0

    def test_unequal_distribution_drift(self, inventory_mgr):
        """Unequal distribution should show drift."""
        # Set unequal BTC balances
        inventory_mgr.balances["binance"]["BTC"] = AssetBalance(
            total=2.0, available=2.0, on_hold=0.0
        )
        inventory_mgr.balances["coinbase"]["BTC"] = AssetBalance(
            total=0.5, available=0.5, on_hold=0.0
        )

        rebalancer = InventoryRebalancer(inventory_mgr=inventory_mgr)
        drift_by_asset = rebalancer.calculate_drift()

        btc_drifts = drift_by_asset.get("BTC", [])
        assert len(btc_drifts) == 2

        # Find binance and coinbase drifts
        binance_drift = next(d for d in btc_drifts if d.venue == "binance")
        coinbase_drift = next(d for d in btc_drifts if d.venue == "coinbase")

        # Binance has 2.0 / 2.5 = 80% (should be 50%)
        # Coinbase has 0.5 / 2.5 = 20% (should be 50%)
        assert binance_drift.drift_pct > 0  # Above ideal
        assert coinbase_drift.drift_pct < 0  # Below ideal

    def test_usd_conversion(self, inventory_mgr):
        """Test USD conversion for drift calculation."""
        inventory_mgr.balances["binance"]["BTC"] = AssetBalance(
            total=2.0, available=2.0, on_hold=0.0
        )
        inventory_mgr.balances["coinbase"]["BTC"] = AssetBalance(
            total=0.5, available=0.5, on_hold=0.0
        )

        rebalancer = InventoryRebalancer(
            inventory_mgr=inventory_mgr,
            asset_prices_usd={"BTC": 50000.0},
        )

        drift_by_asset = rebalancer.calculate_drift()
        btc_drifts = drift_by_asset.get("BTC", [])

        binance_drift = next(d for d in btc_drifts if d.venue == "binance")
        # Balance: 2.0 BTC * $50k = $100k
        assert abs(binance_drift.balance_usd - 100000.0) < 1.0


class TestThresholdDetection:
    """Test drift threshold detection."""

    @pytest.fixture
    def inventory_mgr(self):
        mgr = Mock(spec=InventoryManager)
        mgr.balances = {
            "binance": {
                "BTC": AssetBalance(total=3.0, available=3.0, on_hold=0.0),
            },
            "coinbase": {
                "BTC": AssetBalance(total=0.5, available=0.5, on_hold=0.0),
            },
        }
        return mgr

    def test_above_threshold_detection(self, inventory_mgr):
        """Detect when venue is above upper threshold."""
        rebalancer = InventoryRebalancer(
            inventory_mgr=inventory_mgr,
            lower_threshold_pct=20.0,
            upper_threshold_pct=20.0,  # Low threshold for testing
        )

        drift_by_asset = rebalancer.calculate_drift()
        outliers = rebalancer.identify_drift_outliers(drift_by_asset)

        assert "BTC" in outliers
        venues_above, venues_below = outliers["BTC"]

        # Binance has 3.0/3.5 = 85.7% (ideal is 50%)
        assert "binance" in venues_above
        assert "coinbase" in venues_below

    def test_below_threshold_detection(self, inventory_mgr):
        """Detect when venue is below lower threshold."""
        rebalancer = InventoryRebalancer(
            inventory_mgr=inventory_mgr,
            lower_threshold_pct=20.0,
            upper_threshold_pct=20.0,
        )

        drift_by_asset = rebalancer.calculate_drift()
        outliers = rebalancer.identify_drift_outliers(drift_by_asset)

        venues_above, venues_below = outliers["BTC"]

        # Coinbase has 0.5/3.5 = 14.3% (ideal is 50%)
        assert "coinbase" in venues_below

    def test_no_outliers_within_threshold(self):
        """No outliers when drift is within thresholds."""
        mgr = Mock(spec=InventoryManager)
        mgr.balances = {
            "binance": {"BTC": AssetBalance(total=1.0, available=1.0, on_hold=0.0)},
            "coinbase": {"BTC": AssetBalance(total=1.0, available=1.0, on_hold=0.0)},
        }

        rebalancer = InventoryRebalancer(
            inventory_mgr=mgr,
            lower_threshold_pct=20.0,
            upper_threshold_pct=20.0,
        )

        drift_by_asset = rebalancer.calculate_drift()
        outliers = rebalancer.identify_drift_outliers(drift_by_asset)

        # Equal distribution, no outliers
        assert len(outliers) == 0


class TestDriftStateTracking:
    """Test drift state persistence over time."""

    @pytest.fixture
    def inventory_mgr(self):
        mgr = Mock(spec=InventoryManager)
        mgr.balances = {
            "binance": {"BTC": AssetBalance(total=3.0, available=3.0, on_hold=0.0)},
            "coinbase": {"BTC": AssetBalance(total=0.5, available=0.5, on_hold=0.0)},
        }
        return mgr

    def test_drift_state_creation(self, inventory_mgr):
        """Test creation of new drift state."""
        rebalancer = InventoryRebalancer(
            inventory_mgr=inventory_mgr, upper_threshold_pct=20.0
        )

        drift_by_asset = rebalancer.calculate_drift()
        outliers = rebalancer.identify_drift_outliers(drift_by_asset)
        rebalancer.update_drift_states(outliers)

        assert "BTC" in rebalancer.drift_states
        state = rebalancer.drift_states["BTC"]
        assert "binance" in state.venues_above
        assert "coinbase" in state.venues_below
        assert state.first_exceeded_ts > 0

    def test_drift_state_persistence(self, inventory_mgr):
        """Test that drift state persists across checks."""
        rebalancer = InventoryRebalancer(
            inventory_mgr=inventory_mgr, upper_threshold_pct=20.0
        )

        # First check
        drift_by_asset = rebalancer.calculate_drift()
        outliers = rebalancer.identify_drift_outliers(drift_by_asset)
        rebalancer.update_drift_states(outliers)

        first_ts = rebalancer.drift_states["BTC"].first_exceeded_ts

        # Second check (simulate time passing)
        time.sleep(0.1)
        drift_by_asset = rebalancer.calculate_drift()
        outliers = rebalancer.identify_drift_outliers(drift_by_asset)
        rebalancer.update_drift_states(outliers)

        second_ts = rebalancer.drift_states["BTC"].first_exceeded_ts

        # Timestamp should not change (drift still exists)
        assert first_ts == second_ts

    def test_drift_state_removal(self):
        """Test removal of drift state when resolved."""
        mgr = Mock(spec=InventoryManager)
        # Start with drift
        mgr.balances = {
            "binance": {"BTC": AssetBalance(total=3.0, available=3.0, on_hold=0.0)},
            "coinbase": {"BTC": AssetBalance(total=0.5, available=0.5, on_hold=0.0)},
        }

        rebalancer = InventoryRebalancer(
            inventory_mgr=mgr, upper_threshold_pct=20.0
        )

        # Create drift state
        drift_by_asset = rebalancer.calculate_drift()
        outliers = rebalancer.identify_drift_outliers(drift_by_asset)
        rebalancer.update_drift_states(outliers)
        assert "BTC" in rebalancer.drift_states

        # Resolve drift (equal balances)
        mgr.balances = {
            "binance": {"BTC": AssetBalance(total=1.0, available=1.0, on_hold=0.0)},
            "coinbase": {"BTC": AssetBalance(total=1.0, available=1.0, on_hold=0.0)},
        }

        drift_by_asset = rebalancer.calculate_drift()
        outliers = rebalancer.identify_drift_outliers(drift_by_asset)
        rebalancer.update_drift_states(outliers)

        # Drift state should be removed
        assert "BTC" not in rebalancer.drift_states


class TestNaturalRebalancing:
    """Test natural rebalancing opportunity detection."""

    @pytest.fixture
    def inventory_mgr(self):
        mgr = Mock(spec=InventoryManager)
        mgr.balances = {
            "binance": {"BTC": AssetBalance(total=3.0, available=3.0, on_hold=0.0)},
            "coinbase": {"BTC": AssetBalance(total=0.5, available=0.5, on_hold=0.0)},
        }
        return mgr

    @pytest.fixture
    def rebalancer(self, inventory_mgr):
        rebalancer = InventoryRebalancer(
            inventory_mgr=inventory_mgr, upper_threshold_pct=20.0
        )
        # Set up drift state
        drift_by_asset = rebalancer.calculate_drift()
        outliers = rebalancer.identify_drift_outliers(drift_by_asset)
        rebalancer.update_drift_states(outliers)
        return rebalancer

    def test_natural_rebalance_opportunity_detected(self, rebalancer):
        """Detect reverse arbitrage that helps rebalancing."""
        # We want to move BTC from binance (high) to coinbase (low)
        # Natural rebalance = buy on coinbase, sell on binance
        opportunity = Opportunity(
            symbol="BTC/USDT",
            buy_venue="coinbase",  # Buy on low venue
            sell_venue="binance",  # Sell on high venue
            buy_price=50000.0,
            sell_price=50100.0,
            gross_spread_bps=20.0,
            net_spread_bps=10.0,
            executable_qty=0.1,
            executable_notional_usd=5000.0,
            buy_depth=DepthInfo(level=1, price=50000, cumulative_qty=0.1, cumulative_notional_usd=5000),
            sell_depth=DepthInfo(level=1, price=50100, cumulative_qty=0.1, cumulative_notional_usd=5010),
            timestamp=int(time.time() * 1000),
        )

        available = rebalancer.check_natural_rebalance_available(
            "BTC", [opportunity]
        )
        assert available is True

    def test_natural_rebalance_wrong_direction(self, rebalancer):
        """Wrong direction arbitrage doesn't help rebalancing."""
        # This would make drift worse: buy on binance, sell on coinbase
        opportunity = Opportunity(
            symbol="BTC/USDT",
            buy_venue="binance",  # Wrong direction
            sell_venue="coinbase",
            buy_price=50000.0,
            sell_price=50100.0,
            gross_spread_bps=20.0,
            net_spread_bps=10.0,
            executable_qty=0.1,
            executable_notional_usd=5000.0,
            buy_depth=DepthInfo(level=1, price=50000, cumulative_qty=0.1, cumulative_notional_usd=5000),
            sell_depth=DepthInfo(level=1, price=50100, cumulative_qty=0.1, cumulative_notional_usd=5010),
            timestamp=int(time.time() * 1000),
        )

        available = rebalancer.check_natural_rebalance_available(
            "BTC", [opportunity]
        )
        assert available is False

    def test_natural_rebalance_different_asset(self, rebalancer):
        """Opportunity for different asset doesn't count."""
        opportunity = Opportunity(
            symbol="ETH/USDT",  # Different asset
            buy_venue="coinbase",
            sell_venue="binance",
            buy_price=3000.0,
            sell_price=3010.0,
            gross_spread_bps=33.0,
            net_spread_bps=15.0,
            executable_qty=1.0,
            executable_notional_usd=3000.0,
            buy_depth=DepthInfo(level=1, price=3000, cumulative_qty=1.0, cumulative_notional_usd=3000),
            sell_depth=DepthInfo(level=1, price=3010, cumulative_qty=1.0, cumulative_notional_usd=3010),
            timestamp=int(time.time() * 1000),
        )

        available = rebalancer.check_natural_rebalance_available(
            "BTC", [opportunity]
        )
        assert available is False


class TestRecommendations:
    """Test rebalancing recommendation generation."""

    @pytest.fixture
    def inventory_mgr(self):
        mgr = Mock(spec=InventoryManager)
        mgr.balances = {
            "binance": {"BTC": AssetBalance(total=3.0, available=3.0, on_hold=0.0)},
            "coinbase": {"BTC": AssetBalance(total=0.5, available=0.5, on_hold=0.0)},
        }
        return mgr

    def test_no_action_early_drift(self, inventory_mgr):
        """No action recommended when drift is recent."""
        rebalancer = InventoryRebalancer(
            inventory_mgr=inventory_mgr,
            upper_threshold_pct=20.0,
            drift_persistence_hours=4.0,
        )

        drift_by_asset = rebalancer.calculate_drift()
        outliers = rebalancer.identify_drift_outliers(drift_by_asset)
        rebalancer.update_drift_states(outliers)

        recommendations = rebalancer.generate_recommendations(drift_by_asset)

        assert len(recommendations) == 1
        rec = recommendations[0]
        assert rec.strategy == RebalanceStrategy.NO_ACTION
        assert rec.priority == "low"

    def test_manual_transfer_persistent_drift(self, inventory_mgr):
        """Manual transfer recommended when drift persists."""
        rebalancer = InventoryRebalancer(
            inventory_mgr=inventory_mgr,
            upper_threshold_pct=20.0,
            drift_persistence_hours=1.0,  # 1 hour threshold
        )

        # Set up drift state
        drift_by_asset = rebalancer.calculate_drift()
        outliers = rebalancer.identify_drift_outliers(drift_by_asset)
        rebalancer.update_drift_states(outliers)

        # Manually set drift timestamp to simulate time passing
        rebalancer.drift_states["BTC"].first_exceeded_ts = time.time() - (2 * 3600)  # 2 hours ago

        recommendations = rebalancer.generate_recommendations(drift_by_asset)

        assert len(recommendations) == 1
        rec = recommendations[0]
        assert rec.strategy == RebalanceStrategy.MANUAL_TRANSFER
        assert rec.drift_duration_hours >= 1.0
        assert "binance" in rec.source_venues
        assert "coinbase" in rec.target_venues

    def test_natural_arb_recommended(self, inventory_mgr):
        """Natural arbitrage recommended when available."""
        rebalancer = InventoryRebalancer(
            inventory_mgr=inventory_mgr, upper_threshold_pct=20.0
        )

        drift_by_asset = rebalancer.calculate_drift()
        outliers = rebalancer.identify_drift_outliers(drift_by_asset)
        rebalancer.update_drift_states(outliers)

        # Create natural rebalance opportunity
        opportunity = Opportunity(
            symbol="BTC/USDT",
            buy_venue="coinbase",
            sell_venue="binance",
            buy_price=50000.0,
            sell_price=50100.0,
            gross_spread_bps=20.0,
            net_spread_bps=10.0,
            executable_qty=0.1,
            executable_notional_usd=5000.0,
            buy_depth=DepthInfo(level=1, price=50000, cumulative_qty=0.1, cumulative_notional_usd=5000),
            sell_depth=DepthInfo(level=1, price=50100, cumulative_qty=0.1, cumulative_notional_usd=5010),
            timestamp=int(time.time() * 1000),
        )

        recommendations = rebalancer.generate_recommendations(
            drift_by_asset, opportunities=[opportunity]
        )

        assert len(recommendations) == 1
        rec = recommendations[0]
        assert rec.strategy == RebalanceStrategy.NATURAL_ARB
        assert rec.natural_arb_available is True

    def test_priority_based_on_drift_magnitude(self, inventory_mgr):
        """Priority should be based on drift USD value."""
        # Large drift
        inventory_mgr.balances = {
            "binance": {"BTC": AssetBalance(total=5.0, available=5.0, on_hold=0.0)},
            "coinbase": {"BTC": AssetBalance(total=0.1, available=0.1, on_hold=0.0)},
        }

        rebalancer = InventoryRebalancer(
            inventory_mgr=inventory_mgr,
            upper_threshold_pct=20.0,
            drift_persistence_hours=0.5,
            asset_prices_usd={"BTC": 50000.0},
        )

        drift_by_asset = rebalancer.calculate_drift()
        outliers = rebalancer.identify_drift_outliers(drift_by_asset)
        rebalancer.update_drift_states(outliers)

        # Simulate persistent drift
        rebalancer.drift_states["BTC"].first_exceeded_ts = time.time() - 7200  # 2 hours ago

        recommendations = rebalancer.generate_recommendations(drift_by_asset)

        rec = recommendations[0]
        # Large drift (> $10k) should be high priority
        assert rec.priority in ("high", "medium")


class TestInventorySummary:
    """Test inventory summary for API endpoint."""

    @pytest.fixture
    def inventory_mgr(self):
        mgr = Mock(spec=InventoryManager)
        mgr.balances = {
            "binance": {
                "BTC": AssetBalance(total=1.5, available=1.5, on_hold=0.0),
                "USDT": AssetBalance(total=100000.0, available=100000.0, on_hold=0.0),
            },
            "coinbase": {
                "BTC": AssetBalance(total=0.8, available=0.8, on_hold=0.0),
                "USDT": AssetBalance(total=80000.0, available=80000.0, on_hold=0.0),
            },
        }
        return mgr

    def test_inventory_summary_structure(self, inventory_mgr):
        """Test that inventory summary has correct structure."""
        rebalancer = InventoryRebalancer(inventory_mgr=inventory_mgr)

        summary = rebalancer.get_inventory_summary()

        assert "drift_by_asset" in summary
        assert "recommendations" in summary
        assert "thresholds" in summary

        # Check thresholds
        assert summary["thresholds"]["lower_threshold_pct"] == 20.0
        assert summary["thresholds"]["upper_threshold_pct"] == 50.0

    def test_inventory_summary_serializable(self, inventory_mgr):
        """Test that summary can be JSON serialized."""
        import json

        rebalancer = InventoryRebalancer(inventory_mgr=inventory_mgr)
        summary = rebalancer.get_inventory_summary()

        # Should not raise
        json_str = json.dumps(summary)
        assert len(json_str) > 0


@pytest.mark.asyncio
class TestAsyncOperations:
    """Test async operations (start, stop, check loop)."""

    @pytest.fixture
    async def inventory_mgr(self):
        mgr = Mock(spec=InventoryManager)
        mgr.balances = {
            "binance": {"BTC": AssetBalance(total=1.0, available=1.0, on_hold=0.0)},
            "coinbase": {"BTC": AssetBalance(total=1.0, available=1.0, on_hold=0.0)},
        }
        return mgr

    async def test_start_stop(self, inventory_mgr):
        """Test start and stop of rebalancer."""
        rebalancer = InventoryRebalancer(
            inventory_mgr=inventory_mgr, check_interval_sec=1.0
        )

        await rebalancer.start()
        assert rebalancer._running is True
        assert rebalancer._check_task is not None

        await rebalancer.stop()
        assert rebalancer._running is False

    async def test_check_and_recommend(self, inventory_mgr):
        """Test check_and_recommend method."""
        rebalancer = InventoryRebalancer(inventory_mgr=inventory_mgr)

        recommendations = await rebalancer.check_and_recommend()

        # Should return empty list (no drift)
        assert isinstance(recommendations, list)
