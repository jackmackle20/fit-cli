"""Provider-agnostic Streamable HTTP & stdio MCP server for fit-cli."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import date, timedelta
import io
import json
import logging
from pathlib import Path
import sqlite3
import threading
from typing import Any, Optional
from urllib.parse import urlparse
import zipfile

from mcp.server import MCPServer
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from starlette.requests import Request
from starlette.responses import JSONResponse

from fit_cli.config import APP_DIR, DB_PATH, FIT_DIR
from fit_cli.db import (
    aggregate_activities,
    create_schema,
    get_activity,
    get_connection,
    get_sync_state,
    list_activities,
    list_daily_summaries,
    list_sleep,
    list_weight,
    set_sync_state,
)
from fit_cli.mcp_auth import SCOPES, SingleUserOAuthProvider, StaticTokenVerifier

logger = logging.getLogger("fit_cli.mcp")

SERVER_INSTRUCTIONS = """
Personal Garmin Connect fitness & health database (local SQLite + binary .FIT files).

Tables in garmin.db:
- activities: garmin_id, activity_type (running, cycling, resort_skiing, hiking, strength_training, etc.),
  name, start_time, date, duration_s, elapsed_duration_s, moving_duration_s, distance_m, avg_speed (m/s),
  max_speed (m/s), elevation_gain (m), elevation_loss (m), min_elevation, max_elevation, avg_elevation,
  max_vertical_speed, avg_hr, max_hr, calories, bmr_calories, zone1_s..zone5_s (seconds in HR zones),
  min_temperature (°C), max_temperature (°C), start_latitude, start_longitude, location_name, lap_count, raw_json.
- daily_summary: date, steps, distance_m, calories_total, calories_active, floors_climbed,
  intensity_minutes, resting_hr, avg_hr, max_hr, avg_stress, max_stress, body_battery_high,
  body_battery_low, sleep_score, sleep_duration_s, hrv_value, vo2_max, raw_json.
- sleep: date, sleep_start, sleep_end, duration_s, deep_s, light_s, rem_s, awake_s, score.
- weight: date, weight_kg, bmi, body_fat_pct, muscle_mass_kg.

Tips:
- Start with `get_overview` for quick recent check-ins.
- Use `list_activities` (with optional `group_by`) for activity summaries and totals.
- Use `query_sql` for multi-season comparisons, custom aggregations, or `json_extract(raw_json, ...)`.
- Use `get_activity_detail` for full stats plus downsampled laps and HR/elevation/speed profile from the FIT file.
- Use `sync_now` if the user just finished an activity and wants fresh data from Garmin Connect.
""".strip()


class _NullProgress:
    """No-op progress sink for reusing sync.py helpers headless."""

    def update(self, *args, **kwargs):
        pass


class _SyncManager:
    """Thread-safe coordinator for background and on-demand Garmin syncs."""

    def __init__(
        self,
        *,
        db_path: Optional[str],
        interval_minutes: int,
        download_fits: bool = True,
        workers: int = 4,
    ):
        self.db_path = db_path
        self.interval_minutes = interval_minutes
        self.download_fits = download_fits
        self.workers = workers
        self._lock = threading.Lock()
        self.is_syncing = False
        self.last_error: Optional[str] = None
        self.last_result: Optional[dict[str, Any]] = None

    def run_sync(
        self,
        *,
        days: int = 3,
        full: bool = False,
        download_fits: Optional[bool] = None,
    ) -> dict[str, Any]:
        from fit_cli.client import GarminAPIError, GarminAuthError, get_client
        from fit_cli.commands.sync import _sync_activities, _sync_daily, _sync_weight

        if not self._lock.acquire(blocking=False):
            return {"status": "already_syncing"}

        self.is_syncing = True
        try:
            client = get_client()
            if not client:
                self.last_error = "No Garmin Personal API key configured (set GARMIN_API_KEY)."
                return {"status": "error", "error": self.last_error}

            conn = get_connection(self.db_path)
            create_schema(conn)
            try:
                client.ensure_token()
                end = date.today()
                start = end - timedelta(days=365 if full else days)
                act_start = None if full else start
                act_end = None if full else end
                dl_fits = self.download_fits if download_fits is None else download_fits
                prog = _NullProgress()

                acts, fits = _sync_activities(
                    client,
                    conn,
                    act_start,
                    act_end,
                    prog,
                    None,
                    download_fits=dl_fits,
                    workers=self.workers,
                )
                synced_days = _sync_daily(
                    client,
                    conn,
                    start,
                    end,
                    prog,
                    None,
                    workers=self.workers,
                )
                weight_start = end - timedelta(days=365 * 5) if full else start
                weights = _sync_weight(client, conn, weight_start, end, prog, None)
                set_sync_state(conn, "last_sync", end.strftime("%Y-%m-%d"))
                conn.commit()
            finally:
                conn.close()

            self.last_error = None
            result = {
                "status": "ok",
                "full": full,
                "start": start.strftime("%Y-%m-%d"),
                "end": end.strftime("%Y-%m-%d"),
                "activities_synced": acts,
                "fits_downloaded": fits,
                "days_synced": synced_days,
                "weight_entries": weights,
            }
            self.last_result = result
            logger.info("Garmin sync finished: %s", result)
            return result
        except (GarminAuthError, GarminAPIError) as e:
            self.last_error = str(e)
            logger.warning("Garmin sync failed: %s", e)
            return {"status": "error", "error": str(e)}
        except Exception as e:
            self.last_error = str(e)
            logger.exception("Unexpected Garmin sync error")
            return {"status": "error", "error": str(e)}
        finally:
            self.is_syncing = False
            self._lock.release()


def _open_readonly_conn(db_path: Optional[str]) -> sqlite3.Connection:
    path = Path(db_path) if db_path else DB_PATH
    # Ensure DB exists before opening read-only
    if not path.exists():
        wconn = get_connection(str(path))
        create_schema(wconn)
        wconn.close()
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _summarize_fit_file(garmin_id: int, max_points: int = 40) -> Optional[dict[str, Any]]:
    """Parse a FIT zip into compact laps + downsampled time-series profile."""
    fit_path = FIT_DIR / f"{garmin_id}.zip"
    if not fit_path.exists():
        from fit_cli.client import download_fit, get_client

        client = get_client()
        if client:
            data = download_fit(client, garmin_id)
            if data:
                FIT_DIR.mkdir(parents=True, exist_ok=True)
                fit_path.write_bytes(data)

    if not fit_path.exists():
        return None

    from fitparse import FitFile

    with zipfile.ZipFile(fit_path) as zf:
        fit_names = [n for n in zf.namelist() if n.endswith(".fit")]
        if not fit_names:
            return None
        fit_bytes = zf.read(fit_names[0])

    fitfile = FitFile(io.BytesIO(fit_bytes))

    laps: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []

    for msg in fitfile.get_messages(["lap", "record"]):
        vals = {f.name: f.value for f in msg.fields if f.value is not None}
        if msg.name == "lap":
            laps.append(
                {
                    "lap": len(laps) + 1,
                    "duration_s": vals.get("total_timer_time") or vals.get("total_elapsed_time"),
                    "distance_m": vals.get("total_distance"),
                    "avg_hr": vals.get("avg_heart_rate"),
                    "max_hr": vals.get("max_heart_rate"),
                    "avg_speed_mps": vals.get("enhanced_avg_speed") or vals.get("avg_speed"),
                    "ascent_m": vals.get("total_ascent"),
                    "descent_m": vals.get("total_descent"),
                    "avg_power_w": vals.get("avg_power"),
                    "avg_cadence": vals.get("avg_cadence"),
                }
            )
        elif msg.name == "record":
            ts = vals.get("timestamp")
            records.append(
                {
                    "t": ts.isoformat() if hasattr(ts, "isoformat") else None,
                    "dist_m": round(vals["distance"], 1) if isinstance(vals.get("distance"), (int, float)) else None,
                    "alt_m": round(
                        vals.get("enhanced_altitude", vals.get("altitude")), 1
                    )
                    if isinstance(vals.get("enhanced_altitude", vals.get("altitude")), (int, float))
                    else None,
                    "hr": vals.get("heart_rate"),
                    "spd_mps": round(
                        vals.get("enhanced_speed", vals.get("speed")), 2
                    )
                    if isinstance(vals.get("enhanced_speed", vals.get("speed")), (int, float))
                    else None,
                    "pwr_w": vals.get("power"),
                    "cad": vals.get("cadence"),
                    "temp_c": vals.get("temperature"),
                }
            )

    total_records = len(records)
    if total_records > max_points:
        step = total_records / max_points
        sampled = [records[int(i * step)] for i in range(max_points - 1)] + [records[-1]]
    else:
        sampled = records

    return {
        "total_records": total_records,
        "lap_count": len(laps),
        "laps": laps[:50],
        "profile_samples": sampled,
    }


def create_mcp_server(
    *,
    db_path: Optional[str] = None,
    public_url: Optional[str] = None,
    password: Optional[str] = None,
    static_token: Optional[str] = None,
    sync_interval_minutes: int = 60,
    download_fits: bool = True,
    workers: int = 4,
) -> tuple[MCPServer, Optional[SingleUserOAuthProvider], _SyncManager]:
    """Create and configure the fit-cli MCPServer instance."""
    # Ensure DB & schema exist upfront
    init_conn = get_connection(db_path)
    create_schema(init_conn)
    init_conn.close()

    sync_mgr = _SyncManager(
        db_path=db_path,
        interval_minutes=sync_interval_minutes,
        download_fits=download_fits,
        workers=workers,
    )

    oauth_provider: Optional[SingleUserOAuthProvider] = None
    token_verifier: Optional[StaticTokenVerifier] = None
    auth_settings: Optional[AuthSettings] = None

    base_url = (public_url or "http://127.0.0.1:8788").rstrip("/")
    resource_url = f"{base_url}/mcp"

    if password:
        oauth_provider = SingleUserOAuthProvider(
            password=password,
            state_path=APP_DIR / ".mcp_auth.json",
            issuer_url=base_url,
            resource_url=resource_url,
            static_token=static_token,
        )
        auth_settings = AuthSettings(
            issuer_url=AnyHttpUrl(base_url),
            resource_server_url=AnyHttpUrl(resource_url),
            client_registration_options=ClientRegistrationOptions(
                enabled=True,
                valid_scopes=list(SCOPES),
                default_scopes=list(SCOPES),
            ),
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=[],
            scopes_supported=list(SCOPES),
            validate_token_resource=False,
        )
    elif static_token:
        token_verifier = StaticTokenVerifier(static_token=static_token, resource_url=resource_url)
        auth_settings = AuthSettings(
            issuer_url=AnyHttpUrl(base_url),
            resource_server_url=AnyHttpUrl(resource_url),
            required_scopes=[],
            validate_token_resource=False,
        )

    @asynccontextmanager
    async def lifespan(_server: MCPServer):
        stop_event = asyncio.Event()
        bg_task: Optional[asyncio.Task] = None

        async def _sync_loop():
            # Initial check: if DB has zero activities and a key exists, kick off a full sync
            from fit_cli.config import get_api_key

            if not get_api_key():
                logger.info("No GARMIN_API_KEY configured; background sync disabled.")
                return

            conn = _open_readonly_conn(db_path)
            try:
                act_count = conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0]
            finally:
                conn.close()

            if act_count == 0:
                logger.info("Empty DB detected on startup; running initial full Garmin sync...")
                await asyncio.to_thread(sync_mgr.run_sync, full=True)
            else:
                logger.info("Running startup incremental Garmin sync...")
                await asyncio.to_thread(sync_mgr.run_sync, days=3, full=False)

            while not stop_event.is_set():
                try:
                    await asyncio.wait_for(
                        stop_event.wait(),
                        timeout=max(sync_interval_minutes, 1) * 60,
                    )
                    break
                except asyncio.TimeoutError:
                    await asyncio.to_thread(sync_mgr.run_sync, days=3, full=False)

        if sync_interval_minutes > 0:
            bg_task = asyncio.create_task(_sync_loop())

        try:
            yield {}
        finally:
            stop_event.set()
            if bg_task:
                bg_task.cancel()
                try:
                    await bg_task
                except asyncio.CancelledError:
                    pass

    server = MCPServer(
        name="fit-cli",
        title="fit-cli Personal Garmin Connect",
        instructions=SERVER_INSTRUCTIONS,
        auth_server_provider=oauth_provider,
        token_verifier=token_verifier,
        auth=auth_settings,
        lifespan=lifespan,
    )

    # --- Custom HTTP routes ---

    @server.custom_route("/healthz", methods=["GET"])
    async def healthz(_request: Request):
        conn = _open_readonly_conn(db_path)
        try:
            acts = conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0]
            days_cnt = conn.execute("SELECT COUNT(*) FROM daily_summary").fetchone()[0]
            last_sync = get_sync_state(conn, "last_sync")
        finally:
            conn.close()
        return JSONResponse(
            {
                "status": "ok",
                "activities": acts,
                "daily_summaries": days_cnt,
                "last_sync": last_sync,
                "syncing": sync_mgr.is_syncing,
                "last_sync_error": sync_mgr.last_error,
            }
        )

    if oauth_provider:

        @server.custom_route("/login", methods=["GET"])
        async def login_get(request: Request):
            return await oauth_provider.handle_login_get(request)

        @server.custom_route("/login", methods=["POST"])
        async def login_post(request: Request):
            return await oauth_provider.handle_login_post(request)

    # --- MCP Tools ---

    @server.tool()
    def get_overview(days: int = 7) -> dict[str, Any]:
        """Get a compact snapshot of the last N days: daily health, sleep, recent activities, and DB stats."""
        days = max(1, min(days, 90))
        since = (date.today() - timedelta(days=days)).strftime("%Y-%m-%d")
        conn = _open_readonly_conn(db_path)
        try:
            daily = list_daily_summaries(conn, from_date=since, limit=days + 1)
            sleeps = list_sleep(conn, from_date=since, limit=days + 1)
            activities = list_activities(conn, from_date=since, limit=25)
            weights = list_weight(conn, limit=5)
            totals = {
                "activities_total": conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0],
                "daily_total": conn.execute("SELECT COUNT(*) FROM daily_summary").fetchone()[0],
                "last_sync": get_sync_state(conn, "last_sync"),
                "syncing": sync_mgr.is_syncing,
            }
        finally:
            conn.close()
        return {
            "window_days": days,
            "since": since,
            "db": totals,
            "daily_summaries": daily,
            "sleep": sleeps,
            "recent_activities": activities,
            "latest_weights": weights,
        }

    @server.tool(name="list_activities")
    def list_activities_tool(
        activity_type: Optional[str] = None,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        group_by: Optional[str] = None,
        limit: int = 25,
    ) -> dict[str, Any]:
        """List Garmin activities or aggregate them by period ('week', 'month', or 'year').

        activity_type examples: 'cycling', 'running', 'resort_skiing', 'hiking', 'strength_training'.
        Dates use YYYY-MM-DD format.
        """
        limit = max(1, min(limit, 200))
        conn = _open_readonly_conn(db_path)
        try:
            if group_by in ("week", "month", "year"):
                rows = aggregate_activities(
                    conn,
                    group_by=group_by,
                    from_date=from_date,
                    to_date=to_date,
                    activity_type=activity_type,
                )
                return {"grouped_by": group_by, "count": len(rows), "periods": rows[:limit]}
            rows = list_activities(
                conn,
                from_date=from_date,
                to_date=to_date,
                activity_type=activity_type,
                limit=limit,
            )
            return {"count": len(rows), "activities": rows}
        finally:
            conn.close()

    @server.tool()
    def get_activity_detail(
        garmin_id: int,
        include_fit_summary: bool = True,
    ) -> dict[str, Any]:
        """Get full summary metrics for one activity, plus optional downsampled FIT laps and HR/elevation/speed profile."""
        conn = _open_readonly_conn(db_path)
        try:
            act = get_activity(conn, garmin_id)
        finally:
            conn.close()
        if not act:
            return {"error": f"Activity {garmin_id} not found"}
        result: dict[str, Any] = {"activity": act}
        if include_fit_summary:
            try:
                result["fit_summary"] = _summarize_fit_file(garmin_id)
            except Exception as e:
                result["fit_error"] = str(e)
        return result

    @server.tool()
    def get_daily_health(
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        limit: int = 30,
    ) -> dict[str, Any]:
        """Get daily health summaries (steps, RHR, avg HR, stress, Body Battery, HRV, VO2 max), sleep stages, and weight."""
        limit = max(1, min(limit, 366))
        conn = _open_readonly_conn(db_path)
        try:
            daily = list_daily_summaries(conn, from_date=from_date, to_date=to_date, limit=limit)
            sleeps = list_sleep(conn, from_date=from_date, to_date=to_date, limit=limit)
            weights = list_weight(conn, from_date=from_date, to_date=to_date, limit=limit)
        finally:
            conn.close()
        return {"daily_summary": daily, "sleep": sleeps, "weight": weights}

    @server.tool()
    def query_sql(sql: str, limit: int = 200) -> dict[str, Any]:
        """Run a read-only SQL SELECT query against garmin.db.

        Tables: activities, daily_summary, sleep, weight, sync_state.
        Tip: avoid selecting `raw_json` unless needed (use `json_extract(raw_json, '$.field')` instead).
        """
        stripped = sql.strip()
        upper = stripped.upper()
        if not (upper.startswith("SELECT") or upper.startswith("WITH")):
            return {"error": "Only read-only SELECT / WITH queries are allowed."}
        limit = max(1, min(limit, 500))
        conn = _open_readonly_conn(db_path)
        try:
            cur = conn.execute(stripped)
            rows = [dict(r) for r in cur.fetchmany(limit + 1)]
            truncated = len(rows) > limit
            if truncated:
                rows = rows[:limit]
            return {"row_count": len(rows), "truncated": truncated, "rows": rows}
        except Exception as e:
            return {"error": f"SQL error: {e}"}
        finally:
            conn.close()

    @server.tool()
    async def sync_now(days: int = 3, no_fit: bool = False) -> dict[str, Any]:
        """Trigger an immediate incremental sync from Garmin Connect Personal API."""
        days = max(1, min(days, 30))
        return await asyncio.to_thread(
            sync_mgr.run_sync,
            days=days,
            full=False,
            download_fits=not no_fit,
        )

    return server, oauth_provider, sync_mgr


def build_http_app(
    *,
    host: str,
    db_path: Optional[str] = None,
    public_url: Optional[str] = None,
    password: Optional[str] = None,
    static_token: Optional[str] = None,
    sync_interval_minutes: int = 60,
    download_fits: bool = True,
    workers: int = 4,
):
    """Build the Starlette ASGI app for Streamable HTTP MCP hosting."""
    server, _, _ = create_mcp_server(
        db_path=db_path,
        public_url=public_url,
        password=password,
        static_token=static_token,
        sync_interval_minutes=sync_interval_minutes,
        download_fits=download_fits,
        workers=workers,
    )

    allowed_hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    if public_url:
        parsed = urlparse(public_url)
        if parsed.netloc:
            allowed_hosts.append(parsed.netloc)
        if parsed.hostname and parsed.hostname not in allowed_hosts:
            allowed_hosts.append(parsed.hostname)
            allowed_hosts.append(f"{parsed.hostname}:*")

    transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=bool(public_url or host in ("127.0.0.1", "localhost")),
        allowed_hosts=allowed_hosts,
        validate_host=True,
        validate_origin=False,
    )

    return server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        transport_security=transport_security,
        host=host,
    )
