"""
Kraken exchange adapter implementation.
API Documentation: https://docs.kraken.com/rest/
"""
import os
import time
import hmac
import hashlib
import base64
import json
import logging
from typing import Any, Dict, Optional
from urllib.parse import urlencode

from arbitrage.exchanges.base import ExchangeAdapter, retry_with_backoff


logger = logging.getLogger(__name__)


class KrakenAdapter(ExchangeAdapter):
    """
    Kraken exchange adapter.

    Symbol format: XBT/USDT, ETH/USD (slash separator, BTC -> XBT)
    WebSocket: wss://ws.kraken.com
    REST API: https://api.kraken.com
    """

    BASE_URL = "https://api.kraken.com"
    WS_URL = "wss://ws.kraken.com"

    # Kraken uses XBT instead of BTC
    SYMBOL_MAP = {
        "BTC": "XBT"
    }

    def _get_env_api_key(self) -> str:
        """Get Kraken API key from environment."""
        return os.getenv("KRAKEN_API_KEY", "")

    def _get_env_api_secret(self) -> str:
        """Get Kraken API secret from environment."""
        return os.getenv("KRAKEN_API_SECRET", "")

    def translate_symbol(self, std_symbol: str) -> str:
        """
        Translate standard symbol to Kraken format.

        Args:
            std_symbol: Standard format (e.g., "BTC/USDT")

        Returns:
            Kraken format (e.g., "XBT/USDT")

        Examples:
            "BTC/USDT" -> "XBT/USDT"
            "BTC/USD" -> "XBT/USD"
            "ETH/USDT" -> "ETH/USDT"
        """
        base, quote = std_symbol.split("/")
        base = self.SYMBOL_MAP.get(base.upper(), base.upper())
        quote = quote.upper()
        return f"{base}/{quote}"

    def ws_subscribe_payload(self, std_symbol: str) -> Dict[str, Any]:
        """
        Generate Kraken WebSocket subscription payload.

        Args:
            std_symbol: Standard format symbol (e.g., "BTC/USDT")

        Returns:
            Subscription payload dict

        Example payload:
        {
            "event": "subscribe",
            "pair": ["XBT/USDT"],
            "subscription": {"name": "ticker"}
        }
        """
        symbol = self.translate_symbol(std_symbol)
        return {
            "event": "subscribe",
            "pair": [symbol],
            "subscription": {"name": "ticker"}
        }

    def get_ws_url(self) -> str:
        """Get WebSocket URL for Kraken."""
        return self.WS_URL

    def normalize_ticker(self, msg: Dict[str, Any]) -> Dict[str, float]:
        """
        Normalize Kraken ticker message.

        Kraken ticker format (array-based):
        [
            channelID,
            {
                "a": ["25001.00", 1, "1.000"],  // ask [price, wholeLotVolume, lotVolume]
                "b": ["24999.00", 1, "1.000"],  // bid [price, wholeLotVolume, lotVolume]
                "c": ["25000.00", "0.01234567"], // last trade closed [price, lotVolume]
                ...
            },
            "ticker",
            "XBT/USDT"
        ]

        Args:
            msg: Raw Kraken ticker message

        Returns:
            Normalized dict with bid, ask, ts (timestamp in seconds)

        Raises:
            ValueError: If not a ticker message
        """
        # Kraken sends array-based messages
        if not isinstance(msg, list) or len(msg) < 4:
            raise ValueError(f"Invalid Kraken ticker format: {msg}")

        if msg[2] != "ticker":
            raise ValueError(f"Not a ticker message: {msg[2]}")

        ticker_data = msg[1]

        return {
            "bid": float(ticker_data["b"][0]),
            "ask": float(ticker_data["a"][0]),
            "ts": time.time()
        }

    def _generate_kraken_signature(self, urlpath: str, data: Dict[str, Any], nonce: str) -> str:
        """
        Generate API-Sign header for Kraken API authentication.

        Args:
            urlpath: API endpoint path (e.g., "/0/private/AddOrder")
            data: POST data dictionary
            nonce: Nonce string

        Returns:
            Base64-encoded HMAC SHA512 signature
        """
        postdata = urlencode(data)
        encoded = (nonce + postdata).encode("utf-8")
        message = urlpath.encode("utf-8") + hashlib.sha256(encoded).digest()

        signature = hmac.new(
            base64.b64decode(self.api_secret),
            message,
            hashlib.sha512
        )
        return base64.b64encode(signature.digest()).decode("utf-8")

    def _get_auth_headers(self, urlpath: str, data: Dict[str, Any], nonce: str) -> Dict[str, str]:
        """
        Generate authentication headers for Kraken API requests.

        Args:
            urlpath: API endpoint path
            data: POST data
            nonce: Nonce string

        Returns:
            Headers dict with API-Key and API-Sign
        """
        signature = self._generate_kraken_signature(urlpath, data, nonce)
        return {
            "API-Key": self.api_key,
            "API-Sign": signature,
            "Content-Type": "application/x-www-form-urlencoded"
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
        Place an order on Kraken.

        Args:
            side: Order side ("buy" or "sell")
            std_symbol: Standard format symbol (e.g., "BTC/USDT")
            qty: Order quantity (volume in base currency)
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
            fake_order_id = self.generate_idempotency_key("PAPER_KRK_")
            logger.info(
                f"[PAPER] Kraken {side.upper()} {qty} {std_symbol} "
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

        pair = self.translate_symbol(std_symbol)
        nonce = str(int(time.time() * 1000000))

        # Build order data
        data = {
            "nonce": nonce,
            "ordertype": order_type,
            "type": side,
            "pair": pair,
            "volume": str(qty),
        }

        if order_type == "limit":
            data["price"] = str(price)

        if client_id:
            data["userref"] = client_id  # Kraken's client order ID field

        # Sign request
        urlpath = "/0/private/AddOrder"
        headers = self._get_auth_headers(urlpath, data, nonce)
        url = f"{self.BASE_URL}{urlpath}"

        response = await self.client.post(
            url,
            headers=headers,
            data=data
        )
        response.raise_for_status()

        result = response.json()

        # Check for Kraken API errors
        if result.get("error"):
            raise Exception(f"Kraken API error: {result['error']}")

        # Extract order ID from result
        order_data = result.get("result", {})
        txid = order_data.get("txid", [])
        if not txid:
            raise Exception("No order ID returned from Kraken")

        return {
            "order_id": txid[0],
            "status": "open"  # Kraken returns pending/open status
        }

    @retry_with_backoff(max_retries=3, initial_delay=0.5, max_delay=5.0)
    async def cancel_order(self, order_id: str) -> Dict[str, str]:
        """
        Cancel an order on Kraken.

        Args:
            order_id: Kraken transaction ID (txid)

        Returns:
            Dict with status

        Raises:
            httpx.HTTPStatusError: On API errors
        """
        # Paper mode stub
        if self.paper_mode:
            logger.info(f"[PAPER] Kraken cancel order {order_id}")
            return {"status": "canceled"}

        nonce = str(int(time.time() * 1000000))
        data = {
            "nonce": nonce,
            "txid": order_id
        }

        urlpath = "/0/private/CancelOrder"
        headers = self._get_auth_headers(urlpath, data, nonce)
        url = f"{self.BASE_URL}{urlpath}"

        response = await self.client.post(
            url,
            headers=headers,
            data=data
        )
        response.raise_for_status()

        result = response.json()

        # Check for errors
        if result.get("error"):
            return {"status": "failed"}

        return {"status": "canceled"}

    @retry_with_backoff(max_retries=3, initial_delay=0.5, max_delay=5.0)
    async def fetch_balances(self) -> Dict[str, float]:
        """
        Fetch account balances from Kraken.

        Returns:
            Dict mapping asset -> available balance

        Raises:
            httpx.HTTPStatusError: On API errors
        """
        # Paper mode stub
        if self.paper_mode:
            logger.info("[PAPER] Kraken fetch balances")
            return {
                "XBT": 1.0,
                "USDT": 50000.0,
                "ETH": 10.0
            }

        nonce = str(int(time.time() * 1000000))
        data = {"nonce": nonce}

        urlpath = "/0/private/Balance"
        headers = self._get_auth_headers(urlpath, data, nonce)
        url = f"{self.BASE_URL}{urlpath}"

        response = await self.client.post(
            url,
            headers=headers,
            data=data
        )
        response.raise_for_status()

        result = response.json()

        # Check for errors
        if result.get("error"):
            raise Exception(f"Kraken API error: {result['error']}")

        # Extract balances
        balances = {}
        balance_data = result.get("result", {})
        for asset, balance in balance_data.items():
            amount = float(balance)
            if amount > 0:
                # Normalize asset names (remove Z/X prefixes)
                # Kraken uses ZUSD, ZEUR, XXBT, XETH, etc.
                normalized_asset = asset.lstrip("ZX")
                balances[normalized_asset] = amount

        return balances
