from datetime import date, timedelta
from typing import Optional

import typer
from rich.progress import Progress, SpinnerColumn, TextColumn

import json

from fit_cli.client import (
    require_client, fetch_activities, fetch_daily_summary,
    fetch_heart_rate, fetch_sleep, fetch_stress,
    fetch_body_battery, fetch_weight, fetch_hrv, fetch_user_settings,
    download_fit,
)
from fit_cli.config import FIT_DIR
from fit_cli.db import (
    get_connection, create_schema, upsert_activity, upsert_daily_summary,
    upsert_sleep, upsert_weight, set_sync_state, upsert_user_profile,
)
from fit_cli.output import print_output, err_console

app = typer.Typer(help="Sync data from Garmin Connect")


def _get_existing_activity_ids(conn) -> set:
    """Get set of garmin_ids already in the database."""
    rows = conn.execute("SELECT garmin_id FROM activities").fetchall()
    return {r["garmin_id"] for r in rows}


def _get_existing_daily_dates(conn) -> set:
    """Get set of dates already in daily_summary."""
    rows = conn.execute("SELECT date FROM daily_summary").fetchall()
    return {r["date"] for r in rows}


def _sync_activities(garmin, conn, start: date, end: date, progress, task) -> int:
    """Sync activities from Garmin Connect."""
    progress.update(task, description="[cyan]Syncing activities...")
    existing_ids = _get_existing_activity_ids(conn)
    activities = fetch_activities(garmin, start, end)
    count = 0
    skipped = 0
    for act in activities:
        garmin_id = act.get("activityId")
        if not garmin_id:
            continue

        if garmin_id in existing_ids:
            skipped += 1
            continue

        start_time = act.get("startTimeLocal", "")
        act_date = start_time[:10] if start_time else None

        row = {
            "garmin_id": garmin_id,
            "activity_type": act.get("activityType", {}).get("typeKey"),
            "name": act.get("activityName"),
            "start_time": start_time,
            "date": act_date,
            # durations
            "duration_s": act.get("duration"),
            "elapsed_duration_s": act.get("elapsedDuration"),
            "moving_duration_s": act.get("movingDuration"),
            # distance & speed
            "distance_m": act.get("distance"),
            "avg_speed": act.get("averageSpeed"),
            "max_speed": act.get("maxSpeed"),
            # elevation
            "elevation_gain": act.get("elevationGain"),
            "elevation_loss": act.get("elevationLoss"),
            "min_elevation": act.get("minElevation"),
            "max_elevation": act.get("maxElevation"),
            "avg_elevation": act.get("avgElevation"),
            "max_vertical_speed": act.get("maxVerticalSpeed"),
            # heart rate
            "avg_hr": act.get("averageHR"),
            "max_hr": act.get("maxHR"),
            # calories
            "calories": act.get("calories"),
            "bmr_calories": act.get("bmrCalories"),
            # HR zones — inline in the activity JSON
            "zone1_s": act.get("hrTimeInZone_1"),
            "zone2_s": act.get("hrTimeInZone_2"),
            "zone3_s": act.get("hrTimeInZone_3"),
            "zone4_s": act.get("hrTimeInZone_4"),
            "zone5_s": act.get("hrTimeInZone_5"),
            # environment
            "min_temperature": act.get("minTemperature"),
            "max_temperature": act.get("maxTemperature"),
            # location
            "start_latitude": act.get("startLatitude"),
            "start_longitude": act.get("startLongitude"),
            "end_latitude": act.get("endLatitude"),
            "end_longitude": act.get("endLongitude"),
            "location_name": act.get("locationName"),
            # misc
            "lap_count": act.get("lapCount"),
            "sport_type_id": act.get("sportTypeId"),
            "device_id": act.get("deviceId"),
            "raw_json": json.dumps(act),
        }
        upsert_activity(conn, row)

        # Download FIT file if we don't have it yet
        fit_path = FIT_DIR / f"{garmin_id}.zip"
        if not fit_path.exists():
            FIT_DIR.mkdir(parents=True, exist_ok=True)
            fit_data = download_fit(garmin, garmin_id)
            if fit_data:
                fit_path.write_bytes(fit_data)

        count += 1
    conn.commit()
    return count


def _sync_daily(garmin, conn, start: date, end: date, progress, task) -> int:
    """Sync daily summaries, sleep, stress, body battery, HRV."""
    existing_dates = _get_existing_daily_dates(conn)
    count = 0
    current = start
    while current <= end:
        day_str = current.strftime("%Y-%m-%d")

        if day_str in existing_dates:
            current += timedelta(days=1)
            continue

        progress.update(task, description=f"[cyan]Syncing daily data: {day_str}...")

        # Daily stats
        stats = fetch_daily_summary(garmin, current)
        hr = fetch_heart_rate(garmin, current)
        stress = fetch_stress(garmin, current)
        bb = fetch_body_battery(garmin, current)
        hrv = fetch_hrv(garmin, current)

        row = {"date": day_str}
        if stats:
            row["steps"] = stats.get("totalSteps")
            row["distance_m"] = stats.get("totalDistanceMeters")
            row["calories_total"] = stats.get("totalKilocalories")
            row["calories_active"] = stats.get("activeKilocalories")
            row["floors_climbed"] = stats.get("floorsAscended")
            row["intensity_minutes"] = (
                (stats.get("moderateIntensityMinutes") or 0) +
                (stats.get("vigorousIntensityMinutes") or 0)
            )

        if hr:
            row["resting_hr"] = hr.get("restingHeartRate")
            row["avg_hr"] = hr.get("averageHeartRate") if isinstance(hr.get("averageHeartRate"), int) else None
            row["max_hr"] = hr.get("maxHeartRate")

        if stress:
            row["avg_stress"] = stress.get("averageStressLevel")
            row["max_stress"] = stress.get("maxStressLevel")

        if bb and isinstance(bb, list) and len(bb) > 0:
            values = [b.get("bodyBatteryLevel", 0) for b in bb if isinstance(b, dict) and b.get("bodyBatteryLevel")]
            if values:
                row["body_battery_high"] = max(values)
                row["body_battery_low"] = min(values)

        if hrv:
            summary = hrv.get("hrvSummary", {}) if isinstance(hrv, dict) else {}
            if summary:
                row["hrv_value"] = summary.get("lastNightAvg") or summary.get("weeklyAvg")

        # Sleep
        sleep_data = fetch_sleep(garmin, current)
        if sleep_data:
            daily_sleep = sleep_data.get("dailySleepDTO", {}) if isinstance(sleep_data, dict) else {}
            if daily_sleep:
                row["sleep_score"] = daily_sleep.get("sleepScores", {}).get("overall", {}).get("value") if isinstance(daily_sleep.get("sleepScores"), dict) else None
                dur = daily_sleep.get("sleepTimeInSeconds")
                row["sleep_duration_s"] = dur

                sleep_row = {
                    "date": day_str,
                    "sleep_start": daily_sleep.get("sleepStartTimestampLocal"),
                    "sleep_end": daily_sleep.get("sleepEndTimestampLocal"),
                    "duration_s": dur,
                    "deep_s": daily_sleep.get("deepSleepSeconds"),
                    "light_s": daily_sleep.get("lightSleepSeconds"),
                    "rem_s": daily_sleep.get("remSleepSeconds"),
                    "awake_s": daily_sleep.get("awakeSleepSeconds"),
                    "score": row.get("sleep_score"),
                }
                upsert_sleep(conn, sleep_row)

        # Store all raw API responses for this day
        raw = {}
        if stats:
            raw["stats"] = stats
        if hr:
            raw["heart_rate"] = hr
        if stress:
            raw["stress"] = stress
        if bb:
            raw["body_battery"] = bb
        if hrv:
            raw["hrv"] = hrv
        if sleep_data:
            raw["sleep"] = sleep_data
        row["raw_json"] = json.dumps(raw)

        upsert_daily_summary(conn, row)
        count += 1
        current += timedelta(days=1)

    conn.commit()
    return count


def _sync_weight(garmin, conn, start: date, end: date, progress, task) -> int:
    """Sync weight data."""
    progress.update(task, description="[cyan]Syncing weight data...")
    data = fetch_weight(garmin, start, end)
    if not data:
        return 0

    entries = data.get("dateWeightList", []) if isinstance(data, dict) else []
    count = 0
    for entry in entries:
        day_ts = entry.get("calendarDate")
        if not day_ts:
            continue
        row = {
            "date": day_ts,
            "weight_kg": round(entry.get("weight", 0) / 1000, 2) if entry.get("weight") else None,
            "bmi": entry.get("bmi"),
            "body_fat_pct": entry.get("bodyFat"),
            "muscle_mass_kg": round(entry.get("muscleMass", 0) / 1000, 2) if entry.get("muscleMass") else None,
        }
        upsert_weight(conn, row)
        count += 1
    conn.commit()
    return count


def _sync_profile(garmin, conn, progress, task):
    """Sync user profile and HR zones."""
    progress.update(task, description="[cyan]Syncing profile...")
    settings = fetch_user_settings(garmin)
    if not settings:
        return

    hr_zones = settings.get("userData", {}).get("heartRateZones") if isinstance(settings, dict) else None
    if not hr_zones:
        return

    max_hr = settings.get("userData", {}).get("maxHeartRate")
    profile = {"max_hr": max_hr}

    if isinstance(hr_zones, list):
        for zone in hr_zones:
            zn = zone.get("zoneNumber")
            ceiling = zone.get("zoneCeiling")
            if zn and ceiling and 1 <= zn <= 4:
                profile[f"zone{zn}_ceiling"] = ceiling

    upsert_user_profile(conn, profile)
    conn.commit()


@app.callback(invoke_without_command=True)
def sync(
    days: int = typer.Option(7, "--days", help="Number of days to sync (default: 7)"),
    full: bool = typer.Option(False, "--full", help="Full sync (all history, skips existing data)"),
    since: Optional[str] = typer.Option(None, "--since", help="Sync from this date (YYYY-MM-DD)"),
    json_: bool = typer.Option(False, "--json", help="Output as JSON"),
    db: Optional[str] = typer.Option(None, "--db", help="Path to SQLite DB"),
):
    garmin = require_client(json_)
    conn = get_connection(db)
    create_schema(conn)

    end = date.today()

    if since:
        start = date.fromisoformat(since)
    elif full:
        # Go back ~5 years — Garmin accounts rarely have more than that
        start = end - timedelta(days=365 * 5)
    else:
        start = end - timedelta(days=days)

    results = {}

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=err_console,
        disable=json_,
    ) as progress:
        task = progress.add_task("[cyan]Starting sync...", total=None)

        _sync_profile(garmin, conn, progress, task)
        results["activities"] = _sync_activities(garmin, conn, start, end, progress, task)
        results["daily"] = _sync_daily(garmin, conn, start, end, progress, task)
        results["weight"] = _sync_weight(garmin, conn, start, end, progress, task)

        set_sync_state(conn, "last_sync", end.strftime("%Y-%m-%d"))
        conn.commit()

    total_days = (end - start).days
    data = {
        "start": start.strftime("%Y-%m-%d"),
        "end": end.strftime("%Y-%m-%d"),
        "total_days": total_days,
        "activities_synced": results["activities"],
        "days_synced": results["daily"],
        "weight_entries": results["weight"],
    }

    def rich_fn(d, c):
        c.print(f"\n[green]✓[/green] Sync complete ({d['start']} to {d['end']})")
        c.print(f"  Activities : [bold]{d['activities_synced']}[/bold] new")
        c.print(f"  Days       : [bold]{d['days_synced']}[/bold] new (of {d['total_days']} in range)")
        c.print(f"  Weight     : [bold]{d['weight_entries']}[/bold] entries")

    print_output(data, json_mode=json_, rich_fn=rich_fn)
