"""
Arbitrage engine for opportunity detection and signal generation.

Provides fee management, spread calculation, multi-venue arbitrage detection,
risk management, inventory tracking, order execution, and rebalancing.
"""
from arbitrage.engine.models import (
    Tick, Opportunity, DepthInfo, FeeConfig,
    VenueAssetDrift, RebalanceRecommendation, RebalanceStrategy
)
from arbitrage.engine.fees import FeeManager, net_spread_bps
from arbitrage.engine.signals import find_opportunities, filter_opportunities_by_risk
from arbitrage.engine.events import (
    ExecutionResult, LegResult, TradeEvent, MetricsEvent,
    CircuitBreakerEvent, RiskEvent, InventoryEvent
)
from arbitrage.engine.risk import CircuitBreaker, CircuitState, RiskManager, RiskLimits
from arbitrage.engine.inventory import InventoryManager, AssetBalance
from arbitrage.engine.executor import OrderExecutor, ExecutionMode
from arbitrage.engine.rebalancer import InventoryRebalancer

__all__ = [
    # Models
    "Tick",
    "Opportunity",
    "DepthInfo",
    "FeeConfig",
    "VenueAssetDrift",
    "RebalanceRecommendation",
    "RebalanceStrategy",
    # Fees
    "FeeManager",
    "net_spread_bps",
    # Signals
    "find_opportunities",
    "filter_opportunities_by_risk",
    # Events
    "ExecutionResult",
    "LegResult",
    "TradeEvent",
    "MetricsEvent",
    "CircuitBreakerEvent",
    "RiskEvent",
    "InventoryEvent",
    # Risk
    "CircuitBreaker",
    "CircuitState",
    "RiskManager",
    "RiskLimits",
    # Inventory
    "InventoryManager",
    "AssetBalance",
    # Executor
    "OrderExecutor",
    "ExecutionMode",
    # Rebalancer
    "InventoryRebalancer"
]
