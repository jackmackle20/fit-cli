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
from fit_cli.commands import serve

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
app.add_typer(serve.app, name="serve")


@app.callback()
def main_callback(ctx: typer.Context):
    """Auto-trigger init on first sync (local read commands don't require auth)."""
    import sys

    if "--help" in sys.argv:
        return
    cmd = ctx.invoked_subcommand
    if cmd == "sync" and "--reparse" not in sys.argv:
        from fit_cli.config import is_initialized

        if not is_initialized():
            from fit_cli.output import err_console

            err_console.print("[yellow]First time? Running setup...[/yellow]\n")
            from fit_cli.commands.init import init

            ctx.invoke(init, api_key=None, units=None, json_=False)
            err_console.print()


if __name__ == "__main__":
    app()
