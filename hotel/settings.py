"""Typed settings loaded once from .env and the environment.

Every configurable value is read here and nowhere else. Environment variables win over .env.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent  #: folder holding .env and logs/


def _read_dotenv(path: Path) -> dict[str, str]:
    """Return KEY=VALUE pairs from a .env file (comments and blank lines ignored)."""
    values: dict[str, str] = {}  # parsed pairs
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    return values


@dataclass(frozen=True)
class Settings:
    """All runtime configuration. Build it with Settings.load()."""

    hotel_base_url: str  #: API base, ends in /api/hotel/v1
    hotel_key: str  #: bearer key for the hotel API (secret)
    llm_base_url: str  #: OpenRouter-compatible base URL
    llm_api_key: str  #: key for the LLM provider (secret; may be empty = rules only)
    model_fast: str  #: model id for quick text understanding (comments, messages)
    model_big: str  #: model id for hard cases and the notice
    requests_per_second: float  #: our own cap, below the API's 5/s limit
    max_in_flight: int  #: most hotel API requests running at the same time
    http_timeout: float  #: seconds before a hotel API call is abandoned
    log_dir: Path  #: where decision logs are written

    @classmethod
    def load(cls, env_file: Path | None = None) -> Settings:
        """Read settings from .env (default: project root) overlaid by the environment.

        Raises:
            RuntimeError: HOTEL_KEY is missing.
        """
        values = _read_dotenv(env_file or PROJECT_ROOT / ".env")  # file values
        values.update({k: v for k, v in os.environ.items() if k.startswith(("HOTEL_", "LLM_"))})

        def get(name: str, default: str = "") -> str:
            """Return one setting value, or the default."""
            return values.get(name, default)

        if not get("HOTEL_KEY"):
            raise RuntimeError("HOTEL_KEY is missing: put it in .env")
        return cls(
            hotel_base_url=get(
                "HOTEL_BASE_URL", "https://ai-interview.azzurrohotels.com:3007/api/hotel/v1"
            ).rstrip("/"),
            hotel_key=get("HOTEL_KEY"),
            llm_base_url=get("LLM_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/"),
            llm_api_key=get("LLM_API_KEY"),
            model_fast=get("LLM_MODEL_FAST", "openai/gpt-6-luna"),
            model_big=get("LLM_MODEL_BIG", "openai/gpt-6.2-sol"),
            requests_per_second=float(get("HOTEL_RPS", "4")),
            max_in_flight=int(get("HOTEL_MAX_IN_FLIGHT", "4")),
            http_timeout=float(get("HOTEL_HTTP_TIMEOUT", "10")),
            log_dir=PROJECT_ROOT / get("HOTEL_LOG_DIR", "logs"),
        )
