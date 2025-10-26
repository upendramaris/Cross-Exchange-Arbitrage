"""
Arbitrage opportunity detection and signal generation.

Analyzes market data ticks across multiple venues to identify profitable
arbitrage opportunities with sufficient depth.
"""
import logging
import time
from typing import Dict, List, Optional
from itertools import combinations

from arbitrage.engine.models import Tick, Opportunity, DepthInfo
from arbitrage.engine.fees import get_fee_manager, FeeManager


logger = logging.getLogger(__name__)


def find_opportunities(
    ticks_by_symbol: Dict[str, List[Tick]],
    target_notional_usd: float = 1000.0,
    min_gross_spread_bps: float = 10.0,
    min_net_spread_bps: float = 5.0,
    slippage_bps: float = 5.0,
    max_opportunities: int = 10,
    stale_threshold_ms: int = 5000,
    fee_manager: Optional[FeeManager] = None
) -> List[Opportunity]:
    """
    Find arbitrage opportunities across multiple venues.

    For each symbol, evaluates all venue pairs (A→B) and identifies
    opportunities where:
    1. Gross spread >= min_gross_spread_bps
    2. Net spread (after fees/slippage) >= min_net_spread_bps
    3. Sufficient depth exists for target_notional_usd

    Args:
        ticks_by_symbol: Dictionary mapping symbol -> list of ticks from different venues
        target_notional_usd: Target trade size in USD (default $1000)
        min_gross_spread_bps: Minimum gross spread threshold in bps (default 10)
        min_net_spread_bps: Minimum net spread threshold in bps (default 5)
        slippage_bps: Assumed slippage per side in bps (default 5)
        max_opportunities: Maximum number of opportunities to return (default 10)
        stale_threshold_ms: Reject ticks older than this (default 5000ms)
        fee_manager: Optional FeeManager instance (uses global if None)

    Returns:
        List of Opportunity objects sorted by net_spread_bps descending

    Example:
        >>> ticks = {
        ...     "BTC/USDT": [
        ...         Tick(venue="binance", symbol="BTC/USDT", bid=50000, ask=50001, ...),
        ...         Tick(venue="coinbase", symbol="BTC/USDT", bid=50010, ask=50011, ...)
        ...     ]
        ... }
        >>> opportunities = find_opportunities(ticks, target_notional_usd=5000)
        >>> for opp in opportunities:
        ...     print(f"{opp.buy_venue} -> {opp.sell_venue}: {opp.net_spread_bps:.2f} bps")
    """
    if fee_manager is None:
        fee_manager = get_fee_manager()

    all_opportunities: List[Opportunity] = []
    current_time_ms = int(time.time() * 1000)

    # Process each symbol
    for symbol, ticks in ticks_by_symbol.items():
        if len(ticks) < 2:
            # Need at least 2 venues for arbitrage
            continue

        # Filter out stale ticks
        fresh_ticks = [
            tick for tick in ticks
            if (current_time_ms - tick.ts) <= stale_threshold_ms
        ]

        if len(fresh_ticks) < 2:
            logger.debug(f"[{symbol}] Insufficient fresh ticks ({len(fresh_ticks)}/2)")
            continue

        # Evaluate all venue pairs (A→B)
        for buy_tick, sell_tick in combinations(fresh_ticks, 2):
            # Try both directions: A→B and B→A
            for buy, sell in [(buy_tick, sell_tick), (sell_tick, buy_tick)]:
                # Skip if same venue
                if buy.venue == sell.venue:
                    continue

                # Get prices
                buy_price = buy.ask  # We buy at the ask
                sell_price = sell.bid  # We sell at the bid

                # Quick sanity check: sell price must be > buy price
                if sell_price <= buy_price:
                    continue

                # Calculate spreads
                gross_spread_bps, net_spread_bps = fee_manager.net_spread_bps(
                    buy_venue=buy.venue,
                    sell_venue=sell.venue,
                    buy_price=buy_price,
                    sell_price=sell_price,
                    slippage_bps=slippage_bps,
                    use_maker_fees=False  # Use taker fees (conservative)
                )

                # Filter by spread thresholds
                if gross_spread_bps < min_gross_spread_bps:
                    continue
                if net_spread_bps < min_net_spread_bps:
                    continue

                # Validate depth and calculate executable quantity
                opportunity = _validate_depth_and_create_opportunity(
                    symbol=symbol,
                    buy_tick=buy,
                    sell_tick=sell,
                    buy_price=buy_price,
                    sell_price=sell_price,
                    gross_spread_bps=gross_spread_bps,
                    net_spread_bps=net_spread_bps,
                    target_notional_usd=target_notional_usd,
                    current_time_ms=current_time_ms
                )

                if opportunity:
                    all_opportunities.append(opportunity)

    # Sort by net spread descending and limit results
    all_opportunities.sort(key=lambda x: x.net_spread_bps, reverse=True)

    if len(all_opportunities) > max_opportunities:
        all_opportunities = all_opportunities[:max_opportunities]

    logger.info(f"Found {len(all_opportunities)} opportunities across {len(ticks_by_symbol)} symbols")

    return all_opportunities


def _validate_depth_and_create_opportunity(
    symbol: str,
    buy_tick: Tick,
    sell_tick: Tick,
    buy_price: float,
    sell_price: float,
    gross_spread_bps: float,
    net_spread_bps: float,
    target_notional_usd: float,
    current_time_ms: int
) -> Optional[Opportunity]:
    """
    Validate that sufficient depth exists and create Opportunity object.

    Args:
        symbol: Trading pair symbol
        buy_tick: Tick for buy venue
        sell_tick: Tick for sell venue
        buy_price: Buy execution price
        sell_price: Sell execution price
        gross_spread_bps: Gross spread in bps
        net_spread_bps: Net spread in bps
        target_notional_usd: Target trade size in USD
        current_time_ms: Current timestamp in ms

    Returns:
        Opportunity object if depth is sufficient, None otherwise
    """
    # Calculate target quantity in base currency
    target_qty = target_notional_usd / buy_price

    # Check buy-side depth (we need to buy at ask)
    buy_depth_info = _check_depth(
        tick=buy_tick,
        side="ask",
        target_qty=target_qty,
        price=buy_price
    )

    if not buy_depth_info:
        logger.debug(
            f"[{symbol}] Insufficient buy depth on {buy_tick.venue}: "
            f"need {target_qty:.4f}, available depth insufficient"
        )
        return None

    # Check sell-side depth (we need to sell at bid)
    sell_depth_info = _check_depth(
        tick=sell_tick,
        side="bid",
        target_qty=target_qty,
        price=sell_price
    )

    if not sell_depth_info:
        logger.debug(
            f"[{symbol}] Insufficient sell depth on {sell_tick.venue}: "
            f"need {target_qty:.4f}, available depth insufficient"
        )
        return None

    # Calculate executable quantity (minimum of buy and sell side)
    executable_qty = min(buy_depth_info.cumulative_qty, sell_depth_info.cumulative_qty)
    executable_notional_usd = executable_qty * buy_price

    # Ensure we have at least some executable quantity
    if executable_qty <= 0 or executable_notional_usd < (target_notional_usd * 0.1):
        # Less than 10% of target is too small
        logger.debug(
            f"[{symbol}] Executable quantity too small: "
            f"{executable_notional_usd:.2f} USD < {target_notional_usd * 0.1:.2f} USD"
        )
        return None

    # Create opportunity
    try:
        opportunity = Opportunity(
            symbol=symbol,
            buy_venue=buy_tick.venue,
            sell_venue=sell_tick.venue,
            buy_price=buy_price,
            sell_price=sell_price,
            gross_spread_bps=gross_spread_bps,
            net_spread_bps=net_spread_bps,
            executable_qty=executable_qty,
            executable_notional_usd=executable_notional_usd,
            buy_depth=buy_depth_info,
            sell_depth=sell_depth_info,
            timestamp=current_time_ms
        )
        return opportunity

    except Exception as e:
        logger.error(f"[{symbol}] Failed to create opportunity: {e}", exc_info=True)
        return None


def _check_depth(
    tick: Tick,
    side: str,
    target_qty: float,
    price: float
) -> Optional[DepthInfo]:
    """
    Check if sufficient depth exists at a given side.

    Args:
        tick: Market data tick
        side: "bid" or "ask"
        target_qty: Target quantity to execute
        price: Execution price

    Returns:
        DepthInfo if sufficient depth exists, None otherwise
    """
    if side == "bid":
        # For bids, we're selling, so check bid side quantities
        qty_L1 = tick.bid_qty_L1
        qty_L2 = tick.bid_qty_L2
        qty_L3 = tick.bid_qty_L3
        level_price = tick.bid
    else:  # ask
        # For asks, we're buying, so check ask side quantities
        qty_L1 = tick.ask_qty_L1
        qty_L2 = tick.ask_qty_L2
        qty_L3 = tick.ask_qty_L3
        level_price = tick.ask

    # Check each level to see if we have sufficient depth
    # L1 first (best execution)
    if qty_L1 >= target_qty:
        return DepthInfo(
            level=1,
            price=level_price,
            cumulative_qty=qty_L1,
            cumulative_notional_usd=qty_L1 * price
        )

    # L2 next
    if qty_L2 >= target_qty:
        return DepthInfo(
            level=2,
            price=level_price,
            cumulative_qty=qty_L2,
            cumulative_notional_usd=qty_L2 * price
        )

    # L3 last
    if qty_L3 >= target_qty:
        return DepthInfo(
            level=3,
            price=level_price,
            cumulative_qty=qty_L3,
            cumulative_notional_usd=qty_L3 * price
        )

    # Insufficient depth even at L3
    return None


def filter_opportunities_by_risk(
    opportunities: List[Opportunity],
    max_notional_per_venue: float = 10000.0,
    max_spread_circuit_breaker_bps: float = 500.0
) -> List[Opportunity]:
    """
    Apply risk filters to opportunities.

    Args:
        opportunities: List of opportunities to filter
        max_notional_per_venue: Maximum notional per venue (default $10k)
        max_spread_circuit_breaker_bps: Reject spreads above this (likely bad data)

    Returns:
        Filtered list of opportunities
    """
    filtered = []
    venue_exposure: Dict[str, float] = {}

    for opp in opportunities:
        # Circuit breaker: reject unrealistic spreads (likely bad data)
        if opp.gross_spread_bps > max_spread_circuit_breaker_bps:
            logger.warning(
                f"[{opp.symbol}] Rejecting opportunity with unrealistic spread: "
                f"{opp.gross_spread_bps:.2f} bps"
            )
            continue

        # Check venue exposure limits
        buy_exposure = venue_exposure.get(opp.buy_venue, 0.0)
        sell_exposure = venue_exposure.get(opp.sell_venue, 0.0)

        if buy_exposure + opp.executable_notional_usd > max_notional_per_venue:
            logger.debug(
                f"[{opp.symbol}] Buy venue {opp.buy_venue} exposure limit reached"
            )
            continue

        if sell_exposure + opp.executable_notional_usd > max_notional_per_venue:
            logger.debug(
                f"[{opp.symbol}] Sell venue {opp.sell_venue} exposure limit reached"
            )
            continue

        # Add to exposure tracking
        venue_exposure[opp.buy_venue] = buy_exposure + opp.executable_notional_usd
        venue_exposure[opp.sell_venue] = sell_exposure + opp.executable_notional_usd

        filtered.append(opp)

    logger.info(f"Risk filtering: {len(opportunities)} -> {len(filtered)} opportunities")

    return filtered
