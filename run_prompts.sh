You are a senior staff engineer. Generate a complete, production-grade Python monorepo for a real-time cross-exchange crypto arbitrage system that:

- Detects spot price spreads between multiple centralized exchanges (Binance, Coinbase, Kraken; easy to extend).
- Maintains pre-funded balances on each exchange; never relies on on-chain transfers for closing an opportunity.
- Executes simultaneous buy/sell with safety rails (partial fill handling, retry/cancel, circuit breakers).
- Computes net profitability per opportunity including taker/maker fees and slippage allowances.
- Runs 24/7 with graceful restarts; exposes metrics/health endpoints; logs structured JSON.
- Supports paper mode (no real orders) and live trading modes per-exchange.
- Persists trades/opps/PNL to Postgres; keeps fast ephemeral state in Redis.
- Ships with docker-compose for Postgres + Redis + service; unit tests; and a detailed README.

## Language & libs
- Python 3.11+, asyncio, httpx or aiohttp, websockets.
- ccxt (REST), optional ccxt.pro (if available), else use native exchange WebSockets.
- Pydantic v2 for config/schemas.
- FastAPI for admin API (health, metrics, controls).
- SQLAlchemy 2.0 (async) or psycopg for DB; alembic for migrations.
- redis-py for Redis.
- prometheus_client for metrics.
- pytest + pytest-asyncio.

## Repository layout
Create a monorepo with these files/folders:

.
├─ README.md
├─ docker-compose.yml
├─ .env.example
├─ Makefile
├─ pyproject.toml
├─ scripts/
│  ├─ dev_up.sh
│  ├─ format.sh
│  ├─ lint.sh
│  └─ migrate.sh
├─ migrations/ (alembic)
├─ arbitrage/
│  ├─ __init__.py
│  ├─ config.py
│  ├─ logging.py
│  ├─ utils/time.py
│  ├─ utils/math.py
│  ├─ utils/retry.py
│  ├─ exchanges/
│  │  ├─ base.py
│  │  ├─ binance.py
│  │  ├─ coinbase.py
│  │  └─ kraken.py
│  ├─ data/
│  │  ├─ models.py
│  │  ├─ db.py
│  │  ├─ repo.py
│  │  └─ redis_state.py
│  ├─ marketdata/
│  │  ├─ orderbook.py
│  │  ├─ aggregator.py
│  │  └─ ws_clients.py
│  ├─ engine/
│  │  ├─ fees.py
│  │  ├─ signals.py
│  │  ├─ executor.py
│  │  ├─ risk.py
│  │  ├─ inventory.py
│  │  └─ rebalancer.py
│  ├─ api/
│  │  ├─ server.py
│  │  └─ routes.py
│  └─ main.py
└─ tests/
   ├─ test_spread.py
   ├─ test_executor.py
   ├─ test_orderbook.py
   └─ conftest.py

## Core behavior

### Config (.env)
- ARB_SYMBOLS=BTC/USDT,ETH/USDT  (CSV)
- EXCHANGES=binance,coinbase,kraken
- PAPER_MODE=true|false (default true)
- MIN_GROSS_SPREAD_BPS=50   # e.g., 0.50% trigger
- MIN_NET_SPREAD_BPS=10     # e.g., 0.10% after fees+slippage
- MAX_TRADE_NOTIONAL_USD=20000
- MAX_OPEN_RISK_USD=30000
- SLIPPAGE_BPS=5            # 0.05% default
- FEE_TABLE_JSON='{"binance":{"taker":0.0004,"maker":0.0002},"coinbase":{"taker":0.005,"maker":0.001},"kraken":{"taker":0.0026,"maker":0.0016}}'
- REDIS_URL=redis://redis:6379/0
- DB_URL=postgresql+asyncpg://postgres:postgres@db:5432/arb
- ADMIN_HOST=0.0.0.0
- ADMIN_PORT=8080

### Market data
- Maintain best bid/ask and top N depth (configurable) for each (exchange, symbol) via WebSocket.
- Normalize symbols (e.g., BTC/USDT -> binance: BTCUSDT, coinbase: BTC-USDT, kraken: XBT/USDT).
- Emit a unified tick to aggregator with timestamp (ms), best bid/ask, and cumulative depth at top levels.

### Signal generation
- For each symbol, compute cross-exchange spreads:
  - Spread(A→B) = (Bid_B - Ask_A) / Ask_A
  - Compute net spread after fees(A taker + B taker) and slippage allowance (bps).
- Trigger opportunity only if:
  - gross_spread_bps ≥ MIN_GROSS_SPREAD_BPS
  - net_spread_bps ≥ MIN_NET_SPREAD_BPS
  - orderbook depth can fill desired notional at or better than prices used.
  - inventory & risk checks pass (position/venue caps).

### Execution
- Send concurrent orders: buy on cheaper venue, sell on richer venue.
- Use taker orders by default (market or aggressive limit within top of book).
- Atomicity model:
  - Submit both; if one fills and the other partially fills, immediately place follow-up to flatten delta within max slippage.
  - If second leg rejects/timeouts, fail-safe: immediately unwind the filled side on same venue.
- All orders carry idempotency keys; retries are safe.
- Store trade, fills, realized PnL, fees, latency.

### Risk
- Circuit breakers: disable venue if 5 consecutive failures in 1 min; global kill switch.
- Per-venue caps (max notional per trade; per-hour turnover).
- Net inventory caps per asset and per venue.
- Price sanity checks vs last mid; reject if divergence > X bps.

### Persistence/metrics
- Postgres tables: trades, fills, opportunities, balances, venue_health, configs.
- Redis keys:
  - orderbook:{venue}:{symbol}
  - balances:{venue}
  - open_orders:{venue}
- Prometheus metrics: opportunities_found, opportunities_executed, pnl_realized, order_latency_ms, ws_reconnects, venue_circuit_open.

### API (FastAPI)
- GET /health, /metrics
- GET /state/orderbook?venue=&symbol=
- GET /balances
- POST /controls/kill_switch  (enable/disable)
- POST /controls/paper_mode   (toggle)
- POST /controls/thresholds   (update bps)
- GET /opportunities?since=
- GET /trades?since=

### Tests
- Unit tests for spread math, net profitability calc (fees+slippage), partial fill handling, retry logic, and orderbook merge.
- Mocks for exchange adapters (simulate fills/latency/failures).

### README
- Clear run instructions:
  - `cp .env.example .env`
  - `docker-compose up -d`
  - `make migrate`
  - `make run`
- How to switch PAPER_MODE=false and add API keys (explain where to place them securely).
- Operational runbook: common failures & how the bot responds.

### Implementation Notes
- Exchange adapters implement: 
  - `translate_symbol()`, `get_ws_subscribe_message()`
  - `normalize_ticker()/normalize_book()`
  - `place_order(side, symbol, qty, type="market"/"limit", price=None, client_id=...)`
  - `cancel_order(order_id)`
  - `fetch_balance()`
- Use native WS if ccxt.pro not available; fallback to REST for order submit (with retry/backoff + idempotency).
- Use Pydantic models for normalized ticks, opportunities, orders, trades.
- Prefer asyncio.create_task for concurrent legs; guard with timeouts.
- Implement slippage simulation using cumulative depth across top levels.

Generate all files fully populated (no placeholders). Provide concise, readable, well-commented code.
