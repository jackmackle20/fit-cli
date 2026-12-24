import json
import os
from pathlib import Path
from typing import Optional

_DATA_DIR_ENV = os.environ.get("FIT_DATA_DIR", "").strip()
APP_DIR = Path(_DATA_DIR_ENV).expanduser() if _DATA_DIR_ENV else Path.home() / ".garmin-cli"
DB_PATH = APP_DIR / "garmin.db"
FIT_DIR = APP_DIR / "fit"
CONFIG_PATH = APP_DIR / "config.json"

KEYRING_SERVICE = "garmin-cli"
KEYRING_API_KEY_ACCOUNT = "personal_api_key"
KEYRING_TOKEN_ACCOUNT = "personal_api_token"
ENV_API_KEY = "GARMIN_API_KEY"


def _ensure_app_dir():
    APP_DIR.mkdir(parents=True, exist_ok=True)


def load_config() -> dict:
    _ensure_app_dir()
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text())
        except Exception:
            return {}
    return {}


def save_config(cfg: dict):
    _ensure_app_dir()
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2) + "\n")


def get_api_key() -> Optional[str]:
    """Return Personal API key from GARMIN_API_KEY env var or system keyring."""
    env_key = os.environ.get(ENV_API_KEY, "").strip()
    if env_key:
        return env_key
    try:
        import keyring

        stored = keyring.get_password(KEYRING_SERVICE, KEYRING_API_KEY_ACCOUNT)
        return stored.strip() if stored else None
    except Exception:
        return None


def get_api_key_source() -> Optional[str]:
    """Return where the API key is loaded from ('env', 'keyring', or None)."""
    if os.environ.get(ENV_API_KEY, "").strip():
        return "env"
    try:
        import keyring

        if keyring.get_password(KEYRING_SERVICE, KEYRING_API_KEY_ACCOUNT):
            return "keyring"
    except Exception:
        pass
    return None


def set_api_key(api_key: str):
    """Store Personal API key in system keyring and clear any cached Bearer token."""
    import keyring

    keyring.set_password(KEYRING_SERVICE, KEYRING_API_KEY_ACCOUNT, api_key.strip())
    clear_cached_token()


def get_cached_token() -> Optional[str]:
    try:
        import keyring

        return keyring.get_password(KEYRING_SERVICE, KEYRING_TOKEN_ACCOUNT)
    except Exception:
        return None


def set_cached_token(token: str):
    try:
        import keyring

        keyring.set_password(KEYRING_SERVICE, KEYRING_TOKEN_ACCOUNT, token)
    except Exception:
        pass


def clear_cached_token():
    try:
        import keyring

        keyring.delete_password(KEYRING_SERVICE, KEYRING_TOKEN_ACCOUNT)
    except Exception:
        pass


def get_display_name() -> Optional[str]:
    return load_config().get("display_name")


def set_display_name(display_name: str):
    cfg = load_config()
    cfg["display_name"] = display_name
    save_config(cfg)


def get_units() -> str:
    return load_config().get("units", "metric")


def is_initialized() -> bool:
    return get_api_key() is not None
