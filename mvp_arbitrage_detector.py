#!/usr/bin/env python3
"""
MVP Arbitrage Detector - BTC/USDT Cross-Exchange Opportunity Scanner
Monitors Binance and Coinbase WebSocket feeds for arbitrage opportunities.
"""
import asyncio
import json
import time
from dataclasses import dataclass
from typing import Dict, Optional
import websockets

# ============================================================================
# CONFIGURATION
# ============================================================================
BINANCE_WS_URL = "wss://stream.binance.com:9443/ws/btcusdt@bookTicker"
COINBASE_WS_URL = "wss://ws-feed.exchange.coinbase.com"

# Fee structure (in decimal: 0.0004 = 0.04%)
BINANCE_TAKER_FEE = 0.0004  # 0.04%
COINBASE_TAKER_FEE = 0.0050  # 0.50%
SLIPPAGE_BPS = 5  # 5 basis points = 0.05%
SLIPPAGE_RATE = SLIPPAGE_BPS / 10000

# Opportunity threshold
OPPORTUNITY_THRESHOLD = 0.0010  # 0.10%

# Spread calculation interval
SPREAD_CHECK_INTERVAL_MS = 200
SPREAD_CHECK_INTERVAL_S = SPREAD_CHECK_INTERVAL_MS / 1000

# Reconnection settings
INITIAL_BACKOFF_S = 0.5
MAX_BACKOFF_S = 5.0


# ============================================================================
# DATA STRUCTURES
# ============================================================================
@dataclass
class Quote:
    """Normalized bid/ask quote from an exchange"""
    bid: float
    ask: float
    timestamp: float


# ============================================================================
# GLOBAL STATE
# ============================================================================
state: Dict[str, Optional[Quote]] = {
    "binance": None,
    "coinbase": None
}


# ============================================================================
# EXCHANGE-SPECIFIC HANDLERS
# ============================================================================
async def binance_feed_handler(ws_url: str):
    """Handle Binance WebSocket feed with reconnection logic"""
    backoff = INITIAL_BACKOFF_S

    while True:
        try:
            async with websockets.connect(ws_url) as ws:
                print(f"[BINANCE] Connected to {ws_url}")
                backoff = INITIAL_BACKOFF_S  # Reset backoff on successful connection

                async for message in ws:
                    data = json.loads(message)
                    # Binance bookTicker format: {u: updateId, s: symbol, b: bid, B: bidQty, a: ask, A: askQty}
                    state["binance"] = Quote(
                        bid=float(data["b"]),
                        ask=float(data["a"]),
                        timestamp=time.time()
                    )

        except (websockets.exceptions.WebSocketException, ConnectionError, OSError) as e:
            print(f"[BINANCE] Connection error: {e}. Reconnecting in {backoff:.1f}s...")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF_S)
        except Exception as e:
            print(f"[BINANCE] Unexpected error: {e}. Reconnecting in {backoff:.1f}s...")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF_S)


async def coinbase_feed_handler(ws_url: str):
    """Handle Coinbase WebSocket feed with reconnection logic"""
    backoff = INITIAL_BACKOFF_S

    while True:
        try:
            async with websockets.connect(ws_url) as ws:
                # Subscribe to ticker channel for BTC-USD
                subscribe_msg = {
                    "type": "subscribe",
                    "product_ids": ["BTC-USD"],
                    "channels": ["ticker"]
                }
                await ws.send(json.dumps(subscribe_msg))
                print(f"[COINBASE] Connected and subscribed to BTC-USD ticker")
                backoff = INITIAL_BACKOFF_S  # Reset backoff on successful connection

                async for message in ws:
                    data = json.loads(message)

                    # Only process ticker updates (ignore subscriptions confirmations)
                    if data.get("type") == "ticker":
                        # Coinbase ticker: {type: ticker, best_bid, best_ask, time, ...}
                        state["coinbase"] = Quote(
                            bid=float(data["best_bid"]),
                            ask=float(data["best_ask"]),
                            timestamp=time.time()
                        )

        except (websockets.exceptions.WebSocketException, ConnectionError, OSError) as e:
            print(f"[COINBASE] Connection error: {e}. Reconnecting in {backoff:.1f}s...")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF_S)
        except Exception as e:
            print(f"[COINBASE] Unexpected error: {e}. Reconnecting in {backoff:.1f}s...")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF_S)


# ============================================================================
# SPREAD CALCULATION & OPPORTUNITY DETECTION
# ============================================================================
def calculate_net_spread(buy_price: float, sell_price: float, buy_fee: float, sell_fee: float) -> float:
    """
    Calculate net spread after fees and slippage.

    Net spread = (sell_price_net - buy_price_net) / buy_price_net
    where:
      - buy_price_net = buy_price * (1 + buy_fee + slippage)
      - sell_price_net = sell_price * (1 - sell_fee - slippage)
    """
    buy_price_net = buy_price * (1 + buy_fee + SLIPPAGE_RATE)
    sell_price_net = sell_price * (1 - sell_fee - SLIPPAGE_RATE)
    return (sell_price_net - buy_price_net) / buy_price_net


async def spread_monitor():
    """Monitor spreads every 200ms and detect arbitrage opportunities"""
    print(f"[MONITOR] Starting spread monitor (checking every {SPREAD_CHECK_INTERVAL_MS}ms)")

    while True:
        await asyncio.sleep(SPREAD_CHECK_INTERVAL_S)

        # Only calculate if we have fresh data from both exchanges
        binance_quote = state.get("binance")
        coinbase_quote = state.get("coinbase")

        if not binance_quote or not coinbase_quote:
            continue

        # Check data freshness (ignore if older than 5 seconds)
        current_time = time.time()
        if current_time - binance_quote.timestamp > 5 or current_time - coinbase_quote.timestamp > 5:
            continue

        # Calculate both directions
        # Direction 1: Buy on Binance, Sell on Coinbase
        spread_bin_to_coin = calculate_net_spread(
            buy_price=binance_quote.ask,
            sell_price=coinbase_quote.bid,
            buy_fee=BINANCE_TAKER_FEE,
            sell_fee=COINBASE_TAKER_FEE
        )

        # Direction 2: Buy on Coinbase, Sell on Binance
        spread_coin_to_bin = calculate_net_spread(
            buy_price=coinbase_quote.ask,
            sell_price=binance_quote.bid,
            buy_fee=COINBASE_TAKER_FEE,
            sell_fee=BINANCE_TAKER_FEE
        )

        # Report opportunities
        if spread_bin_to_coin >= OPPORTUNITY_THRESHOLD:
            print(
                f"[OPPORTUNITY] BIN→COIN | Net Spread: {spread_bin_to_coin*100:.3f}% | "
                f"Buy@Binance: ${binance_quote.ask:.2f} | Sell@Coinbase: ${coinbase_quote.bid:.2f} | "
                f"Timestamps: BIN={binance_quote.timestamp:.3f}, COIN={coinbase_quote.timestamp:.3f}"
            )

        if spread_coin_to_bin >= OPPORTUNITY_THRESHOLD:
            print(
                f"[OPPORTUNITY] COIN→BIN | Net Spread: {spread_coin_to_bin*100:.3f}% | "
                f"Buy@Coinbase: ${coinbase_quote.ask:.2f} | Sell@Binance: ${binance_quote.bid:.2f} | "
                f"Timestamps: COIN={coinbase_quote.timestamp:.3f}, BIN={binance_quote.timestamp:.3f}"
            )


# ============================================================================
# MAIN ENTRY POINT
# ============================================================================
async def main():
    """Launch all async tasks"""
    print("=" * 80)
    print("MVP Arbitrage Detector - BTC/USDT")
    print("=" * 80)
    print(f"Binance taker fee: {BINANCE_TAKER_FEE*100:.2f}%")
    print(f"Coinbase taker fee: {COINBASE_TAKER_FEE*100:.2f}%")
    print(f"Slippage assumption: {SLIPPAGE_BPS} bps ({SLIPPAGE_RATE*100:.2f}%)")
    print(f"Opportunity threshold: {OPPORTUNITY_THRESHOLD*100:.2f}%")
    print("=" * 80)

    # Launch all tasks concurrently
    await asyncio.gather(
        binance_feed_handler(BINANCE_WS_URL),
        coinbase_feed_handler(COINBASE_WS_URL),
        spread_monitor()
    )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[SHUTDOWN] Shutting down gracefully...")
