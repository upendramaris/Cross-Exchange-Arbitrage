"""
Binance exchange adapter implementation.
API Documentation: https://binance-docs.github.io/apidocs/spot/en/
"""
import os
import time
import hmac
import hashlib
import logging
from typing import Any, Dict, Optional
from urllib.parse import urlencode

from arbitrage.exchanges.base import ExchangeAdapter, retry_with_backoff


logger = logging.getLogger(__name__)


class BinanceAdapter(ExchangeAdapter):
    """
    Binance exchange adapter.

    Symbol format: BTCUSDT (no separator)
    WebSocket: wss://stream.binance.com:9443/ws/{symbol}@bookTicker
    REST API: https://api.binance.com
    """

    BASE_URL = "https://api.binance.com"
    WS_BASE_URL = "wss://stream.binance.com:9443/ws"

    def _get_env_api_key(self) -> str:
        """Get Binance API key from environment."""
        return os.getenv("BINANCE_API_KEY", "")

    def _get_env_api_secret(self) -> str:
        """Get Binance API secret from environment."""
        return os.getenv("BINANCE_API_SECRET", "")

    def translate_symbol(self, std_symbol: str) -> str:
        """
        Translate standard symbol to Binance format.

        Args:
            std_symbol: Standard format (e.g., "BTC/USDT")

        Returns:
            Binance format (e.g., "BTCUSDT")

        Examples:
            "BTC/USDT" -> "BTCUSDT"
            "ETH/USDT" -> "ETHUSDT"
        """
        return std_symbol.replace("/", "").upper()

    def ws_subscribe_payload(self, std_symbol: str) -> Any:
        """
        Generate WebSocket URL for Binance bookTicker stream.

        Binance uses URL-based subscription, so this returns None.
        The WebSocket URL should be: wss://stream.binance.com:9443/ws/{symbol}@bookTicker

        Args:
            std_symbol: Standard format symbol (e.g., "BTC/USDT")

        Returns:
            None (URL-based subscription)
        """
        # Binance uses URL-based subscriptions
        # URL format: wss://stream.binance.com:9443/ws/btcusdt@bookTicker
        return None

    def get_ws_url(self, std_symbol: str) -> str:
        """
        Get WebSocket URL for ticker subscription.

        Args:
            std_symbol: Standard format symbol (e.g., "BTC/USDT")

        Returns:
            WebSocket URL string
        """
        symbol = self.translate_symbol(std_symbol).lower()
        return f"{self.WS_BASE_URL}/{symbol}@bookTicker"

    def normalize_ticker(self, msg: Dict[str, Any]) -> Dict[str, float]:
        """
        Normalize Binance bookTicker message.

        Binance bookTicker format:
        {
            "u": 400900217,     // order book updateId
            "s": "BTCUSDT",     // symbol
            "b": "25.35190000", // best bid price
            "B": "31.21000000", // best bid qty
            "a": "25.36520000", // best ask price
            "A": "40.66000000"  // best ask qty
        }

        Args:
            msg: Raw Binance ticker message

        Returns:
            Normalized dict with bid, ask, ts (timestamp in seconds)
        """
        return {
            "bid": float(msg["b"]),
            "ask": float(msg["a"]),
            "ts": time.time()  # Binance doesn't provide timestamp in bookTicker
        }

    def _sign_request(self, params: Dict[str, Any]) -> str:
        """
        Generate signature for authenticated Binance API requests.

        Args:
            params: Request parameters

        Returns:
            HMAC SHA256 signature
        """
        query_string = urlencode(params)
        signature = hmac.new(
            self.api_secret.encode("utf-8"),
            query_string.encode("utf-8"),
            hashlib.sha256
        ).hexdigest()
        return signature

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
        Place an order on Binance.

        Args:
            side: Order side ("buy" or "sell")
            std_symbol: Standard format symbol (e.g., "BTC/USDT")
            qty: Order quantity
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
            fake_order_id = self.generate_idempotency_key("PAPER_BIN_")
            logger.info(
                f"[PAPER] Binance {side.upper()} {qty} {std_symbol} "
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

        symbol = self.translate_symbol(std_symbol)
        timestamp = int(time.time() * 1000)

        # Build request parameters
        params = {
            "symbol": symbol,
            "side": side.upper(),
            "type": order_type.upper(),
            "quantity": qty,
            "timestamp": timestamp,
            "recvWindow": 5000
        }

        if order_type == "limit":
            params["price"] = price
            params["timeInForce"] = "GTC"  # Good Till Cancel

        if client_id:
            params["newClientOrderId"] = client_id
        else:
            params["newClientOrderId"] = self.generate_idempotency_key("BIN_")

        # Sign request
        signature = self._sign_request(params)
        params["signature"] = signature

        # Make request
        headers = {"X-MBX-APIKEY": self.api_key}
        url = f"{self.BASE_URL}/api/v3/order"

        response = await self.client.post(url, headers=headers, params=params)
        response.raise_for_status()

        data = response.json()

        return {
            "order_id": str(data["orderId"]),
            "status": data["status"].lower()  # NEW, FILLED, PARTIALLY_FILLED, etc.
        }

    @retry_with_backoff(max_retries=3, initial_delay=0.5, max_delay=5.0)
    async def cancel_order(self, order_id: str) -> Dict[str, str]:
        """
        Cancel an order on Binance.

        Args:
            order_id: Binance order ID

        Returns:
            Dict with status

        Raises:
            httpx.HTTPStatusError: On API errors
        """
        # Paper mode stub
        if self.paper_mode:
            logger.info(f"[PAPER] Binance cancel order {order_id}")
            return {"status": "canceled"}

        # Note: This requires symbol, but we don't store it in order_id
        # In production, you'd need to track order_id -> symbol mapping
        # For now, this is a simplified implementation
        raise NotImplementedError(
            "cancel_order requires symbol tracking. "
            "Store order_id -> symbol mapping in production."
        )

    @retry_with_backoff(max_retries=3, initial_delay=0.5, max_delay=5.0)
    async def fetch_balances(self) -> Dict[str, float]:
        """
        Fetch account balances from Binance.

        Returns:
            Dict mapping asset -> available balance

        Raises:
            httpx.HTTPStatusError: On API errors
        """
        # Paper mode stub
        if self.paper_mode:
            logger.info("[PAPER] Binance fetch balances")
            return {
                "BTC": 1.0,
                "USDT": 50000.0,
                "ETH": 10.0
            }

        timestamp = int(time.time() * 1000)
        params = {
            "timestamp": timestamp,
            "recvWindow": 5000
        }

        # Sign request
        signature = self._sign_request(params)
        params["signature"] = signature

        headers = {"X-MBX-APIKEY": self.api_key}
        url = f"{self.BASE_URL}/api/v3/account"

        response = await self.client.get(url, headers=headers, params=params)
        response.raise_for_status()

        data = response.json()

        # Extract balances (only non-zero free balances)
        balances = {}
        for balance in data.get("balances", []):
            asset = balance["asset"]
            free = float(balance["free"])
            if free > 0:
                balances[asset] = free

        return balances
