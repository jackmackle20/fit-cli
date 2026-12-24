# fit-cli

A fast, local-first CLI for syncing, caching, and querying your Garmin Connect fitness and health data — built for both humans and AI coding agents.

Uses Garmin's **official Connect Personal API** (no password scraping, no `garminconnect`/`garth`, pure Python stdlib HTTP), stores everything locally in **SQLite + original `.FIT` files**, and answers local queries in ~50ms.

## Why fit-cli?

* **Official Personal API** — Authenticates with your own `GCDC_...` Personal API key stored in your OS keychain (or `GARMIN_API_KEY` env var). No credentials on disk, no third-party cloud middleman.
* **Three layers of data locally** — Structured SQLite columns for fast queries, full `raw_json` Garmin API responses, and binary `.FIT` files for per-second HR, GPS, power, cadence, and lap data.
* **Fast concurrent sync** — Parallel fetching (`--workers`), resumable incremental commits, batched Body Battery requests, and lazy `.FIT` downloads on demand.
* **Agent-ready** — Structured JSON output, arbitrary read-only SQL via `fit raw query`, and a built-in Claude Code slash command (`fit install-skill`).

## Install

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
uv tool install git+https://github.com/jackmackle20/fit-cli.git
```

For local development:

```bash
git clone https://github.com/jackmackle20/fit-cli.git
cd fit-cli
uv sync
```

## Setup

1. Generate a **Personal API key** (`GCDC_...`) in Garmin Connect Web:
   **Profile & Account → Settings → Personal API Key**
   *(Garmin Personal API keys are for individual personal use and expire after your chosen window, 30–365 days — re-run `fit init` when rotating keys.)*

2. Store your key in the system keychain (macOS Keychain / Linux Secret Service):

```bash
fit init
```

You can also pass the key via environment variable (handy for scripts, cron, or CI):

```bash
export GARMIN_API_KEY="GCDC_..."
```

## Usage

### Syncing data

```bash
# Sync last 7 days (activities, daily health, sleep, weight, FIT files)
# Always refreshes today and yesterday so partial-day stats stay current
fit sync

# Full historical backfill (all activities + 365 days of daily health)
fit sync --full

# Fast metadata-only backfill (skip binary FIT zips; download lazily later via `fit raw fit`)
fit sync --full --no-fit

# Sync from a specific date, or only specific sections
fit sync --since 2024-01-01
fit sync --only activities --no-fit
fit sync --days 30 --only daily --force

# Tune concurrency (default: 6 workers, with automatic 429 retry backoff)
fit sync --since 2025-01-01 --workers 4
```

### Querying local data

All read commands query the local SQLite database directly (zero network calls, no keychain lookup):

```bash
# Browse activities
fit activities list
fit activities list --type cycling --from 2026-01-01
fit activities show 12345678

# Aggregate activities by period (duration, distance, elevation, HR zones 1-5)
fit activities list --type running --group-by week
fit activities list --type resort_skiing --group-by month --from 2025-11-01

# Daily health summary (steps, calories, RHR, avg HR, stress, Body Battery, sleep)
fit summary              # latest day
fit summary 2026-03-15   # specific date
fit summary --from 2026-03-01 --to 2026-03-15

# Sleep, weight, and period averages
fit sleep --from 2026-03-01
fit weight
fit stats --period week
fit stats --period month --from 2026-01-01
```

Query and sync commands support `--json` for scripting (`fit raw *` always outputs JSON):

```bash
fit activities list --type cycling --json | jq '.[].name'
```

### Raw data & SQL

```bash
# Full Garmin API summary JSON for an activity
fit raw activity 12345678

# Per-second FIT records (HR, GPS, cadence, power, elevation, laps)
# Automatically downloads and caches the FIT zip from Garmin if not present locally
fit raw fit 12345678

# Full daily health API JSON (stats, heart rate curve, Body Battery, sleep, HRV, VO2 max)
fit raw day 2026-03-15

# Read-only SQL against local SQLite
fit raw query "SELECT date, activity_type, duration_s, zone2_s FROM activities WHERE activity_type='cycling' ORDER BY date DESC LIMIT 10"
```

## Commands

| Command | Description |
|---|---|
| `fit init` | Store and verify your Garmin Personal API key (`--api-key`, `--units`) |
| `fit sync` | Sync from Garmin Connect (`--days`, `--full`, `--since`, `--only`, `--no-fit`, `--force`, `--reparse`, `--workers`) |
| `fit config show` | View current config and API key source (`env` / `keyring`) |
| `fit config set KEY VALUE` | Set a config value (`display_name`, `units`) |
| `fit activities list` | List or aggregate activities (`--type`, `--from`, `--to`, `--group-by`) |
| `fit activities show ID` | Detailed metrics for a single activity |
| `fit summary [DATE]` | Daily health summary (`--from`, `--to`) |
| `fit sleep` | Sleep stages and durations |
| `fit weight` | Weight and body composition history |
| `fit stats` | Daily health averages by `week`, `month`, or `year` |
| `fit raw activity ID` | Raw Garmin API JSON for an activity |
| `fit raw fit ID` | Parse `.FIT` file as JSON (downloads lazily if missing) |
| `fit raw day DATE` | Raw Garmin API JSON for a day's health metrics |
| `fit raw query SQL` | Run read-only `SELECT` SQL, returns JSON |
| `fit install-skill` | Install the `/fit` slash command for Claude Code |
| `fit serve` | Run personal MCP server (Streamable HTTP `/mcp` or `--transport stdio`) |

*(Note: table output currently formats values in metric units; raw SQLite and JSON fields store Garmin's native metric units such as meters, seconds, m/s, °C, and kg.)*

## Local Storage

By default, data is stored in `~/.garmin-cli/` (override with the `FIT_DATA_DIR` environment variable, or pass `--db PATH` to query/sync a specific database):

| Path | Contents |
|---|---|
| `garmin.db` | SQLite database (WAL mode) with `activities`, `daily_summary`, `sleep`, `weight`, and `sync_state` |
| `fit/<id>.zip` | Original binary `.FIT` archives downloaded from Garmin |
| `config.json` | Non-secret preferences (`display_name`, `units`) |

## Personal MCP Server (ChatGPT, Gemini, Muse, Claude)

`fit-cli` includes a provider-agnostic **Streamable HTTP MCP server** (`fit serve`) so your phone and desktop AI apps can query your personal Garmin database live — with hourly auto-sync and zero external auth services.

Install with the optional `[mcp]` extra:

```bash
uv tool install "git+https://github.com/jackmackle20/fit-cli.git[mcp]"
```

### Exposed MCP tools

* `get_overview` — last N days of sleep, RHR, Body Battery, stress, and recent workouts
* `list_activities` — filter by type/date or aggregate by `week` / `month` / `year`
* `get_activity_detail` — full activity stats + downsampled `.FIT` laps and HR/elevation/speed profile
* `get_daily_health` — daily summaries, sleep stages, weight, and VO2 max
* `query_sql` — read-only `SELECT` / `WITH` SQL over `garmin.db`
* `sync_now` — trigger an immediate incremental Garmin sync

### Deploy anywhere (Docker / Render / Fly.io / Railway / VPS / Cloudflare Tunnel)

The bundled [Dockerfile](Dockerfile) and [docker-compose.yml](docker-compose.yml) keep everything stateful in one `/data` volume (`garmin.db`, `fit/*.zip`, and `.mcp_auth.json`) and configure purely via environment variables:

| Env Var | Required | Description |
|---|---|---|
| `GARMIN_API_KEY` | Yes (for sync) | Your personal `GCDC_...` key |
| `FIT_MCP_PUBLIC_URL` | Yes (for OAuth) | Public HTTPS base URL, e.g. `https://fit.yourdomain.com` |
| `FIT_MCP_PASSWORD` | For OAuth 2.1 | Single-user passphrase for ChatGPT / Gemini / Claude login screen |
| `FIT_MCP_TOKEN` | For Bearer auth | Static secret for Meta Muse, scripts, or curl |
| `FIT_DATA_DIR` | Optional | Data directory (default `~/.garmin-cli`, `/data` in Docker) |
| `FIT_SYNC_INTERVAL_MINUTES` | Optional | Background sync interval in minutes (default `60`, `0` to disable) |

Mount a persistent volume at `/data` (4+ years of data + FIT zips is ~50–80 MB). Health checks live at `GET /healthz`.

### Connecting your AI apps (all private — no public directory publishing needed)

* **ChatGPT (Web + iOS):** Add `https://<your-domain>/mcp` in ChatGPT Web → Settings → Apps/Connectors (Developer Mode) and authorize with `FIT_MCP_PASSWORD`. Syncs to iOS automatically.
* **Gemini (Web + Mobile):** Add `https://<your-domain>/mcp` at `gemini.google.com` → Settings → Connected Apps → Add a custom app, and authorize with `FIT_MCP_PASSWORD`.
* **Meta Muse (Mobile / WhatsApp):** Tell Muse in chat to add a custom Streamable HTTP MCP connector at `https://<your-domain>/mcp` using Bearer auth, and enter `FIT_MCP_TOKEN` in Muse's Secure Credentials Store prompt.
* **Claude (Web + iOS):** Add `https://<your-domain>/mcp` in Claude Web → Settings → Connectors → Add custom connector.
* **Local desktop clients (zero hosting):** Run `fit serve --transport stdio` directly from Claude Desktop, Cursor, or Muse Code.

## Using with AI Agents

Because all data is cached locally in SQLite and exposed as JSON, coding agents (Claude Code, Codex, Gemini CLI, etc.) can run instant multi-year analyses using `fit raw query` and `fit raw fit`.

For Claude Code, install the bundled `/fit` skill:

```bash
fit install-skill
```

Then ask questions like:

```text
/fit how much zone 2 cycling did I do this month?
/fit what's my resting HR trend over the last 3 months?
/fit show me my HR curve from yesterday's run
```

## License

MIT
