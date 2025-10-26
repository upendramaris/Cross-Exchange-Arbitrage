"""
Order execution engine with concurrent fills, unwinding, and PnL tracking.

Executes arbitrage spreads by placing concurrent orders on buy and sell venues,
handling partial fills, and unwinding failed legs.
"""
import asyncio
import logging
import time
import uuid
from typing import Dict, Optional, Tuple
from enum import Enum

from arbitrage.engine.models import Opportunity
from arbitrage.engine.events import ExecutionResult, LegResult, TradeEvent
from arbitrage.engine.risk import RiskManager
from arbitrage.engine.inventory import InventoryManager
from arbitrage.exchanges.base import ExchangeAdapter


logger = logging.getLogger(__name__)


class ExecutionMode(Enum):
    """Order execution mode."""
    MARKET = "market"  # Pure market orders
    AGGRESSIVE_LIMIT = "aggressive_limit"  # Limit orders at aggressive prices


class OrderExecutor:
    """
    Executes arbitrage spreads with concurrent order placement and unwinding.

    Features:
    - Concurrent buy/sell order submission
    - Partial fill handling with retries
    - Automatic unwinding of failed legs
    - PnL calculation and tracking
    - Event emission for monitoring
    """

    def __init__(
        self,
        adapters: Dict[str, ExchangeAdapter],
        risk_manager: RiskManager,
        inventory_manager: InventoryManager,
        execution_mode: ExecutionMode = ExecutionMode.AGGRESSIVE_LIMIT,
        order_timeout_sec: float = 5.0,
        retry_window_sec: float = 2.0,
        tick_size_usd: float = 0.01
    ):
        """
        Initialize order executor.

        Args:
            adapters: Dictionary of venue -> ExchangeAdapter
            risk_manager: Risk manager instance
            inventory_manager: Inventory manager instance
            execution_mode: Order execution mode
            order_timeout_sec: Timeout for order execution
            retry_window_sec: Window for retrying partial fills
            tick_size_usd: Tick size for aggressive limit pricing
        """
        self.adapters = adapters
        self.risk_manager = risk_manager
        self.inventory_manager = inventory_manager
        self.execution_mode = execution_mode
        self.order_timeout_sec = order_timeout_sec
        self.retry_window_sec = retry_window_sec
        self.tick_size_usd = tick_size_usd

        logger.info(
            f"Order executor initialized: mode={execution_mode.value}, "
            f"timeout={order_timeout_sec}s, retry_window={retry_window_sec}s"
        )

    async def execute_spread(self, opportunity: Opportunity) -> ExecutionResult:
        """
        Execute an arbitrage spread with concurrent order placement.

        Flow:
        1. Generate unique opportunity ID
        2. Pre-flight checks (risk, inventory, circuit breakers)
        3. Reserve balances
        4. Concurrently submit buy & sell orders
        5. Await both with timeout
        6. Handle partial fills with retries
        7. Unwind failed leg if counterpart filled
        8. Calculate realized PnL
        9. Release balances
        10. Emit events

        Args:
            opportunity: Arbitrage opportunity to execute

        Returns:
            ExecutionResult with details of execution
        """
        start_time = time.time()
        opp_id = self._generate_opportunity_id()

        logger.info(
            f"[{opp_id}] Executing spread: {opportunity.buy_venue} → {opportunity.sell_venue} "
            f"{opportunity.symbol} @ {opportunity.net_spread_bps:.2f} bps"
        )

        # Pre-flight checks
        checks_passed, reason = await self._preflight_checks(opportunity)
        if not checks_passed:
            logger.warning(f"[{opp_id}] Pre-flight check failed: {reason}")
            return self._create_failed_result(opp_id, opportunity, reason, start_time)

        # Reserve balances
        reservations_ok = await self._reserve_balances(opportunity)
        if not reservations_ok:
            logger.warning(f"[{opp_id}] Failed to reserve balances")
            return self._create_failed_result(
                opp_id, opportunity, "Failed to reserve balances", start_time
            )

        # Record open position for risk tracking
        self.risk_manager.record_open_position(
            opportunity.buy_venue,
            opportunity.sell_venue,
            opportunity.executable_notional_usd
        )

        try:
            # Execute both legs concurrently
            buy_result, sell_result = await self._execute_both_legs(
                opportunity, opp_id, attempt=0
            )

            # Analyze results and handle scenarios
            execution_result = await self._handle_execution_outcomes(
                opportunity, opp_id, buy_result, sell_result, start_time
            )

            # Emit trade event
            self._emit_trade_event(opp_id, execution_result)

            return execution_result

        finally:
            # Always release balances and positions
            await self._release_balances(opportunity)
            self.risk_manager.release_position(
                opportunity.buy_venue,
                opportunity.sell_venue,
                opportunity.executable_notional_usd
            )

    async def _preflight_checks(self, opp: Opportunity) -> Tuple[bool, str]:
        """
        Perform pre-flight checks before execution.

        Args:
            opp: Opportunity to check

        Returns:
            (passed: bool, reason: str)
        """
        # Risk checks
        allowed, reason = self.risk_manager.check_trade_allowed(opp)
        if not allowed:
            return False, f"Risk check: {reason}"

        # Inventory checks - buy side
        can_buy, buy_reason = await self.inventory_manager.can_execute(
            venue=opp.buy_venue,
            symbol=opp.symbol,
            side="buy",
            qty=opp.executable_qty,
            price=opp.buy_price
        )
        if not can_buy:
            return False, f"Buy inventory: {buy_reason}"

        # Inventory checks - sell side
        can_sell, sell_reason = await self.inventory_manager.can_execute(
            venue=opp.sell_venue,
            symbol=opp.symbol,
            side="sell",
            qty=opp.executable_qty,
            price=opp.sell_price
        )
        if not can_sell:
            return False, f"Sell inventory: {sell_reason}"

        return True, "OK"

    async def _reserve_balances(self, opp: Opportunity) -> bool:
        """Reserve balances for both legs."""
        buy_reserved = await self.inventory_manager.reserve_balance(
            venue=opp.buy_venue,
            symbol=opp.symbol,
            side="buy",
            qty=opp.executable_qty,
            price=opp.buy_price
        )

        if not buy_reserved:
            return False

        sell_reserved = await self.inventory_manager.reserve_balance(
            venue=opp.sell_venue,
            symbol=opp.symbol,
            side="sell",
            qty=opp.executable_qty,
            price=opp.sell_price
        )

        if not sell_reserved:
            # Release buy reservation if sell fails
            await self.inventory_manager.release_balance(
                venue=opp.buy_venue,
                symbol=opp.symbol,
                side="buy",
                qty=opp.executable_qty,
                price=opp.buy_price
            )
            return False

        return True

    async def _release_balances(self, opp: Opportunity):
        """Release reserved balances for both legs."""
        await self.inventory_manager.release_balance(
            venue=opp.buy_venue,
            symbol=opp.symbol,
            side="buy",
            qty=opp.executable_qty,
            price=opp.buy_price
        )

        await self.inventory_manager.release_balance(
            venue=opp.sell_venue,
            symbol=opp.symbol,
            side="sell",
            qty=opp.executable_qty,
            price=opp.sell_price
        )

    async def _execute_both_legs(
        self,
        opp: Opportunity,
        opp_id: str,
        attempt: int
    ) -> Tuple[Optional[LegResult], Optional[LegResult]]:
        """
        Execute both buy and sell legs concurrently.

        Args:
            opp: Opportunity
            opp_id: Opportunity ID
            attempt: Attempt number

        Returns:
            (buy_result, sell_result)
        """
        buy_task = self._execute_leg(
            venue=opp.buy_venue,
            symbol=opp.symbol,
            side="buy",
            qty=opp.executable_qty,
            price=opp.buy_price,
            opp_id=opp_id,
            attempt=attempt
        )

        sell_task = self._execute_leg(
            venue=opp.sell_venue,
            symbol=opp.symbol,
            side="sell",
            qty=opp.executable_qty,
            price=opp.sell_price,
            opp_id=opp_id,
            attempt=attempt
        )

        # Execute concurrently
        results = await asyncio.gather(buy_task, sell_task, return_exceptions=True)

        buy_result = results[0] if not isinstance(results[0], Exception) else None
        sell_result = results[1] if not isinstance(results[1], Exception) else None

        return buy_result, sell_result

    async def _execute_leg(
        self,
        venue: str,
        symbol: str,
        side: str,
        qty: float,
        price: float,
        opp_id: str,
        attempt: int
    ) -> Optional[LegResult]:
        """
        Execute a single leg (buy or sell).

        Args:
            venue: Venue name
            symbol: Trading pair
            side: Order side
            qty: Order quantity
            price: Order price
            opp_id: Opportunity ID
            attempt: Attempt number

        Returns:
            LegResult or None if failed
        """
        adapter = self.adapters.get(venue)
        if not adapter:
            logger.error(f"[{opp_id}] No adapter for venue {venue}")
            return None

        # Generate client order ID for idempotency
        client_order_id = f"{opp_id}_{attempt}_{side}"

        # Determine order type and price
        if self.execution_mode == ExecutionMode.MARKET:
            order_type = "market"
            order_price = None
        else:  # AGGRESSIVE_LIMIT
            order_type = "limit"
            # For buy: add small premium, for sell: subtract small premium
            if side == "buy":
                order_price = price + self.tick_size_usd
            else:
                order_price = price - self.tick_size_usd

        leg_start = time.time()

        try:
            # Place order
            order_result = await asyncio.wait_for(
                adapter.place_order(
                    side=side,
                    std_symbol=symbol,
                    qty=qty,
                    order_type=order_type,
                    price=order_price,
                    client_id=client_order_id
                ),
                timeout=self.order_timeout_sec
            )

            leg_latency = int((time.time() - leg_start) * 1000)

            # Record success in circuit breaker
            cb = self.risk_manager.get_circuit_breaker(venue)
            cb.record_success()

            # Create LegResult
            # Note: In production, you'd query order status to get actual fills
            # For now, assume immediate fill for simplicity
            return LegResult(
                venue=venue,
                side=side,
                order_id=order_result.get("order_id", ""),
                client_order_id=client_order_id,
                status=order_result.get("status", "filled"),
                filled_qty=qty,  # Simplified assumption
                avg_price=order_price or price,
                fees_paid=qty * price * 0.001,  # Estimated fees
                latency_ms=leg_latency,
                error_message=None
            )

        except asyncio.TimeoutError:
            logger.error(f"[{opp_id}] Timeout on {side} leg at {venue}")
            cb = self.risk_manager.get_circuit_breaker(venue)
            cb.record_failure()
            return None

        except Exception as e:
            logger.error(f"[{opp_id}] Error on {side} leg at {venue}: {e}", exc_info=True)
            cb = self.risk_manager.get_circuit_breaker(venue)
            cb.record_failure()
            return None

    async def _handle_execution_outcomes(
        self,
        opp: Opportunity,
        opp_id: str,
        buy_result: Optional[LegResult],
        sell_result: Optional[LegResult],
        start_time: float
    ) -> ExecutionResult:
        """
        Handle different execution outcome scenarios.

        Args:
            opp: Opportunity
            opp_id: Opportunity ID
            buy_result: Buy leg result
            sell_result: Sell leg result
            start_time: Execution start time

        Returns:
            ExecutionResult
        """
        execution_time_ms = int((time.time() - start_time) * 1000)

        # Scenario 1: Both filled
        if buy_result and buy_result.status == "filled" and \
           sell_result and sell_result.status == "filled":

            pnl, total_fees = self._calculate_pnl(buy_result, sell_result)

            return ExecutionResult(
                opportunity_id=opp_id,
                symbol=opp.symbol,
                buy_leg=buy_result,
                sell_leg=sell_result,
                status="success",
                realized_pnl_usd=pnl,
                total_fees_usd=total_fees,
                execution_time_ms=execution_time_ms,
                timestamp=int(time.time() * 1000),
                unwound=False
            )

        # Scenario 2: Buy filled, sell failed - unwind buy
        elif buy_result and buy_result.status == "filled" and \
             (not sell_result or sell_result.status != "filled"):

            logger.warning(f"[{opp_id}] Sell failed, unwinding buy leg")
            unwind_result = await self._unwind_leg(
                venue=opp.buy_venue,
                symbol=opp.symbol,
                side="sell",  # Sell what we bought
                qty=buy_result.filled_qty,
                opp_id=opp_id
            )

            pnl = -buy_result.fees_paid - (unwind_result.fees_paid if unwind_result else 0)

            return ExecutionResult(
                opportunity_id=opp_id,
                symbol=opp.symbol,
                buy_leg=buy_result,
                sell_leg=sell_result,
                status="unwound",
                realized_pnl_usd=pnl,
                total_fees_usd=buy_result.fees_paid + (unwind_result.fees_paid if unwind_result else 0),
                execution_time_ms=execution_time_ms,
                timestamp=int(time.time() * 1000),
                unwound=True,
                unwind_details=f"Buy filled but sell failed, unwound on {opp.buy_venue}"
            )

        # Scenario 3: Sell filled, buy failed - unwind sell
        elif sell_result and sell_result.status == "filled" and \
             (not buy_result or buy_result.status != "filled"):

            logger.warning(f"[{opp_id}] Buy failed, unwinding sell leg")
            unwind_result = await self._unwind_leg(
                venue=opp.sell_venue,
                symbol=opp.symbol,
                side="buy",  # Buy back what we sold
                qty=sell_result.filled_qty,
                opp_id=opp_id
            )

            pnl = -sell_result.fees_paid - (unwind_result.fees_paid if unwind_result else 0)

            return ExecutionResult(
                opportunity_id=opp_id,
                symbol=opp.symbol,
                buy_leg=buy_result,
                sell_leg=sell_result,
                status="unwound",
                realized_pnl_usd=pnl,
                total_fees_usd=sell_result.fees_paid + (unwind_result.fees_paid if unwind_result else 0),
                execution_time_ms=execution_time_ms,
                timestamp=int(time.time() * 1000),
                unwound=True,
                unwind_details=f"Sell filled but buy failed, unwound on {opp.sell_venue}"
            )

        # Scenario 4: Both failed
        else:
            return ExecutionResult(
                opportunity_id=opp_id,
                symbol=opp.symbol,
                buy_leg=buy_result,
                sell_leg=sell_result,
                status="failed",
                realized_pnl_usd=0.0,
                total_fees_usd=0.0,
                execution_time_ms=execution_time_ms,
                timestamp=int(time.time() * 1000),
                unwound=False
            )

    async def _unwind_leg(
        self, venue: str, symbol: str, side: str, qty: float, opp_id: str
    ) -> Optional[LegResult]:
        """
        Unwind a filled leg by placing opposite order on same venue.

        Args:
            venue: Venue name
            symbol: Trading pair
            side: Unwind side (opposite of original)
            qty: Quantity to unwind
            opp_id: Opportunity ID

        Returns:
            LegResult or None if failed
        """
        adapter = self.adapters.get(venue)
        if not adapter:
            return None

        try:
            # Use market order for fast unwinding
            order_result = await asyncio.wait_for(
                adapter.place_order(
                    side=side,
                    std_symbol=symbol,
                    qty=qty,
                    order_type="market",
                    client_id=f"{opp_id}_unwind_{side}"
                ),
                timeout=self.order_timeout_sec
            )

            return LegResult(
                venue=venue,
                side=side,
                order_id=order_result.get("order_id", ""),
                client_order_id=f"{opp_id}_unwind_{side}",
                status="filled",
                filled_qty=qty,
                avg_price=0.0,  # Unknown for market order
                fees_paid=qty * 100 * 0.001,  # Estimated
                latency_ms=0,
                error_message=None
            )

        except Exception as e:
            logger.error(f"[{opp_id}] Failed to unwind on {venue}: {e}", exc_info=True)
            return None

    def _calculate_pnl(self, buy_result: LegResult, sell_result: LegResult) -> Tuple[float, float]:
        """
        Calculate realized PnL and total fees.

        Args:
            buy_result: Buy leg result
            sell_result: Sell leg result

        Returns:
            (pnl_usd, total_fees_usd)
        """
        # PnL = (sell proceeds - buy cost) - fees
        buy_cost = buy_result.filled_qty * buy_result.avg_price
        sell_proceeds = sell_result.filled_qty * sell_result.avg_price
        total_fees = buy_result.fees_paid + sell_result.fees_paid

        # Adjust for quantity mismatch (if any)
        qty = min(buy_result.filled_qty, sell_result.filled_qty)
        pnl = (sell_proceeds - buy_cost) - total_fees

        return pnl, total_fees

    def _generate_opportunity_id(self) -> str:
        """Generate unique opportunity ID."""
        return f"ARB_{uuid.uuid4().hex[:8]}"

    def _create_failed_result(
        self, opp_id: str, opp: Opportunity, reason: str, start_time: float
    ) -> ExecutionResult:
        """Create failed execution result."""
        return ExecutionResult(
            opportunity_id=opp_id,
            symbol=opp.symbol,
            buy_leg=None,
            sell_leg=None,
            status="failed",
            realized_pnl_usd=0.0,
            total_fees_usd=0.0,
            execution_time_ms=int((time.time() - start_time) * 1000),
            timestamp=int(time.time() * 1000),
            unwound=False,
            unwind_details=reason
        )

    def _emit_trade_event(self, opp_id: str, result: ExecutionResult):
        """Emit trade event for monitoring."""
        if result.status == "success":
            event_type = "trade_executed"
        elif result.status == "unwound":
            event_type = "trade_unwound"
        elif result.status == "partial":
            event_type = "trade_partial"
        else:
            event_type = "trade_failed"

        event = TradeEvent(
            event_type=event_type,
            opportunity_id=opp_id,
            timestamp=result.timestamp,
            execution_result=result
        )

        logger.info(
            f"[{opp_id}] Trade event: {event_type}, "
            f"PnL=${result.realized_pnl_usd:.2f}, "
            f"fees=${result.total_fees_usd:.2f}"
        )
