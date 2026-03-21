import typer

from fit_cli.commands import init
from fit_cli.commands import config_cmd
from fit_cli.commands import sync
from fit_cli.commands import activities
from fit_cli.commands import summary
from fit_cli.commands import sleep_cmd
from fit_cli.commands import weight
from fit_cli.commands import stats
from fit_cli.commands import raw
from fit_cli.commands import skill

app = typer.Typer(
    name="fit",
    help="Garmin Connect data fetcher, cache, and analyzer.",
    no_args_is_help=True,
)

app.add_typer(init.app, name="init")
app.add_typer(config_cmd.app, name="config")
app.add_typer(sync.app, name="sync")
app.add_typer(activities.app, name="activities")
app.add_typer(summary.app, name="summary")
app.add_typer(sleep_cmd.app, name="sleep")
app.add_typer(weight.app, name="weight")
app.add_typer(stats.app, name="stats")
app.add_typer(raw.app, name="raw")
app.add_typer(skill.app, name="install-skill")


@app.callback()
def main_callback(ctx: typer.Context):
    """Auto-trigger init on first run (unless already running init or config)."""
    from fit_cli.config import is_initialized
    cmd = ctx.invoked_subcommand
    if "--help" in (ctx.params.get("help", False),) or any("--help" in a for a in (ctx.args or [])):
        return
    import sys
    if "--help" in sys.argv:
        return
    if cmd not in ("init", "config", None) and not is_initialized():
        from fit_cli.output import err_console
        err_console.print("[yellow]First time? Running setup...[/yellow]\n")
        from fit_cli.commands.init import init
        ctx.invoke(init)
        err_console.print()


if __name__ == "__main__":
    app()
