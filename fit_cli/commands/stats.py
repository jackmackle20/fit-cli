from typing import Optional

import typer
from rich.table import Table

from fit_cli.db import get_connection, create_schema
from fit_cli.output import print_output, print_error

app = typer.Typer(help="Aggregate statistics")


@app.callback(invoke_without_command=True)
def stats(
    period: str = typer.Option("month", "--period", help="Grouping: week, month, year"),
    from_date: Optional[str] = typer.Option(None, "--from", help="Start date (YYYY-MM-DD)"),
    to_date: Optional[str] = typer.Option(None, "--to", help="End date (YYYY-MM-DD)"),
    json_: bool = typer.Option(False, "--json", help="Output as JSON"),
    db: Optional[str] = typer.Option(None, "--db", help="Path to SQLite DB"),
):
    conn = get_connection(db)
    create_schema(conn)

    # Build date grouping expression
    if period == "week":
        group_expr = "strftime('%Y-W%W', date)"
    elif period == "year":
        group_expr = "strftime('%Y', date)"
    else:
        group_expr = "strftime('%Y-%m', date)"

    where = ["1=1"]
    params: list = []
    if from_date:
        where.append("date>=?")
        params.append(from_date)
    if to_date:
        where.append("date<=?")
        params.append(to_date)

    sql = f"""
        SELECT
            {group_expr} as period,
            COUNT(*) as days,
            ROUND(AVG(steps)) as avg_steps,
            ROUND(AVG(resting_hr), 1) as avg_resting_hr,
            ROUND(AVG(avg_stress), 1) as avg_stress,
            ROUND(AVG(sleep_duration_s)) as avg_sleep_s,
            ROUND(AVG(sleep_score), 1) as avg_sleep_score,
            ROUND(AVG(body_battery_high), 1) as avg_bb_high,
            ROUND(AVG(hrv_value), 1) as avg_hrv
        FROM daily_summary
        WHERE {' AND '.join(where)}
        GROUP BY {group_expr}
        ORDER BY period DESC
    """

    rows = conn.execute(sql, params).fetchall()
    if not rows:
        print_error("No data found. Run `fit sync` first.", json_)
        return

    data = [dict(r) for r in rows]

    def _fmt_sleep(seconds):
        if not seconds:
            return "-"
        h, rem = divmod(int(seconds), 3600)
        m, _ = divmod(rem, 60)
        return f"{h}h {m}m"

    def rich_fn(d, c):
        table = Table(title=f"Stats by {period}")
        table.add_column("Period")
        table.add_column("Days", justify="right")
        table.add_column("Avg Steps", justify="right")
        table.add_column("Avg RHR", justify="right")
        table.add_column("Avg Stress", justify="right")
        table.add_column("Avg Sleep", justify="right")
        table.add_column("Sleep Score", justify="right")
        table.add_column("Avg BB High", justify="right")
        table.add_column("Avg HRV", justify="right")

        for row in d:
            table.add_row(
                row["period"],
                str(row["days"]),
                str(int(row["avg_steps"])) if row.get("avg_steps") else "-",
                str(row["avg_resting_hr"]) if row.get("avg_resting_hr") else "-",
                str(row["avg_stress"]) if row.get("avg_stress") else "-",
                _fmt_sleep(row.get("avg_sleep_s")),
                str(row["avg_sleep_score"]) if row.get("avg_sleep_score") else "-",
                str(row["avg_bb_high"]) if row.get("avg_bb_high") else "-",
                str(row["avg_hrv"]) if row.get("avg_hrv") else "-",
            )
        c.print(table)

    print_output(data, json_mode=json_, rich_fn=rich_fn)
