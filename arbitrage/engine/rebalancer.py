"""
Inventory rebalancing for cross-venue arbitrage.

Monitors per-venue asset drift and recommends rebalancing actions:
1. Natural rebalancing via reverse arbitrage (preferred)
2. Manual on-chain transfers (when drift persists)

Never auto-executes transfers - only provides recommendations.
"""

import asyncio
import logging
import time
from typing import Dict, List, Optional, Tuple
from collections import defaultdict
from dataclasses import dataclass, field

from arbitrage.engine.models import (
    VenueAssetDrift,
    RebalanceRecommendation,
    RebalanceStrategy,
    Opportunity,
)
from arbitrage.engine.inventory import InventoryManager


logger = logging.getLogger(__name__)


@dataclass
class DriftState:
    """Track when drift first exceeded threshold."""

    asset: str
    venues_above: List[str] = field(default_factory=list)
    venues_below: List[str] = field(default_factory=list)
    first_exceeded_ts: float = 0.0  # Unix timestamp
    total_drift_usd: float = 0.0

    def get_duration_hours(self) -> float:
        """Get hours since drift first exceeded threshold."""
        if self.first_exceeded_ts == 0.0:
            return 0.0
        return (time.time() - self.first_exceeded_ts) / 3600.0


class InventoryRebalancer:
    """
    Monitor and recommend inventory rebalancing across venues.

    Features:
    - Track per-venue asset drift from ideal allocation
    - Detect natural rebalancing opportunities (reverse arbitrage)
    - Generate manual transfer recommendations when drift persists
    - Cost-aware recommendations (network fees, slippage)
    """

    def __init__(
        self,
        inventory_mgr: InventoryManager,
        lower_threshold_pct: float = 20.0,
        upper_threshold_pct: float = 50.0,
        drift_persistence_hours: float = 4.0,
        network_fee_usd: float = 5.0,
        check_interval_sec: float = 900.0,  # 15 minutes
        asset_prices_usd: Optional[Dict[str, float]] = None,
    ):
        """
        Initialize inventory rebalancer.

        Args:
            inventory_mgr: InventoryManager instance
            lower_threshold_pct: % below ideal to trigger rebalance (default 20%)
            upper_threshold_pct: % above ideal to trigger rebalance (default 50%)
            drift_persistence_hours: Hours before recommending manual action (default 4h)
            network_fee_usd: Estimated transfer cost in USD (default $5)
            check_interval_sec: Rebalance check interval in seconds (default 900s/15min)
            asset_prices_usd: Optional asset price overrides (e.g., {"BTC": 50000.0})
        """
        self.inventory_mgr = inventory_mgr
        self.lower_threshold_pct = lower_threshold_pct
        self.upper_threshold_pct = upper_threshold_pct
        self.drift_persistence_hours = drift_persistence_hours
        self.network_fee_usd = network_fee_usd
        self.check_interval_sec = check_interval_sec

        # Asset prices for USD conversion (updated periodically)
        self.asset_prices_usd: Dict[str, float] = asset_prices_usd or {
            "BTC": 50000.0,
            "ETH": 3000.0,
            "USDT": 1.0,
            "USD": 1.0,
        }

        # Track drift state over time
        self.drift_states: Dict[str, DriftState] = {}  # asset -> DriftState

        # Background task
        self._running = False
        self._check_task: Optional[asyncio.Task] = None

        logger.info(
            f"Rebalancer initialized: lower={lower_threshold_pct}%, "
            f"upper={upper_threshold_pct}%, persistence={drift_persistence_hours}h"
        )

    async def start(self):
        """Start the rebalancer background task."""
        if self._running:
            return

        self._running = True
        self._check_task = asyncio.create_task(self._rebalance_loop())
        logger.info("Rebalancer started")

    async def stop(self):
        """Stop the rebalancer."""
        logger.info("Stopping rebalancer...")
        self._running = False

        if self._check_task:
            self._check_task.cancel()
            try:
                await self._check_task
            except asyncio.CancelledError:
                pass

        logger.info("Rebalancer stopped")

    async def _rebalance_loop(self):
        """Background task for periodic drift checking."""
        try:
            while self._running:
                await asyncio.sleep(self.check_interval_sec)
                await self.check_and_recommend()
        except asyncio.CancelledError:
            logger.debug("Rebalance loop cancelled")
        except Exception as e:
            logger.error(f"Rebalance loop error: {e}", exc_info=True)

    def update_asset_prices(self, prices: Dict[str, float]):
        """Update asset prices for USD conversion."""
        self.asset_prices_usd.update(prices)
        logger.debug(f"Updated asset prices: {prices}")

    def get_asset_price_usd(self, asset: str) -> float:
        """Get USD price for an asset."""
        # Handle stablecoins
        if asset in ("USDT", "USD", "USDC", "DAI"):
            return 1.0

        # Kraken XBT -> BTC
        if asset == "XBT":
            asset = "BTC"

        return self.asset_prices_usd.get(asset, 0.0)

    def calculate_drift(
        self, venues: Optional[List[str]] = None
    ) -> Dict[str, List[VenueAssetDrift]]:
        """
        Calculate drift for all assets across venues.

        Args:
            venues: Optional list of venues to analyze (default: all)

        Returns:
            Dictionary mapping asset -> list of VenueAssetDrift
        """
        balances = self.inventory_mgr.balances

        if venues is None:
            venues = list(balances.keys())

        # Organize balances by asset
        assets_by_venue: Dict[str, Dict[str, Tuple[float, float, float]]] = defaultdict(
            dict
        )  # asset -> {venue: (total, available, on_hold)}

        for venue in venues:
            if venue not in balances:
                continue

            for asset, bal in balances[venue].items():
                assets_by_venue[asset][venue] = (
                    bal.total,
                    bal.available,
                    bal.on_hold,
                )

        # Calculate drift for each asset
        drift_by_asset: Dict[str, List[VenueAssetDrift]] = {}

        for asset, venue_balances in assets_by_venue.items():
            if len(venue_balances) < 2:
                # Need at least 2 venues for drift calculation
                continue

            # Calculate total across all venues
            total_balance = sum(total for total, _, _ in venue_balances.values())

            if total_balance == 0:
                # No balance for this asset
                continue

            # Ideal allocation: equal distribution
            ideal_pct = 100.0 / len(venue_balances)

            # Asset price
            asset_price = self.get_asset_price_usd(asset)

            drifts = []
            for venue, (total, available, on_hold) in venue_balances.items():
                current_pct = (total / total_balance) * 100.0
                drift_pct = current_pct - ideal_pct

                balance_usd = total * asset_price
                drift_usd = (drift_pct / 100.0) * total_balance * asset_price

                drift = VenueAssetDrift(
                    venue=venue,
                    asset=asset,
                    total_balance=total,
                    available_balance=available,
                    on_hold_balance=on_hold,
                    balance_usd=balance_usd,
                    ideal_allocation_pct=ideal_pct,
                    current_allocation_pct=current_pct,
                    drift_pct=drift_pct,
                    drift_usd=drift_usd,
                )
                drifts.append(drift)

            drift_by_asset[asset] = drifts

        return drift_by_asset

    def identify_drift_outliers(
        self, drift_by_asset: Dict[str, List[VenueAssetDrift]]
    ) -> Dict[str, Tuple[List[str], List[str]]]:
        """
        Identify venues above/below thresholds for each asset.

        Args:
            drift_by_asset: Output from calculate_drift()

        Returns:
            Dictionary mapping asset -> (venues_above, venues_below)
        """
        outliers: Dict[str, Tuple[List[str], List[str]]] = {}

        for asset, drifts in drift_by_asset.items():
            venues_above = []
            venues_below = []

            for drift in drifts:
                if drift.is_above_threshold(self.upper_threshold_pct):
                    venues_above.append(drift.venue)
                elif drift.is_below_threshold(self.lower_threshold_pct):
                    venues_below.append(drift.venue)

            if venues_above or venues_below:
                outliers[asset] = (venues_above, venues_below)

        return outliers

    def update_drift_states(
        self, outliers: Dict[str, Tuple[List[str], List[str]]]
    ):
        """Update drift states with current outliers."""
        current_time = time.time()
        current_assets = set(outliers.keys())

        # Update existing or create new drift states
        for asset, (venues_above, venues_below) in outliers.items():
            if asset in self.drift_states:
                # Update existing state
                state = self.drift_states[asset]
                state.venues_above = venues_above
                state.venues_below = venues_below
                # first_exceeded_ts remains unchanged
            else:
                # New drift state
                self.drift_states[asset] = DriftState(
                    asset=asset,
                    venues_above=venues_above,
                    venues_below=venues_below,
                    first_exceeded_ts=current_time,
                )

        # Remove assets that are no longer drifting
        assets_to_remove = []
        for asset in self.drift_states:
            if asset not in current_assets:
                logger.info(f"[{asset}] Drift resolved, removing from tracking")
                assets_to_remove.append(asset)

        for asset in assets_to_remove:
            del self.drift_states[asset]

    def check_natural_rebalance_available(
        self, asset: str, opportunities: List[Opportunity]
    ) -> bool:
        """
        Check if natural rebalancing opportunities exist.

        Natural rebalancing = reverse arbitrage that moves assets in the
        desired direction.

        Args:
            asset: Asset to check (e.g., "BTC")
            opportunities: List of current arbitrage opportunities

        Returns:
            True if natural rebalance opportunities exist
        """
        if asset not in self.drift_states:
            return False

        state = self.drift_states[asset]

        # We want to move asset FROM venues_above TO venues_below
        # This means: buy on venues_below, sell on venues_above

        for opp in opportunities:
            # Check if opportunity symbol contains this asset
            if asset not in opp.symbol:
                continue

            # Check if direction helps rebalancing
            if opp.buy_venue in state.venues_below and opp.sell_venue in state.venues_above:
                logger.debug(
                    f"[{asset}] Natural rebalance opportunity: "
                    f"Buy {opp.buy_venue} (low), Sell {opp.sell_venue} (high)"
                )
                return True

        return False

    def generate_recommendations(
        self,
        drift_by_asset: Dict[str, List[VenueAssetDrift]],
        opportunities: Optional[List[Opportunity]] = None,
    ) -> List[RebalanceRecommendation]:
        """
        Generate rebalancing recommendations.

        Args:
            drift_by_asset: Current drift data
            opportunities: Optional list of current arbitrage opportunities

        Returns:
            List of rebalancing recommendations
        """
        recommendations = []
        opportunities = opportunities or []

        for asset, state in self.drift_states.items():
            # Calculate total drift USD
            drifts = drift_by_asset.get(asset, [])
            total_drift_usd = sum(abs(d.drift_usd) for d in drifts) / 2  # Divide by 2 to avoid double-counting

            # Check for natural rebalancing
            natural_available = self.check_natural_rebalance_available(
                asset, opportunities
            )

            # Determine strategy
            drift_hours = state.get_duration_hours()

            if natural_available:
                strategy = RebalanceStrategy.NATURAL_ARB
                priority = "low"
                action_time = "monitor"
                description = (
                    f"Natural rebalancing available for {asset}. "
                    f"Reverse arbitrage opportunities will naturally rebalance inventory."
                )

            elif drift_hours < self.drift_persistence_hours:
                strategy = RebalanceStrategy.NO_ACTION
                priority = "low"
                action_time = "monitor"
                hours_remaining = self.drift_persistence_hours - drift_hours
                description = (
                    f"{asset} drift detected ({drift_hours:.1f}h). "
                    f"Monitoring for natural rebalancing. "
                    f"Manual action recommended in {hours_remaining:.1f}h if drift persists."
                )

            else:
                # Drift has persisted, recommend manual transfer
                strategy = RebalanceStrategy.MANUAL_TRANSFER

                # Priority based on drift magnitude
                if total_drift_usd > 10000:
                    priority = "high"
                    action_time = "now"
                elif total_drift_usd > 5000:
                    priority = "medium"
                    action_time = "within_24h"
                else:
                    priority = "low"
                    action_time = "within_24h"

                description = (
                    f"{asset} drift has persisted for {drift_hours:.1f}h. "
                    f"Manual transfer recommended. "
                    f"Move from {', '.join(state.venues_above)} to {', '.join(state.venues_below)}. "
                    f"Estimated cost: ${self.network_fee_usd:.2f}."
                )

            recommendation = RebalanceRecommendation(
                asset=asset,
                strategy=strategy,
                priority=priority,
                source_venues=state.venues_above,
                target_venues=state.venues_below,
                total_drift_usd=total_drift_usd,
                estimated_transfer_cost_usd=self.network_fee_usd,
                natural_arb_available=natural_available,
                drift_duration_hours=drift_hours,
                recommended_action_time=action_time,
                description=description,
                details={
                    "drift_state": {
                        "venues_above": state.venues_above,
                        "venues_below": state.venues_below,
                        "first_exceeded_ts": state.first_exceeded_ts,
                    }
                },
            )

            recommendations.append(recommendation)

            # Log recommendation
            if priority in ("high", "medium"):
                logger.warning(f"Rebalance recommendation: {description}")
            else:
                logger.info(f"Rebalance status: {description}")

        return recommendations

    async def check_and_recommend(
        self, opportunities: Optional[List[Opportunity]] = None
    ) -> List[RebalanceRecommendation]:
        """
        Check drift and generate recommendations.

        Args:
            opportunities: Optional list of current opportunities for natural rebalance detection

        Returns:
            List of rebalancing recommendations
        """
        # Calculate current drift
        drift_by_asset = self.calculate_drift()

        # Identify outliers
        outliers = self.identify_drift_outliers(drift_by_asset)

        # Update drift states
        self.update_drift_states(outliers)

        # Generate recommendations
        recommendations = self.generate_recommendations(
            drift_by_asset, opportunities
        )

        return recommendations

    def get_inventory_summary(self) -> Dict:
        """
        Get complete inventory summary for API endpoint.

        Returns:
            Dictionary with balances, drift, and recommendations
        """
        drift_by_asset = self.calculate_drift()
        outliers = self.identify_drift_outliers(drift_by_asset)
        self.update_drift_states(outliers)
        recommendations = self.generate_recommendations(drift_by_asset)

        # Convert to serializable format
        summary = {
            "drift_by_asset": {
                asset: [
                    {
                        "venue": d.venue,
                        "asset": d.asset,
                        "total_balance": d.total_balance,
                        "available_balance": d.available_balance,
                        "on_hold_balance": d.on_hold_balance,
                        "balance_usd": d.balance_usd,
                        "ideal_allocation_pct": d.ideal_allocation_pct,
                        "current_allocation_pct": d.current_allocation_pct,
                        "drift_pct": d.drift_pct,
                        "drift_usd": d.drift_usd,
                    }
                    for d in drifts
                ]
                for asset, drifts in drift_by_asset.items()
            },
            "recommendations": [
                {
                    "asset": r.asset,
                    "strategy": r.strategy.value,
                    "priority": r.priority,
                    "source_venues": r.source_venues,
                    "target_venues": r.target_venues,
                    "total_drift_usd": r.total_drift_usd,
                    "estimated_transfer_cost_usd": r.estimated_transfer_cost_usd,
                    "natural_arb_available": r.natural_arb_available,
                    "drift_duration_hours": r.drift_duration_hours,
                    "recommended_action_time": r.recommended_action_time,
                    "description": r.description,
                }
                for r in recommendations
            ],
            "thresholds": {
                "lower_threshold_pct": self.lower_threshold_pct,
                "upper_threshold_pct": self.upper_threshold_pct,
                "drift_persistence_hours": self.drift_persistence_hours,
                "network_fee_usd": self.network_fee_usd,
            },
        }

        return summary
