# Garmin CLI Skill

You have access to the `fit` CLI tool for querying Garmin Connect health and fitness data cached in a local SQLite database at `~/.garmin-cli/garmin.db`.

## Available Commands

### Sync & Setup
- `fit init` — Configure Garmin Connect Personal API key (`GCDC_...`, stored in system keyring; `GARMIN_API_KEY` env var also supported)
- `fit sync --days N` — Sync last N days concurrently (default 7; `--full` for all activities + 365 days daily; `--no-fit` to skip FIT zips; `--only activities|daily|weight`; `--force` to refresh cached rows; `--workers N`)
- `fit config show` — View current config and API key status

### Browsing
- `fit activities list` — List activities
  - `--type cycling|running|...` filter by type
  - `--from YYYY-MM-DD --to YYYY-MM-DD` date range
  - `--group-by week|month|year` aggregate with totals for duration, distance, elevation, HR zones, calories
  - `--json` structured output
- `fit activities show <ID>` — Full detail for one activity
- `fit summary [DATE]` — Daily health panel (steps, HR, stress, body battery, sleep)
  - `--from --to` for range view
- `fit sleep` — Sleep data table
- `fit weight` — Weight/body composition table
- `fit stats --period week|month|year` — Aggregated daily averages

### Raw Data Access
- `fit raw activity <ID>` — Full Garmin API JSON for an activity (summary-level)
- `fit raw fit <ID>` — Parse the FIT file for an activity as JSON (per-second records: HR, GPS, cadence, power, elevation, speed, temperature, lap markers, etc.)
- `fit raw day <YYYY-MM-DD>` — Full raw JSON for a day's health data (stats, HR, stress, body battery, HRV, sleep)
- `fit raw query "SELECT ..."` — Run arbitrary read-only SQL against the database, returns JSON

## Database Schema

### activities
Key columns: `garmin_id`, `activity_type`, `name`, `date`, `start_time`, `duration_s`, `elapsed_duration_s`, `moving_duration_s`, `distance_m`, `avg_speed`, `max_speed`, `elevation_gain`, `elevation_loss`, `min_elevation`, `max_elevation`, `avg_elevation`, `max_vertical_speed`, `avg_hr`, `max_hr`, `calories`, `bmr_calories`, `zone1_s`, `zone2_s`, `zone3_s`, `zone4_s`, `zone5_s`, `min_temperature`, `max_temperature`, `start_latitude`, `start_longitude`, `end_latitude`, `end_longitude`, `location_name`, `lap_count`, `raw_json`

### daily_summary
Key columns: `date`, `steps`, `distance_m`, `calories_total`, `calories_active`, `floors_climbed`, `intensity_minutes`, `resting_hr`, `avg_hr`, `max_hr`, `avg_stress`, `max_stress`, `body_battery_high`, `body_battery_low`, `sleep_score`, `sleep_duration_s`, `hrv_value`, `vo2_max`, `raw_json`

### sleep
Key columns: `date`, `sleep_start`, `sleep_end`, `duration_s`, `deep_s`, `light_s`, `rem_s`, `awake_s`, `score`

### weight
Key columns: `date`, `weight_kg`, `bmi`, `body_fat_pct`, `muscle_mass_kg`

### user_profile
Key columns: `max_hr`, `zone1_ceiling`, `zone2_ceiling`, `zone3_ceiling`, `zone4_ceiling`

## Data Layers

There are three levels of detail:

1. **SQLite columns** — parsed summary fields, fast to query and aggregate
2. **raw_json** — complete Garmin API response stored per activity/day, use `json_extract()` in SQL or `fit raw activity/day`
3. **FIT files** — per-second binary data at `~/.garmin-cli/fit/{garmin_id}.zip`, parse with `fit raw fit <ID>` for HR curves, GPS tracks, lap splits, cadence, power, temperature, etc.

## Tips
- All commands support `--json` for structured output, pipe to `jq` for further processing
- Use `fit raw query` for any analysis not covered by built-in commands
- Use `fit raw fit <ID>` when you need per-second granularity (HR curve, pace splits, GPS track)
- Zone columns (zone1_s through zone5_s) are seconds spent in each HR zone during an activity
- `raw_json` columns contain the complete Garmin API response — use `json_extract()` in SQL to pull any field
- Activity types use Garmin's typeKey values: `running`, `cycling`, `swimming`, `resort_skiing`, `hiking`, `strength_training`, etc.
- FIT file records include types: `record` (per-second data), `lap` (split markers), `session` (activity summary), `event` (start/stop), `device_info`

## Example Queries

Weekly cycling zone 2 time:
```
fit raw query "SELECT strftime('%Y-W%W', date) as week, ROUND(SUM(zone2_s)/3600.0, 1) as z2_hours FROM activities WHERE activity_type='cycling' GROUP BY week ORDER BY week DESC LIMIT 8"
```

Best resting HR days this month:
```
fit raw query "SELECT date, resting_hr FROM daily_summary WHERE date >= date('now', 'start of month') AND resting_hr IS NOT NULL ORDER BY resting_hr ASC LIMIT 5"
```

Activity with most elevation gain:
```
fit raw query "SELECT name, date, activity_type, elevation_gain FROM activities ORDER BY elevation_gain DESC LIMIT 5"
```
