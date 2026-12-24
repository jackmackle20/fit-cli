import sqlite3
from pathlib import Path
from typing import Optional

from fit_cli.config import DB_PATH

DDL = """
CREATE TABLE IF NOT EXISTS activities (
    garmin_id           INTEGER PRIMARY KEY,
    activity_type       TEXT,
    name                TEXT,
    start_time          TEXT,
    date                TEXT,
    -- durations
    duration_s          REAL,
    elapsed_duration_s  REAL,
    moving_duration_s   REAL,
    -- distance & speed
    distance_m          REAL,
    avg_speed           REAL,
    max_speed           REAL,
    -- elevation
    elevation_gain      REAL,
    elevation_loss      REAL,
    min_elevation       REAL,
    max_elevation       REAL,
    avg_elevation       REAL,
    max_vertical_speed  REAL,
    -- heart rate
    avg_hr              INTEGER,
    max_hr              INTEGER,
    -- calories
    calories            INTEGER,
    bmr_calories        INTEGER,
    -- hr zones (seconds in each zone)
    zone1_s             REAL,
    zone2_s             REAL,
    zone3_s             REAL,
    zone4_s             REAL,
    zone5_s             REAL,
    -- environment
    min_temperature     REAL,
    max_temperature     REAL,
    -- location
    start_latitude      REAL,
    start_longitude     REAL,
    end_latitude        REAL,
    end_longitude       REAL,
    location_name       TEXT,
    -- misc
    lap_count           INTEGER,
    sport_type_id       INTEGER,
    device_id           INTEGER,
    -- raw API response
    raw_json            TEXT
);
CREATE INDEX IF NOT EXISTS idx_activities_date ON activities(date);
CREATE INDEX IF NOT EXISTS idx_activities_start_time ON activities(start_time DESC);
CREATE INDEX IF NOT EXISTS idx_activities_type ON activities(activity_type);
CREATE INDEX IF NOT EXISTS idx_activities_type_nocase ON activities(activity_type COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS daily_summary (
    date                TEXT PRIMARY KEY,
    steps               INTEGER,
    distance_m          REAL,
    calories_total      INTEGER,
    calories_active     INTEGER,
    floors_climbed      INTEGER,
    intensity_minutes   INTEGER,
    resting_hr          INTEGER,
    avg_hr              INTEGER,
    max_hr              INTEGER,
    avg_stress          INTEGER,
    max_stress          INTEGER,
    body_battery_high   INTEGER,
    body_battery_low    INTEGER,
    sleep_score         INTEGER,
    sleep_duration_s    INTEGER,
    hrv_value           REAL,
    vo2_max             REAL,
    raw_json            TEXT
);

CREATE TABLE IF NOT EXISTS sleep (
    date            TEXT PRIMARY KEY,
    sleep_start     TEXT,
    sleep_end       TEXT,
    duration_s      INTEGER,
    deep_s          INTEGER,
    light_s         INTEGER,
    rem_s           INTEGER,
    awake_s         INTEGER,
    score           INTEGER
);

CREATE TABLE IF NOT EXISTS weight (
    date            TEXT PRIMARY KEY,
    weight_kg       REAL,
    bmi             REAL,
    body_fat_pct    REAL,
    muscle_mass_kg  REAL
);

CREATE TABLE IF NOT EXISTS user_profile (
    id                  INTEGER PRIMARY KEY DEFAULT 1,
    max_hr              INTEGER,
    zone1_ceiling       INTEGER,
    zone2_ceiling       INTEGER,
    zone3_ceiling       INTEGER,
    zone4_ceiling       INTEGER
);

CREATE TABLE IF NOT EXISTS sync_state (
    data_type       TEXT PRIMARY KEY,
    last_sync_date  TEXT
);
"""

ACTIVITY_COLUMNS = [
    "garmin_id", "activity_type", "name", "start_time", "date",
    "duration_s", "elapsed_duration_s", "moving_duration_s",
    "distance_m", "avg_speed", "max_speed",
    "elevation_gain", "elevation_loss", "min_elevation", "max_elevation",
    "avg_elevation", "max_vertical_speed",
    "avg_hr", "max_hr",
    "calories", "bmr_calories",
    "zone1_s", "zone2_s", "zone3_s", "zone4_s", "zone5_s",
    "min_temperature", "max_temperature",
    "start_latitude", "start_longitude", "end_latitude", "end_longitude",
    "location_name",
    "lap_count", "sport_type_id", "device_id",
    "raw_json",
]

ACTIVITY_LIST_COLUMNS = [c for c in ACTIVITY_COLUMNS if c != "raw_json"]
ACTIVITY_LIST_SELECT = ", ".join(ACTIVITY_LIST_COLUMNS)

DAILY_SUMMARY_COLUMNS = [
    "date", "steps", "distance_m", "calories_total", "calories_active",
    "floors_climbed", "intensity_minutes", "resting_hr", "avg_hr", "max_hr",
    "avg_stress", "max_stress", "body_battery_high", "body_battery_low",
    "sleep_score", "sleep_duration_s", "hrv_value", "vo2_max",
    "raw_json",
]

DAILY_SUMMARY_LIST_COLUMNS = [c for c in DAILY_SUMMARY_COLUMNS if c != "raw_json"]
DAILY_SUMMARY_LIST_SELECT = ", ".join(DAILY_SUMMARY_LIST_COLUMNS)

SLEEP_COLUMNS = [
    "date", "sleep_start", "sleep_end", "duration_s", "deep_s",
    "light_s", "rem_s", "awake_s", "score",
]

WEIGHT_COLUMNS = [
    "date", "weight_kg", "bmi", "body_fat_pct", "muscle_mass_kg",
]


def get_connection(db_path: Optional[str] = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def create_schema(conn: sqlite3.Connection):
    conn.executescript(DDL)
    # Lightweight idempotent migrations for existing databases
    daily_cols = {r["name"] for r in conn.execute("PRAGMA table_info(daily_summary)").fetchall()}
    if "vo2_max" not in daily_cols:
        conn.execute("ALTER TABLE daily_summary ADD COLUMN vo2_max REAL")
    conn.commit()


def _upsert(conn: sqlite3.Connection, table: str, pk: str, columns: list[str], row: dict):
    """Generic upsert helper."""
    cols = ", ".join(columns)
    placeholders = ", ".join("?" for _ in columns)
    updates = ", ".join(f"{c}=excluded.{c}" for c in columns if c != pk)
    values = [row.get(c) for c in columns]
    conn.execute(
        f"INSERT INTO {table} ({cols}) VALUES ({placeholders}) "
        f"ON CONFLICT({pk}) DO UPDATE SET {updates}",
        values,
    )


def upsert_activity(conn: sqlite3.Connection, activity: dict):
    _upsert(conn, "activities", "garmin_id", ACTIVITY_COLUMNS, activity)


def upsert_daily_summary(conn: sqlite3.Connection, summary: dict):
    _upsert(conn, "daily_summary", "date", DAILY_SUMMARY_COLUMNS, summary)


def upsert_sleep(conn: sqlite3.Connection, sleep: dict):
    _upsert(conn, "sleep", "date", SLEEP_COLUMNS, sleep)


def upsert_weight(conn: sqlite3.Connection, weight: dict):
    _upsert(conn, "weight", "date", WEIGHT_COLUMNS, weight)


def get_sync_state(conn: sqlite3.Connection, data_type: str) -> Optional[str]:
    row = conn.execute(
        "SELECT last_sync_date FROM sync_state WHERE data_type=?",
        (data_type,),
    ).fetchone()
    return row["last_sync_date"] if row else None


def set_sync_state(conn: sqlite3.Connection, data_type: str, last_date: str):
    conn.execute(
        "INSERT INTO sync_state (data_type, last_sync_date) VALUES (?, ?) "
        "ON CONFLICT(data_type) DO UPDATE SET last_sync_date=excluded.last_sync_date",
        (data_type, last_date),
    )


def list_activities(
    conn: sqlite3.Connection,
    *,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    activity_type: Optional[str] = None,
    limit: int = 20,
    offset: int = 0,
    include_raw: bool = False,
) -> list[dict]:
    where = ["1=1"]
    params: list = []

    if from_date:
        where.append("date>=?")
        params.append(from_date)
    if to_date:
        where.append("date<=?")
        params.append(to_date)
    if activity_type:
        where.append("activity_type=? COLLATE NOCASE")
        params.append(activity_type)

    cols = "*" if include_raw else ACTIVITY_LIST_SELECT
    sql = (
        f"SELECT {cols} FROM activities WHERE {' AND '.join(where)} "
        f"ORDER BY start_time DESC LIMIT ? OFFSET ?"
    )
    params += [limit, offset]
    rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def get_activity(
    conn: sqlite3.Connection,
    garmin_id: int,
    *,
    include_raw: bool = False,
) -> Optional[dict]:
    cols = "*" if include_raw else ACTIVITY_LIST_SELECT
    row = conn.execute(
        f"SELECT {cols} FROM activities WHERE garmin_id=?", (garmin_id,)
    ).fetchone()
    return dict(row) if row else None


def aggregate_activities(
    conn: sqlite3.Connection,
    *,
    group_by: str = "week",
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    activity_type: Optional[str] = None,
) -> list[dict]:
    """Aggregate activity metrics grouped by period."""
    if group_by == "month":
        group_expr = "strftime('%Y-%m', date)"
    elif group_by == "year":
        group_expr = "strftime('%Y', date)"
    else:
        group_expr = "strftime('%Y-W%W', date)"

    where = ["1=1"]
    params: list = []

    if from_date:
        where.append("date>=?")
        params.append(from_date)
    if to_date:
        where.append("date<=?")
        params.append(to_date)
    if activity_type:
        where.append("activity_type=? COLLATE NOCASE")
        params.append(activity_type)

    sql = f"""
        SELECT
            {group_expr} as period,
            COUNT(*) as count,
            ROUND(SUM(duration_s), 1) as total_duration_s,
            ROUND(SUM(moving_duration_s), 1) as total_moving_s,
            ROUND(SUM(distance_m), 1) as total_distance_m,
            ROUND(AVG(avg_speed), 2) as avg_speed,
            ROUND(SUM(elevation_gain), 1) as total_elevation_gain,
            ROUND(SUM(elevation_loss), 1) as total_elevation_loss,
            ROUND(AVG(avg_hr), 1) as avg_hr,
            ROUND(MAX(max_hr)) as max_hr,
            ROUND(SUM(calories)) as total_calories,
            ROUND(SUM(zone1_s), 1) as zone1_s,
            ROUND(SUM(zone2_s), 1) as zone2_s,
            ROUND(SUM(zone3_s), 1) as zone3_s,
            ROUND(SUM(zone4_s), 1) as zone4_s,
            ROUND(SUM(zone5_s), 1) as zone5_s
        FROM activities
        WHERE {' AND '.join(where)}
        GROUP BY {group_expr}
        ORDER BY period DESC
    """
    rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def list_daily_summaries(
    conn: sqlite3.Connection,
    *,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    limit: int = 20,
    include_raw: bool = False,
) -> list[dict]:
    where = ["1=1"]
    params: list = []

    if from_date:
        where.append("date>=?")
        params.append(from_date)
    if to_date:
        where.append("date<=?")
        params.append(to_date)

    cols = "*" if include_raw else DAILY_SUMMARY_LIST_SELECT
    sql = (
        f"SELECT {cols} FROM daily_summary WHERE {' AND '.join(where)} "
        f"ORDER BY date DESC LIMIT ?"
    )
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def list_sleep(
    conn: sqlite3.Connection,
    *,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    limit: int = 20,
) -> list[dict]:
    where = ["1=1"]
    params: list = []

    if from_date:
        where.append("date>=?")
        params.append(from_date)
    if to_date:
        where.append("date<=?")
        params.append(to_date)

    sql = (
        f"SELECT * FROM sleep WHERE {' AND '.join(where)} "
        f"ORDER BY date DESC LIMIT ?"
    )
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def list_weight(
    conn: sqlite3.Connection,
    *,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    limit: int = 20,
) -> list[dict]:
    where = ["1=1"]
    params: list = []

    if from_date:
        where.append("date>=?")
        params.append(from_date)
    if to_date:
        where.append("date<=?")
        params.append(to_date)

    sql = (
        f"SELECT * FROM weight WHERE {' AND '.join(where)} "
        f"ORDER BY date DESC LIMIT ?"
    )
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def get_user_profile(conn: sqlite3.Connection) -> Optional[dict]:
    row = conn.execute("SELECT * FROM user_profile WHERE id=1").fetchone()
    return dict(row) if row else None


def upsert_user_profile(conn: sqlite3.Connection, profile: dict):
    conn.execute(
        "INSERT INTO user_profile (id, max_hr, zone1_ceiling, zone2_ceiling, zone3_ceiling, zone4_ceiling) "
        "VALUES (1, ?, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET "
        "max_hr=excluded.max_hr, zone1_ceiling=excluded.zone1_ceiling, "
        "zone2_ceiling=excluded.zone2_ceiling, zone3_ceiling=excluded.zone3_ceiling, "
        "zone4_ceiling=excluded.zone4_ceiling",
        (
            profile.get("max_hr"),
            profile.get("zone1_ceiling"),
            profile.get("zone2_ceiling"),
            profile.get("zone3_ceiling"),
            profile.get("zone4_ceiling"),
        ),
    )
