from typing import Optional

import typer
from rich.panel import Panel
from rich.table import Table

from fit_cli.db import get_connection, create_schema, list_daily_summaries
from fit_cli.output import print_output, print_error

app = typer.Typer(help="Daily health summary")


def _fmt_duration(seconds: Optional[int]) -> str:
    if not seconds:
        return "-"
    h, rem = divmod(seconds, 3600)
    m, _ = divmod(rem, 60)
    return f"{h}h {m}m"


@app.callback(invoke_without_command=True)
def summary(
    date_arg: Optional[str] = typer.Argument(None, help="Date (YYYY-MM-DD, default: latest)"),
    from_date: Optional[str] = typer.Option(None, "--from", help="Start date"),
    to_date: Optional[str] = typer.Option(None, "--to", help="End date"),
    json_: bool = typer.Option(False, "--json", help="Output as JSON"),
    db: Optional[str] = typer.Option(None, "--db", help="Path to SQLite DB"),
):
    conn = get_connection(db)
    create_schema(conn)

    if date_arg:
        rows = list_daily_summaries(conn, from_date=date_arg, to_date=date_arg, limit=1)
    elif from_date or to_date:
        rows = list_daily_summaries(conn, from_date=from_date, to_date=to_date, limit=30)
    else:
        rows = list_daily_summaries(conn, limit=1)

    if not rows:
        print_error("No daily data found. Run `fit sync` first.", json_)
        return

    if len(rows) == 1:
        data = rows[0]

        def rich_fn(d, c):
            lines = []
            lines.append(f"Steps         : [bold]{d.get('steps') or '-'}[/bold]")
            lines.append(f"Distance      : {round(d.get('distance_m', 0) / 1000, 2) if d.get('distance_m') else '-'} km")
            lines.append(f"Calories      : {d.get('calories_total') or '-'} ({d.get('calories_active') or '-'} active)")
            lines.append(f"Floors        : {d.get('floors_climbed') or '-'}")
            lines.append(f"Intensity Min : {d.get('intensity_minutes') or '-'}")
            lines.append(f"")
            lines.append(f"Resting HR    : {d.get('resting_hr') or '-'}")
            lines.append(f"Avg HR        : {d.get('avg_hr') or '-'}")
            lines.append(f"Max HR        : {d.get('max_hr') or '-'}")
            lines.append(f"")
            lines.append(f"Avg Stress    : {d.get('avg_stress') or '-'}")
            lines.append(f"Max Stress    : {d.get('max_stress') or '-'}")
            lines.append(f"Body Battery  : {d.get('body_battery_low') or '-'} → {d.get('body_battery_high') or '-'}")
            lines.append(f"")
            lines.append(f"Sleep         : {_fmt_duration(d.get('sleep_duration_s'))}")
            lines.append(f"Sleep Score   : {d.get('sleep_score') or '-'}")
            lines.append(f"HRV           : {d.get('hrv_value') or '-'}")
            if d.get("vo2_max") is not None:
                lines.append(f"VO2 Max       : {d.get('vo2_max')}")

            panel = Panel("\n".join(lines), title=f"Daily Summary — {d.get('date')}", border_style="blue")
            c.print(panel)

        print_output(data, json_mode=json_, rich_fn=rich_fn)
    else:
        data = rows

        def rich_fn(d, c):
            table = Table(title="Daily Summaries")
            table.add_column("Date")
            table.add_column("Steps", justify="right")
            table.add_column("Cal", justify="right")
            table.add_column("RHR", justify="right")
            table.add_column("Stress", justify="right")
            table.add_column("BB", justify="right")
            table.add_column("Sleep", justify="right")
            table.add_column("Score", justify="right")

            for row in d:
                bb = f"{row.get('body_battery_low') or '?'}-{row.get('body_battery_high') or '?'}" if row.get("body_battery_high") else "-"
                table.add_row(
                    row["date"],
                    str(row.get("steps") or "-"),
                    str(row.get("calories_total") or "-"),
                    str(row.get("resting_hr") or "-"),
                    str(row.get("avg_stress") or "-"),
                    bb,
                    _fmt_duration(row.get("sleep_duration_s")),
                    str(row.get("sleep_score") or "-"),
                )
            c.print(table)

        print_output(data, json_mode=json_, rich_fn=rich_fn)
