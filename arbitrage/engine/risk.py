"""
Risk management with circuit breakers, position limits, and price sanity checks.

Provides protection against exchange failures, excessive exposure, and bad market data.
"""
import os
import time
import logging
from typing import Dict, Tuple, Optional, Deque
from enum import Enum
from collections import deque
from dataclasses import dataclass, field

from arbitrage.engine.models import Opportunity
from arbitrage.engine.events import CircuitBreakerEvent, RiskEvent


logger = logging.getLogger(__name__)


# ============================================================================
# CIRCUIT BREAKER
# ============================================================================

class CircuitState(Enum):
    """Circuit breaker states."""
    CLOSED = "closed"      # Normal operation
    OPEN = "open"          # Blocking all requests
    HALF_OPEN = "half_open"  # Testing recovery


@dataclass
class CircuitBreakerConfig:
    """Configuration for circuit breaker."""
    failure_threshold: int = 3  # Number of failures to trigger open
    window_sec: int = 60        # Time window to count failures
    timeout_sec: int = 30       # Time to wait before half-open
    half_open_max_calls: int = 1  # Max calls to allow in half-open state


class CircuitBreaker:
    """
    Circuit breaker for protecting against cascading failures.

    State transitions:
    - CLOSED → OPEN: After N failures within time window
    - OPEN → HALF_OPEN: After timeout period
    - HALF_OPEN → CLOSED: After successful test request
    - HALF_OPEN → OPEN: After failed test request
    """

    def __init__(
        self,
        venue: str,
        config: Optional[CircuitBreakerConfig] = None
    ):
        """
        Initialize circuit breaker for a venue.

        Args:
            venue: Venue name
            config: Circuit breaker configuration
        """
        self.venue = venue
        self.config = config or CircuitBreakerConfig()

        # State
        self.state = CircuitState.CLOSED
        self.failures: Deque[float] = deque(maxlen=self.config.failure_threshold)
        self.last_failure_time: Optional[float] = None
        self.opened_at: Optional[float] = None
        self.half_open_calls = 0

        logger.info(f"[{venue}] Circuit breaker initialized in CLOSED state")

    def is_available(self) -> bool:
        """
        Check if circuit breaker allows requests.

        Returns:
            True if requests are allowed, False otherwise
        """
        now = time.time()

        if self.state == CircuitState.CLOSED:
            return True

        elif self.state == CircuitState.OPEN:
            # Check if timeout has expired
            if self.opened_at and (now - self.opened_at) >= self.config.timeout_sec:
                self._transition_to_half_open()
                return True
            return False

        elif self.state == CircuitState.HALF_OPEN:
            # Allow limited calls in half-open state
            return self.half_open_calls < self.config.half_open_max_calls

        return False

    def record_success(self):
        """Record a successful operation."""
        if self.state == CircuitState.HALF_OPEN:
            logger.info(f"[{self.venue}] Half-open test succeeded, closing circuit")
            self._transition_to_closed()
        elif self.state == CircuitState.CLOSED:
            # Clear old failures on success
            self._clear_expired_failures()

    def record_failure(self):
        """Record a failed operation."""
        now = time.time()
        self.last_failure_time = now

        if self.state == CircuitState.HALF_OPEN:
            logger.warning(f"[{self.venue}] Half-open test failed, reopening circuit")
            self._transition_to_open()
            return

        if self.state == CircuitState.CLOSED:
            # Add failure to window
            self.failures.append(now)
            self._clear_expired_failures()

            # Check if threshold reached
            if len(self.failures) >= self.config.failure_threshold:
                logger.error(
                    f"[{self.venue}] Failure threshold reached "
                    f"({len(self.failures)}/{self.config.failure_threshold}), opening circuit"
                )
                self._transition_to_open()

    def reset(self):
        """Manually reset circuit breaker to CLOSED state."""
        logger.info(f"[{self.venue}] Manually resetting circuit breaker")
        self._transition_to_closed()

    def _clear_expired_failures(self):
        """Remove failures outside the time window."""
        now = time.time()
        cutoff = now - self.config.window_sec

        while self.failures and self.failures[0] < cutoff:
            self.failures.popleft()

    def _transition_to_open(self):
        """Transition to OPEN state."""
        old_state = self.state
        self.state = CircuitState.OPEN
        self.opened_at = time.time()
        self.half_open_calls = 0
        self._emit_state_change(old_state, "Failure threshold reached")

    def _transition_to_half_open(self):
        """Transition to HALF_OPEN state."""
        old_state = self.state
        self.state = CircuitState.HALF_OPEN
        self.half_open_calls = 0
        self._emit_state_change(old_state, "Timeout expired, testing recovery")

    def _transition_to_closed(self):
        """Transition to CLOSED state."""
        old_state = self.state
        self.state = CircuitState.CLOSED
        self.failures.clear()
        self.opened_at = None
        self.half_open_calls = 0
        self._emit_state_change(old_state, "Recovery successful")

    def _emit_state_change(self, old_state: CircuitState, reason: str):
        """Emit circuit breaker state change event."""
        event = CircuitBreakerEvent(
            venue=self.venue,
            old_state=old_state.value,
            new_state=self.state.value,
            reason=reason,
            timestamp=int(time.time() * 1000)
        )
        logger.info(f"[{self.venue}] Circuit breaker: {old_state.value} → {self.state.value} ({reason})")

    def __repr__(self) -> str:
        return f"CircuitBreaker({self.venue}, state={self.state.value}, failures={len(self.failures)})"


# ============================================================================
# RISK MANAGER
# ============================================================================

@dataclass
class RiskLimits:
    """Risk limit configuration."""
    max_trade_notional_usd: float = 10000.0
    max_open_risk_usd: float = 50000.0
    max_venue_exposure_usd: float = 25000.0
    limit_basis_bps: float = 100.0
    mid_price_lookback: int = 10
    per_asset_limits: Dict[str, float] = field(default_factory=dict)


class RiskManager:
    """
    Manages risk limits, position tracking, and price sanity checks.
    """

    def __init__(self, limits: Optional[RiskLimits] = None):
        """
        Initialize risk manager.

        Args:
            limits: Risk limit configuration
        """
        self.limits = limits or self._load_limits_from_env()

        # Circuit breakers per venue
        self.circuit_breakers: Dict[str, CircuitBreaker] = {}

        # Position tracking
        self.open_positions: Dict[str, float] = {}  # venue -> total notional
        self.total_open_risk = 0.0

        # Price history for sanity checks
        self.mid_price_history: Dict[str, Deque[float]] = {}  # symbol -> prices

        logger.info(f"Risk manager initialized with limits: {self.limits}")

    def _load_limits_from_env(self) -> RiskLimits:
        """Load risk limits from environment variables."""
        return RiskLimits(
            max_trade_notional_usd=float(os.getenv("MAX_TRADE_NOTIONAL_USD", "10000")),
            max_open_risk_usd=float(os.getenv("MAX_OPEN_RISK_USD", "50000")),
            max_venue_exposure_usd=float(os.getenv("MAX_VENUE_EXPOSURE_USD", "25000")),
            limit_basis_bps=float(os.getenv("LIMIT_BASIS_BPS", "100")),
            mid_price_lookback=int(os.getenv("MID_PRICE_LOOKBACK", "10"))
        )

    def get_circuit_breaker(self, venue: str) -> CircuitBreaker:
        """Get or create circuit breaker for venue."""
        if venue not in self.circuit_breakers:
            self.circuit_breakers[venue] = CircuitBreaker(venue)
        return self.circuit_breakers[venue]

    def check_trade_allowed(self, opp: Opportunity) -> Tuple[bool, str]:
        """
        Check if trade is allowed based on all risk limits.

        Args:
            opp: Arbitrage opportunity

        Returns:
            (allowed: bool, reason: str)
        """
        # Check circuit breakers
        buy_cb = self.get_circuit_breaker(opp.buy_venue)
        sell_cb = self.get_circuit_breaker(opp.sell_venue)

        if not buy_cb.is_available():
            return False, f"Circuit breaker open for {opp.buy_venue}"

        if not sell_cb.is_available():
            return False, f"Circuit breaker open for {opp.sell_venue}"

        # Check trade notional limit
        if opp.executable_notional_usd > self.limits.max_trade_notional_usd:
            self._emit_risk_event(
                event_type="limit_breached",
                limit_type="trade_notional",
                current_value=opp.executable_notional_usd,
                limit_value=self.limits.max_trade_notional_usd,
                symbol=opp.symbol
            )
            return False, f"Trade notional {opp.executable_notional_usd:.2f} exceeds limit {self.limits.max_trade_notional_usd:.2f}"

        # Check total open risk limit
        if self.total_open_risk + opp.executable_notional_usd > self.limits.max_open_risk_usd:
            self._emit_risk_event(
                event_type="limit_breached",
                limit_type="open_risk",
                current_value=self.total_open_risk + opp.executable_notional_usd,
                limit_value=self.limits.max_open_risk_usd
            )
            return False, f"Total open risk would exceed limit {self.limits.max_open_risk_usd:.2f}"

        # Check per-venue exposure limits
        buy_venue_exposure = self.open_positions.get(opp.buy_venue, 0.0)
        if buy_venue_exposure + opp.executable_notional_usd > self.limits.max_venue_exposure_usd:
            return False, f"Venue {opp.buy_venue} exposure would exceed limit"

        sell_venue_exposure = self.open_positions.get(opp.sell_venue, 0.0)
        if sell_venue_exposure + opp.executable_notional_usd > self.limits.max_venue_exposure_usd:
            return False, f"Venue {opp.sell_venue} exposure would exceed limit"

        # Check price sanity
        if not self.check_price_sanity(opp.symbol, opp.buy_price):
            return False, f"Buy price {opp.buy_price} fails sanity check for {opp.symbol}"

        if not self.check_price_sanity(opp.symbol, opp.sell_price):
            return False, f"Sell price {opp.sell_price} fails sanity check for {opp.symbol}"

        return True, "OK"

    def check_price_sanity(self, symbol: str, price: float) -> bool:
        """
        Check if price is within acceptable range of recent mid prices.

        Args:
            symbol: Trading pair symbol
            price: Price to check

        Returns:
            True if price passes sanity check, False otherwise
        """
        if symbol not in self.mid_price_history:
            # No history yet, accept any price
            return True

        history = self.mid_price_history[symbol]
        if len(history) == 0:
            return True

        # Calculate median of recent prices
        sorted_prices = sorted(history)
        median_price = sorted_prices[len(sorted_prices) // 2]

        # Check deviation
        deviation_bps = abs((price / median_price) - 1) * 10000

        if deviation_bps > self.limits.limit_basis_bps:
            logger.warning(
                f"[{symbol}] Price {price:.2f} deviates {deviation_bps:.2f} bps "
                f"from median {median_price:.2f} (limit: {self.limits.limit_basis_bps} bps)"
            )
            self._emit_risk_event(
                event_type="limit_breached",
                limit_type="price_sanity",
                current_value=deviation_bps,
                limit_value=self.limits.limit_basis_bps,
                symbol=symbol
            )
            return False

        return True

    def update_mid_price(self, symbol: str, mid_price: float):
        """
        Update mid price history for a symbol.

        Args:
            symbol: Trading pair symbol
            mid_price: Mid price to add
        """
        if symbol not in self.mid_price_history:
            self.mid_price_history[symbol] = deque(maxlen=self.limits.mid_price_lookback)

        self.mid_price_history[symbol].append(mid_price)

    def record_open_position(self, buy_venue: str, sell_venue: str, notional: float):
        """
        Record a new open position.

        Args:
            buy_venue: Venue for buy leg
            sell_venue: Venue for sell leg
            notional: Notional value in USD
        """
        self.open_positions[buy_venue] = self.open_positions.get(buy_venue, 0.0) + notional
        self.open_positions[sell_venue] = self.open_positions.get(sell_venue, 0.0) + notional
        self.total_open_risk += notional

        logger.debug(
            f"Position recorded: {buy_venue}/{sell_venue} ${notional:.2f} "
            f"(total open risk: ${self.total_open_risk:.2f})"
        )

    def release_position(self, buy_venue: str, sell_venue: str, notional: float):
        """
        Release a completed/closed position.

        Args:
            buy_venue: Venue for buy leg
            sell_venue: Venue for sell leg
            notional: Notional value in USD
        """
        self.open_positions[buy_venue] = max(0, self.open_positions.get(buy_venue, 0.0) - notional)
        self.open_positions[sell_venue] = max(0, self.open_positions.get(sell_venue, 0.0) - notional)
        self.total_open_risk = max(0, self.total_open_risk - notional)

        logger.debug(
            f"Position released: {buy_venue}/{sell_venue} ${notional:.2f} "
            f"(total open risk: ${self.total_open_risk:.2f})"
        )

    def _emit_risk_event(
        self,
        event_type: str,
        limit_type: str,
        current_value: float,
        limit_value: float,
        venue: Optional[str] = None,
        symbol: Optional[str] = None
    ):
        """Emit risk event for monitoring."""
        event = RiskEvent(
            event_type=event_type,
            limit_type=limit_type,
            venue=venue,
            symbol=symbol,
            current_value=current_value,
            limit_value=limit_value,
            timestamp=int(time.time() * 1000)
        )
        # Event can be logged or sent to monitoring system
        logger.info(f"Risk event: {event.dict()}")
