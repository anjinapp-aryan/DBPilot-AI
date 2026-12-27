import os
import warnings
from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["development", "staging", "production"]

_PLACEHOLDER_SECRET_KEY = "change-me-in-production"
_MIN_PRODUCTION_SECRET_KEY_LENGTH = 16
_SUSPICIOUS_PRODUCTION_ORIGINS = {"*", "http://localhost:3000"}
# Single-value headers that a reverse proxy overwrites. X-Forwarded-For is
# deliberately absent: proxies append to it, so a client chooses its start.
_PROXY_IP_HEADERS = {"cf-connecting-ip", "x-real-ip"}
_RENDER_IP_HEADERS = {"cf-connecting-ip"}


class Settings(BaseSettings):
    """Application configuration, populated from environment variables.

    See ../../.env.example at the repo root for the full variable list.
    Production safety checks (below) run once, at construction time —
    the app refuses to boot rather than run insecurely configured.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        populate_by_name=True,
        # A refused start must not print SECRET_KEY or API keys into the deploy log.
        hide_input_in_errors=True,
    )

    app_name: str = "DBPilot AI"
    app_version: str = "0.1.0"
    backend_env: Environment = "development"

    database_url: str = "postgresql+psycopg://user:password@localhost:5432/dbpilot"

    allowed_origins: str = "http://localhost:3000"
    # Explicit host names only. Render's own external host name is added
    # automatically (see allowed_hosts_list).
    allowed_hosts: str = "localhost,127.0.0.1"
    secret_key: str = "change-me-in-production"
    rate_limit_default: str = "60/minute"
    # Header carrying the real client address, set by a trusted reverse proxy
    # that overwrites any client-supplied value. Empty = use the socket peer.
    client_ip_header: str = ""
    admin_token: str = ""

    # --- Anonymous public demo limits (see app/core/quota.py) ---
    ai_enabled: bool = True
    ai_ip_requests_per_minute: int = 10
    ai_ip_requests_per_day: int = 50
    ai_session_requests_per_day: int = 30
    ai_daily_request_budget: int = 200
    # Calls to providers, counting every retry and failover hop.
    ai_daily_upstream_budget: int = 400
    ai_max_concurrent_requests: int = 4
    ai_ip_max_concurrent_requests: int = 2
    # Calls in flight to one provider; above this the request fails over.
    ai_provider_max_concurrency: int = 2
    # Total wall-clock limit for one request across retries and failover.
    ai_request_deadline_seconds: float = Field(default=60.0, gt=0)
    # A client that will not accept a chunk, or finish its body, is dropped.
    http_write_timeout_seconds: float = Field(default=10.0, gt=0)
    http_body_timeout_seconds: float = Field(default=10.0, gt=0)
    # /health/ready probes the database at most once per cache period.
    readiness_timeout_seconds: float = Field(default=3.0, gt=0)
    readiness_cache_seconds: float = Field(default=5.0, ge=0)
    # Where the daily budgets live: "database" survives restarts.
    quota_store: Literal["memory", "database"] = "memory"
    ai_max_output_tokens: int = 2048
    max_request_body_bytes: int = 32_768

    # --- AI Gateway: routing ---
    primary_provider: str = "deepseek"
    ai_provider_order: str = "deepseek,gemini,groq,qwen,openrouter"
    ai_gateway_default_temperature: float = 0.4

    # --- NVIDIA-hosted models (DeepSeek + Qwen share base URL / timeout) ---
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
    nvidia_timeout_ms: int = 20_000

    # DEEP_SHEEK_NVIDIA_API_KEY matches the spelling already used in the
    # upstream (CareerPilot AI) project's env/config — kept identical here
    # so an existing .env can be reused without editing.
    deepseek_nvidia_api_key: str = Field(default="", validation_alias="DEEP_SHEEK_NVIDIA_API_KEY")
    nvidia_deepseek_model: str = "deepseek-ai/deepseek-v4-flash"
    deepseek_display_name: str = "DeepSeek"

    qwen3_nvidia_api_key: str = ""
    nvidia_qwen_model: str = "qwen/qwen3-next-80b-a3b-instruct"
    qwen_display_name: str = "Qwen"

    # --- Groq ---
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_model: str = "llama-3.3-70b-versatile"
    groq_timeout_ms: int = 20_000
    groq_display_name: str = "Groq"

    # --- Gemini (native REST API, not OpenAI-compatible) ---
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    gemini_model: str = "gemini-2.5-flash"
    gemini_timeout_ms: int = 20_000
    gemini_display_name: str = "Gemini"

    # --- OpenRouter (final fallback) ---
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_model: str = ""
    openrouter_timeout_ms: int = 20_000
    openrouter_display_name: str = "OpenRouter"

    @property
    def allowed_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]

    @property
    def allowed_hosts_list(self) -> list[str]:
        hosts = [host.strip() for host in self.allowed_hosts.split(",") if host.strip()]
        render_host = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip()
        if render_host and render_host not in hosts:
            hosts.append(render_host)
        return hosts

    @property
    def ai_provider_order_list(self) -> list[str]:
        return [key.strip() for key in self.ai_provider_order.split(",") if key.strip()]

    @model_validator(mode="after")
    def _validate_production_safety(self) -> "Settings":
        if self.backend_env != "production":
            return self

        # A forgotten variable must not leave the budgets resettable by restart.
        if "quota_store" not in self.model_fields_set:
            self.quota_store = "database"
        if self.quota_store != "database":
            raise ValueError("QUOTA_STORE must be 'database' when BACKEND_ENV=production.")

        allowed = _RENDER_IP_HEADERS if os.environ.get("RENDER") else _PROXY_IP_HEADERS
        self.client_ip_header = self.client_ip_header.strip()
        if self.client_ip_header.lower() not in allowed:
            raise ValueError(
                "CLIENT_IP_HEADER must name the header your trusted proxy overwrites when "
                f"BACKEND_ENV=production (allowed here: {', '.join(sorted(allowed))})."
            )

        if self.secret_key == _PLACEHOLDER_SECRET_KEY:
            raise ValueError(
                "SECRET_KEY is still the placeholder default — set a real secret "
                "before running with BACKEND_ENV=production."
            )
        if len(self.secret_key) < _MIN_PRODUCTION_SECRET_KEY_LENGTH:
            raise ValueError(
                f"SECRET_KEY must be at least {_MIN_PRODUCTION_SECRET_KEY_LENGTH} "
                "characters when BACKEND_ENV=production."
            )
        if not self.allowed_origins_list:
            raise ValueError(
                "ALLOWED_ORIGINS must be set when BACKEND_ENV=production "
                "(refusing to boot with no configured CORS origins)."
            )
        if "*" in self.allowed_hosts_list:
            raise ValueError("ALLOWED_HOSTS must not contain '*' when BACKEND_ENV=production.")
        if _SUSPICIOUS_PRODUCTION_ORIGINS & set(self.allowed_origins_list):
            warnings.warn(
                "ALLOWED_ORIGINS includes a wildcard or localhost origin while "
                "BACKEND_ENV=production — verify this is intentional.",
                stacklevel=2,
            )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
