"""Root CLI app — registers the henosis subcommands."""

from __future__ import annotations

import typer

from henosis.cli.cmd_compile import compile_command
from henosis.cli.cmd_explorer import explorer_command
from henosis.cli.cmd_export import export_command
from henosis.cli.cmd_graph import graph_command
from henosis.cli.cmd_init import init_command
from henosis.cli.cmd_serve import serve_command
from henosis.cli.cmd_sync import sync_command
from henosis.cli.cmd_validate import validate_command
from henosis.ontology.store import StoreLockedError

app = typer.Typer(name="henosis", no_args_is_help=True, add_completion=False)


# Empty body, deliberately: Typer collapses to a flat single-command CLI when
# only one subcommand is registered. This callback forces group mode so the
# subcommands are always addressed as `henosis <command>`. Only the first line
# of the docstring is help text — the rest would print in `henosis --help`.
@app.callback()
def _root() -> None:
    """henosis — an open-source asset intelligence context framework."""


app.command("init")(init_command)
app.command("validate")(validate_command)
app.command("compile")(compile_command)
app.command("sync")(sync_command)
app.command("graph")(graph_command)
app.command("serve")(serve_command)
app.command("explorer")(explorer_command)
app.command("export")(export_command)


def main() -> None:
    try:
        app()
    except StoreLockedError as exc:
        # Actionable on its own — a traceback adds nothing.
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
