import typer

from fit_cli.config import set_email, save_config, load_config
from fit_cli.output import err_console

app = typer.Typer(help="First-time setup")


@app.callback(invoke_without_command=True)
def init(
    json_: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Set up Garmin CLI with your Garmin Connect credentials."""
    from fit_cli.client import login
    from fit_cli.output import print_output

    err_console.print("\n[bold]Garmin CLI Setup[/bold]\n")

    email = typer.prompt("Garmin Connect email")
    password = typer.prompt("Garmin Connect password", hide_input=True)

    err_console.print("\n[dim]Logging in to Garmin Connect...[/dim]")

    try:
        garmin = login(email, password)
    except Exception as e:
        from fit_cli.output import print_error
        print_error(f"Login failed: {e}", json_)
        return

    set_email(email)
    display_name = garmin.display_name
    err_console.print(f"[green]✓[/green] Logged in as [bold]{display_name}[/bold]")

    # Ask about units
    units = typer.prompt("Preferred units", default="metric", type=str)
    cfg = load_config()
    cfg["units"] = units
    save_config(cfg)

    data = {"email": email, "display_name": display_name, "units": units}

    def rich_fn(d, c):
        c.print(f"\n[green]✓[/green] Setup complete!")
        c.print(f"  Run [bold]fit sync[/bold] to fetch your data.")

    print_output(data, json_mode=json_, rich_fn=rich_fn)
