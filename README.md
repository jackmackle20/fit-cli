# fit-cli

A CLI tool for syncing, caching, and querying your Garmin Connect health and fitness data. Local SQLite database for fast queries, raw JSON for full API responses, and FIT files for per-second granularity.

## Install

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/jackmackle20/fit-cli.git
uv tool install ./fit-cli
```

Or for development:

```bash
cd fit-cli
uv venv && source .venv/bin/activate
uv pip install -e .
```

## Setup

Generate a Personal API key in Garmin Connect Web: **Profile & Account → Settings → Personal API Key** (`GCDC_...`).

```bash
fit init
```

Paste your Personal API key when prompted. The key and its short-lived Bearer token are stored in your system keychain (macOS Keychain, Linux Secret Service) — no secrets on disk.

You can also provide the key via the `GARMIN_API_KEY` environment variable (useful for scripts or CI).

## Usage

```bash
# Sync last 7 days of data (activities, daily health, sleep, weight, FIT files)
fit sync

# Full historical sync (all activities + 365 days of daily health)
fit sync --full

# Fast backfill without downloading binary FIT files, or sync only one section
fit sync --full --no-fit
fit sync --only activities --no-fit
fit sync --days 30 --only daily --force

# Browse activities
fit activities list
fit activities list --type cycling --from 2026-01-01
fit activities show 12345678

# Aggregate activities by period
fit activities list --type running --group-by week
fit activities list --type cycling --group-by month --from 2026-01-01

# Daily health summary
fit summary              # latest day
fit summary 2026-03-15   # specific date
fit summary --from 2026-03-01 --to 2026-03-15

# Sleep and weight
fit sleep --from 2026-03-01
fit weight

# Aggregated stats by period
fit stats --period week
fit stats --period month --from 2026-01-01
```

All commands support `--json` for structured output:

```bash
fit activities list --type cycling --json | jq '.[].name'
```

## Raw Data Access

Three levels of data are available:

```bash
# Activity summary (Garmin API JSON)
fit raw activity 12345678

# Per-second data from FIT file (HR, GPS, cadence, power, temperature, laps)
fit raw fit 12345678

# Full daily health data (stats, HR, stress, body battery, HRV, sleep)
fit raw day 2026-03-15

# Arbitrary SQL against the local database
fit raw query "SELECT date, activity_type, duration_s, zone2_s FROM activities WHERE activity_type='cycling' ORDER BY date DESC LIMIT 10"
```

## Commands

| Command | Description |
|---|---|
| `fit init` | First-time setup — configure Garmin Personal API key |
| `fit sync` | Sync data from Garmin Connect (`--full`, `--days`, `--since`, `--only`, `--no-fit`, `--force`, `--workers`) |
| `fit config show` | View current configuration |
| `fit config set KEY VALUE` | Set a config value (units, display_name) |
| `fit activities list` | List activities with filters and aggregation |
| `fit activities show ID` | Full detail for a single activity |
| `fit summary [DATE]` | Daily health summary |
| `fit sleep` | Sleep data |
| `fit weight` | Weight and body composition |
| `fit stats` | Aggregated daily averages by period |
| `fit raw activity ID` | Raw API JSON for an activity |
| `fit raw fit ID` | Parse FIT file as JSON (per-second records) |
| `fit raw day DATE` | Raw API JSON for a day's health data |
| `fit raw query SQL` | Run read-only SQL, returns JSON |
| `fit install-skill` | Install the Claude Code skill |

## Data Architecture

| Layer | What | Granularity |
|---|---|---|
| SQLite columns | Parsed summary fields | Per activity / per day |
| `raw_json` | Complete Garmin API response | Per activity / per day |
| FIT files | Binary activity data | Per second |

Data is stored at `~/.garmin-cli/`:
- `garmin.db` — SQLite database
- `fit/` — FIT files (one zip per activity)
- `config.json` — display name and units preference (no secrets)

## Claude Code Skill

```bash
fit install-skill
```

Then in Claude Code:

```
/fit how much zone 2 cycling did I do this month?
/fit what's my resting HR trend over the last 3 months?
/fit show me my HR curve from yesterday's run
```

The skill teaches Claude the full database schema, all commands, and how to use `fit raw query` and `fit raw fit` for anything the built-in commands don't cover.

## License

MIT
