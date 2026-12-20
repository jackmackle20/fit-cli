import typer

from fit_cli.config import get_api_key_source, load_config, save_config
from fit_cli.output import print_output

app = typer.Typer(help="View and modify configuration")


@app.command("show")
def show(
    json_: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Show current configuration."""
    cfg = load_config()
    source = get_api_key_source()
    data = {
        **cfg,
        "api_key": f"configured ({source})" if source else "not set",
    }

    def rich_fn(d, c):
        c.print("\n[bold]Configuration[/bold]")
        for k, v in d.items():
            c.print(f"  {k}: {v}")
        c.print()

    print_output(data, json_mode=json_, rich_fn=rich_fn)


@app.command("set")
def set_value(
    key: str = typer.Argument(..., help="Config key (units, display_name)"),
    value: str = typer.Argument(..., help="Config value"),
):
    """Set a configuration value."""
    cfg = load_config()
    cfg[key] = value
    save_config(cfg)
    typer.echo(f"Set {key} = {value}")
