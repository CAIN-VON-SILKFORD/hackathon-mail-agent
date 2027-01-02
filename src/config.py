"""Application configuration, profile loading, and encrypted credential helpers."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from cryptography.fernet import Fernet, InvalidToken
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _load_json_env_or_file(env_var: str, fallback_path: Path) -> dict[str, Any]:
    raw = os.getenv(env_var, "").strip()
    if raw:
        return json.loads(raw)
    if fallback_path.exists():
        return json.loads(fallback_path.read_text(encoding="utf-8"))
    return {}


def load_profile() -> dict[str, Any]:
    """Load applicant profile from JSON env/file, allowing flat APPLY_* overrides."""
    profile = _load_json_env_or_file("APPLICANT_PROFILE_JSON", BASE_DIR / "config" / "profile.json")
    flat_overrides = {
        "full_name": os.getenv("APPLY_FULL_NAME", "").strip(),
        "email": os.getenv("APPLY_EMAIL", "").strip(),
        "phone": os.getenv("APPLY_PHONE", "").strip(),
        "organization": os.getenv("APPLY_ORGANIZATION", "").strip(),
        "github_url": os.getenv("APPLY_GITHUB_URL", "").strip(),
        "linkedin_url": os.getenv("APPLY_LINKEDIN_URL", "").strip(),
        "portfolio_url": os.getenv("APPLY_PORTFOLIO_URL", "").strip(),
    }
    for key, val in flat_overrides.items():
        if val:
            profile[key] = val
    return profile


def _normalize_credentials(data: Any) -> dict[str, dict[str, str]]:
    """Accept common spellings: 'Unstop'/'unstop.com', 'username'/'mail' -> email, 'pass' -> password."""
    out: dict[str, dict[str, str]] = {}
    if not isinstance(data, dict):
        return out
    for platform, creds in data.items():
        if not isinstance(creds, dict):
            continue
        name = re.sub(r"\.(com|co|io|in|dev)$", "", str(platform).strip().lower())
        clean: dict[str, str] = {}
        for key, val in creds.items():
            k = str(key).strip().lower()
            if k in ("email", "mail", "username", "user", "login", "id", "email_id", "emailid"):
                k = "email"
            elif k in ("password", "pass", "pwd", "passwd"):
                k = "password"
            clean[k] = str(val).strip()
        out[name] = clean
    return out


def load_platform_credentials() -> dict[str, dict[str, str]]:
    """Load platform credentials from env, decrypting with CREDENTIALS_FERNET_KEY if encrypted."""
    raw = os.getenv("PLATFORM_CREDENTIALS_JSON", "").strip()
    if not raw:
        return {}

    fernet_key = os.getenv("CREDENTIALS_FERNET_KEY", "").strip()
    if fernet_key and not raw.startswith("{"):
        try:
            decrypted = Fernet(fernet_key.encode()).decrypt(raw.encode()).decode("utf-8")
            return _normalize_credentials(json.loads(decrypted))
        except InvalidToken as exc:
            raise ValueError("Failed to decrypt PLATFORM_CREDENTIALS_JSON with CREDENTIALS_FERNET_KEY") from exc

    return _normalize_credentials(json.loads(raw))


def load_rules() -> dict[str, Any]:
    rules_path = BASE_DIR / "config" / "rules.yaml"
    if not rules_path.exists():
        return {}
    return yaml.safe_load(rules_path.read_text(encoding="utf-8")) or {}


@dataclass(frozen=True)
class Settings:
    gmail_address: str = field(default_factory=lambda: os.getenv("GMAIL_ADDRESS", "").strip())
    gmail_app_password: str = field(default_factory=lambda: os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "").strip())
    imap_host: str = field(default_factory=lambda: os.getenv("IMAP_HOST", "imap.gmail.com").strip())
    smtp_host: str = field(default_factory=lambda: os.getenv("SMTP_HOST", "smtp.gmail.com").strip())

    composio_api_key: str = field(default_factory=lambda: os.getenv("COMPOSIO_API_KEY", "").strip())
    composio_gmail_account_id: str = field(default_factory=lambda: os.getenv("COMPOSIO_GMAIL_ACCOUNT_ID", "").strip())

    composio_user_id: str = field(default_factory=lambda: os.getenv("COMPOSIO_USER_ID", "").strip())

    telegram_bot_token: str = field(default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN", "").strip())
    telegram_chat_id: str = field(default_factory=lambda: os.getenv("TELEGRAM_CHAT_ID", "").strip())

    openrouter_api_key: str = field(default_factory=lambda: os.getenv("OPENROUTER_API_KEY", "").strip())
    openrouter_model: str = field(default_factory=lambda: os.getenv("OPENROUTER_MODEL", "google/gemma-4-26b-a4b-it:free").strip())
    openrouter_site_url: str = field(default_factory=lambda: os.getenv("OPENROUTER_SITE_URL", "https://github.com/hackathon-mail-agent").strip())
    openrouter_app_name: str = field(default_factory=lambda: os.getenv("OPENROUTER_APP_NAME", "Hackathon Mail Agent").strip())

    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", "").strip())
    sqlite_path: Path = field(default_factory=lambda: Path(os.getenv("SQLITE_PATH", str(BASE_DIR / "data" / "agent.db"))))

    timezone: str = field(default_factory=lambda: os.getenv("TIMEZONE", "Asia/Kolkata").strip())
    poll_interval_minutes: int = field(default_factory=lambda: int(os.getenv("POLL_INTERVAL_MINUTES", "30")))
    weekly_summary_day: str = field(default_factory=lambda: os.getenv("WEEKLY_SUMMARY_DAY", "sun").strip().lower())
    weekly_summary_hour: int = field(default_factory=lambda: int(os.getenv("WEEKLY_SUMMARY_HOUR", "20")))
    weekly_summary_minute: int = field(default_factory=lambda: int(os.getenv("WEEKLY_SUMMARY_MINUTE", "0")))

    # AI release alerts are opt-in and remain disabled until explicitly enabled.
    ai_news_enabled: bool = field(default_factory=lambda: os.getenv("AI_NEWS_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on"))
    ai_news_poll_interval_minutes: int = field(default_factory=lambda: max(15, int(os.getenv("AI_NEWS_POLL_INTERVAL_MINUTES", "30"))))

    rules: dict[str, Any] = field(default_factory=load_rules)
    profile: dict[str, Any] = field(default_factory=load_profile)
    platform_credentials: dict[str, dict[str, str]] = field(default_factory=load_platform_credentials)
