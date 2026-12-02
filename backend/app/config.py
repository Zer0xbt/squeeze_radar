"""Configuration and tracked derivatives universe."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "SqueezeRadar AI"
    host: str = "0.0.0.0"
    port: int = 8000
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:3000"]

    # Optional AI provider keys (system runs full deterministic quant reasoning if unset)
    deepseek_api_key: str | None = None
    deepseek_model: str = "deepseek-chat"
    openrouter_api_key: str | None = None
    openrouter_model: str = "openrouter/free"
    groq_api_key: str | None = None
    groq_model: str = "llama-3.3-70b-versatile"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"
    openai_api_key: str | None = None
    openai_model: str = "gpt-4o-mini"
    ollama_base_url: str = "http://localhost:11434/v1"
    ollama_model: str | None = None

    # Polling and caching intervals (sized to stay safely inside exchange rate limits)
    scanner_refresh_seconds: int = 60
    http_timeout_seconds: float = 8.0

    # Top 24 baseline perpetuals (automatically augmented by full Binance USDT-M discovery)
    universe: list[str] = [
        "BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "SUI", "AVAX",
        "LINK", "ADA", "NEAR", "APT", "ARB", "INJ", "TIA", "WIF",
        "PEPE", "ENA", "ONDO", "JUP", "RENDER", "TAO", "PENDLE", "AAVE",
    ]


settings = Settings()
