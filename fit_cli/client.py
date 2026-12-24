"""Garmin Connect Personal API client with keyring-backed key and token caching."""

import base64
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from typing import Any, Optional

from fit_cli.config import (
    clear_cached_token,
    get_api_key,
    get_cached_token,
    set_api_key,
    set_cached_token,
)

BASE_URL = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
TOKEN_EXPIRY_BUFFER_S = 300
DEFAULT_TIMEOUT_S = 30
MAX_RETRIES = 5


class GarminAuthError(Exception):
    """Raised when the Personal API key is missing, invalid, or expired."""


class GarminAPIError(Exception):
    """Raised on unexpected Garmin Personal API HTTP errors."""

    def __init__(self, status: int, path: str, message: str = ""):
        self.status = status
        self.path = path
        super().__init__(f"Garmin API HTTP {status} on {path}: {message}")


def _jwt_exp(token: str) -> Optional[float]:
    """Decode the `exp` claim from a JWT without verifying signature."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded))
        exp = payload.get("exp")
        return float(exp) if exp is not None else None
    except Exception:
        return None


def _is_token_valid(token: Optional[str]) -> bool:
    if not token:
        return False
    exp = _jwt_exp(token)
    if exp is None:
        return True
    return time.time() < (exp - TOKEN_EXPIRY_BUFFER_S)


class GarminPersonalClient:
    """Thin stdlib HTTP client for the Garmin Connect Personal API."""

    def __init__(self, api_key: str, *, persist_token: bool = True):
        self.api_key = api_key.strip()
        self.persist_token = persist_token
        self._token: Optional[str] = None
        self._token_lock = threading.Lock()
        if persist_token:
            cached = get_cached_token()
            if _is_token_valid(cached):
                self._token = cached

    def _exchange_token(self) -> str:
        """Exchange Personal API key for a temporary Bearer JWT."""
        url = f"{BASE_URL}{TOKEN_PATH}"
        req = urllib.request.Request(
            url,
            method="POST",
            headers={
                # Accept: */* is required — Garmin returns HTTP 406 for application/json
                "Authorization": f"ApiKey {self.api_key}",
                "Accept": "*/*",
            },
            data=b"",
        )
        try:
            with urllib.request.urlopen(req, timeout=DEFAULT_TIMEOUT_S) as resp:
                raw = resp.read().decode("utf-8").strip()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise GarminAuthError(
                    "Personal API key is invalid or expired. "
                    "Generate a new key in Garmin Connect and run `fit init`."
                ) from e
            body = e.read().decode("utf-8", errors="replace")[:200]
            raise GarminAPIError(e.code, TOKEN_PATH, body) from e
        except urllib.error.URLError as e:
            raise GarminAPIError(0, TOKEN_PATH, str(e.reason)) from e

        token = self._parse_token_response(raw)
        self._token = token
        if self.persist_token:
            set_cached_token(token)
        return token

    @staticmethod
    def _parse_token_response(raw: str) -> str:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                for key in ("access_token", "token", "jwt"):
                    if isinstance(parsed.get(key), str):
                        return parsed[key].strip()
            elif isinstance(parsed, str):
                return parsed.strip()
        except json.JSONDecodeError:
            pass
        return raw.strip().strip('"')

    def _get_token(self, *, force_refresh: bool = False) -> str:
        if not force_refresh and _is_token_valid(self._token):
            return self._token  # type: ignore[return-value]
        with self._token_lock:
            if not force_refresh and _is_token_valid(self._token):
                return self._token  # type: ignore[return-value]
            return self._exchange_token()

    def ensure_token(self) -> str:
        """Ensure a valid Bearer token is cached (call before spawning threads)."""
        return self._get_token()

    def _request(
        self,
        path: str,
        params: Optional[dict[str, Any]] = None,
        *,
        binary: bool = False,
        _retried_auth: bool = False,
    ) -> Any:
        url = f"{BASE_URL}{path}"
        if params:
            clean = {k: str(v) for k, v in params.items() if v is not None}
            if clean:
                url = f"{url}?{urllib.parse.urlencode(clean)}"

        last_err: Optional[Exception] = None
        for attempt in range(MAX_RETRIES):
            token = self._get_token()
            req = urllib.request.Request(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "*/*",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=DEFAULT_TIMEOUT_S) as resp:
                    if resp.status == 204:
                        return None
                    data = resp.read()
                    if not data:
                        return None
                    if binary:
                        return data
                    return json.loads(data.decode("utf-8"))
            except urllib.error.HTTPError as e:
                if e.code == 401 and not _retried_auth:
                    with self._token_lock:
                        if self._token == token:
                            self._token = None
                            if self.persist_token:
                                clear_cached_token()
                    self._get_token(force_refresh=True)
                    return self._request(
                        path,
                        params=params,
                        binary=binary,
                        _retried_auth=True,
                    )
                if e.code == 404:
                    return None
                if e.code in (429, 500, 502, 503, 504) and attempt < MAX_RETRIES - 1:
                    retry_after = e.headers.get("Retry-After") if e.headers else None
                    try:
                        delay = float(retry_after) if retry_after else (1.0 * (2**attempt))
                    except ValueError:
                        delay = 1.0 * (2**attempt)
                    time.sleep(min(delay, 10.0))
                    continue
                body = e.read().decode("utf-8", errors="replace")[:200]
                raise GarminAPIError(e.code, path, body) from e
            except urllib.error.URLError as e:
                last_err = e
                if attempt < MAX_RETRIES - 1:
                    time.sleep(1.0 * (2**attempt))
                    continue
                raise GarminAPIError(0, path, str(e.reason)) from e

        raise GarminAPIError(0, path, str(last_err or "request failed"))

    def get_json(self, path: str, params: Optional[dict[str, Any]] = None) -> Any:
        return self._request(path, params=params, binary=False)

    def get_bytes(self, path: str, params: Optional[dict[str, Any]] = None) -> Optional[bytes]:
        return self._request(path, params=params, binary=True)


def authenticate(api_key: str) -> tuple[GarminPersonalClient, dict]:
    """Validate a Personal API key, save it to keyring, and return (client, settings)."""
    api_key = api_key.strip()
    client = GarminPersonalClient(api_key, persist_token=False)
    token = client._exchange_token()
    settings = client.get_json("/userprofile-service/userprofile/settings") or {}
    set_api_key(api_key)
    set_cached_token(token)
    client.persist_token = True
    return client, settings


def get_client() -> Optional[GarminPersonalClient]:
    """Initialize Personal API client from GARMIN_API_KEY env var or keyring."""
    api_key = get_api_key()
    if not api_key:
        return None
    return GarminPersonalClient(api_key)


def require_client(json_mode: bool = False) -> GarminPersonalClient:
    """Get Garmin Personal API client or exit with error."""
    client = get_client()
    if not client:
        from fit_cli.output import print_error

        print_error(
            "No Garmin Personal API key configured. Run `fit init` or set GARMIN_API_KEY.",
            json_mode,
        )
    return client  # type: ignore[return-value]


def fetch_settings(client: GarminPersonalClient) -> Optional[dict]:
    """Fetch user profile settings (displayName, measurementSystem, timeZone)."""
    try:
        return client.get_json("/userprofile-service/userprofile/settings")
    except GarminAuthError:
        raise
    except Exception:
        return None


def fetch_activities(
    client: GarminPersonalClient,
    start: Optional[date] = None,
    end: Optional[date] = None,
    page_size: int = 100,
) -> list[dict]:
    """Fetch activities via paginated search. Omit start/end to fetch full history."""
    activities: list[dict] = []
    offset = 0
    base_params: dict[str, Any] = {"limit": page_size}
    if start is not None:
        base_params["startDate"] = start.strftime("%Y-%m-%d")
    if end is not None:
        base_params["endDate"] = end.strftime("%Y-%m-%d")

    while True:
        params = {**base_params, "start": offset}
        batch = client.get_json(
            "/activitylist-service/activities/search/activities",
            params=params,
        )
        if not batch or not isinstance(batch, list):
            break
        activities.extend(batch)
        if len(batch) < page_size:
            break
        offset += len(batch)

    return activities


def fetch_daily_summary(client: GarminPersonalClient, day: date) -> Optional[dict]:
    """Fetch daily summary (steps, calories, HR, stress, body battery) for a date."""
    try:
        return client.get_json(
            "/usersummary-service/usersummary/daily",
            params={"calendarDate": day.strftime("%Y-%m-%d")},
        )
    except GarminAuthError:
        raise
    except Exception:
        return None


def fetch_heart_rate(client: GarminPersonalClient, day: date) -> Optional[dict]:
    """Fetch heart rate data for a specific date."""
    try:
        return client.get_json(
            "/wellness-service/wellness/dailyHeartRate",
            params={"date": day.strftime("%Y-%m-%d")},
        )
    except GarminAuthError:
        raise
    except Exception:
        return None


def fetch_sleep(client: GarminPersonalClient, day: date) -> Optional[dict]:
    """Fetch sleep data for a specific date."""
    try:
        return client.get_json(
            "/wellness-service/wellness/dailySleep",
            params={"date": day.strftime("%Y-%m-%d")},
        )
    except GarminAuthError:
        raise
    except Exception:
        return None


def fetch_body_battery(
    client: GarminPersonalClient,
    start: date,
    end: Optional[date] = None,
) -> Optional[list]:
    """Fetch body battery reports for a date or date range."""
    try:
        end_date = end or start
        return client.get_json(
            "/wellness-service/wellness/bodyBattery/reports/daily",
            params={
                "startDate": start.strftime("%Y-%m-%d"),
                "endDate": end_date.strftime("%Y-%m-%d"),
            },
        )
    except GarminAuthError:
        raise
    except Exception:
        return None


def fetch_weight(
    client: GarminPersonalClient,
    start: date,
    end: date,
) -> Optional[dict]:
    """Fetch weight / body composition summaries for a date range."""
    try:
        start_s = start.strftime("%Y-%m-%d")
        end_s = end.strftime("%Y-%m-%d")
        return client.get_json(
            f"/weight-service/weight/range/{start_s}/{end_s}",
            params={"includeAll": "true"},
        )
    except GarminAuthError:
        raise
    except Exception:
        return None


def fetch_hrv(client: GarminPersonalClient, day: date) -> Optional[dict]:
    """Fetch HRV data for a specific date."""
    try:
        return client.get_json(f"/hrv-service/hrv/{day.strftime('%Y-%m-%d')}")
    except GarminAuthError:
        raise
    except Exception:
        return None


def fetch_vo2_max(
    client: GarminPersonalClient,
    start: date,
    end: date,
) -> Optional[list]:
    """Fetch VO2 max (maxmet) daily estimates for a date range (up to 366 days)."""
    try:
        start_s = start.strftime("%Y-%m-%d")
        end_s = end.strftime("%Y-%m-%d")
        return client.get_json(f"/metrics-service/metrics/maxmet/daily/{start_s}/{end_s}")
    except GarminAuthError:
        raise
    except Exception:
        return None


def download_fit(client: GarminPersonalClient, activity_id: int) -> Optional[bytes]:
    """Download original FIT file (zip) for an activity. Returns raw bytes."""
    try:
        return client.get_bytes(f"/download-service/files/activity/{activity_id}")
    except GarminAuthError:
        raise
    except Exception:
        return None
