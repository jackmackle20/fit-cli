import os
from typing import Optional

import typer

from fit_cli.config import ENV_API_KEY, load_config, save_config, set_display_name
from fit_cli.output import err_console

app = typer.Typer(help="First-time setup")


@app.callback(invoke_without_command=True)
def init(
    api_key: Optional[str] = typer.Option(
        None,
        "--api-key",
        help="Garmin Connect Personal API key (GCDC_...)",
    ),
    units: Optional[str] = typer.Option(
        None,
        "--units",
        help="Preferred units (metric or imperial)",
    ),
    json_: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Set up fit-cli with your Garmin Connect Personal API key."""
    from fit_cli.client import GarminAPIError, GarminAuthError, authenticate
    from fit_cli.output import print_error, print_output

    if not json_:
        err_console.print("\n[bold]fit-cli Setup (Garmin Connect Personal API)[/bold]\n")
        err_console.print(
            "[dim]Generate a key at Garmin Connect Web → Profile & Account → "
            "Settings → Personal API Key.[/dim]\n"
        )

    if not api_key:
        env_key = os.environ.get(ENV_API_KEY, "").strip()
        if env_key and not json_:
            use_env = typer.confirm(
                f"Found {ENV_API_KEY} in environment. Store it in keyring?",
                default=True,
            )
            if use_env:
                api_key = env_key
        if not api_key:
            api_key = typer.prompt("Garmin Personal API key (GCDC_...)", hide_input=True)

    api_key = api_key.strip()
    if not api_key:
        print_error("API key cannot be empty.", json_)
        return

    if not api_key.startswith("GCDC_") and not json_:
        err_console.print(
            "[yellow]Warning:[/yellow] Garmin Personal API keys normally start with 'GCDC_'."
        )

    if not json_:
        err_console.print("\n[dim]Verifying Personal API key with Garmin Connect...[/dim]")

    try:
        _, settings = authenticate(api_key)
    except (GarminAuthError, GarminAPIError) as e:
        print_error(f"Authentication failed: {e}", json_)
        return
    except Exception as e:
        print_error(f"Authentication failed: {e}", json_)
        return

    display_name = settings.get("displayName") or "Garmin User"
    set_display_name(display_name)
    if not json_:
        err_console.print(f"[green]✓[/green] Authenticated ([bold]{display_name}[/bold])")

    garmin_units = settings.get("measurementSystem")
    default_units = "imperial" if garmin_units and "statute" in garmin_units.lower() else "metric"

    if not units:
        if json_:
            units = default_units
        else:
            units = typer.prompt("Preferred units (metric/imperial)", default=default_units, type=str)

    cfg = load_config()
    cfg["units"] = units
    save_config(cfg)

    data = {"display_name": display_name, "units": units, "auth": "personal_api_key"}

    def rich_fn(d, c):
        c.print("\n[green]✓[/green] Setup complete! Key stored in system keyring.")
        c.print("  Run [bold]fit sync[/bold] to fetch your data.")

    print_output(data, json_mode=json_, rich_fn=rich_fn)
