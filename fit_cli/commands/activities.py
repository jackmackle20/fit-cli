from typing import Optional

import typer
from rich.table import Table

from fit_cli.db import get_connection, create_schema, list_activities, get_activity, aggregate_activities
from fit_cli.output import print_output, print_error

app = typer.Typer(help="Browse and aggregate activities")


def _fmt_duration(seconds: Optional[float]) -> str:
    if not seconds:
        return "-"
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def _fmt_hm(seconds: Optional[float]) -> str:
    """Format as h:mm for aggregated totals."""
    if not seconds:
        return "0:00"
    h, rem = divmod(int(seconds), 3600)
    m, _ = divmod(rem, 60)
    return f"{h}:{m:02d}"


def _fmt_distance(meters: Optional[float]) -> str:
    if not meters:
        return "-"
    return f"{meters / 1000:.2f} km"


def _fmt_speed(mps: Optional[float]) -> str:
    if not mps:
        return "-"
    return f"{mps * 3.6:.1f} km/h"


def _fmt_elevation(meters: Optional[float]) -> str:
    if meters is None:
        return "-"
    return f"{meters:.0f} m"


def _fmt_temp(celsius: Optional[float]) -> str:
    if celsius is None:
        return "-"
    return f"{celsius:.0f}°C"


@app.command("list")
def list_cmd(
    from_date: Optional[str] = typer.Option(None, "--from", help="Start date (YYYY-MM-DD)"),
    to_date: Optional[str] = typer.Option(None, "--to", help="End date (YYYY-MM-DD)"),
    activity_type: Optional[str] = typer.Option(None, "--type", help="Activity type (running, cycling, etc.)"),
    group_by: Optional[str] = typer.Option(None, "--group-by", help="Aggregate by: week, month, year"),
    limit: int = typer.Option(20, "--limit", help="Max results"),
    offset: int = typer.Option(0, "--offset", help="Skip N results"),
    json_: bool = typer.Option(False, "--json", help="Output as JSON"),
    db: Optional[str] = typer.Option(None, "--db", help="Path to SQLite DB"),
):
    """List activities, or aggregate them with --group-by."""
    conn = get_connection(db)
    create_schema(conn)

    if group_by:
        rows = aggregate_activities(
            conn,
            group_by=group_by,
            from_date=from_date,
            to_date=to_date,
            activity_type=activity_type,
        )
        if not rows:
            print_error("No activities found. Run `fit sync` first.", json_)
            return

        type_label = activity_type or "all"

        def rich_fn(d, c):
            table = Table(title=f"Activities ({type_label}) by {group_by}")
            table.add_column("Period")
            table.add_column("#", justify="right", style="dim")
            table.add_column("Time", justify="right")
            table.add_column("Distance", justify="right")
            table.add_column("Avg Spd", justify="right")
            table.add_column("Elev+", justify="right")
            table.add_column("Elev-", justify="right")
            table.add_column("Avg HR", justify="right")
            table.add_column("Cal", justify="right")
            table.add_column("Z1", justify="right")
            table.add_column("Z2", justify="right")
            table.add_column("Z3", justify="right")
            table.add_column("Z4", justify="right")
            table.add_column("Z5", justify="right")

            for row in d:
                table.add_row(
                    row["period"],
                    str(row["count"]),
                    _fmt_hm(row.get("total_duration_s")),
                    _fmt_distance(row.get("total_distance_m")),
                    _fmt_speed(row.get("avg_speed")),
                    _fmt_elevation(row.get("total_elevation_gain")),
                    _fmt_elevation(row.get("total_elevation_loss")),
                    str(int(row["avg_hr"])) if row.get("avg_hr") else "-",
                    str(int(row["total_calories"])) if row.get("total_calories") else "-",
                    _fmt_hm(row.get("zone1_s")),
                    _fmt_hm(row.get("zone2_s")),
                    _fmt_hm(row.get("zone3_s")),
                    _fmt_hm(row.get("zone4_s")),
                    _fmt_hm(row.get("zone5_s")),
                )
            c.print(table)

        print_output(rows, json_mode=json_, rich_fn=rich_fn)
        return

    # Regular list mode
    rows = list_activities(
        conn,
        from_date=from_date,
        to_date=to_date,
        activity_type=activity_type,
        limit=limit,
        offset=offset,
    )

    if not rows:
        print_error("No activities found. Run `fit sync` first.", json_)
        return

    def rich_fn(d, c):
        table = Table(title="Activities")
        table.add_column("ID", style="dim")
        table.add_column("Date")
        table.add_column("Type")
        table.add_column("Name")
        table.add_column("Duration", justify="right")
        table.add_column("Distance", justify="right")
        table.add_column("Avg HR", justify="right")
        table.add_column("Cal", justify="right")

        for row in d:
            table.add_row(
                str(row["garmin_id"]),
                row.get("date") or "-",
                row.get("activity_type") or "-",
                row.get("name") or "-",
                _fmt_duration(row.get("duration_s")),
                _fmt_distance(row.get("distance_m")),
                str(row["avg_hr"]) if row.get("avg_hr") else "-",
                str(int(row["calories"])) if row.get("calories") else "-",
            )
        c.print(table)

    print_output(rows, json_mode=json_, rich_fn=rich_fn)


@app.command("show")
def show_cmd(
    garmin_id: int = typer.Argument(..., help="Activity Garmin ID"),
    json_: bool = typer.Option(False, "--json", help="Output as JSON"),
    db: Optional[str] = typer.Option(None, "--db", help="Path to SQLite DB"),
):
    """Show full details of an activity."""
    conn = get_connection(db)
    create_schema(conn)

    row = get_activity(conn, garmin_id)
    if not row:
        print_error(f"Activity {garmin_id} not found.", json_)
        return

    def rich_fn(d, c):
        c.print(f"\n[bold]{d.get('name') or 'Activity'}[/bold]  ({d.get('activity_type') or 'unknown'})")
        c.print(f"  Date         : {d.get('date') or '-'}")
        if d.get("location_name"):
            c.print(f"  Location     : {d['location_name']}")
        c.print()

        # Timing
        c.print(f"  [bold]Timing[/bold]")
        c.print(f"    Duration     : {_fmt_duration(d.get('duration_s'))}")
        c.print(f"    Elapsed      : {_fmt_duration(d.get('elapsed_duration_s'))}")
        c.print(f"    Moving       : {_fmt_duration(d.get('moving_duration_s'))}")
        if d.get("lap_count"):
            c.print(f"    Laps         : {d['lap_count']}")
        c.print()

        # Distance & Speed
        c.print(f"  [bold]Distance & Speed[/bold]")
        c.print(f"    Distance     : {_fmt_distance(d.get('distance_m'))}")
        c.print(f"    Avg Speed    : {_fmt_speed(d.get('avg_speed'))}")
        c.print(f"    Max Speed    : {_fmt_speed(d.get('max_speed'))}")
        c.print()

        # Elevation
        has_elev = any(d.get(k) is not None for k in ["elevation_gain", "elevation_loss", "min_elevation", "max_elevation"])
        if has_elev:
            c.print(f"  [bold]Elevation[/bold]")
            c.print(f"    Gain         : {_fmt_elevation(d.get('elevation_gain'))}")
            c.print(f"    Loss         : {_fmt_elevation(d.get('elevation_loss'))}")
            c.print(f"    Min / Max    : {_fmt_elevation(d.get('min_elevation'))} / {_fmt_elevation(d.get('max_elevation'))}")
            c.print(f"    Avg          : {_fmt_elevation(d.get('avg_elevation'))}")
            if d.get("max_vertical_speed") is not None:
                c.print(f"    Max Vert Spd : {d['max_vertical_speed']:.1f} m/s")
            c.print()

        # Heart Rate
        c.print(f"  [bold]Heart Rate[/bold]")
        c.print(f"    Avg HR       : {d.get('avg_hr') or '-'}")
        c.print(f"    Max HR       : {d.get('max_hr') or '-'}")

        # Zone breakdown
        has_zones = any(d.get(f"zone{i}_s") for i in range(1, 6))
        if has_zones:
            c.print(f"    Zones:")
            for i in range(1, 6):
                secs = d.get(f"zone{i}_s")
                if secs is not None:
                    c.print(f"      Z{i}: {_fmt_hm(secs)}")
        c.print()

        # Calories
        c.print(f"  [bold]Calories[/bold]")
        c.print(f"    Total        : {int(d['calories']) if d.get('calories') else '-'}")
        c.print(f"    BMR          : {int(d['bmr_calories']) if d.get('bmr_calories') else '-'}")

        # Temperature
        if d.get("min_temperature") is not None or d.get("max_temperature") is not None:
            c.print()
            c.print(f"  [bold]Temperature[/bold]")
            c.print(f"    Min / Max    : {_fmt_temp(d.get('min_temperature'))} / {_fmt_temp(d.get('max_temperature'))}")

    print_output(row, json_mode=json_, rich_fn=rich_fn)
