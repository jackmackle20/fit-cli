from typing import Optional

import typer
from rich.table import Table

from fit_cli.db import get_connection, create_schema, list_sleep
from fit_cli.output import print_output, print_error

app = typer.Typer(help="Sleep data")


def _fmt_duration(seconds: Optional[int]) -> str:
    if not seconds:
        return "-"
    h, rem = divmod(seconds, 3600)
    m, _ = divmod(rem, 60)
    return f"{h}h {m}m"


@app.callback(invoke_without_command=True)
def sleep(
    from_date: Optional[str] = typer.Option(None, "--from", help="Start date (YYYY-MM-DD)"),
    to_date: Optional[str] = typer.Option(None, "--to", help="End date (YYYY-MM-DD)"),
    limit: int = typer.Option(14, "--limit", help="Max results"),
    json_: bool = typer.Option(False, "--json", help="Output as JSON"),
    db: Optional[str] = typer.Option(None, "--db", help="Path to SQLite DB"),
):
    conn = get_connection(db)
    create_schema(conn)

    rows = list_sleep(conn, from_date=from_date, to_date=to_date, limit=limit)

    if not rows:
        print_error("No sleep data found. Run `fit sync` first.", json_)
        return

    data = rows

    def rich_fn(d, c):
        table = Table(title="Sleep")
        table.add_column("Date")
        table.add_column("Duration", justify="right")
        table.add_column("Deep", justify="right")
        table.add_column("Light", justify="right")
        table.add_column("REM", justify="right")
        table.add_column("Awake", justify="right")
        table.add_column("Score", justify="right")

        for row in d:
            table.add_row(
                row["date"],
                _fmt_duration(row.get("duration_s")),
                _fmt_duration(row.get("deep_s")),
                _fmt_duration(row.get("light_s")),
                _fmt_duration(row.get("rem_s")),
                _fmt_duration(row.get("awake_s")),
                str(row.get("score") or "-"),
            )
        c.print(table)

    print_output(data, json_mode=json_, rich_fn=rich_fn)
