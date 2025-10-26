# Cross-Exchange Arbitrage Trading System

Production-ready cryptocurrency arbitrage system for detecting and executing profitable spreads across multiple exchanges.

## Features

- 🔄 **Multi-Exchange**: Binance, Coinbase, Kraken support
- ⚡ **Real-Time**: WebSocket feeds with L2 order book aggregation
- 🎯 **Smart Execution**: Concurrent orders with automatic unwinding
- 🛡️ **Risk Management**: Circuit breakers, position limits, price validation
- 📊 **Monitoring**: Prometheus metrics, REST API, structured logging
- 💾 **Persistence**: PostgreSQL + Redis for state management
- 🧪 **Paper Trading**: Test without risking capital
- ⚖️ **Inventory Rebalancing**: Natural and manual rebalancing strategies

## Quick Start

See `INFRASTRUCTURE_COMPLETE.md` for detailed setup instructions.

---

# Operations Runbook

## Kill Switch

### Overview
The kill switch immediately halts all trading activity while preserving system state. Use in emergency situations or for planned maintenance.

### Toggle via API

**Enable kill switch (stop trading):**
```bash
curl -X POST http://localhost:8080/controls/kill_switch \
  -H "Content-Type: application/json" \
  -d '{"enabled": true}'
```

**Disable kill switch (resume trading):**
```bash
curl -X POST http://localhost:8080/controls/kill_switch \
  -H "Content-Type: application/json" \
  -d '{"enabled": false}'
```

### Toggle via Environment

Add to `.env`:
```bash
KILL_SWITCH_ENABLED=true  # Stops all trading
```

Restart application for changes to take effect.

### Expected Behavior

When kill switch is **enabled**:
- ✅ Existing orders remain active (complete or cancel manually if needed)
- ✅ No new arbitrage opportunities will be executed
- ✅ WebSocket feeds continue streaming (maintains market data)
- ✅ API endpoints remain accessible
- ✅ Inventory tracking continues
- ⚠️ All execution attempts return immediately with status "kill_switch_active"

### Verify Kill Switch State

```bash
# Check health endpoint
curl http://localhost:8080/health

# Response includes:
{
  "status": "healthy",
  "kill_switch_enabled": true,
  "timestamp": "2025-01-15T10:30:00Z"
}
```

### Use Cases

- **Exchange maintenance**: Venue announces scheduled downtime
- **Abnormal market conditions**: Flash crash, extreme volatility
- **Configuration changes**: Updating fee tables, risk limits
- **Emergency stop**: Unexpected losses, suspected system issues

---

## Circuit Breakers

### Overview
Per-venue circuit breakers automatically halt trading with a specific exchange after repeated failures, preventing cascading errors.

### States

**CLOSED** (Normal):
- All orders are allowed
- Venue is healthy

**OPEN** (Tripped):
- No orders allowed to this venue
- Triggered after `CIRCUIT_BREAKER_FAILURE_THRESHOLD` failures (default: 3) within `CIRCUIT_BREAKER_WINDOW_SEC` (default: 60s)
- Automatic timeout: `CIRCUIT_BREAKER_TIMEOUT_SEC` (default: 30s)

**HALF_OPEN** (Testing):
- After timeout expires, allows ONE test order
- Success → transition to CLOSED
- Failure → transition back to OPEN (with extended timeout)

### Triggering Conditions

Circuit breaker trips when venue experiences:
- Order rejections (insufficient balance, invalid parameters)
- Timeouts (> `ORDER_TIMEOUT_SEC`)
- Rate limit errors (429 status)
- Exchange errors (5xx responses)

### Check Circuit Breaker Status

```bash
# View all circuit breaker states
curl http://localhost:8080/metrics | grep circuit_breaker_state

# Response:
# arbitrage_circuit_breaker_state{venue="binance"} 0  # CLOSED
# arbitrage_circuit_breaker_state{venue="coinbase"} 1  # OPEN
# arbitrage_circuit_breaker_state{venue="kraken"} 2  # HALF_OPEN
```

### Manual Reset

```bash
# Reset specific venue circuit breaker
curl -X POST http://localhost:8080/controls/circuit_breaker \
  -H "Content-Type: application/json" \
  -d '{"venue": "coinbase", "action": "reset"}'
```

### Monitoring

Watch logs for circuit breaker events:
```bash
# Filter logs for circuit breaker activity
docker-compose logs -f app | grep "circuit_breaker"

# Example log output:
# {"level": "warning", "venue": "coinbase", "event": "circuit_breaker_opened", "failure_count": 3, "window_sec": 60}
# {"level": "info", "venue": "coinbase", "event": "circuit_breaker_half_open", "timeout_elapsed": 30}
# {"level": "info", "venue": "coinbase", "event": "circuit_breaker_closed", "test_success": true}
```

### Configuration

Adjust circuit breaker sensitivity in `.env`:
```bash
# Stricter (faster to trip)
CIRCUIT_BREAKER_FAILURE_THRESHOLD=2
CIRCUIT_BREAKER_WINDOW_SEC=30
CIRCUIT_BREAKER_TIMEOUT_SEC=60

# Looser (more tolerant)
CIRCUIT_BREAKER_FAILURE_THRESHOLD=5
CIRCUIT_BREAKER_WINDOW_SEC=120
CIRCUIT_BREAKER_TIMEOUT_SEC=20
```

---

## Paper Mode Smoke Test

### 24-Hour Testing Procedure

Before going live with real funds, run a comprehensive 24-hour paper trading test.

### Setup

1. **Configure paper mode:**
```bash
# .env
PAPER_MODE=true
LOG_LEVEL=INFO
MIN_NET_SPREAD_BPS=5.0
TRADING_SYMBOLS=BTC/USDT,ETH/USDT
ACTIVE_VENUES=binance,coinbase,kraken
```

2. **Start services:**
```bash
docker-compose up -d
docker-compose logs -f app
```

### Expected Logs

**Startup (first 5 minutes):**
```
✅ WebSocket connections established (all venues)
✅ Initial balance fetch successful
✅ Order books synchronized
✅ First opportunity detected
✅ First trade executed (paper mode)
```

**Steady state (after 1 hour):**
```
INFO: Opportunity detected: BTC/USDT binance->coinbase, net=12.5 bps
INFO: Executing spread: buy binance @ $50000, sell coinbase @ $50062
INFO: Trade completed: status=success, pnl_usd=$5.23, latency_ms=187
INFO: Balance updated: binance BTC +0.1, coinbase USDT +5006.2
```

**WebSocket reconnections (expected occasionally):**
```
WARNING: WebSocket disconnected: venue=binance, reason=timeout
INFO: Reconnecting with backoff: attempt=1, delay_sec=0.5
INFO: WebSocket reconnected: venue=binance
```

### Metrics to Monitor

Check Prometheus metrics every 4 hours:

```bash
curl http://localhost:9090/metrics
```

**Key metrics:**

| Metric | Expected Range | Alert If |
|--------|----------------|----------|
| `arbitrage_opportunities_detected_total` | 50-500/hour | < 10/hour |
| `arbitrage_trades_executed_total` | 10-100/hour | 0 trades for > 1 hour |
| `arbitrage_execution_success_ratio` | > 0.90 | < 0.85 |
| `arbitrage_pnl_realized_usd` | Positive trend | Negative after 24h |
| `arbitrage_order_latency_ms{p95}` | < 500ms | > 1000ms |
| `arbitrage_circuit_breaker_trips_total` | 0-2 | > 5 |
| `arbitrage_websocket_reconnects_total` | 0-10 | > 30 |

### Success Criteria

After 24 hours, verify:

- ✅ **No crashes**: Application uptime = 100%
- ✅ **Trades executed**: At least 50 successful paper trades
- ✅ **Positive PnL**: Cumulative realized PnL > $0 (paper)
- ✅ **Low errors**: Execution success ratio ≥ 90%
- ✅ **Stable connections**: < 5 circuit breaker trips per venue
- ✅ **Reasonable latency**: p95 order latency < 500ms
- ✅ **No stale books**: All order books updating within 5s

### Troubleshooting Test Failures

**No opportunities detected:**
- Check `MIN_NET_SPREAD_BPS` (may be too high)
- Verify WebSocket connections active
- Check exchange fee configurations in `config/fees.json`

**High execution failures:**
- Review circuit breaker logs
- Check for 429 rate limit errors
- Verify paper mode is enabled (no real API key issues)

**Negative PnL in paper mode:**
- **This is a red flag** - indicates incorrect fee calculations or execution logic
- Review fee configurations
- Check slippage assumptions
- Verify spread calculation logic

---

## Going Live Checklist

### Staged Rollout Strategy

**Never enable all venues simultaneously.** Follow this conservative rollout:

### Stage 1: Single Venue Paper → Live (Week 1)

**Day 1-2: Final paper test**
```bash
# .env
PAPER_MODE=true
ACTIVE_VENUES=binance  # One venue only
MIN_NET_SPREAD_BPS=15.0  # Conservative
MAX_TRADE_NOTIONAL_USD=1000
TRADING_SYMBOLS=BTC/USDT  # One symbol only
```

- ✅ Run 48-hour paper test
- ✅ Verify ≥ 95% execution success
- ✅ Verify positive PnL trend

**Day 3: Go live on Binance only**
```bash
# .env - CRITICAL CHANGES
PAPER_MODE=false  # ⚠️ REAL TRADING ENABLED
ACTIVE_VENUES=binance  # Still one venue
MIN_NET_SPREAD_BPS=20.0  # Extra conservative for first live trades
MAX_TRADE_NOTIONAL_USD=500  # Very small size
MAX_OPEN_RISK_USD=2500
```

**Day 3-7: Monitor first 50 live trades**

Track every trade manually:
```bash
# Watch trades in real-time
curl http://localhost:8080/trades | jq '.trades[] | {symbol, pnl_usd, status}'

# Check balances frequently
curl http://localhost:8080/balances
```

**Success criteria for first 50 trades:**
- ✅ Execution success ratio ≥ 95%
- ✅ Realized PnL > $0 (cumulative)
- ✅ No balance discrepancies
- ✅ Order latency p95 < 500ms
- ✅ Zero circuit breaker trips
- ✅ All trades reconcile with exchange history

### Stage 2: Increase Position Size (Week 2)

If Stage 1 successful after 50+ trades:

```bash
# Gradual size increases
# Day 8-9
MAX_TRADE_NOTIONAL_USD=1000
MAX_OPEN_RISK_USD=5000

# Day 10-11
MAX_TRADE_NOTIONAL_USD=2000
MAX_OPEN_RISK_USD=10000

# Day 12-14
MAX_TRADE_NOTIONAL_USD=5000
MAX_OPEN_RISK_USD=25000
```

**Monitor closely:**
- Balance drift (should trigger rebalancing recommendations)
- Execution quality (should remain ≥ 95%)
- Realized PnL (should scale proportionally with size)

### Stage 3: Add Second Venue (Week 3)

```bash
# .env
ACTIVE_VENUES=binance,coinbase  # Two venues
MIN_NET_SPREAD_BPS=15.0  # Can reduce now
MAX_TRADE_NOTIONAL_USD=3000  # Back to conservative
```

**Critical checks:**
- ✅ Fund Coinbase account adequately
- ✅ Verify Coinbase API keys have trade permissions
- ✅ Test Coinbase circuit breaker manually (submit invalid order, verify it trips)
- ✅ Run 24h with both venues before increasing size

### Stage 4: Add Third Venue (Week 4)

```bash
ACTIVE_VENUES=binance,coinbase,kraken
```

Repeat Stage 3 process.

### Stage 5: Add Symbols (Week 5+)

Only after all venues stable for 1 week:

```bash
# Add one symbol at a time
TRADING_SYMBOLS=BTC/USDT,ETH/USDT

# Monitor for 48h, then add more
TRADING_SYMBOLS=BTC/USDT,ETH/USDT,BTC/USD
```

### Stage 6: Production Configuration (Week 6+)

Final production config after all stages successful:

```bash
# .env - Production
PAPER_MODE=false
ACTIVE_VENUES=binance,coinbase,kraken
TRADING_SYMBOLS=BTC/USDT,ETH/USDT,BTC/USD,ETH/USD

MIN_NET_SPREAD_BPS=10.0
MAX_TRADE_NOTIONAL_USD=10000
MAX_OPEN_RISK_USD=50000
MAX_VENUE_EXPOSURE_USD=25000

CIRCUIT_BREAKER_FAILURE_THRESHOLD=3
CIRCUIT_BREAKER_WINDOW_SEC=60
CIRCUIT_BREAKER_TIMEOUT_SEC=30

REBALANCE_LOWER_THRESHOLD_PCT=20.0
REBALANCE_UPPER_THRESHOLD_PCT=50.0
```

### Emergency Rollback

If any stage shows:
- Execution success ratio < 90%
- Negative PnL for > 4 hours
- Frequent circuit breaker trips (> 5/day per venue)
- Balance discrepancies

**Immediately:**
1. Enable kill switch: `curl -X POST localhost:8080/controls/kill_switch -d '{"enabled":true}'`
2. Set `PAPER_MODE=true`
3. Review logs and metrics
4. Identify root cause before resuming

---

## Compliance & Security

### API Key Management

**Storage:**
- ✅ **DO**: Store in `.env` file (gitignored) or secret manager
- ✅ **DO**: Use AWS Secrets Manager, HashiCorp Vault, or Azure Key Vault in production
- ❌ **DON'T**: Hardcode keys in source code
- ❌ **DON'T**: Commit `.env` to git

**Rotation:**
- Rotate API keys quarterly (every 90 days)
- After rotation, update `.env` and restart application
- Test with paper mode before resuming live trading

**Logging:**
- System automatically redacts secrets from logs
- Verify: `grep -i "secret\|key" logs/` should show only `[REDACTED]`

**Permissions:**
```bash
# Minimal required permissions:
# ✅ Read account balances
# ✅ Read order history
# ✅ Place/cancel orders
# ❌ Withdraw funds (DISABLE THIS)
# ❌ Manage API keys
# ❌ Change account settings
```

### Withdrawal Security

**Critical: Disable withdrawal permissions on trading API keys**

For each exchange:
1. Create **two separate API keys**:
   - **Trading key**: Read + Trade only (NO withdrawals)
   - **Withdrawal key**: Withdrawals only (store in separate secure location)

2. **Whitelist addresses**:
   - Enable withdrawal whitelist on all exchanges
   - Only allow withdrawals to pre-approved addresses
   - Require 2FA for withdrawal key management

3. **Rate limits**:
   - Set daily withdrawal limits
   - Enable withdrawal delay periods (24-48h)

### Balance Diversification

**Never hold > 20% of total capital on any single venue:**

```python
# Example allocation for $100k capital
{
    "binance": {"BTC": 0.6, "USDT": 25000},   # ~$55k (55%)
    "coinbase": {"BTC": 0.3, "USDT": 10000},  # ~$25k (25%)
    "kraken": {"BTC": 0.2, "USDT": 5000},     # ~$15k (15%)
    "cold_storage": {"BTC": 0.1}              # ~$5k (5% reserve)
}
```

**Rebalancing for compliance:**
- Monitor `/inventory` endpoint weekly
- If any venue exceeds 30%, manually withdraw excess
- Maintain 5-10% cold storage reserve for emergencies

### Audit Logging

**Enable comprehensive trade logging:**

```bash
# .env
ENABLE_REQUEST_LOGGING=true
LOG_FORMAT=json
LOG_LEVEL=INFO
```

**Archive requirements:**
- Retain all trade logs for **7 years** minimum (regulatory compliance)
- Store in immutable storage (AWS S3 with versioning, Glacier)
- Include: timestamps, venues, symbols, quantities, prices, PnL, order IDs

**Audit trail example:**
```json
{
  "timestamp": "2025-01-15T10:30:45.123Z",
  "event": "trade_executed",
  "opportunity_id": "opp_abc123",
  "symbol": "BTC/USDT",
  "buy_venue": "binance",
  "sell_venue": "coinbase",
  "qty": 0.1,
  "buy_price": 50000.00,
  "sell_price": 50100.00,
  "realized_pnl_usd": 8.45,
  "buy_order_id": "binance_order_xyz",
  "sell_order_id": "coinbase_order_abc"
}
```

### Regulatory Compliance

**Know Your Jurisdiction:**
- Some countries require **money transmitter licenses** for automated trading
- Consult legal counsel before operating at scale
- Register business entity for liability protection

**Tax Reporting:**
- Enable PnL tracking in application
- Export trade history monthly
- Use crypto tax software (CoinTracker, Koinly) for accurate reporting
- File quarterly estimated taxes if required

### Network Security

**Firewall:**
```bash
# Only allow outbound to exchanges
sudo ufw allow out to api.binance.com port 443
sudo ufw allow out to api.coinbase.com port 443
sudo ufw allow out to api.kraken.com port 443

# Block all other outbound traffic
sudo ufw default deny outgoing
```

**VPN/Static IP:**
- Use static IP for API requests
- Add IP to exchange whitelist
- Consider dedicated VPN for trading (reduced latency)

---

## Troubleshooting

### WebSocket Reconnect Storms

**Symptoms:**
```
WARNING: WebSocket disconnected: venue=binance, reason=timeout
INFO: Reconnecting: attempt=1, delay=0.5s
WARNING: WebSocket disconnected: venue=binance, reason=timeout
INFO: Reconnecting: attempt=2, delay=1.0s
... (repeats rapidly)
```

**Causes:**
- Exchange maintenance/downtime
- Network instability
- Firewall blocking WebSocket traffic
- Exchange banning IP (too many connections)

**Solutions:**

1. **Check exchange status:**
```bash
# Binance
curl https://www.binance.com/api/v3/ping

# Coinbase
curl https://api.coinbase.com/v2/time

# Kraken
curl https://api.kraken.com/0/public/Time
```

2. **Increase backoff:**
```bash
# .env
WS_RECONNECT_INITIAL_DELAY_SEC=2.0  # Up from 0.5
WS_RECONNECT_MAX_DELAY_SEC=30.0     # Up from 5.0
```

3. **Check firewall:**
```bash
# Verify WebSocket ports (443) not blocked
telnet stream.binance.com 443
```

4. **Temporary disable venue:**
```bash
# Remove problematic venue from active list
ACTIVE_VENUES=coinbase,kraken  # Binance removed
```

---

### 429 Rate Limit Errors

**Symptoms:**
```
ERROR: Order rejected: venue=binance, status=429, message="Rate limit exceeded"
WARNING: Circuit breaker opened: venue=binance, reason=rate_limit
```

**Causes:**
- Burst trading (too many orders too quickly)
- Insufficient backoff after failed requests
- Exchange tier limits exceeded

**Solutions:**

1. **Check exchange tier limits:**
```
# Binance VIP levels
# VIP 0: 1200 requests/min (default)
# VIP 1: 2400 requests/min
# VIP 2: 3600 requests/min
```

2. **Reduce order frequency:**
```bash
# .env
MIN_NET_SPREAD_BPS=15.0  # Higher threshold = fewer trades
ORDER_TIMEOUT_SEC=10.0   # Longer timeout = fewer retries
```

3. **Enable adaptive backoff:**
```python
# System already uses exponential backoff
# If still getting 429s, increase:
RETRY_WINDOW_SEC=5.0  # Up from 2.0
```

4. **Upgrade exchange tier:**
- Contact exchange for VIP upgrade
- Provide trading volume history
- May reduce or eliminate fees + increase rate limits

---

### Time Synchronization Issues

**Symptoms:**
```
ERROR: Order rejected: venue=binance, status=400, message="Timestamp for this request is outside of the recvWindow"
ERROR: Signature verification failed: clock_skew_ms=2500
```

**Causes:**
- Local system clock drift > 1000ms
- NTP service disabled
- Timezone misconfiguration

**Solutions:**

1. **Enable NTP:**
```bash
# Ubuntu/Debian
sudo systemctl enable systemd-timesyncd
sudo systemctl start systemd-timesyncd

# Verify sync
timedatectl status
```

2. **Check clock skew:**
```bash
# Compare local time to exchange server time
curl -s https://api.binance.com/api/v3/time | jq '.serverTime'
date +%s%3N  # Local time in milliseconds

# Difference should be < 1000ms
```

3. **Set timezone:**
```bash
# Set to UTC (recommended for trading systems)
sudo timedatectl set-timezone UTC
```

4. **Monitor skew:**
```bash
# .env
ENABLE_CLOCK_SKEW_MONITORING=true
ALERT_CLOCK_SKEW_MS=500  # Alert if > 500ms drift
```

Expected log:
```
INFO: Clock skew check: local_ts=1705315845123, server_ts=1705315845089, skew_ms=34
```

---

### Fee Table Outdated

**Symptoms:**
```
WARNING: Expected profit: $12.50, Actual profit: $3.20 (74% lower)
WARNING: Net spreads consistently lower than calculated
```

**Causes:**
- Exchange updated fee schedule
- VIP tier changed
- Maker/taker fee structure modified

**Solutions:**

1. **Verify current fees:**

Check each exchange's fee page:
- Binance: https://www.binance.com/en/fee/schedule
- Coinbase: https://help.coinbase.com/en/exchange/trading-and-funding/exchange-fees
- Kraken: https://www.kraken.com/features/fee-schedule

2. **Update fee configuration:**
```bash
# config/fees.json
{
  "binance": {
    "maker_fee_bps": 2.0,   # Update if changed
    "taker_fee_bps": 4.0
  },
  "coinbase": {
    "maker_fee_bps": 40.0,
    "taker_fee_bps": 50.0
  },
  "kraken": {
    "maker_fee_bps": 16.0,
    "taker_fee_bps": 26.0
  }
}
```

3. **Restart application:**
```bash
docker-compose restart app
```

4. **Verify in paper mode:**
```bash
# Test with updated fees in paper mode first
PAPER_MODE=true docker-compose up -d
# Monitor for 2 hours, verify spreads match expectations
```

5. **Schedule monthly reviews:**
- Set calendar reminder to check fee schedules monthly
- Compare actual vs expected PnL weekly
- Alert if discrepancy > 10%

---

### Balance Exhaustion

**Symptoms:**
```
ERROR: Order rejected: venue=binance, reason="Insufficient balance"
WARNING: Inventory check failed: required=10000 USDT, available=2500 USDT
```

**Causes:**
- Unbalanced trading (buying more than selling)
- Withdrawal without updating system
- Failed rebalancing

**Solutions:**

1. **Check current balances:**
```bash
curl http://localhost:8080/balances | jq '.'
```

2. **Review rebalancing recommendations:**
```bash
curl http://localhost:8080/inventory | jq '.recommendations'
```

3. **Manual rebalance if needed:**
```bash
# If USDT low on binance, high on coinbase:
# Option 1: Wait for natural rebalancing (reverse arb)
# Option 2: Manual transfer (use withdrawal API key, NOT trading key)
```

4. **Adjust position limits:**
```bash
# .env
MAX_TRADE_NOTIONAL_USD=5000  # Reduce if frequently exhausting
BALANCE_SAFETY_BUFFER_PCT=10.0  # Increase buffer
```

---

### Stale Order Books

**Symptoms:**
```
WARNING: No opportunities detected for 30+ minutes
INFO: Last tick timestamp: 1705315000000 (5 minutes old)
WARNING: Order book stale: venue=binance, symbol=BTC/USDT, age_sec=300
```

**Causes:**
- WebSocket connection dropped silently
- Exchange data feed issue
- Network packet loss

**Solutions:**

1. **Check WebSocket connections:**
```bash
curl http://localhost:8080/health | jq '.websocket_status'
```

2. **Restart WebSocket connections:**
```bash
curl -X POST http://localhost:8080/controls/reconnect_websockets
```

3. **Enable staleness detection:**
```bash
# .env
STALE_TICK_THRESHOLD_MS=5000  # Alert if tick > 5s old
ENABLE_STALE_BOOK_ALERTS=true
```

4. **Monitor network:**
```bash
# Check packet loss
ping -c 100 stream.binance.com

# Should see 0% packet loss
```

---

## Support & Escalation

**For operational issues:**
1. Check this runbook first
2. Review logs: `docker-compose logs -f app | grep ERROR`
3. Check metrics: `curl localhost:9090/metrics`
4. Consult `INFRASTRUCTURE_COMPLETE.md` for architecture details

**For development issues:**
- GitHub Issues: https://github.com/yourusername/cross-exchange-arbitrage/issues
- Documentation: See `/docs`

**Security issues:**
- Email: security@example.com
- Do not create public GitHub issues for security vulnerabilities