"""Simple .env loader for RootCauseIQ Stage 5."""

import os
from pathlib import Path

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


def load_dotenv(env_path: Path | str = ".env") -> dict[str, str]:
    """Parse KEY=VALUE pairs from a .env file without modifying os.environ."""
    path = Path(env_path)
    if not path.exists():
        return {}
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def get_gemini_settings(env_path: Path | str = ".env") -> tuple[str, str]:
    """Return (api_key, model) from environment variables or .env."""
    file_vars = load_dotenv(env_path)
    api_key = os.environ.get("GEMINI_API_KEY") or file_vars.get("GEMINI_API_KEY", "")
    model = (
        os.environ.get("GEMINI_MODEL")
        or file_vars.get("GEMINI_MODEL")
        or DEFAULT_GEMINI_MODEL
    )
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is not set in environment or .env"
        )
    return api_key, model
