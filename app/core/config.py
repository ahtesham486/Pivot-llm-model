from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    app_secret_key: SecretStr = SecretStr("development-only-change-this-key-before-deploying")
    environment: str = "development"
    api_debug_logging: bool = False
    api_debug_log_chunk_chars: int = Field(default=10000, ge=500, le=30000)
    database_url: str = "postgresql+asyncpg://audit:audit@localhost:5432/audit"
    redis_url: str = "redis://localhost:6379/0"
    # Comma-separated origins for OAuth return redirects, e.g.
    # http://localhost:5000,https://pivot-9f562.web.app
    # First origin is the default redirect when the request has no Origin.
    frontend_url: str = "http://127.0.0.1:3000"
    # CORS allowlist. Empty = same as FRONTEND_URL. Set to * to allow every origin.
    cors_origins: str = ""
    public_api_url: str = "http://localhost:8000"
    fernet_key: SecretStr = SecretStr("")
    meta_app_id: str = ""
    meta_app_secret: SecretStr = SecretStr("")
    meta_redirect_uri: str = "http://localhost:8000/api/v1/instagram/callback"
    meta_force_reauth: bool = True
    meta_messages_enabled: bool = False
    meta_insights_enabled: bool = False
    meta_comments_enabled: bool = False
    apify_comment_actor: str = "apify/instagram-comment-scraper"
    comment_collection_limit: int = Field(default=1000, ge=400, le=5000)
    allow_code_only_oauth: bool = False
    admin_api_key: SecretStr = SecretStr("")
    engine_upload_root: str = ".local/uploads"
    engine_max_upload_mb: int = Field(default=100, ge=1, le=500)
    max_json_body_bytes: int = Field(default=1048576, ge=1024, le=16777216)
    transcription_api_url: str = ""
    transcription_api_key: SecretStr = SecretStr("")
    transcription_model: str = ""
    transcription_provider: Literal["local", "openrouter"] = "local"
    local_speech_model: str = "small"
    local_speech_cache: str = ".local/models"
    local_speech_threads: int = Field(default=2, ge=1, le=16)
    transcription_max_seconds: int = Field(default=600, ge=1, le=3600)
    ffmpeg_path: str = "ffmpeg"
    pdf_font_path: str = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    pdf_fallback_font_path: str = "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf"
    meta_publish_enabled: bool = False
    publishing_media_hosts: str = ""
    # Operational capture window; this is not a performance qualification threshold.
    outcome_capture_grace_hours: int | None = Field(default=24, ge=1, le=168)
    metric_refresh_enabled: bool = True
    meta_webhook_verify_token: SecretStr = SecretStr("")
    apify_token: SecretStr = SecretStr("")
    # JSON array copied from an authorized Instagram browser session. Kept in
    # env only; never returned to clients or logged.
    apify_instagram_session_cookies: SecretStr = SecretStr("")
    apify_profile_actor: str = "apify/instagram-scraper"
    apify_reel_actor: str = "apify/instagram-reel-scraper"
    apify_include_transcript: bool = True
    apify_include_shares_count: bool = False  # Apify paid/Starter feature
    apify_include_downloaded_video: bool = False
    apify_memory_mb: int = Field(default=8192, ge=128, le=32768)
    apify_timeout_seconds: int = 360
    apify_max_results: int = Field(default=50, ge=1, le=100)
    # Only reels at or below this duration are admitted to analysis/output.
    # The provider may still inspect source items before this application-side
    # filter runs; this is a content-scope guard, not an Apify billing cap.
    max_reel_duration_seconds: float = Field(default=30, gt=0, le=600)
    apify_max_charge_usd: float = Field(default=5.0, gt=0)
    scrape_cache_ttl_seconds: int = 86400
    # Trend acquisition is intentionally small and env-configurable.
    trend_max_hashtags: int = Field(default=1, ge=1, le=3)
    trend_results_limit: int = Field(default=3, ge=3, le=50)
    trend_refresh_hours: int = Field(default=24, ge=1, le=168)
    trend_cache_ttl_seconds: int = Field(default=259200, ge=3600, le=2592000)
    # Linked analysis (profile/reels/influencers/deep-dive/audit) reuses prior step
    # results this many days. History and user memory are never deleted by this TTL.
    analysis_reuse_days: int = Field(default=7, ge=1, le=90)
    max_influencers: int = Field(default=3, ge=1, le=3)
    max_reels_per_influencer: int = Field(default=10, ge=1, le=10)
    # Number of the creator's own newest posts admitted for full analysis.
    # Keep this separate from the influencer/leader reel limit.
    max_owner_content: int = Field(default=50, ge=1, le=100)
    daily_audit_limit: int = 3
    # Local/demo default is generous so analysis + Daily 3 + AI rewrite can finish.
    daily_job_limit: int = 200
    daily_metric_job_limit: int = Field(default=24, ge=1, le=1000)
    daily_regeneration_limit: int = Field(default=50, ge=1, le=1000)
    deep_dive_count: int = Field(default=3, ge=1, le=3)
    influencer_suggestions_enabled: bool = False
    llm_provider: Literal["openai", "openrouter"] = "openai"
    openai_api_key: SecretStr = SecretStr("")
    openai_base_url: str = "https://api.openai.com/v1"
    openrouter_api_key: SecretStr = SecretStr("")
    # OpenAI-only defaults (TINA's env): gpt-4.1-mini where long context
    # is needed (analysis via model_analysis, audit/engine_idea via
    # model_audit, subject_audit via model_analysis), gpt-4o-mini for
    # the small memory and web-search tasks. gpt-4o was $2.50/$10 per
    # 1M tokens vs gpt-4o-mini $0.15/$0.60 for the same web-search job.
    model_analysis: str = "gpt-4.1-mini"
    model_audit: str = "gpt-4.1-mini"
    model_memory: str = "gpt-4o-mini"
    # Responses API + web_search (OpenAI-hosted model).
    model_web_search: str = "gpt-4o-mini"
    llm_structured_outputs: bool = True
    model_embedding: str = "openai/text-embedding-3-small"
    embeddings_enabled: bool = False
    embedding_dimensions: int = 1536
    memory_top_k: int = 12
    llm_timeout_seconds: int = 180
    # Legacy shared cap, kept for compatibility. The live output cap is
    # per-task in app/services/llm_pricing.py (engine_idea 12000, audit
    # 8000, subject_audit 3000, memory 2000). Do not lower this expecting
    # shorter outputs; change the per-task table instead.
    llm_max_tokens: int = 8000
    # Reasoning doubles latency/tokens on free pools and causes intermittent timeouts.
    llm_reasoning_enabled: bool = False
    # Comma-separated model IDs tried after the primary model fails.
    # Only ONE fallback is tried, once (see app/services/llm.py).
    llm_model_fallbacks: str = "gpt-4o-mini"
    # Truncate reel transcripts before LLM to avoid 80k+ token free-tier failures.
    llm_transcript_max_chars: int = Field(default=1600, ge=400, le=8000)
    rate_limit_per_minute: int = 300
    access_token_minutes: int = 15
    refresh_token_days: int = 30

    @property
    def llm_fallback_list(self) -> list[str]:
        return [p.strip() for p in self.llm_model_fallbacks.split(",") if p.strip()]

    @staticmethod
    def _split_origins(raw: str) -> list[str]:
        value = (raw or "").strip()
        if not value:
            return []
        if value == "*":
            return ["*"]
        return [part.strip().rstrip("/") for part in value.split(",") if part.strip()]

    @property
    def frontend_origins(self) -> list[str]:
        return self._split_origins(self.frontend_url)

    @property
    def cors_origin_list(self) -> list[str]:
        """Origins for browser CORS. CORS_ORIGINS=* allows all."""
        explicit = self._split_origins(self.cors_origins)
        return explicit if explicit else self.frontend_origins

    @property
    def primary_frontend_url(self) -> str:
        for origin in self.frontend_origins:
            if origin != "*":
                return origin
        return ""

    def is_trusted_frontend(self, origin: str | None) -> bool:
        if not origin:
            return False
        allowed = self.cors_origin_list
        if not allowed:
            return False
        if "*" in allowed:
            return True
        return origin.rstrip("/") in allowed

    def resolve_frontend_origin(
        self, *, origin_header: str | None = None, explicit: str | None = None
    ) -> str:
        """Pick OAuth return origin from FRONTEND_URL allowlist.

        Prefers an explicit query value, then the browser Origin header, then the
        first configured FRONTEND_URL entry.
        """
        allowed = self.frontend_origins
        if not allowed or allowed == ["*"]:
            if origin_header and self.is_trusted_frontend(origin_header):
                return origin_header.rstrip("/")
            return self.primary_frontend_url
        for candidate in (explicit, origin_header):
            if not candidate:
                continue
            cleaned = candidate.strip().rstrip("/")
            if cleaned in allowed:
                return cleaned
        return self.primary_frontend_url

    @model_validator(mode="after")
    def secure_production(self):
        if self.apify_memory_mb & (self.apify_memory_mb - 1):
            raise ValueError("APIFY_MEMORY_MB must be a power of two (128 through 32768)")
        if self.environment == "production":
            if self.allow_code_only_oauth:
                raise ValueError("Code-only OAuth is forbidden in production")
            secret = self.app_secret_key.get_secret_value()
            if len(secret) < 32 or secret.startswith("development-"):
                raise ValueError("Set a random APP_SECRET_KEY with at least 32 characters")
            if not self.fernet_key.get_secret_value():
                raise ValueError("FERNET_KEY is required in production")
            for origin in self.frontend_origins:
                if origin == "*":
                    continue
                if origin.startswith("https://"):
                    continue
                # Local Flutter (e.g. localhost:5000) may call a hosted API.
                if origin.startswith(("http://localhost:", "http://127.0.0.1:")):
                    continue
                raise ValueError(
                    "Production FRONTEND_URL entries must use HTTPS "
                    "(http://localhost / http://127.0.0.1 allowed for local clients)"
                )
        if self.embedding_dimensions != 1536:
            raise ValueError("Vector migration requires 1536 dimensions")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
