import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    database_url: str = field(
        default_factory=lambda: os.getenv(
            "DATABASE_URL", "postgresql://tenure:tenure@localhost:5436/tenure"
        )
    )
    model_backend: str = field(default_factory=lambda: os.getenv("MODEL_BACKEND", "scripted"))
    openrouter_key: str = field(default_factory=lambda: os.getenv("OPENROUTER_API_KEY", ""))
    admin_token: str = field(default_factory=lambda: os.getenv("ADMIN_TOKEN", "local-admin"))
    alert_webhook: str = field(default_factory=lambda: os.getenv("ALERT_WEBHOOK_URL", ""))
    lease_seconds: int = field(default_factory=lambda: int(os.getenv("LEASE_SECONDS", "120")))
    roles_dir: Path = ROOT / "roles"
    data_dir: Path = ROOT / "data"


settings = Settings()
