"""
Application configuration management.

Loads configuration from environment variables with validation and defaults.
"""

import os
from typing import List
from pydantic_settings import BaseSettings
from pydantic import Field, field_validator


class Config(BaseSettings):
    """
    Application configuration loaded from environment variables.

    All settings can be overridden via .env file or environment variables.
    """

    # ==============================================================================
    # Environment
    # ==============================================================================
    NODE_ENV: str = Field(default="development", description="Environment (development/production)")
    PAPER_MODE: bool = Field(default=True, description="Enable paper trading mode")
    LOG_LEVEL: str = Field(default="INFO", description="Logging level")
    LOG_FORMAT: str = Field(default="json", description="Log format (json/text)")
    DEBUG: bool = Field(default=False, description="Enable debug mode")

    # ==============================================================================
    # Trading Configuration
    # ==============================================================================
    TRADING_SYMBOLS: str = Field(default="BTC/USDT", description="Comma-separated trading pairs")
    ACTIVE_VENUES: str = Field(default="binance,coinbase", description="Comma-separated active venues")

    # ==============================================================================
    # Risk Limits
    # ==============================================================================
    MAX_TRADE_NOTIONAL_USD: float = Field(default=10000.0, description="Max notional per trade")
    MAX_OPEN_RISK_USD: float = Field(default=50000.0, description="Max total open risk")
    MAX_VENUE_EXPOSURE_USD: float = Field(default=25000.0, description="Max exposure per venue")
    LIMIT_BASIS_BPS: float = Field(default=100.0, description="Price deviation limit (bps)")
    MID_PRICE_LOOKBACK: int = Field(default=10, description="Mid price lookback window")

    # ==============================================================================
    # Spread Thresholds
    # ==============================================================================
    MIN_GROSS_SPREAD_BPS: float = Field(default=10.0, description="Min gross spread (bps)")
    MIN_NET_SPREAD_BPS: float = Field(default=5.0, description="Min net spread (bps)")
    SLIPPAGE_BPS: float = Field(default=5.0, description="Assumed slippage per side (bps)")

    # ==============================================================================
    # Circuit Breaker
    # ==============================================================================
    CIRCUIT_BREAKER_FAILURE_THRESHOLD: int = Field(default=3, description="Failures to trip circuit")
    CIRCUIT_BREAKER_WINDOW_SEC: int = Field(default=60, description="Failure window (seconds)")
    CIRCUIT_BREAKER_TIMEOUT_SEC: int = Field(default=30, description="Timeout before recovery (seconds)")

    # ==============================================================================
    # Execution
    # ==============================================================================
    EXECUTION_MODE: str = Field(default="aggressive_limit", description="Execution mode")
    ORDER_TIMEOUT_SEC: float = Field(default=5.0, description="Order timeout (seconds)")
    RETRY_WINDOW_SEC: float = Field(default=2.0, description="Retry window for partial fills (seconds)")
    TICK_SIZE_USD: float = Field(default=0.01, description="Tick size for aggressive limits (USD)")

    # ==============================================================================
    # Inventory Management
    # ==============================================================================
    BALANCE_REFRESH_INTERVAL_SEC: float = Field(default=10.0, description="Balance refresh interval (seconds)")
    BALANCE_SAFETY_BUFFER_PCT: float = Field(default=5.0, description="Safety buffer for fees/slippage (%)")

    # ==============================================================================
    # Rebalancing
    # ==============================================================================
    REBALANCE_CHECK_INTERVAL_MIN: float = Field(default=15.0, description="Rebalance check interval (minutes)")
    REBALANCE_LOWER_THRESHOLD_PCT: float = Field(default=20.0, description="Lower drift threshold (%)")
    REBALANCE_UPPER_THRESHOLD_PCT: float = Field(default=50.0, description="Upper drift threshold (%)")
    REBALANCE_DRIFT_PERSISTENCE_HOURS: float = Field(default=4.0, description="Hours before manual action")
    REBALANCE_NETWORK_FEE_USD: float = Field(default=5.0, description="Estimated transfer cost (USD)")

    # ==============================================================================
    # API Server (Optional)
    # ==============================================================================
    API_HOST: str = Field(default="0.0.0.0", description="API server host")
    API_PORT: int = Field(default=8080, description="API server port")
    API_WORKERS: int = Field(default=4, description="API worker processes")
    API_RELOAD: bool = Field(default=True, description="Enable hot reload")

    # ==============================================================================
    # Database (Optional)
    # ==============================================================================
    DATABASE_URL: str = Field(
        default="postgresql+asyncpg://arbitrage:arbitrage@localhost:5432/arb",
        description="Database connection string"
    )
    DATABASE_POOL_SIZE: int = Field(default=20, description="Connection pool size")
    DATABASE_MAX_OVERFLOW: int = Field(default=10, description="Max overflow connections")
    SQL_ECHO: bool = Field(default=False, description="Echo SQL queries")

    # ==============================================================================
    # Redis (Optional)
    # ==============================================================================
    REDIS_URL: str = Field(default="redis://localhost:6379/0", description="Redis connection string")
    REDIS_MAX_CONNECTIONS: int = Field(default=50, description="Max Redis connections")

    # ==============================================================================
    # Monitoring
    # ==============================================================================
    PROMETHEUS_PORT: int = Field(default=9090, description="Prometheus metrics port")
    ENABLE_REQUEST_LOGGING: bool = Field(default=True, description="Enable request logging")

    # ==============================================================================
    # Exchange API Keys (Loaded from environment)
    # ==============================================================================
    BINANCE_API_KEY: str = Field(default="", description="Binance API key")
    BINANCE_API_SECRET: str = Field(default="", description="Binance API secret")
    COINBASE_API_KEY: str = Field(default="", description="Coinbase API key")
    COINBASE_API_SECRET: str = Field(default="", description="Coinbase API secret")
    KRAKEN_API_KEY: str = Field(default="", description="Kraken API key")
    KRAKEN_API_SECRET: str = Field(default="", description="Kraken API secret")

    # ==============================================================================
    # Validators
    # ==============================================================================
    @field_validator('LOG_LEVEL')
    @classmethod
    def validate_log_level(cls, v):
        """Validate log level."""
        valid_levels = ['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL']
        if v.upper() not in valid_levels:
            raise ValueError(f"Invalid log level. Must be one of: {valid_levels}")
        return v.upper()

    @field_validator('LOG_FORMAT')
    @classmethod
    def validate_log_format(cls, v):
        """Validate log format."""
        valid_formats = ['json', 'text']
        if v.lower() not in valid_formats:
            raise ValueError(f"Invalid log format. Must be one of: {valid_formats}")
        return v.lower()

    def get_trading_symbols(self) -> List[str]:
        """Parse trading symbols from comma-separated string."""
        return [s.strip() for s in self.TRADING_SYMBOLS.split(',') if s.strip()]

    def get_active_venues(self) -> List[str]:
        """Parse active venues from comma-separated string."""
        return [v.strip() for v in self.ACTIVE_VENUES.split(',') if v.strip()]

    class Config:
        """Pydantic configuration."""
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = True


# Global configuration instance
_config: Config | None = None


def get_config() -> Config:
    """
    Get or create global configuration instance.

    Returns:
        Config instance loaded from environment
    """
    global _config

    if _config is None:
        _config = Config()

    return _config


def reload_config():
    """Reload configuration from environment."""
    global _config
    _config = Config()
    return _config
