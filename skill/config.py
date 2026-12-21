"""Configuration loading for the Alexa Navidrome music skill.

All configuration access goes exclusively through ``get_user_config()``.
In V1, values are read from environment variables for a single user.
In future multi-user versions, this function can be replaced by a database
lookup keyed by Alexa ``user_id`` without changing the rest of the codebase.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


class ConfigError(RuntimeError):
    """Raised when required configuration values are missing or invalid."""


@dataclass(frozen=True)
class UserConfig:
    """Connection and identity settings for a single skill user."""

    navidrome_internal_url: str
    navidrome_public_url: str
    navidrome_user: str
    navidrome_password: str
    skill_id: str
    skill_display_name: str = "My Music"
    genre_aliases_file: str | None = None


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"Missing required environment variable: {name}")
    return value


def get_user_config(user_id: str | None = None) -> UserConfig:
    """Return the Navidrome and Alexa configuration for the given user.

    ``user_id`` is accepted for forward compatibility with multi-user setups
    and unused in V1.
    """
    _ = user_id
    display_name = os.environ.get("SKILL_DISPLAY_NAME", "").strip() or "My Music"
    aliases_file = os.environ.get("GENRE_ALIASES_FILE", "").strip() or None
    return UserConfig(
        navidrome_internal_url=_require_env("NAVIDROME_INTERNAL_URL").rstrip("/"),
        navidrome_public_url=_require_env("NAVIDROME_PUBLIC_URL").rstrip("/"),
        navidrome_user=_require_env("NAVIDROME_USER"),
        navidrome_password=_require_env("NAVIDROME_PASSWORD"),
        skill_id=_require_env("SKILL_ID"),
        skill_display_name=display_name,
        genre_aliases_file=aliases_file,
    )
