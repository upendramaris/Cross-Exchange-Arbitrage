"""
Fee management and spread calculation for arbitrage engine.

Handles loading fee configurations from files and environment variables,
and provides utilities for calculating net spreads after fees and slippage.
"""
import os
import json
import logging
from pathlib import Path
from typing import Dict, Tuple, Optional

from arbitrage.engine.models import FeeConfig


logger = logging.getLogger(__name__)


# Default fees (basis points) if config not found
DEFAULT_FEES = {
    "binance": FeeConfig(maker_fee_bps=2.0, taker_fee_bps=4.0),
    "coinbase": FeeConfig(maker_fee_bps=40.0, taker_fee_bps=50.0),
    "kraken": FeeConfig(maker_fee_bps=16.0, taker_fee_bps=26.0),
}


class FeeManager:
    """
    Manages fee configurations for multiple exchanges.

    Loads fees from:
    1. config/fees.json (default)
    2. Environment variables (override): {VENUE}_MAKER_FEE_BPS, {VENUE}_TAKER_FEE_BPS
    3. Hardcoded defaults (fallback)
    """

    def __init__(self, config_path: Optional[str] = None):
        """
        Initialize fee manager.

        Args:
            config_path: Path to fee configuration JSON file.
                        Defaults to "config/fees.json" in project root.
        """
        self.fees: Dict[str, FeeConfig] = {}
        self._load_fees(config_path)

    def _load_fees(self, config_path: Optional[str] = None):
        """
        Load fee configurations from file and environment.

        Args:
            config_path: Path to fee configuration file
        """
        # Start with default fees
        self.fees = DEFAULT_FEES.copy()

        # Try to load from config file
        if config_path is None:
            # Default path: config/fees.json relative to project root
            project_root = Path(__file__).parent.parent.parent
            config_path = project_root / "config" / "fees.json"

        if Path(config_path).exists():
            try:
                with open(config_path, 'r') as f:
                    config_data = json.load(f)

                for venue, fee_data in config_data.items():
                    venue_lower = venue.lower()
                    self.fees[venue_lower] = FeeConfig(
                        maker_fee_bps=fee_data["maker_fee_bps"],
                        taker_fee_bps=fee_data["taker_fee_bps"]
                    )

                logger.info(f"Loaded fee config from {config_path}")

            except (json.JSONDecodeError, KeyError, ValueError) as e:
                logger.warning(f"Failed to load fee config from {config_path}: {e}")
                logger.info("Using default fees")
        else:
            logger.info(f"Fee config not found at {config_path}, using defaults")

        # Override with environment variables
        self._load_from_env()

        logger.info(f"Fee manager initialized with {len(self.fees)} venues")

    def _load_from_env(self):
        """Load fee overrides from environment variables."""
        for venue in list(self.fees.keys()):
            venue_upper = venue.upper()

            maker_env = f"{venue_upper}_MAKER_FEE_BPS"
            taker_env = f"{venue_upper}_TAKER_FEE_BPS"

            maker_fee = os.getenv(maker_env)
            taker_fee = os.getenv(taker_env)

            if maker_fee is not None or taker_fee is not None:
                current = self.fees[venue]
                self.fees[venue] = FeeConfig(
                    maker_fee_bps=float(maker_fee) if maker_fee else current.maker_fee_bps,
                    taker_fee_bps=float(taker_fee) if taker_fee else current.taker_fee_bps
                )
                logger.info(f"Loaded fee override from env for {venue}")

    def get_fee_config(self, venue: str) -> FeeConfig:
        """
        Get fee configuration for a venue.

        Args:
            venue: Exchange name (case-insensitive)

        Returns:
            FeeConfig for the venue

        Raises:
            KeyError: If venue not found
        """
        venue_lower = venue.lower()
        if venue_lower not in self.fees:
            raise KeyError(f"No fee configuration for venue: {venue}")
        return self.fees[venue_lower]

    def get_maker_fee_bps(self, venue: str) -> float:
        """Get maker fee in basis points for a venue."""
        return self.get_fee_config(venue).maker_fee_bps

    def get_taker_fee_bps(self, venue: str) -> float:
        """Get taker fee in basis points for a venue."""
        return self.get_fee_config(venue).taker_fee_bps

    def net_spread_bps(
        self,
        buy_venue: str,
        sell_venue: str,
        buy_price: float,
        sell_price: float,
        slippage_bps: float = 5.0,
        use_maker_fees: bool = False
    ) -> Tuple[float, float]:
        """
        Calculate gross and net spread in basis points.

        Args:
            buy_venue: Venue to buy from
            sell_venue: Venue to sell on
            buy_price: Buy execution price (typically ask)
            sell_price: Sell execution price (typically bid)
            slippage_bps: Assumed slippage in basis points (default 5 bps)
            use_maker_fees: If True, use maker fees; otherwise taker fees

        Returns:
            Tuple of (gross_spread_bps, net_spread_bps)

        Example:
            >>> fm = FeeManager()
            >>> gross, net = fm.net_spread_bps("binance", "coinbase", 50000, 50100, slippage_bps=5)
            >>> print(f"Gross: {gross:.2f} bps, Net: {net:.2f} bps")
        """
        # Calculate gross spread (before fees/slippage)
        gross_spread_bps = ((sell_price / buy_price) - 1) * 10000

        # Get fees for each venue
        if use_maker_fees:
            buy_fee_bps = self.get_maker_fee_bps(buy_venue)
            sell_fee_bps = self.get_maker_fee_bps(sell_venue)
        else:
            buy_fee_bps = self.get_taker_fee_bps(buy_venue)
            sell_fee_bps = self.get_taker_fee_bps(sell_venue)

        # Calculate net spread (after fees and slippage)
        # Net spread = Gross spread - Buy fee - Sell fee - Total slippage (buy + sell)
        total_slippage_bps = slippage_bps * 2  # Slippage on both sides
        net_spread_bps = gross_spread_bps - buy_fee_bps - sell_fee_bps - total_slippage_bps

        return (gross_spread_bps, net_spread_bps)


# Global singleton instance
_fee_manager: Optional[FeeManager] = None


def get_fee_manager(config_path: Optional[str] = None) -> FeeManager:
    """
    Get global FeeManager singleton instance.

    Args:
        config_path: Optional path to fee config file (only used on first call)

    Returns:
        FeeManager instance
    """
    global _fee_manager
    if _fee_manager is None:
        _fee_manager = FeeManager(config_path)
    return _fee_manager


def net_spread_bps(
    buy_venue: str,
    sell_venue: str,
    buy_price: float,
    sell_price: float,
    slippage_bps: float = 5.0,
    use_maker_fees: bool = False,
    fee_manager: Optional[FeeManager] = None
) -> Tuple[float, float]:
    """
    Calculate gross and net spread in basis points (convenience function).

    Args:
        buy_venue: Venue to buy from
        sell_venue: Venue to sell on
        buy_price: Buy execution price (typically ask)
        sell_price: Sell execution price (typically bid)
        slippage_bps: Assumed slippage in basis points (default 5 bps)
        use_maker_fees: If True, use maker fees; otherwise taker fees
        fee_manager: Optional FeeManager instance (uses global if None)

    Returns:
        Tuple of (gross_spread_bps, net_spread_bps)

    Example:
        >>> from arbitrage.engine import net_spread_bps
        >>> gross, net = net_spread_bps("binance", "coinbase", 50000, 50100)
        >>> print(f"Gross: {gross:.2f} bps, Net: {net:.2f} bps")
        Gross: 20.00 bps, Net: 6.00 bps
    """
    if fee_manager is None:
        fee_manager = get_fee_manager()

    return fee_manager.net_spread_bps(
        buy_venue=buy_venue,
        sell_venue=sell_venue,
        buy_price=buy_price,
        sell_price=sell_price,
        slippage_bps=slippage_bps,
        use_maker_fees=use_maker_fees
    )
