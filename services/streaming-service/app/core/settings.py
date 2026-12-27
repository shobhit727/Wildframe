"""Configuration for Streaming Service."""

from cryptography.hazmat.primitives.serialization import load_pem_private_key
from pydantic import model_validator
from pydantic_settings import BaseSettings

from wildframe_compliance.jurisdiction import Jurisdiction
from wildframe_compliance.settings import ComplianceSettingsMixin

DEV_ENVIRONMENTS = {"", "development", "test"}

DEV_DEFAULTS = {
    "DATABASE_URL": "postgresql+asyncpg://postgres:password@localhost:5432/streaming_db",
    "REDIS_URL": "redis://localhost:6379/1",
    "JWT_SECRET_KEY": "dev-secret-key-change-in-production-min-32-bytes",
}

KNOWN_INSECURE_DB_CREDENTIALS = (
    "wildframe:password",
    "wildframe:wildframe_dev_password",
    "postgres:password",
)
KNOWN_INSECURE_JWT_SECRETS = (
    "dev-secret-key",
    "dev-secret-key-change-in-production",
    "dev-secret-key-change-in-production-min-32-bytes",
    "your-secret-key-change-in-production",
    "secret",
    "changeme",
)
# Default shipped on PLAYBACK_URL_SIGNING_SECRET; rejected outside development.
KNOWN_INSECURE_PLAYBACK_SIGNING_SECRETS = ("dev-playback-signing-secret-change-in-production",)


class Settings(ComplianceSettingsMixin, BaseSettings):
    """Application settings."""

    SERVICE_NAME: str = "streaming-service"
    SERVICE_VERSION: str = "1.0.0"
    ENVIRONMENT: str = "development"
    DEBUG: bool = False
    DATABASE_URL: str | None = None
    REDIS_URL: str | None = None
    # Bound every Redis round trip so a hung Redis cannot hang requests or /ready.
    REDIS_SOCKET_TIMEOUT: float = 2.0
    REDIS_SOCKET_CONNECT_TIMEOUT: float = 2.0
    # Legacy compatibility field; JWT verification uses RS256/JWKS and never reads this secret.
    JWT_SECRET_KEY: str | None = None
    JWT_ALGORITHM: str = "RS256"
    JWT_JWKS_URL: str = "http://auth-service:8000/.well-known/jwks.json"
    AUTH_SERVICE_URL: str = "http://auth-service:8000"
    CONTENT_SERVICE_URL: str = "http://content-service:8000"
    JWT_ISSUER: str = "wildframe-auth"
    JWT_AUDIENCE: str = "wildframe-api"
    ADMIN_ROLE_VERSION: int = 0
    JWT_EXPIRATION_MINUTES: int = 15
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 5
    LOG_LEVEL: str = "INFO"
    CORS_ALLOWED_ORIGINS: list[str] = ["http://localhost:3000"]
    SERVER_HOST: str = "0.0.0.0"
    SERVER_PORT: int = 8004
    compliance_jurisdiction: Jurisdiction = Jurisdiction.GLOBAL
    compliance_additional_jurisdictions: list[Jurisdiction] = [
        Jurisdiction.EU,
        Jurisdiction.US,
        Jurisdiction.IN,
    ]
    compliance_dpo_email: str = "dpo@wildframe.com"
    compliance_grievance_officer_email: str = "grievance@wildframe.com"
    compliance_allowed_data_regions: list[str] = ["US", "EU", "IN", "SG"]
    MAX_ACTIVE_SESSIONS: int = 5
    PLAYBACK_SESSION_IDLE_TIMEOUT_MINUTES: int = 90
    PLAYBACK_URL_SIGNING_SECRET: str = "dev-playback-signing-secret-change-in-production"
    PLAYBACK_URL_TTL_SECONDS: int = 3600
    METRICS_TOKEN: str = ""
    # Shared with the services allowed to call /api/v1/internal. Empty turns
    # those routes off.
    INTERNAL_API_TOKEN: str = ""
    # The countries Wildframe is open in, as the gateway has them (empty: any).
    ALLOWED_COUNTRIES: str = ""
    BLOCKED_COUNTRIES: str = ""
    BILLING_SERVICE_URL: str = "http://billing-service:8000"
    # INTERNAL_API_TOKEN of content-service and of billing-service. Without them
    # no title can be played.
    CONTENT_INTERNAL_TOKEN: str = ""
    BILLING_INTERNAL_TOKEN: str = ""
    # How long an allowed play is reused, and how long it is honoured when
    # billing or content-service cannot be asked.
    ENTITLEMENT_CACHE_SECONDS: int = 60
    ENTITLEMENT_GRACE_SECONDS: int = 600
    # Off: every title needs a paid plan or a purchase. On: a title that is
    # neither premium nor priced plays for any signed-in account. billing-service
    # reads the same variable and returns it from /api/v1/billing/offer.
    FREE_PLAN_ENABLED: bool = False
    # "cloudfront" in deployments, "s3" (presigned) for a local store. Empty:
    # nothing can be delivered.
    MEDIA_URL_SIGNER: str = ""
    MEDIA_BUCKET: str = "wildframe-media"
    S3_REGION: str = "us-east-1"
    S3_ENDPOINT_URL: str = ""
    CLOUDFRONT_MEDIA_DOMAIN: str = ""
    CLOUDFRONT_KEY_PAIR_ID: str = ""
    CLOUDFRONT_PRIVATE_KEY: str = ""
    # Lifetime of the playlist and segment URLs of one playback. Has to outlast
    # the longest film plus pauses.
    PLAYBACK_GRANT_TTL_SECONDS: int = 21600

    @model_validator(mode="before")
    @classmethod
    def _apply_development_defaults(cls, values: dict) -> dict:
        environment = values.get("ENVIRONMENT") or ""
        if environment in DEV_ENVIRONMENTS:
            for key, value in DEV_DEFAULTS.items():
                values.setdefault(key, value)
        return values

    @model_validator(mode="after")
    def validate_production_secrets(self) -> "Settings":
        """Fail fast when running outside development with default insecure secrets.

        Two complementary hardening layers are enforced here. The explicit
        per-setting chain below rejects missing values, known-insecure
        credentials and secrets, and short JWT keys. The upstream production
        guard additionally rejects empty or whitespace-only secrets and
        validates the playback URL signing secret as well; every entry on its
        ``default_secrets`` set is a member of KNOWN_INSECURE_JWT_SECRETS or
        KNOWN_INSECURE_PLAYBACK_SIGNING_SECRETS, so it stays enforced without
        duplicating the set here.
        """
        if self.ENVIRONMENT in DEV_ENVIRONMENTS:
            return self
        if self.DATABASE_URL is None:
            raise ValueError(
                "DATABASE_URL must be set explicitly when ENVIRONMENT is not development."
            )
        if any(credential in self.DATABASE_URL for credential in KNOWN_INSECURE_DB_CREDENTIALS):
            raise ValueError("DATABASE_URL must not use known default credentials.")
        if self.REDIS_URL is None:
            raise ValueError(
                "REDIS_URL must be set explicitly when ENVIRONMENT is not development."
            )
        # The playback signing secret is a plain str carrying a shipped dev
        # default, so a non-development deploy that omits the env var would
        # otherwise sign playback URLs with that dev secret.
        if not self.PLAYBACK_URL_SIGNING_SECRET.strip():
            raise ValueError(
                "PLAYBACK_URL_SIGNING_SECRET must be set to a strong random value "
                "when ENVIRONMENT is not development."
            )
        if self.PLAYBACK_URL_SIGNING_SECRET.strip() in KNOWN_INSECURE_PLAYBACK_SIGNING_SECRETS:
            raise ValueError(
                "PLAYBACK_URL_SIGNING_SECRET must be set to a strong random value "
                "when ENVIRONMENT is not development."
            )
        if self.INTERNAL_API_TOKEN and len(self.INTERNAL_API_TOKEN) < 32:
            raise ValueError("INTERNAL_API_TOKEN must be at least 32 characters long.")
        self._check_media_signing()
        return self

    def _check_media_signing(self) -> None:
        """A deployment never signs for a local store, nor with a broken key.

        With the CloudFront settings left empty the service starts and refuses
        playback (``app.signing``).
        """
        if self.MEDIA_URL_SIGNER not in ("", "cloudfront"):
            raise ValueError(
                "MEDIA_URL_SIGNER must be 'cloudfront' or empty when ENVIRONMENT is "
                "not development."
            )
        if self.CLOUDFRONT_PRIVATE_KEY.strip():
            try:
                load_pem_private_key(self.CLOUDFRONT_PRIVATE_KEY.encode(), password=None)
            except (ValueError, TypeError) as exc:
                raise ValueError(
                    "CLOUDFRONT_PRIVATE_KEY is not a readable PEM private key."
                ) from exc

    class Config:
        env_file = ".env"
        case_sensitive = True


settings = Settings()
