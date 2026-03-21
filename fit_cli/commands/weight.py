from typing import Optional

import typer
from rich.table import Table

from fit_cli.db import get_connection, create_schema, list_weight
from fit_cli.output import print_output, print_error

app = typer.Typer(help="Weight and body composition")


@app.callback(invoke_without_command=True)
def weight(
    from_date: Optional[str] = typer.Option(None, "--from", help="Start date (YYYY-MM-DD)"),
    to_date: Optional[str] = typer.Option(None, "--to", help="End date (YYYY-MM-DD)"),
    limit: int = typer.Option(14, "--limit", help="Max results"),
    json_: bool = typer.Option(False, "--json", help="Output as JSON"),
    db: Optional[str] = typer.Option(None, "--db", help="Path to SQLite DB"),
):
    conn = get_connection(db)
    create_schema(conn)

    rows = list_weight(conn, from_date=from_date, to_date=to_date, limit=limit)

    if not rows:
        print_error("No weight data found. Run `fit sync` first.", json_)
        return

    data = rows

    def rich_fn(d, c):
        table = Table(title="Weight")
        table.add_column("Date")
        table.add_column("Weight (kg)", justify="right")
        table.add_column("BMI", justify="right")
        table.add_column("Body Fat %", justify="right")
        table.add_column("Muscle (kg)", justify="right")

        for row in d:
            table.add_row(
                row["date"],
                f"{row['weight_kg']:.1f}" if row.get("weight_kg") else "-",
                f"{row['bmi']:.1f}" if row.get("bmi") else "-",
                f"{row['body_fat_pct']:.1f}" if row.get("body_fat_pct") else "-",
                f"{row['muscle_mass_kg']:.1f}" if row.get("muscle_mass_kg") else "-",
            )
        c.print(table)

    print_output(data, json_mode=json_, rich_fn=rich_fn)
