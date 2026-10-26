from functools import lru_cache

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    app_secret_key: SecretStr = SecretStr("development-only-change-this-key-before-deploying")
    environment: str = "development"
    database_url: str = "postgresql+asyncpg://audit:audit@localhost:5432/audit"
    redis_url: str = "redis://localhost:6379/0"
    frontend_url: str = "http://localhost:3000"
    public_api_url: str = "http://localhost:8000"
    fernet_key: SecretStr = SecretStr("")
    meta_app_id: str = ""
    meta_app_secret: SecretStr = SecretStr("")
    meta_redirect_uri: str = "http://localhost:8000/api/v1/instagram/callback"
    meta_insights_enabled: bool = False
    meta_webhook_verify_token: SecretStr = SecretStr("")
    apify_token: SecretStr = SecretStr("")
    apify_profile_actor: str = "apify/instagram-scraper"
    apify_reel_actor: str = "apify/instagram-reel-scraper"
    apify_include_transcript: bool = True
    apify_include_downloaded_video: bool = False
    apify_memory_mb: int = 1024
    apify_timeout_seconds: int = 180
    apify_max_results: int = Field(default=30, ge=1, le=100)
    apify_max_charge_usd: float = Field(default=2.0, gt=0)
    scrape_cache_ttl_seconds: int = 86400
    max_influencers: int = Field(default=3, ge=1, le=3)
    max_reels_per_influencer: int = Field(default=10, ge=1, le=10)
    daily_audit_limit: int = 3
    daily_job_limit: int = 12
    deep_dive_count: int = Field(default=3, ge=1, le=3)
    influencer_suggestions_enabled: bool = False
    openrouter_api_key: SecretStr = SecretStr("")
    model_analysis: str = "nvidia/nemotron-3-ultra-550b-a55b:free"
    model_audit: str = "nvidia/nemotron-3-ultra-550b-a55b:free"
    model_memory: str = "nvidia/nemotron-3-ultra-550b-a55b:free"
    model_embedding: str = "openai/text-embedding-3-small"
    embeddings_enabled: bool = False
    embedding_dimensions: int = 1536
    memory_top_k: int = 12
    llm_timeout_seconds: int = 120
    llm_max_tokens: int = 12000
    llm_reasoning_enabled: bool = True
    rate_limit_per_minute: int = 60
    access_token_minutes: int = 15
    refresh_token_days: int = 30

    @model_validator(mode="after")
    def secure_production(self):
        if self.environment == "production":
            secret = self.app_secret_key.get_secret_value()
            if len(secret) < 32 or secret.startswith("development-"):
                raise ValueError("Set a random APP_SECRET_KEY with at least 32 characters")
            if not self.fernet_key.get_secret_value():
                raise ValueError("FERNET_KEY is required in production")
            if not self.frontend_url.startswith("https://"):
                raise ValueError("Production FRONTEND_URL must use HTTPS")
        if self.embedding_dimensions != 1536:
            raise ValueError("Vector migration requires 1536 dimensions")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
