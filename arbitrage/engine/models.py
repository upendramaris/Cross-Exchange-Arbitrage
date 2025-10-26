"""
Pydantic data models for arbitrage engine.

Defines validated data structures for ticks, opportunities, and configuration.
"""
from typing import Optional, Dict, List
from enum import Enum
from pydantic import BaseModel, Field, field_validator


class Tick(BaseModel):
    """
    Normalized market data tick with validation.

    Compatible with NormalizedTick from marketdata.aggregator.
    """
    venue: str = Field(..., description="Exchange name (e.g., 'binance', 'coinbase')")
    symbol: str = Field(..., description="Trading pair in standard format (e.g., 'BTC/USDT')")
    bid: float = Field(..., gt=0, description="Best bid price")
    ask: float = Field(..., gt=0, description="Best ask price")
    bid_qty_L1: float = Field(..., ge=0, description="Bid quantity at level 1")
    bid_qty_L2: float = Field(..., ge=0, description="Cumulative bid quantity at level 2")
    bid_qty_L3: float = Field(..., ge=0, description="Cumulative bid quantity at level 3")
    ask_qty_L1: float = Field(..., ge=0, description="Ask quantity at level 1")
    ask_qty_L2: float = Field(..., ge=0, description="Cumulative ask quantity at level 2")
    ask_qty_L3: float = Field(..., ge=0, description="Cumulative ask quantity at level 3")
    ts: int = Field(..., gt=0, description="Timestamp in milliseconds")

    @field_validator('ask')
    @classmethod
    def ask_must_be_greater_than_bid(cls, v, info):
        """Validate that ask > bid (no inverted market)."""
        if 'bid' in info.data and v <= info.data['bid']:
            raise ValueError(f"Ask price ({v}) must be greater than bid price ({info.data['bid']})")
        return v

    @field_validator('bid_qty_L2')
    @classmethod
    def L2_must_be_gte_L1_bid(cls, v, info):
        """Validate that L2 cumulative >= L1."""
        if 'bid_qty_L1' in info.data and v < info.data['bid_qty_L1']:
            raise ValueError(f"L2 cumulative ({v}) must be >= L1 ({info.data['bid_qty_L1']})")
        return v

    @field_validator('bid_qty_L3')
    @classmethod
    def L3_must_be_gte_L2_bid(cls, v, info):
        """Validate that L3 cumulative >= L2."""
        if 'bid_qty_L2' in info.data and v < info.data['bid_qty_L2']:
            raise ValueError(f"L3 cumulative ({v}) must be >= L2 ({info.data['bid_qty_L2']})")
        return v

    @field_validator('ask_qty_L2')
    @classmethod
    def L2_must_be_gte_L1_ask(cls, v, info):
        """Validate that L2 cumulative >= L1."""
        if 'ask_qty_L1' in info.data and v < info.data['ask_qty_L1']:
            raise ValueError(f"L2 cumulative ({v}) must be >= L1 ({info.data['ask_qty_L1']})")
        return v

    @field_validator('ask_qty_L3')
    @classmethod
    def L3_must_be_gte_L2_ask(cls, v, info):
        """Validate that L3 cumulative >= L2."""
        if 'ask_qty_L2' in info.data and v < info.data['ask_qty_L2']:
            raise ValueError(f"L3 cumulative ({v}) must be >= L2 ({info.data['ask_qty_L2']})")
        return v

    def get_spread_bps(self) -> float:
        """Calculate raw spread in basis points."""
        return ((self.ask / self.bid) - 1) * 10000

    class Config:
        """Pydantic configuration."""
        frozen = False
        extra = "forbid"


class DepthInfo(BaseModel):
    """
    Available liquidity depth at a specific price level.
    """
    level: int = Field(..., ge=1, le=3, description="Price level (1, 2, or 3)")
    price: float = Field(..., gt=0, description="Price at this level")
    cumulative_qty: float = Field(..., ge=0, description="Cumulative quantity up to this level")
    cumulative_notional_usd: float = Field(..., ge=0, description="Cumulative notional value in USD")

    class Config:
        """Pydantic configuration."""
        frozen = True


class Opportunity(BaseModel):
    """
    Detected arbitrage opportunity with execution details.

    Represents a profitable cross-exchange arbitrage:
    Buy on buy_venue at buy_price, sell on sell_venue at sell_price.
    """
    symbol: str = Field(..., description="Trading pair symbol (e.g., 'BTC/USDT')")
    buy_venue: str = Field(..., description="Exchange to buy from")
    sell_venue: str = Field(..., description="Exchange to sell on")
    buy_price: float = Field(..., gt=0, description="Execution price on buy venue (ask)")
    sell_price: float = Field(..., gt=0, description="Execution price on sell venue (bid)")
    gross_spread_bps: float = Field(..., description="Gross spread before fees/slippage (bps)")
    net_spread_bps: float = Field(..., description="Net spread after fees/slippage (bps)")
    executable_qty: float = Field(..., gt=0, description="Maximum executable quantity (base currency)")
    executable_notional_usd: float = Field(..., gt=0, description="Notional value in USD")
    buy_depth: DepthInfo = Field(..., description="Depth information for buy side")
    sell_depth: DepthInfo = Field(..., description="Depth information for sell side")
    timestamp: int = Field(..., gt=0, description="Opportunity timestamp (milliseconds)")

    @field_validator('sell_price')
    @classmethod
    def sell_must_be_greater_than_buy(cls, v, info):
        """Validate that sell_price > buy_price (positive spread)."""
        if 'buy_price' in info.data and v <= info.data['buy_price']:
            raise ValueError(
                f"Sell price ({v}) must be greater than buy price ({info.data['buy_price']}) "
                f"for a valid opportunity"
            )
        return v

    @field_validator('buy_venue')
    @classmethod
    def venues_must_differ(cls, v, info):
        """Validate that buy and sell venues are different."""
        if 'sell_venue' in info.data and v == info.data['sell_venue']:
            raise ValueError("Buy and sell venues must be different")
        return v

    def get_profit_usd(self) -> float:
        """
        Calculate expected profit in USD.

        Returns:
            Profit in USD based on executable notional and net spread
        """
        return self.executable_notional_usd * (self.net_spread_bps / 10000)

    def get_return_on_capital(self) -> float:
        """
        Calculate return on capital (ROC) percentage.

        Returns:
            ROC as a percentage (net_spread_bps / 100)
        """
        return self.net_spread_bps / 100

    class Config:
        """Pydantic configuration."""
        frozen = True


class FeeConfig(BaseModel):
    """
    Fee configuration for an exchange.

    Fees are expressed in basis points (bps):
    - 1 bps = 0.01%
    - 100 bps = 1%
    """
    maker_fee_bps: float = Field(..., ge=0, le=1000, description="Maker fee in basis points")
    taker_fee_bps: float = Field(..., ge=0, le=1000, description="Taker fee in basis points")

    def get_maker_fee_rate(self) -> float:
        """Get maker fee as decimal rate (e.g., 0.0002 for 2 bps)."""
        return self.maker_fee_bps / 10000

    def get_taker_fee_rate(self) -> float:
        """Get taker fee as decimal rate (e.g., 0.0004 for 4 bps)."""
        return self.taker_fee_bps / 10000

    class Config:
        """Pydantic configuration."""
        frozen = True


# =============================================================================
# Rebalancing Models
# =============================================================================

class RebalanceStrategy(str, Enum):
    """Strategy for rebalancing inventory."""
    NATURAL_ARB = "natural_arb"  # Use reverse arbitrage opportunities
    MANUAL_TRANSFER = "manual_transfer"  # Manual on-chain transfer recommended
    NO_ACTION = "no_action"  # No action needed


class VenueAssetDrift(BaseModel):
    """
    Per-venue asset balance with drift metrics.

    Tracks how far a venue's asset balance has drifted from ideal allocation.
    """
    venue: str = Field(..., description="Exchange name")
    asset: str = Field(..., description="Asset symbol (BTC, ETH, USDT, etc)")
    total_balance: float = Field(..., ge=0, description="Total balance for this asset")
    available_balance: float = Field(..., ge=0, description="Available balance (not on hold)")
    on_hold_balance: float = Field(..., ge=0, description="Balance currently on hold")
    balance_usd: float = Field(..., ge=0, description="Balance in USD equivalent")
    ideal_allocation_pct: float = Field(..., ge=0, le=100, description="Ideal % of total across venues")
    current_allocation_pct: float = Field(..., ge=0, le=100, description="Current % of total")
    drift_pct: float = Field(..., description="Drift from ideal (current - ideal), can be negative")
    drift_usd: float = Field(..., description="Drift amount in USD")

    def is_below_threshold(self, lower_threshold_pct: float) -> bool:
        """Check if allocation is below lower threshold."""
        return self.current_allocation_pct < (self.ideal_allocation_pct - lower_threshold_pct)

    def is_above_threshold(self, upper_threshold_pct: float) -> bool:
        """Check if allocation is above upper threshold."""
        return self.current_allocation_pct > (self.ideal_allocation_pct + upper_threshold_pct)

    class Config:
        """Pydantic configuration."""
        frozen = True


class RebalanceRecommendation(BaseModel):
    """
    Recommended rebalancing action with cost estimates.

    Provides details on how to rebalance inventory, either through natural
    arbitrage or manual transfers.
    """
    asset: str = Field(..., description="Asset to rebalance")
    strategy: RebalanceStrategy = Field(..., description="Recommended strategy")
    priority: str = Field(..., description="Priority: high, medium, low")

    # Drift details
    source_venues: List[str] = Field(default_factory=list, description="Venues with excess balance")
    target_venues: List[str] = Field(default_factory=list, description="Venues with deficit")
    total_drift_usd: float = Field(..., description="Total USD value that needs rebalancing")

    # Cost estimates
    estimated_transfer_cost_usd: float = Field(default=0.0, ge=0, description="Network/withdrawal fees")
    natural_arb_available: bool = Field(default=False, description="Reverse arb opportunities exist")

    # Timing
    drift_duration_hours: float = Field(..., ge=0, description="Hours since drift exceeded threshold")
    recommended_action_time: str = Field(..., description="When to act: now, within_24h, monitor")

    # Details
    description: str = Field(..., description="Human-readable recommendation")
    details: Optional[Dict] = Field(default=None, description="Additional details/metadata")

    class Config:
        """Pydantic configuration."""
        frozen = True
