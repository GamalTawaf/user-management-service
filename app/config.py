from pydantic_settings import BaseSettings, SettingsConfigDict

_JWT_SECRET_MIN_LEN = 32
_JWT_SECRET_MIN_DISTINCT = 8
# Published in this repo or its history, so anyone can sign tokens with them.
_PUBLISHED_JWT_SECRETS = frozenset(
    {
        "dev-only-change-me-32bytes-min!!",
        "test-secret-32-bytes-minimum!!!!",
        "ci-secret-32-bytes-minimum-key!!",
    }
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://ums:ums@localhost:5433/user_mgmt"
    jwt_secret: str = ""
    jwt_algorithm: str = "HS256"
    allow_insecure_defaults: bool = False
    otel_service_name: str = "user-management-api"
    log_level: str = "INFO"
    max_request_body_bytes: int = 262_144
    smtp_host: str = ""
    smtp_port: int = 1025
    smtp_from: str = "noreply@user-mgmt.local"
    outbox_poll_seconds: float = 2.0
    outbox_batch_size: int = 20
    outbox_max_attempts: int = 8
    redis_url: str = ""
    rate_limit_enabled: bool = True
    rate_limit_capacity: int = 120
    rate_limit_refill_per_second: float = 2.0
    rate_limit_key_prefix: str = "rl:"
    # Only trust X-Forwarded-For when a reverse proxy overwrites it.
    trust_x_forwarded_for: bool = False

    def validate_security(self) -> None:
        """Refuse unset secrets; refuse short or published ones unless opted in."""
        if not self.jwt_secret:
            raise RuntimeError("JWT_SECRET must be set")
        published = self.jwt_secret in _PUBLISHED_JWT_SECRETS
        long_enough = len(self.jwt_secret) >= _JWT_SECRET_MIN_LEN
        distinct = set(self.jwt_secret)
        varied = len(distinct) >= _JWT_SECRET_MIN_DISTINCT
        if long_enough and varied and not published:
            return
        if self.allow_insecure_defaults:
            return
        raise RuntimeError(
            f"JWT_SECRET must be at least {_JWT_SECRET_MIN_LEN} characters, varied, and not a value published in this repo "
            "(set ALLOW_INSECURE_DEFAULTS=true only for local demos)"
        )


settings = Settings()
