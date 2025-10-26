"""
Base abstract class for exchange adapters.
Provides unified interface for trading across multiple cryptocurrency exchanges.
"""
import os
import uuid
import asyncio
import logging
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional, Callable
from functools import wraps

import httpx


logger = logging.getLogger(__name__)


# ============================================================================
# RETRY DECORATOR WITH EXPONENTIAL BACKOFF
# ============================================================================
def retry_with_backoff(max_retries: int = 3, initial_delay: float = 0.5, max_delay: float = 5.0):
    """
    Decorator that retries a function on 429/5xx errors with exponential backoff.

    Args:
        max_retries: Maximum number of retry attempts
        initial_delay: Initial delay in seconds before first retry
        max_delay: Maximum delay cap in seconds
    """
    def decorator(func: Callable):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            delay = initial_delay
            last_exception = None

            for attempt in range(max_retries + 1):
                try:
                    return await func(*args, **kwargs)
                except httpx.HTTPStatusError as e:
                    last_exception = e
                    # Retry on rate limit (429) or server errors (5xx)
                    if e.response.status_code in (429, 500, 502, 503, 504):
                        if attempt < max_retries:
                            logger.warning(
                                f"HTTP {e.response.status_code} error. "
                                f"Retrying in {delay:.2f}s (attempt {attempt + 1}/{max_retries})"
                            )
                            await asyncio.sleep(delay)
                            delay = min(delay * 2, max_delay)
                            continue
                    # For other status codes, raise immediately
                    raise
                except (httpx.RequestError, httpx.TimeoutException) as e:
                    last_exception = e
                    if attempt < max_retries:
                        logger.warning(
                            f"Request error: {e}. "
                            f"Retrying in {delay:.2f}s (attempt {attempt + 1}/{max_retries})"
                        )
                        await asyncio.sleep(delay)
                        delay = min(delay * 2, max_delay)
                        continue
                    raise

            # All retries exhausted
            raise last_exception

        return wrapper
    return decorator


# ============================================================================
# EXCHANGE ADAPTER BASE CLASS
# ============================================================================
class ExchangeAdapter(ABC):
    """
    Abstract base class for exchange adapters.

    Provides a unified interface for:
    - Symbol translation between standard and exchange-specific formats
    - WebSocket ticker feed subscription
    - Order placement and cancellation
    - Balance retrieval

    Supports paper mode via PAPER_MODE environment variable.
    """

    def __init__(self, api_key: Optional[str] = None, api_secret: Optional[str] = None,
                 timeout: float = 10.0, paper_mode: Optional[bool] = None):
        """
        Initialize exchange adapter.

        Args:
            api_key: API key for authentication (defaults to env var)
            api_secret: API secret for authentication (defaults to env var)
            timeout: HTTP request timeout in seconds
            paper_mode: If True, simulate orders without actual execution
        """
        self.api_key = api_key or self._get_env_api_key()
        self.api_secret = api_secret or self._get_env_api_secret()
        self.timeout = timeout
        self.paper_mode = paper_mode if paper_mode is not None else self._is_paper_mode()
        self.client = httpx.AsyncClient(timeout=timeout)

        logger.info(f"Initialized {self.__class__.__name__} (paper_mode={self.paper_mode})")

    @abstractmethod
    def _get_env_api_key(self) -> str:
        """Get API key from environment variable (exchange-specific)."""
        pass

    @abstractmethod
    def _get_env_api_secret(self) -> str:
        """Get API secret from environment variable (exchange-specific)."""
        pass

    def _is_paper_mode(self) -> bool:
        """Check if paper mode is enabled via environment variable."""
        return os.getenv("PAPER_MODE", "false").lower() in ("true", "1", "yes")

    def generate_idempotency_key(self, prefix: str = "") -> str:
        """
        Generate a unique idempotency key for order operations.

        Args:
            prefix: Optional prefix for the key

        Returns:
            Unique idempotency key string
        """
        unique_id = uuid.uuid4().hex
        return f"{prefix}{unique_id}" if prefix else unique_id

    # ========================================================================
    # ABSTRACT METHODS - MUST BE IMPLEMENTED BY SUBCLASSES
    # ========================================================================

    @abstractmethod
    def translate_symbol(self, std_symbol: str) -> str:
        """
        Translate standard symbol format to exchange-specific format.

        Args:
            std_symbol: Standard format symbol (e.g., "BTC/USDT")

        Returns:
            Exchange-specific symbol format

        Examples:
            "BTC/USDT" -> "BTCUSDT" (Binance)
            "BTC/USDT" -> "BTC-USDT" (Coinbase)
            "BTC/USDT" -> "XBT/USDT" (Kraken)
        """
        pass

    @abstractmethod
    def ws_subscribe_payload(self, std_symbol: str) -> Any:
        """
        Generate WebSocket subscription payload for ticker data.

        Args:
            std_symbol: Standard format symbol (e.g., "BTC/USDT")

        Returns:
            Exchange-specific subscription payload (dict or None for URL-based)
        """
        pass

    @abstractmethod
    def normalize_ticker(self, msg: Dict[str, Any]) -> Dict[str, float]:
        """
        Normalize exchange-specific ticker message to standard format.

        Args:
            msg: Raw ticker message from WebSocket feed

        Returns:
            Dictionary with keys: bid (float), ask (float), ts (float)
        """
        pass

    @abstractmethod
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
        Place an order on the exchange.

        Args:
            side: Order side ("buy" or "sell")
            std_symbol: Standard format symbol (e.g., "BTC/USDT")
            qty: Order quantity
            order_type: Order type ("market" or "limit")
            price: Limit price (required for limit orders)
            client_id: Optional client-assigned order ID for idempotency

        Returns:
            Dictionary with keys:
                - order_id (str): Exchange order ID
                - status (str): Order status (e.g., "filled", "open", "pending")

        Raises:
            httpx.HTTPStatusError: On API errors
            ValueError: On invalid parameters
        """
        pass

    @abstractmethod
    async def cancel_order(self, order_id: str) -> Dict[str, str]:
        """
        Cancel an open order.

        Args:
            order_id: Exchange order ID to cancel

        Returns:
            Dictionary with keys:
                - status (str): Cancellation status (e.g., "canceled", "failed")

        Raises:
            httpx.HTTPStatusError: On API errors
        """
        pass

    @abstractmethod
    async def fetch_balances(self) -> Dict[str, float]:
        """
        Fetch account balances for all assets.

        Returns:
            Dictionary mapping asset symbols to available balances
            Example: {"BTC": 0.5, "USDT": 10000.0, "ETH": 2.3}

        Raises:
            httpx.HTTPStatusError: On API errors
        """
        pass

    # ========================================================================
    # UTILITY METHODS
    # ========================================================================

    async def close(self):
        """Close the HTTP client connection pool."""
        await self.client.aclose()

    async def __aenter__(self):
        """Async context manager entry."""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit."""
        await self.close()
