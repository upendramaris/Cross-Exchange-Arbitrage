"""
Coinbase Advanced Trade API adapter implementation.
API Documentation: https://docs.cloud.coinbase.com/advanced-trade-api/docs/
"""
import os
import time
import hmac
import hashlib
import json
import logging
from typing import Any, Dict, Optional

from arbitrage.exchanges.base import ExchangeAdapter, retry_with_backoff


logger = logging.getLogger(__name__)


class CoinbaseAdapter(ExchangeAdapter):
    """
    Coinbase Advanced Trade API adapter.

    Symbol format: BTC-USD, BTC-USDT (hyphen separator)
    WebSocket: wss://ws-feed.exchange.coinbase.com
    REST API: https://api.coinbase.com/api/v3/brokerage
    """

    BASE_URL = "https://api.coinbase.com/api/v3/brokerage"
    WS_URL = "wss://ws-feed.exchange.coinbase.com"

    def _get_env_api_key(self) -> str:
        """Get Coinbase API key from environment."""
        return os.getenv("COINBASE_API_KEY", "")

    def _get_env_api_secret(self) -> str:
        """Get Coinbase API secret from environment."""
        return os.getenv("COINBASE_API_SECRET", "")

    def translate_symbol(self, std_symbol: str) -> str:
        """
        Translate standard symbol to Coinbase format.

        Args:
            std_symbol: Standard format (e.g., "BTC/USDT")

        Returns:
            Coinbase format (e.g., "BTC-USDT")

        Examples:
            "BTC/USDT" -> "BTC-USDT"
            "ETH/USD" -> "ETH-USD"
        """
        return std_symbol.replace("/", "-").upper()

    def ws_subscribe_payload(self, std_symbol: str) -> Dict[str, Any]:
        """
        Generate Coinbase WebSocket subscription payload.

        Args:
            std_symbol: Standard format symbol (e.g., "BTC/USDT")

        Returns:
            Subscription payload dict

        Example payload:
        {
            "type": "subscribe",
            "product_ids": ["BTC-USD"],
            "channels": ["ticker"]
        }
        """
        symbol = self.translate_symbol(std_symbol)
        return {
            "type": "subscribe",
            "product_ids": [symbol],
            "channels": ["ticker"]
        }

    def get_ws_url(self) -> str:
        """Get WebSocket URL for Coinbase."""
        return self.WS_URL

    def normalize_ticker(self, msg: Dict[str, Any]) -> Dict[str, float]:
        """
        Normalize Coinbase ticker message.

        Coinbase ticker format:
        {
            "type": "ticker",
            "sequence": 12345,
            "product_id": "BTC-USD",
            "price": "25000.00",
            "best_bid": "24999.00",
            "best_ask": "25001.00",
            "time": "2024-01-01T00:00:00.000000Z",
            ...
        }

        Args:
            msg: Raw Coinbase ticker message

        Returns:
            Normalized dict with bid, ask, ts (timestamp in seconds)
        """
        # Skip non-ticker messages (e.g., subscription confirmations)
        if msg.get("type") != "ticker":
            raise ValueError(f"Not a ticker message: {msg.get('type')}")

        return {
            "bid": float(msg["best_bid"]),
            "ask": float(msg["best_ask"]),
            "ts": time.time()
        }

    def _generate_cb_access_sign(self, timestamp: str, method: str, path: str, body: str = "") -> str:
        """
        Generate CB-ACCESS-SIGN header for Coinbase API authentication.

        Args:
            timestamp: Unix timestamp as string
            method: HTTP method (GET, POST, etc.)
            path: Request path (e.g., "/api/v3/brokerage/orders")
            body: Request body as JSON string

        Returns:
            HMAC SHA256 signature (base64 encoded)
        """
        message = timestamp + method + path + body
        signature = hmac.new(
            self.api_secret.encode("utf-8"),
            message.encode("utf-8"),
            hashlib.sha256
        ).hexdigest()
        return signature

    def _get_auth_headers(self, method: str, path: str, body: str = "") -> Dict[str, str]:
        """
        Generate authentication headers for Coinbase API requests.

        Args:
            method: HTTP method
            path: Request path
            body: Request body (JSON string)

        Returns:
            Headers dict with CB-ACCESS-* headers
        """
        timestamp = str(int(time.time()))
        signature = self._generate_cb_access_sign(timestamp, method, path, body)

        return {
            "CB-ACCESS-KEY": self.api_key,
            "CB-ACCESS-SIGN": signature,
            "CB-ACCESS-TIMESTAMP": timestamp,
            "Content-Type": "application/json"
        }

    @retry_with_backoff(max_retries=3, initial_delay=0.5, max_delay=5.0)
    async def place_order(
        self,
        side: str,
        std_symbol: str,
        qty: float,
        order_type: str = "market",
        price: Optional[float] = None,
        client_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Place an order on Coinbase Advanced Trade.

        Args:
            side: Order side ("buy" or "sell")
            std_symbol: Standard format symbol (e.g., "BTC/USDT")
            qty: Order quantity (in base currency)
            order_type: Order type ("market" or "limit")
            price: Limit price (required for limit orders)
            client_id: Optional client order ID for idempotency

        Returns:
            Dict with order_id and status

        Raises:
            ValueError: On invalid parameters
            httpx.HTTPStatusError: On API errors
        """
        # Paper mode stub
        if self.paper_mode:
            fake_order_id = self.generate_idempotency_key("PAPER_CB_")
            logger.info(
                f"[PAPER] Coinbase {side.upper()} {qty} {std_symbol} "
                f"@ {order_type} {price or 'market'}"
            )
            return {"order_id": fake_order_id, "status": "filled"}

        # Validate parameters
        if side not in ("buy", "sell"):
            raise ValueError(f"Invalid side: {side}. Must be 'buy' or 'sell'")
        if order_type not in ("market", "limit"):
            raise ValueError(f"Invalid order_type: {order_type}")
        if order_type == "limit" and price is None:
            raise ValueError("price is required for limit orders")

        product_id = self.translate_symbol(std_symbol)

        # Build order configuration based on type
        if order_type == "market":
            order_config = {
                "market_market_ioc": {
                    f"quote_size" if side == "buy" else "base_size": str(qty)
                }
            }
        else:  # limit
            order_config = {
                "limit_limit_gtc": {
                    "base_size": str(qty),
                    "limit_price": str(price),
                    "post_only": False
                }
            }

        # Build request body
        payload = {
            "client_order_id": client_id or self.generate_idempotency_key("CB_"),
            "product_id": product_id,
            "side": side.upper(),
            "order_configuration": order_config
        }

        body = json.dumps(payload)
        path = "/api/v3/brokerage/orders"
        headers = self._get_auth_headers("POST", path, body)
        url = f"{self.BASE_URL}/orders"

        response = await self.client.post(url, headers=headers, content=body)
        response.raise_for_status()

        data = response.json()

        # Coinbase response format:
        # {
        #     "success": true,
        #     "order_id": "xxxx-xxxx-xxxx-xxxx",
        #     "success_response": {...}
        # }
        return {
            "order_id": data["order_id"],
            "status": "open"  # Coinbase doesn't immediately provide fill status
        }

    @retry_with_backoff(max_retries=3, initial_delay=0.5, max_delay=5.0)
    async def cancel_order(self, order_id: str) -> Dict[str, str]:
        """
        Cancel an order on Coinbase.

        Args:
            order_id: Coinbase order ID

        Returns:
            Dict with status

        Raises:
            httpx.HTTPStatusError: On API errors
        """
        # Paper mode stub
        if self.paper_mode:
            logger.info(f"[PAPER] Coinbase cancel order {order_id}")
            return {"status": "canceled"}

        path = f"/api/v3/brokerage/orders/batch_cancel"
        payload = {"order_ids": [order_id]}
        body = json.dumps(payload)

        headers = self._get_auth_headers("POST", path, body)
        url = f"{self.BASE_URL}/orders/batch_cancel"

        response = await self.client.post(url, headers=headers, content=body)
        response.raise_for_status()

        data = response.json()

        # Check if cancellation was successful
        results = data.get("results", [])
        if results and results[0].get("success"):
            return {"status": "canceled"}
        else:
            return {"status": "failed"}

    @retry_with_backoff(max_retries=3, initial_delay=0.5, max_delay=5.0)
    async def fetch_balances(self) -> Dict[str, float]:
        """
        Fetch account balances from Coinbase.

        Returns:
            Dict mapping asset -> available balance

        Raises:
            httpx.HTTPStatusError: On API errors
        """
        # Paper mode stub
        if self.paper_mode:
            logger.info("[PAPER] Coinbase fetch balances")
            return {
                "BTC": 1.0,
                "USD": 50000.0,
                "ETH": 10.0
            }

        path = "/api/v3/brokerage/accounts"
        headers = self._get_auth_headers("GET", path)
        url = f"{self.BASE_URL}/accounts"

        response = await self.client.get(url, headers=headers)
        response.raise_for_status()

        data = response.json()

        # Extract balances
        balances = {}
        for account in data.get("accounts", []):
            currency = account["currency"]
            available = float(account["available_balance"]["value"])
            if available > 0:
                balances[currency] = available

        return balances
