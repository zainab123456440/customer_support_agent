# app/config.py
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import SecretStr
from typing import Optional


class Settings(BaseSettings):
    """Application settings with environment variable support"""

    # FastAPI
    APP_NAME: str = "Hopify Support Agent"
    DEBUG: bool = False
    ENVIRONMENT: str = "development"  # development, staging, production

    # Server
    HOST: str = "0.0.0.0"
    PORT: int = 8000

    # CORS
    ALLOWED_ORIGINS: list[str] = ["http://localhost:3000", "http://localhost:5173"]

    # Shopify
    SHOPIFY_API_KEY: SecretStr
    SHOPIFY_API_SECRET: SecretStr
    SHOPIFY_ACCESS_TOKEN: SecretStr
    SHOPIFY_STORE_URL: str          # e.g., "your-store.myshopify.com"
    SHOPIFY_API_VERSION: str = "2025-04"

    # LLM (OpenAI / Groq / Anthropic)
    LLM_PROVIDER: str = "openai"    # openai, groq, anthropic
    OPENAI_API_KEY: Optional[SecretStr] = None
    GROQ_API_KEY: Optional[SecretStr] = None
    ANTHROPIC_API_KEY: Optional[SecretStr] = None
    LLM_MODEL: str = "gpt-4o-mini"
    LLM_TEMPERATURE: float = 0.0

    # Supabase
    SUPABASE_URL: str
    SUPABASE_SERVICE_KEY: SecretStr
    SUPABASE_ANON_KEY: Optional[str] = None

    # Qdrant (Vector DB)
    QDRANT_URL: str
    QDRANT_API_KEY: Optional[SecretStr] = None
    QDRANT_COLLECTION_NAME: str = "shopify_products"

    
    # Other
    LOG_LEVEL: str = "INFO"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


# Global settings instance
settings = Settings()