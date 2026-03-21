from importlib import resources
from pathlib import Path
from typing import Optional

import typer

from fit_cli.output import print_output, print_error

app = typer.Typer(help="Install the Claude Code fit skill")

SKILL_DEST = Path.home() / ".claude" / "commands" / "fit.md"


@app.callback(invoke_without_command=True)
def install_skill(
    json_: bool = typer.Option(False, "--json"),
):
    """Install the fit skill to ~/.claude/commands/ for use in Claude Code."""
    try:
        skill_source = resources.files("fit_cli") / "data" / "garmin-skill.md"
        content = skill_source.read_text(encoding="utf-8")
    except Exception as e:
        print_error(f"Could not read bundled skill file: {e}", json_)
        return

    SKILL_DEST.parent.mkdir(parents=True, exist_ok=True)
    SKILL_DEST.write_text(content)

    data = {"path": str(SKILL_DEST), "installed": True}

    def rich_fn(d, c):
        c.print(f"[green]✓[/green] Skill installed to [bold]{d['path']}[/bold]")
        c.print(f"\n  Use it in Claude Code:")
        c.print(f"  [dim]/fit how much zone 2 cycling did I do this month?[/dim]")
        c.print(f"  [dim]/fit what's my resting HR trend?[/dim]")

    print_output(data, json_mode=json_, rich_fn=rich_fn)
