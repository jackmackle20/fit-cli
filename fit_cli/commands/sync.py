from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
import json
from typing import Any, Optional

import typer

from fit_cli.config import FIT_DIR
from fit_cli.db import (
    create_schema,
    get_connection,
    set_sync_state,
    upsert_activity,
    upsert_daily_summary,
    upsert_sleep,
    upsert_weight,
)
from fit_cli.output import err_console, print_error, print_output

app = typer.Typer(help="Sync data from Garmin Connect")

VALID_SECTIONS = {"activities", "daily", "weight"}
COMMIT_BATCH_SIZE = 10


def _get_existing_activity_ids(conn) -> set:
    """Get set of garmin_ids already in the database."""
    rows = conn.execute("SELECT garmin_id FROM activities").fetchall()
    return {r["garmin_id"] for r in rows}


def _get_existing_daily_dates(conn) -> set:
    """Get set of dates already in daily_summary."""
    rows = conn.execute("SELECT date FROM daily_summary").fetchall()
    return {r["date"] for r in rows}


def _sync_activities(
    client,
    conn,
    start: Optional[date],
    end: Optional[date],
    progress,
    task,
    *,
    download_fits: bool = True,
    force: bool = False,
    workers: int = 6,
) -> tuple[int, int]:
    """Sync activities from Garmin Connect, with concurrent FIT downloads.

    Returns (activities_upserted, fit_files_downloaded).
    """
    from fit_cli.client import download_fit, fetch_activities

    progress.update(task, description="[cyan]Fetching activity list...")
    existing_ids = _get_existing_activity_ids(conn)
    activities = fetch_activities(client, start, end)

    upserted = 0
    fit_ids_to_download: list[int] = []
    seen_fit_ids: set[int] = set()

    for act in activities:
        garmin_id = act.get("activityId")
        if not garmin_id:
            continue

        if force or garmin_id not in existing_ids:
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
            upserted += 1

        # Always backfill any missing FIT archive for activities in range
        if (
            download_fits
            and garmin_id not in seen_fit_ids
            and not (FIT_DIR / f"{garmin_id}.zip").exists()
        ):
            fit_ids_to_download.append(garmin_id)
            seen_fit_ids.add(garmin_id)

    # Commit all activity metadata immediately before downloading binary FIT archives
    conn.commit()

    fits_downloaded = 0
    if download_fits and fit_ids_to_download:
        FIT_DIR.mkdir(parents=True, exist_ok=True)
        total_fits = len(fit_ids_to_download)
        done_fits = 0

        def _fetch_one_fit(aid: int) -> tuple[int, Optional[bytes]]:
            return aid, download_fit(client, aid)

        if workers <= 1 or total_fits == 1:
            for aid in fit_ids_to_download:
                done_fits += 1
                progress.update(
                    task,
                    description=f"[cyan]Downloading FIT files ({done_fits}/{total_fits})...",
                )
                _, data = _fetch_one_fit(aid)
                if data:
                    (FIT_DIR / f"{aid}.zip").write_bytes(data)
                    fits_downloaded += 1
        else:
            with ThreadPoolExecutor(max_workers=min(workers, total_fits)) as pool:
                futures = [pool.submit(_fetch_one_fit, aid) for aid in fit_ids_to_download]
                for fut in as_completed(futures):
                    aid, data = fut.result()
                    if data:
                        (FIT_DIR / f"{aid}.zip").write_bytes(data)
                        fits_downloaded += 1
                    done_fits += 1
                    progress.update(
                        task,
                        description=f"[cyan]Downloading FIT files ({done_fits}/{total_fits})...",
                    )

    return upserted, fits_downloaded


def _fetch_body_battery_map(client, start: date, end: date, workers: int = 6) -> dict[str, dict]:
    """Fetch body battery reports in <=30-day chunks (concurrently), keyed by YYYY-MM-DD."""
    from fit_cli.client import fetch_body_battery

    chunks: list[tuple[date, date]] = []
    chunk_start = start
    while chunk_start <= end:
        chunk_end = min(chunk_start + timedelta(days=29), end)
        chunks.append((chunk_start, chunk_end))
        chunk_start = chunk_end + timedelta(days=1)

    bb_by_day: dict[str, dict] = {}
    if workers <= 1 or len(chunks) <= 1:
        for cs, ce in chunks:
            reports = fetch_body_battery(client, cs, ce)
            if isinstance(reports, list):
                for entry in reports:
                    if isinstance(entry, dict) and entry.get("date"):
                        bb_by_day[entry["date"]] = entry
        return bb_by_day

    with ThreadPoolExecutor(max_workers=min(workers, len(chunks))) as pool:
        futures = [pool.submit(fetch_body_battery, client, cs, ce) for cs, ce in chunks]
        for fut in as_completed(futures):
            reports = fut.result()
            if isinstance(reports, list):
                for entry in reports:
                    if isinstance(entry, dict) and entry.get("date"):
                        bb_by_day[entry["date"]] = entry
    return bb_by_day


def _extract_vo2_from_entry(entry: Any) -> Optional[float]:
    """Extract numeric VO2 max (preferring precise generic, then cycling) from a maxmet record."""
    if not isinstance(entry, dict):
        return None
    for bucket in (entry.get("generic"), entry.get("cycling"), entry):
        if not isinstance(bucket, dict):
            continue
        for key in ("vo2MaxPreciseValue", "vo2MaxValue"):
            val = bucket.get(key)
            if isinstance(val, (int, float)) and val > 0:
                return round(float(val), 1)
    return None


def _extract_vo2_date(entry: Any) -> Optional[str]:
    if not isinstance(entry, dict):
        return None
    for bucket in (entry, entry.get("generic"), entry.get("cycling")):
        if isinstance(bucket, dict) and isinstance(bucket.get("calendarDate"), str):
            return bucket["calendarDate"][:10]
    return None


def _fetch_vo2_max_map(client, start: date, end: date, workers: int = 6) -> dict[str, dict]:
    """Fetch VO2 max (maxmet) daily entries in <=365-day chunks, keyed by YYYY-MM-DD."""
    from fit_cli.client import fetch_vo2_max

    chunks: list[tuple[date, date]] = []
    chunk_start = start
    while chunk_start <= end:
        chunk_end = min(chunk_start + timedelta(days=364), end)
        chunks.append((chunk_start, chunk_end))
        chunk_start = chunk_end + timedelta(days=1)

    vo2_by_day: dict[str, dict] = {}
    if workers <= 1 or len(chunks) <= 1:
        for cs, ce in chunks:
            entries = fetch_vo2_max(client, cs, ce)
            if isinstance(entries, list):
                for entry in entries:
                    day_str = _extract_vo2_date(entry)
                    if day_str:
                        vo2_by_day[day_str] = entry
        return vo2_by_day

    with ThreadPoolExecutor(max_workers=min(workers, len(chunks))) as pool:
        futures = [pool.submit(fetch_vo2_max, client, cs, ce) for cs, ce in chunks]
        for fut in as_completed(futures):
            entries = fut.result()
            if isinstance(entries, list):
                for entry in entries:
                    day_str = _extract_vo2_date(entry)
                    if day_str:
                        vo2_by_day[day_str] = entry
    return vo2_by_day


def _extract_avg_hr(hr: dict) -> Optional[int]:
    """Extract or compute daily average HR from dailyHeartRate response."""
    direct = hr.get("averageHeartRate")
    if isinstance(direct, (int, float)) and direct > 0:
        return round(direct)
    values = hr.get("heartRateValues")
    if isinstance(values, list):
        valid = [
            v[1]
            for v in values
            if isinstance(v, (list, tuple))
            and len(v) >= 2
            and isinstance(v[1], (int, float))
            and v[1] > 0
        ]
        if valid:
            return round(sum(valid) / len(valid))
    return None


def _extract_bb_levels(bb: Any) -> list[int]:
    """Extract numeric body battery levels from either a dict or list of daily report dicts."""
    entries = bb if isinstance(bb, list) else ([bb] if isinstance(bb, dict) else [])
    levels: list[int] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if isinstance(entry.get("bodyBatteryLevel"), (int, float)):
            levels.append(int(entry["bodyBatteryLevel"]))
        arr = entry.get("bodyBatteryValuesArray")
        if isinstance(arr, list):
            for v in arr:
                if (
                    isinstance(v, (list, tuple))
                    and len(v) >= 2
                    and isinstance(v[1], (int, float))
                ):
                    levels.append(int(v[1]))
    return levels


def _parse_sleep(sleep_data: dict) -> Optional[dict]:
    """Normalize Personal API flat dailySleep (or nested dailySleepDTO)."""
    if not isinstance(sleep_data, dict) or not sleep_data:
        return None
    dto = sleep_data.get("dailySleepDTO")
    src = dto if isinstance(dto, dict) else sleep_data

    duration_s = src.get("sleepTimeSeconds")
    if duration_s is None:
        duration_s = src.get("sleepTimeInSeconds")

    scores = src.get("sleepScores")
    score = None
    if isinstance(scores, dict):
        overall = scores.get("overall")
        if isinstance(overall, dict):
            score = overall.get("value")

    if duration_s is None and not any(
        src.get(k) for k in ("deepSleepSeconds", "lightSleepSeconds", "remSleepSeconds")
    ):
        return None

    return {
        "sleep_start": src.get("sleepStartTimestampLocal"),
        "sleep_end": src.get("sleepEndTimestampLocal"),
        "duration_s": duration_s,
        "deep_s": src.get("deepSleepSeconds"),
        "light_s": src.get("lightSleepSeconds"),
        "rem_s": src.get("remSleepSeconds"),
        "awake_s": src.get("awakeSleepSeconds"),
        "score": score,
    }


def _non_negative(val) -> Optional[int]:
    if isinstance(val, (int, float)) and val >= 0:
        return round(val)
    return None


def _fetch_day_bundle(
    client, day: date
) -> tuple[str, Optional[dict], Optional[dict], Optional[dict], Optional[dict]]:
    """Fetch all per-day endpoints for a single date (runs in worker threads)."""
    from fit_cli.client import (
        fetch_daily_summary,
        fetch_heart_rate,
        fetch_hrv,
        fetch_sleep,
    )

    stats = fetch_daily_summary(client, day)
    hr = fetch_heart_rate(client, day)
    sleep_data = fetch_sleep(client, day)
    hrv = fetch_hrv(client, day)
    return day.strftime("%Y-%m-%d"), stats, hr, sleep_data, hrv


def _write_day_bundle(
    conn,
    day_str: str,
    stats: Optional[dict],
    hr: Optional[dict],
    sleep_data: Optional[dict],
    hrv: Optional[dict],
    bb: Any,
    *,
    stress: Optional[dict] = None,
    vo2_data: Optional[dict] = None,
    existing_raw: Optional[dict] = None,
):
    """Persist one day's parsed metrics on the main thread."""
    row: dict = {"date": day_str}

    if isinstance(stats, dict):
        row["steps"] = stats.get("totalSteps")
        row["distance_m"] = stats.get("totalDistanceMeters")
        row["calories_total"] = stats.get("totalKilocalories")
        row["calories_active"] = stats.get("activeKilocalories")
        row["floors_climbed"] = (
            round(stats["floorsAscended"])
            if isinstance(stats.get("floorsAscended"), (int, float))
            else None
        )
        mod = stats.get("moderateIntensityMinutes")
        vig = stats.get("vigorousIntensityMinutes")
        if mod is not None or vig is not None:
            row["intensity_minutes"] = (mod or 0) + (vig or 0)

        row["resting_hr"] = stats.get("restingHeartRate")
        row["max_hr"] = stats.get("maxHeartRate")
        row["avg_stress"] = _non_negative(stats.get("averageStressLevel"))
        row["max_stress"] = _non_negative(stats.get("maxStressLevel"))
        row["body_battery_high"] = stats.get("bodyBatteryHighestValue")
        row["body_battery_low"] = stats.get("bodyBatteryLowestValue")

    if isinstance(stress, dict):
        if row.get("avg_stress") is None:
            row["avg_stress"] = _non_negative(stress.get("averageStressLevel"))
        if row.get("max_stress") is None:
            row["max_stress"] = _non_negative(stress.get("maxStressLevel"))

    if isinstance(hr, dict):
        if hr.get("restingHeartRate") is not None:
            row["resting_hr"] = hr.get("restingHeartRate")
        avg_hr = _extract_avg_hr(hr)
        if avg_hr is not None:
            row["avg_hr"] = avg_hr
        if hr.get("maxHeartRate") is not None:
            row["max_hr"] = hr.get("maxHeartRate")

    if bb and (row.get("body_battery_high") is None or row.get("body_battery_low") is None):
        levels = _extract_bb_levels(bb)
        if levels:
            row["body_battery_high"] = max(levels)
            row["body_battery_low"] = min(levels)

    if isinstance(hrv, dict):
        summary = hrv.get("hrvSummary")
        if isinstance(summary, dict):
            row["hrv_value"] = summary.get("lastNightAvg") or summary.get("weeklyAvg")

    if vo2_data is not None:
        row["vo2_max"] = _extract_vo2_from_entry(vo2_data)

    parsed_sleep = _parse_sleep(sleep_data) if sleep_data else None
    if parsed_sleep:
        row["sleep_score"] = parsed_sleep.get("score")
        row["sleep_duration_s"] = parsed_sleep.get("duration_s")
        upsert_sleep(conn, {"date": day_str, **parsed_sleep})
    elif isinstance(stats, dict) and stats.get("sleepingSeconds"):
        row["sleep_duration_s"] = stats.get("sleepingSeconds")

    if existing_raw is not None:
        raw = dict(existing_raw)
        if vo2_data is not None:
            raw["vo2_max"] = vo2_data
    else:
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
        if vo2_data:
            raw["vo2_max"] = vo2_data
    row["raw_json"] = json.dumps(raw)

    upsert_daily_summary(conn, row)


def _reparse_local(conn) -> int:
    """Re-parse all daily_summary and sleep columns locally from stored raw_json."""
    rows = conn.execute(
        "SELECT date, raw_json FROM daily_summary WHERE raw_json IS NOT NULL AND raw_json != ''"
    ).fetchall()
    count = 0
    for r in rows:
        try:
            raw = json.loads(r["raw_json"])
        except Exception:
            continue
        if not isinstance(raw, dict):
            continue
        _write_day_bundle(
            conn,
            r["date"],
            raw.get("stats"),
            raw.get("heart_rate"),
            raw.get("sleep"),
            raw.get("hrv"),
            raw.get("body_battery"),
            stress=raw.get("stress"),
            vo2_data=raw.get("vo2_max"),
            existing_raw=raw,
        )
        count += 1
    conn.commit()
    return count


def _sync_daily(
    client,
    conn,
    start: date,
    end: date,
    progress,
    task,
    *,
    force: bool = False,
    workers: int = 6,
) -> int:
    """Sync daily summaries, heart rate, sleep, stress, body battery, HRV, VO2 max."""
    existing_dates = _get_existing_daily_dates(conn)
    today = date.today()
    always_refresh = {
        today.strftime("%Y-%m-%d"),
        (today - timedelta(days=1)).strftime("%Y-%m-%d"),
    }

    days_to_sync: list[date] = []
    current = start
    while current <= end:
        day_str = current.strftime("%Y-%m-%d")
        if force or day_str not in existing_dates or day_str in always_refresh:
            days_to_sync.append(current)
        current += timedelta(days=1)

    # Fetch batched VO2 max across the entire requested range (1 call/year)
    progress.update(task, description="[cyan]Fetching VO2 max history...")
    vo2_by_day = _fetch_vo2_max_map(client, start, end, workers=workers)

    # Backfill VO2 max onto any already-synced rows in range
    if vo2_by_day:
        sync_set = {d.strftime("%Y-%m-%d") for d in days_to_sync}
        for day_str, vo2_entry in vo2_by_day.items():
            if day_str in existing_dates and day_str not in sync_set:
                val = _extract_vo2_from_entry(vo2_entry)
                if val is not None:
                    conn.execute(
                        "UPDATE daily_summary SET vo2_max=? WHERE date=?",
                        (val, day_str),
                    )
        conn.commit()

    if not days_to_sync:
        return 0

    progress.update(task, description="[cyan]Fetching body battery reports...")
    bb_by_day = _fetch_body_battery_map(client, days_to_sync[0], days_to_sync[-1], workers=workers)

    total = len(days_to_sync)
    count = 0

    if workers <= 1 or total == 1:
        for day in days_to_sync:
            day_str, stats, hr, sleep_data, hrv = _fetch_day_bundle(client, day)
            _write_day_bundle(
                conn,
                day_str,
                stats,
                hr,
                sleep_data,
                hrv,
                bb_by_day.get(day_str),
                vo2_data=vo2_by_day.get(day_str),
            )
            count += 1
            progress.update(
                task,
                description=f"[cyan]Syncing daily data ({count}/{total}): {day_str}...",
            )
            if count % COMMIT_BATCH_SIZE == 0:
                conn.commit()
    else:
        with ThreadPoolExecutor(max_workers=min(workers, total)) as pool:
            futures = [pool.submit(_fetch_day_bundle, client, day) for day in days_to_sync]
            try:
                for fut in as_completed(futures):
                    day_str, stats, hr, sleep_data, hrv = fut.result()
                    _write_day_bundle(
                        conn,
                        day_str,
                        stats,
                        hr,
                        sleep_data,
                        hrv,
                        bb_by_day.get(day_str),
                        vo2_data=vo2_by_day.get(day_str),
                    )
                    count += 1
                    progress.update(
                        task,
                        description=f"[cyan]Syncing daily data ({count}/{total}): {day_str}...",
                    )
                    if count % COMMIT_BATCH_SIZE == 0:
                        conn.commit()
            except Exception:
                conn.commit()
                for f in futures:
                    f.cancel()
                raise

    conn.commit()
    return count


def _sync_weight(client, conn, start: date, end: date, progress, task) -> int:
    """Sync weight data."""
    from fit_cli.client import fetch_weight

    progress.update(task, description="[cyan]Syncing weight data...")
    data = fetch_weight(client, start, end)
    if not isinstance(data, dict):
        return 0

    entries: list[dict] = []
    # Personal API format: dailyWeightSummaries[].latestWeight
    for summary in data.get("dailyWeightSummaries") or []:
        if not isinstance(summary, dict):
            continue
        latest = summary.get("latestWeight")
        if isinstance(latest, dict):
            entries.append(latest)
        elif summary.get("summaryDate") and summary.get("maxWeight"):
            entries.append(
                {
                    "calendarDate": summary["summaryDate"],
                    "weight": summary["maxWeight"],
                }
            )

    # Fallback format: dateWeightList
    if not entries and isinstance(data.get("dateWeightList"), list):
        entries = [e for e in data["dateWeightList"] if isinstance(e, dict)]

    count = 0
    for entry in entries:
        day_str = entry.get("calendarDate")
        if not day_str:
            continue
        weight_g = entry.get("weight")
        muscle_g = entry.get("muscleMass")
        row = {
            "date": day_str,
            "weight_kg": round(weight_g / 1000, 2) if weight_g else None,
            "bmi": entry.get("bmi"),
            "body_fat_pct": entry.get("bodyFat"),
            "muscle_mass_kg": round(muscle_g / 1000, 2) if muscle_g else None,
        }
        upsert_weight(conn, row)
        count += 1
    conn.commit()
    return count


@app.callback(invoke_without_command=True)
def sync(
    days: int = typer.Option(7, "--days", help="Number of days to sync (default: 7)"),
    full: bool = typer.Option(
        False,
        "--full",
        help="Full sync (all activity history + 365 days of daily/weight data)",
    ),
    since: Optional[str] = typer.Option(None, "--since", help="Sync from this date (YYYY-MM-DD)"),
    only: Optional[str] = typer.Option(
        None,
        "--only",
        help="Comma-separated sections to sync: activities,daily,weight",
    ),
    no_fit: bool = typer.Option(
        False,
        "--no-fit",
        help="Skip downloading binary FIT files for activities",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Re-sync already cached activities/days in range",
    ),
    reparse: bool = typer.Option(
        False,
        "--reparse",
        help="Re-parse cached daily/sleep columns locally from raw_json (no API calls)",
    ),
    workers: int = typer.Option(
        6,
        "--workers",
        min=1,
        max=12,
        help="Concurrent worker threads for API fetches (default: 6)",
    ),
    json_: bool = typer.Option(False, "--json", help="Output as JSON"),
    db: Optional[str] = typer.Option(None, "--db", help="Path to SQLite DB"),
):
    conn = get_connection(db)
    create_schema(conn)

    if reparse:
        reparsed = _reparse_local(conn)
        data = {"reparsed_days": reparsed}

        def rich_reparse(d, c):
            c.print(f"[green]✓[/green] Re-parsed [bold]{d['reparsed_days']}[/bold] days locally from raw_json.")

        print_output(data, json_mode=json_, rich_fn=rich_reparse)
        return

    from rich.progress import Progress, SpinnerColumn, TextColumn

    from fit_cli.client import GarminAPIError, GarminAuthError, require_client

    sections = VALID_SECTIONS
    if only:
        requested = {s.strip().lower() for s in only.split(",") if s.strip()}
        invalid = requested - VALID_SECTIONS
        if invalid:
            print_error(
                f"Invalid --only section(s): {', '.join(sorted(invalid))}. "
                f"Choose from: {', '.join(sorted(VALID_SECTIONS))}.",
                json_,
            )
            return
        sections = requested

    client = require_client(json_)

    end = date.today()
    if since:
        start = date.fromisoformat(since)
        activity_start: Optional[date] = start
        activity_end: Optional[date] = end
    elif full:
        # Activities paginate all history; daily/weight go back 365 days by default
        start = end - timedelta(days=365)
        activity_start = None
        activity_end = None
    else:
        start = end - timedelta(days=days)
        activity_start = start
        activity_end = end

    results = {"activities": 0, "fits": 0, "daily": 0, "weight": 0}

    try:
        # Pre-warm Bearer token once on the main thread before concurrent fetches
        client.ensure_token()

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=err_console,
            disable=json_,
        ) as progress:
            task = progress.add_task("[cyan]Starting sync...", total=None)

            if "activities" in sections:
                acts_synced, fits_downloaded = _sync_activities(
                    client,
                    conn,
                    activity_start,
                    activity_end,
                    progress,
                    task,
                    download_fits=not no_fit,
                    force=force,
                    workers=workers,
                )
                results["activities"] = acts_synced
                results["fits"] = fits_downloaded
            if "daily" in sections:
                results["daily"] = _sync_daily(
                    client,
                    conn,
                    start,
                    end,
                    progress,
                    task,
                    force=force,
                    workers=workers,
                )
            if "weight" in sections:
                weight_start = start if not full else end - timedelta(days=365 * 5)
                results["weight"] = _sync_weight(client, conn, weight_start, end, progress, task)

            set_sync_state(conn, "last_sync", end.strftime("%Y-%m-%d"))
            conn.commit()
    except (GarminAuthError, GarminAPIError) as e:
        print_error(str(e), json_)
        return

    total_days = (end - start).days + 1
    data = {
        "start": start.strftime("%Y-%m-%d"),
        "end": end.strftime("%Y-%m-%d"),
        "full": full,
        "sections": sorted(sections),
        "total_days": total_days,
        "activities_synced": results["activities"],
        "fits_downloaded": results["fits"],
        "days_synced": results["daily"],
        "weight_entries": results["weight"],
    }

    def rich_fn(d, c):
        range_label = (
            "all history"
            if d["full"] and "activities" in sections
            else f"{d['start']} to {d['end']}"
        )
        c.print(f"\n[green]✓[/green] Sync complete ({range_label})")
        if "activities" in sections:
            fit_note = f" (+{d['fits_downloaded']} FIT files)" if d.get("fits_downloaded") else ""
            c.print(f"  Activities : [bold]{d['activities_synced']}[/bold] synced{fit_note}")
        if "daily" in sections:
            c.print(f"  Days       : [bold]{d['days_synced']}[/bold] synced (of {d['total_days']} in range)")
        if "weight" in sections:
            c.print(f"  Weight     : [bold]{d['weight_entries']}[/bold] entries")

    print_output(data, json_mode=json_, rich_fn=rich_fn)
