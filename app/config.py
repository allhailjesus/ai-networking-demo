"""Runtime configuration from environment variables.

Secrets are never hard-coded. Missing secrets are generated once and stored
under the private data directory (never in source control).
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader. Existing environment variables win."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv(ROOT / ".env")


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value


DATA_DIR = Path(_env("NETWORK_DATA_DIR", str(ROOT / "data"))).expanduser().resolve()
DB_PATH = Path(_env("NETWORK_DB_PATH", str(DATA_DIR / "network.db"))).expanduser().resolve()
BACKUP_DIR = Path(_env("NETWORK_BACKUP_DIR", str(DATA_DIR / "backups"))).expanduser().resolve()
SECRET_FILE = DATA_DIR / "secret.key"
API_TOKEN_FILE = DATA_DIR / "api_token.txt"


def _ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)


def get_secret_key() -> str:
    """Return the master secret (env var or private file, generated on demand)."""
    env_value = _env("NETWORK_SECRET_KEY")
    if env_value:
        return env_value
    _ensure_dir(DATA_DIR)
    if SECRET_FILE.exists():
        return SECRET_FILE.read_text(encoding="utf-8").strip()
    key = secrets.token_urlsafe(48)
    SECRET_FILE.write_text(key, encoding="utf-8")
    try:
        SECRET_FILE.chmod(0o600)
    except OSError:
        pass
    return key


def get_api_token() -> str:
    """Bearer token that allows Codex (and only Codex) to call the tool API."""
    env_value = _env("NETWORK_API_TOKEN")
    if env_value:
        return env_value
    _ensure_dir(DATA_DIR)
    if API_TOKEN_FILE.exists():
        return API_TOKEN_FILE.read_text(encoding="utf-8").strip()
    token = secrets.token_urlsafe(32)
    API_TOKEN_FILE.write_text(token, encoding="utf-8")
    try:
        API_TOKEN_FILE.chmod(0o600)
    except OSError:
        pass
    return token


def env(name: str, default: str | None = None) -> str | None:
    return _env(name, default)


def public_url() -> str:
    return (_env("NETWORK_PUBLIC_URL", "") or "").rstrip("/")


def scheduler_disabled() -> bool:
    return _env("NETWORK_DISABLE_SCHEDULER", "0") == "1"
