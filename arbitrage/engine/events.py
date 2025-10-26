"""
Event models for trade execution and metrics.

Defines Pydantic models for execution results, trade events, and metrics
for monitoring and observability.
"""
from typing import Dict, Optional
from pydantic import BaseModel, Field


class LegResult(BaseModel):
    """
    Result of executing one leg of an arbitrage trade.

    Represents either the buy or sell side of the spread.
    """
    venue: str = Field(..., description="Exchange where order was placed")
    side: str = Field(..., description="Order side: 'buy' or 'sell'")
    order_id: str = Field(..., description="Exchange order ID")
    client_order_id: str = Field(..., description="Client-assigned order ID for idempotency")
    status: str = Field(..., description="Order status: filled, partial, failed, cancelled")
    filled_qty: float = Field(..., ge=0, description="Quantity filled")
    avg_price: float = Field(..., ge=0, description="Average fill price")
    fees_paid: float = Field(..., ge=0, description="Fees paid in quote currency")
    latency_ms: int = Field(..., ge=0, description="Order execution latency in milliseconds")
    error_message: Optional[str] = Field(None, description="Error message if failed")

    class Config:
        """Pydantic configuration."""
        frozen = True


class ExecutionResult(BaseModel):
    """
    Complete result of executing an arbitrage spread.

    Contains results from both buy and sell legs, plus aggregate metrics.
    """
    opportunity_id: str = Field(..., description="Unique ID for this arbitrage opportunity")
    symbol: str = Field(..., description="Trading pair symbol")
    buy_leg: Optional[LegResult] = Field(None, description="Buy leg result")
    sell_leg: Optional[LegResult] = Field(None, description="Sell leg result")
    status: str = Field(
        ...,
        description="Overall status: success, partial, failed, unwound, timeout"
    )
    realized_pnl_usd: float = Field(..., description="Realized profit/loss in USD")
    total_fees_usd: float = Field(..., ge=0, description="Total fees paid across both legs")
    execution_time_ms: int = Field(..., ge=0, description="Total execution time in milliseconds")
    timestamp: int = Field(..., gt=0, description="Execution timestamp in milliseconds")
    unwound: bool = Field(False, description="Whether this trade was unwound")
    unwind_details: Optional[str] = Field(None, description="Details about unwinding if occurred")

    def get_roi_bps(self) -> float:
        """
        Calculate return on investment in basis points.

        Returns:
            ROI in bps, or 0 if no capital deployed
        """
        if not self.buy_leg or self.buy_leg.filled_qty == 0:
            return 0.0

        capital_deployed = self.buy_leg.filled_qty * self.buy_leg.avg_price
        if capital_deployed == 0:
            return 0.0

        return (self.realized_pnl_usd / capital_deployed) * 10000

    def is_successful(self) -> bool:
        """Check if execution was fully successful."""
        return self.status == "success"

    def is_profitable(self) -> bool:
        """Check if execution was profitable (PnL > 0)."""
        return self.realized_pnl_usd > 0

    class Config:
        """Pydantic configuration."""
        frozen = True


class TradeEvent(BaseModel):
    """
    Event emitted when a trade is executed.

    Used for event streaming, logging, and real-time monitoring.
    """
    event_type: str = Field(
        ...,
        description="Event type: trade_executed, trade_failed, trade_unwound, trade_partial"
    )
    opportunity_id: str = Field(..., description="Unique opportunity ID")
    timestamp: int = Field(..., gt=0, description="Event timestamp in milliseconds")
    execution_result: ExecutionResult = Field(..., description="Execution result details")

    class Config:
        """Pydantic configuration."""
        frozen = True


class MetricsEvent(BaseModel):
    """
    Prometheus-compatible metrics event.

    Used for exporting metrics to monitoring systems.
    """
    metric_name: str = Field(..., description="Metric name (e.g., 'arbitrage_trades_total')")
    value: float = Field(..., description="Metric value")
    labels: Dict[str, str] = Field(default_factory=dict, description="Metric labels")
    timestamp: int = Field(..., gt=0, description="Metric timestamp in milliseconds")

    class Config:
        """Pydantic configuration."""
        frozen = True


class CircuitBreakerEvent(BaseModel):
    """
    Event emitted when circuit breaker state changes.
    """
    venue: str = Field(..., description="Venue name")
    old_state: str = Field(..., description="Previous state: closed, open, half_open")
    new_state: str = Field(..., description="New state: closed, open, half_open")
    reason: str = Field(..., description="Reason for state change")
    timestamp: int = Field(..., gt=0, description="Event timestamp in milliseconds")

    class Config:
        """Pydantic configuration."""
        frozen = True


class RiskEvent(BaseModel):
    """
    Event emitted when a risk limit is breached.
    """
    event_type: str = Field(
        ...,
        description="Event type: limit_breached, limit_warning, limit_reset"
    )
    limit_type: str = Field(
        ...,
        description="Limit type: trade_notional, open_risk, venue_exposure, price_sanity"
    )
    venue: Optional[str] = Field(None, description="Venue (if applicable)")
    symbol: Optional[str] = Field(None, description="Symbol (if applicable)")
    current_value: float = Field(..., description="Current value that triggered event")
    limit_value: float = Field(..., description="Limit threshold")
    timestamp: int = Field(..., gt=0, description="Event timestamp in milliseconds")

    class Config:
        """Pydantic configuration."""
        frozen = True


class InventoryEvent(BaseModel):
    """
    Event emitted when inventory state changes.
    """
    event_type: str = Field(
        ...,
        description="Event type: balance_updated, insufficient_balance, balance_reserved"
    )
    venue: str = Field(..., description="Venue name")
    asset: str = Field(..., description="Asset symbol")
    available: float = Field(..., ge=0, description="Available balance")
    on_hold: float = Field(..., ge=0, description="Balance on hold")
    timestamp: int = Field(..., gt=0, description="Event timestamp in milliseconds")

    class Config:
        """Pydantic configuration."""
        frozen = True
