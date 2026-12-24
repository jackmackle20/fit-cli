import io
import json
import zipfile
from typing import Optional

import typer

from fit_cli.config import FIT_DIR
from fit_cli.db import get_connection, create_schema
from fit_cli.output import print_error

app = typer.Typer(help="Access raw data")


@app.command("activity")
def raw_activity(
    garmin_id: int = typer.Argument(..., help="Activity Garmin ID"),
    db: Optional[str] = typer.Option(None, "--db", help="Path to SQLite DB"),
):
    """Dump raw JSON for an activity (the Garmin API summary response)."""
    conn = get_connection(db)
    create_schema(conn)

    row = conn.execute(
        "SELECT raw_json FROM activities WHERE garmin_id=?", (garmin_id,)
    ).fetchone()

    if not row or not row["raw_json"]:
        print_error(f"No raw data for activity {garmin_id}.")
        return

    print(json.dumps(json.loads(row["raw_json"]), indent=2))


@app.command("fit")
def raw_fit(
    garmin_id: int = typer.Argument(..., help="Activity Garmin ID"),
):
    """Parse and dump a FIT file as JSON (downloads lazily from Garmin if not cached)."""
    fit_path = FIT_DIR / f"{garmin_id}.zip"
    if not fit_path.exists():
        from fit_cli.client import download_fit, get_client

        client = get_client()
        if client:
            fit_data = download_fit(client, garmin_id)
            if fit_data:
                FIT_DIR.mkdir(parents=True, exist_ok=True)
                fit_path.write_bytes(fit_data)

    if not fit_path.exists():
        print_error(f"No FIT file for activity {garmin_id}. Run `fit sync` first.")
        return

    try:
        from fitparse import FitFile
    except ImportError:
        print_error("fitparse not installed. Run: pip install fitparse")
        return

    # Extract .fit from the zip
    with zipfile.ZipFile(fit_path) as zf:
        fit_names = [n for n in zf.namelist() if n.endswith(".fit")]
        if not fit_names:
            print_error(f"No .fit file found in {fit_path}.")
            return
        fit_bytes = zf.read(fit_names[0])

    # Parse the FIT file
    fitfile = FitFile(io.BytesIO(fit_bytes))

    records = []
    for record in fitfile.get_messages():
        entry = {"type": record.name}
        for field in record.fields:
            val = field.value
            # Convert non-serializable types to string
            if isinstance(val, bytes):
                continue
            if hasattr(val, "isoformat"):
                val = val.isoformat()
            entry[field.name] = val
        records.append(entry)

    print(json.dumps(records, indent=2, default=str))


@app.command("day")
def raw_day(
    date: str = typer.Argument(..., help="Date (YYYY-MM-DD)"),
    db: Optional[str] = typer.Option(None, "--db", help="Path to SQLite DB"),
):
    """Dump raw JSON for a day's health data."""
    conn = get_connection(db)
    create_schema(conn)

    row = conn.execute(
        "SELECT raw_json FROM daily_summary WHERE date=?", (date,)
    ).fetchone()

    if not row or not row["raw_json"]:
        print_error(f"No raw data for {date}.")
        return

    print(json.dumps(json.loads(row["raw_json"]), indent=2))


@app.command("query")
def raw_query(
    sql: str = typer.Argument(..., help="SQL query to run against the database"),
    db: Optional[str] = typer.Option(None, "--db", help="Path to SQLite DB"),
):
    """Run a read-only SQL query and output results as JSON."""
    conn = get_connection(db)
    create_schema(conn)

    stripped = sql.strip().upper()
    if not stripped.startswith("SELECT"):
        print_error("Only SELECT queries are allowed.")
        return

    try:
        rows = conn.execute(sql).fetchall()
        data = [dict(r) for r in rows]
        print(json.dumps(data, indent=2))
    except Exception as e:
        print_error(f"Query failed: {e}")
