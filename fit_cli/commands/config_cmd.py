import typer

from fit_cli.config import load_config, save_config
from fit_cli.output import print_output

app = typer.Typer(help="View and modify configuration")


@app.command("show")
def show(
    json_: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Show current configuration."""
    cfg = load_config()

    def rich_fn(d, c):
        c.print("\n[bold]Configuration[/bold]")
        for k, v in d.items():
            c.print(f"  {k}: {v}")
        c.print()

    print_output(cfg, json_mode=json_, rich_fn=rich_fn)


@app.command("set")
def set_value(
    key: str = typer.Argument(..., help="Config key (email, units)"),
    value: str = typer.Argument(..., help="Config value"),
):
    """Set a configuration value."""
    cfg = load_config()
    cfg[key] = value
    save_config(cfg)
    typer.echo(f"Set {key} = {value}")
