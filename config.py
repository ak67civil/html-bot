"""Runtime configuration, read once from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass


class ConfigError(RuntimeError):
    """Raised when a required environment variable is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    api_id: int
    api_hash: str
    bot_token: str
    owner_id: int
    mongo_uri: str
    db_name: str
    brand: str
    max_file_mb: int
    batch_wait_seconds: float
    max_files_per_batch: int
    image_workers: int
    concurrent_jobs: int


def _int(env, name: str, default: int) -> int:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a whole number, got {raw!r}") from exc


def load_settings(env=None) -> Settings:
    env = os.environ if env is None else env
    required = ("API_ID", "API_HASH", "BOT_TOKEN", "OWNER_ID")
    missing = [name for name in required if not (env.get(name) or "").strip()]
    if missing:
        raise ConfigError("Missing required environment variables: " + ", ".join(missing))
    return Settings(
        api_id=_int(env, "API_ID", 0),
        api_hash=env["API_HASH"].strip(),
        bot_token=env["BOT_TOKEN"].strip(),
        owner_id=_int(env, "OWNER_ID", 0),
        mongo_uri=(env.get("MONGO_URI") or "").strip(),
        db_name=(env.get("DB_NAME") or "test_pdf_bot").strip(),
        brand=(env.get("BRAND_NAME") or "TAUFEEQUE ♥").strip(),
        max_file_mb=_int(env, "MAX_FILE_MB", 25),
        batch_wait_seconds=float(_int(env, "BATCH_WAIT_SECONDS", 5)),
        max_files_per_batch=_int(env, "MAX_FILES_PER_BATCH", 40),
        image_workers=_int(env, "IMAGE_WORKERS", 8),
        concurrent_jobs=_int(env, "CONCURRENT_JOBS", 2),
    )
