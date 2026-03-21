import json
from pathlib import Path
from typing import Optional

APP_DIR = Path.home() / ".garmin-cli"
DB_PATH = APP_DIR / "garmin.db"
FIT_DIR = APP_DIR / "fit"
CONFIG_PATH = APP_DIR / "config.json"
KEYRING_SERVICE = "garmin-cli"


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


def get_email() -> Optional[str]:
    return load_config().get("email")


def set_email(email: str):
    cfg = load_config()
    cfg["email"] = email
    save_config(cfg)


def get_units() -> str:
    return load_config().get("units", "metric")


def is_initialized() -> bool:
    return CONFIG_PATH.exists() and get_email() is not None
