"""Garmin Connect API wrapper with keyring-based credential storage."""

from datetime import date
from typing import Optional

import keyring
from garminconnect import Garmin

from fit_cli.config import KEYRING_SERVICE, get_email


def login(email: str, password: str) -> Garmin:
    """Login to Garmin Connect and store OAuth tokens in keyring."""
    garmin = Garmin(email, password)
    garmin.login()

    # Store OAuth tokens
    tokens = garmin.garth.dumps()
    keyring.set_password(KEYRING_SERVICE, email, tokens)

    return garmin


def get_client() -> Optional[Garmin]:
    """Initialize Garmin client from stored credentials."""
    email = get_email()
    if not email:
        return None

    tokens = keyring.get_password(KEYRING_SERVICE, email)
    if not tokens:
        return None

    try:
        garmin = Garmin()
        garmin.garth.loads(tokens)

        # garth.loads() restores the session but doesn't populate
        # display_name, which many API endpoints embed in URLs.
        # Fetch the profile manually (same as Garmin.login() does).
        profile = garmin.garth.profile or garmin.garth.connectapi(
            "/userprofile-service/userprofile/profile"
        )
        if isinstance(profile, dict):
            garmin.display_name = profile.get("displayName")

        if not garmin.display_name:
            return None

        # Refresh tokens in keyring in case garth renewed them
        keyring.set_password(KEYRING_SERVICE, email, garmin.garth.dumps())

        return garmin
    except Exception:
        return None


def require_client(json_mode: bool = False) -> Garmin:
    """Get Garmin client or exit with error."""
    client = get_client()
    if not client:
        from fit_cli.output import print_error
        print_error("Not logged in. Run `fit init` first.", json_mode)
    return client


def fetch_activities(garmin: Garmin, start: date, end: date) -> list[dict]:
    """Fetch activity list for a date range."""
    return garmin.get_activities_by_date(
        start.strftime("%Y-%m-%d"),
        end.strftime("%Y-%m-%d"),
    )



def fetch_daily_summary(garmin: Garmin, day: date) -> Optional[dict]:
    """Fetch daily summary for a specific date."""
    try:
        return garmin.get_stats(day.strftime("%Y-%m-%d"))
    except Exception:
        return None


def fetch_heart_rate(garmin: Garmin, day: date) -> Optional[dict]:
    """Fetch heart rate data for a specific date."""
    try:
        return garmin.get_heart_rates(day.strftime("%Y-%m-%d"))
    except Exception:
        return None


def fetch_sleep(garmin: Garmin, day: date) -> Optional[dict]:
    """Fetch sleep data for a specific date."""
    try:
        return garmin.get_sleep_data(day.strftime("%Y-%m-%d"))
    except Exception:
        return None


def fetch_stress(garmin: Garmin, day: date) -> Optional[dict]:
    """Fetch stress data for a specific date."""
    try:
        return garmin.get_stress_data(day.strftime("%Y-%m-%d"))
    except Exception:
        return None


def fetch_body_battery(garmin: Garmin, day: date) -> Optional[list]:
    """Fetch body battery data for a specific date."""
    try:
        return garmin.get_body_battery(day.strftime("%Y-%m-%d"))
    except Exception:
        return None


def fetch_weight(garmin: Garmin, start: date, end: date) -> Optional[dict]:
    """Fetch weight data for a date range."""
    try:
        return garmin.get_body_composition(
            start.strftime("%Y-%m-%d"),
            end.strftime("%Y-%m-%d"),
        )
    except Exception:
        return None


def fetch_hrv(garmin: Garmin, day: date) -> Optional[dict]:
    """Fetch HRV data for a specific date."""
    try:
        return garmin.get_hrv_data(day.strftime("%Y-%m-%d"))
    except Exception:
        return None


def download_fit(garmin: Garmin, activity_id: int) -> Optional[bytes]:
    """Download FIT file (zip) for an activity. Returns raw bytes."""
    try:
        return garmin.download_activity(
            activity_id,
            dl_fmt=Garmin.ActivityDownloadFormat.ORIGINAL,
        )
    except Exception:
        return None


def fetch_user_settings(garmin: Garmin) -> Optional[dict]:
    """Fetch user settings including HR zones."""
    try:
        return garmin.get_user_settings()
    except Exception:
        return None
