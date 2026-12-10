"""Application settings, read from environment variables and the repository's `.env` file."""

from __future__ import annotations

import base64
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(REPO_DIR / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---- App ----
    port: int = 8000
    base_url: str = "http://localhost:8000"
    public_url: str = "https://mcp.venxr.ai"
    node_env: str = Field(default="development", alias="NODE_ENV")
    frontend_dist: Path = REPO_DIR / "frontend" / "dist"
    skip_migrations: bool = False

    # ---- Database ----
    database_url: str
    database_ssl: Literal["require", "disable"] | None = None

    # ---- Security ----
    encryption_key: str
    admin_emails: str = ""

    # ---- Company / website ----
    company_name: str = "venxr"
    company_legal_name: str = "venxr"
    company_address: str = ""
    company_phone: str = ""
    support_email: str = "support@venxr.com"
    payment_processor: str = "Dodo Payments"

    # ---- Meta (ads connection + Facebook login) ----
    meta_app_id: str = ""
    meta_app_secret: str = ""
    meta_api_version: str = "v26.0"
    meta_scopes: str = "public_profile,ads_read,business_management,pages_show_list,pages_read_engagement,read_insights"
    meta_config_id: str = ""
    meta_login_host: str = "business.facebook.com"

    # ---- Google Ads ----
    enable_google: bool = False
    google_client_id: str = ""
    google_client_secret: str = ""
    google_ads_developer_token: str = ""
    google_ads_api_version: str = "v26"

    # ---- Billing: Dodo Payments ----
    dodo_env: Literal["test_mode", "live_mode"] = "test_mode"
    dodo_api_key: str = ""
    dodo_webhook_secret: str = ""
    dodo_one_time_product_id: str = ""
    dodo_product_starter_month: str = ""
    dodo_product_starter_year: str = ""
    dodo_product_pro_month: str = ""
    dodo_product_pro_year: str = ""
    dodo_product_agency_month: str = ""
    dodo_product_agency_year: str = ""

    # ---- Email (Resend) ----
    resend_api_key: str = ""
    email_from: str = ""

    # ---- Social sign-in ----
    google_login_client_id: str = ""
    google_login_client_secret: str = ""
    github_client_id: str = ""
    github_client_secret: str = ""
    microsoft_client_id: str = ""
    microsoft_client_secret: str = ""
    microsoft_tenant: str = "common"
    facebook_login_app_id: str = ""
    facebook_login_app_secret: str = ""
    linkedin_client_id: str = ""
    linkedin_client_secret: str = ""

    # ---- Other ad, analytics and commerce platforms (backend/tools/connectors) ----
    # Google platforms (DV360, CM360, SA360, GA4, Search Console) use the Google Ads OAuth client above.
    amazon_client_id: str = ""  # Login with Amazon security profile with Amazon Ads API access
    amazon_client_secret: str = ""
    microsoft_ads_client_id: str = ""  # Entra app for Microsoft Advertising (not the sign-in app)
    microsoft_ads_client_secret: str = ""
    microsoft_ads_developer_token: str = ""
    linkedin_ads_client_id: str = ""  # LinkedIn app with the Advertising API product (not the sign-in app)
    linkedin_ads_client_secret: str = ""
    snapchat_client_id: str = ""  # Snap Business Manager > Business details > OAuth app
    snapchat_client_secret: str = ""
    pinterest_app_id: str = ""  # Pinterest developer app (ads:read)
    pinterest_app_secret: str = ""
    flipkart_client_id: str = ""  # Flipkart Ads partner app
    flipkart_client_secret: str = ""
    adobe_client_id: str = ""  # Adobe Developer Console project (OAuth Web App) with the Adobe Analytics API
    adobe_client_secret: str = ""
    x_consumer_key: str = ""  # X developer app with Ads API access (OAuth 1.0a)
    x_consumer_secret: str = ""

    google_auth_url: str = "https://accounts.google.com/o/oauth2/v2/auth"
    google_token_url: str = "https://oauth2.googleapis.com/token"
    microsoft_auth_url: str = "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
    microsoft_token_url: str = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
    amazon_auth_url: str = "https://www.amazon.com/ap/oa"
    amazon_token_url: str = "https://api.amazon.com/auth/o2/token"
    linkedin_auth_url: str = "https://www.linkedin.com/oauth/v2/authorization"
    linkedin_token_url: str = "https://www.linkedin.com/oauth/v2/accessToken"
    snapchat_auth_url: str = "https://accounts.snapchat.com/login/oauth2/authorize"
    snapchat_token_url: str = "https://accounts.snapchat.com/login/oauth2/access_token"
    pinterest_auth_url: str = "https://www.pinterest.com/oauth/"
    pinterest_token_url: str = "https://api.pinterest.com/v5/oauth/token"
    flipkart_auth_url: str = "https://ads.api.flipkart.net/ads-agency/authenticate"
    flipkart_token_url: str = "https://ads.api.flipkart.net/ads-agency/token"
    adobe_auth_url: str = "https://ims-na1.adobelogin.com/ims/authorize/v2"
    adobe_token_url: str = "https://ims-na1.adobelogin.com/ims/token/v3"
    shopify_admin_url: str = "https://{shop}/admin"  # {shop} is <store>.myshopify.com
    x_oauth_base: str = "https://api.x.com"

    # ---- Tool services ----
    meta_tools_port: int = 8811
    google_tools_port: int = 8812
    connectors_port: int = 8813
    # Shared secret between the backend and the connectors process. Empty: a random one per start (the connectors
    # process is our child and inherits it). Set it when the connectors run as their own service.
    mcp_internal_key: str = ""
    # Tool-call rows the database couldn't take are kept here and written on the next start (billing).
    # In containers, point it at a persistent volume.
    call_spill_file: str = str(BACKEND_DIR / "var" / "unwritten_tool_calls.jsonl")
    tools_timeout_seconds: float = 120.0

    @field_validator("base_url", "public_url")
    @classmethod
    def _strip_slash(cls, v: str) -> str:
        return v.rstrip("/")

    @field_validator("database_ssl", mode="before")
    @classmethod
    def _empty_ssl(cls, v: object) -> object:
        return v or None

    # ---- Derived ----
    @property
    def is_prod(self) -> bool:
        return self.node_env == "production"

    @cached_property
    def encryption_key_bytes(self) -> bytes:
        key = base64.b64decode(self.encryption_key)
        if len(key) != 32:
            raise ValueError("ENCRYPTION_KEY must be 32 bytes, base64-encoded")
        return key

    @property
    def admin_email_list(self) -> list[str]:
        return [e.strip().lower() for e in self.admin_emails.split(",") if e.strip()]

    @property
    def use_db_ssl(self) -> bool:
        if self.database_ssl:
            return self.database_ssl == "require"
        return "supabase" in self.database_url

    @property
    def async_database_url(self) -> str:
        """SQLAlchemy URL for asyncpg (accepts postgres:// and postgresql:// inputs)."""
        url = self.database_url
        for prefix in ("postgresql://", "postgres://"):
            if url.startswith(prefix):
                return "postgresql+asyncpg://" + url[len(prefix) :]
        return url

    @property
    def meta_configured(self) -> bool:
        return bool(self.meta_app_id and self.meta_app_secret)

    @property
    def google_configured(self) -> bool:
        # Google retired Ads developer tokens on 9 Sep 2026 (access follows the Cloud project): the token is optional.
        return bool(self.google_client_id and self.google_client_secret)

    @cached_property
    def connectors_key(self) -> str:
        """The X-Internal-Key the connectors check (MCP_INTERNAL_KEY, else one random key for this process)."""
        import secrets

        return self.mcp_internal_key or secrets.token_urlsafe(32)

    @property
    def mcp_url(self) -> str:
        return f"{self.base_url}/mcp"

    @property
    def tools_dir(self) -> Path:
        return BACKEND_DIR / "tools"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
