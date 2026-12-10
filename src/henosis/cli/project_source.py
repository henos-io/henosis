"""Find the project a serving command runs on: a directory, or a bundled example built once."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import typer

from henosis.scaffold.catalog import EXAMPLES, by_slug

PROJECT_FILE = "henosis.yaml"


def examples_home() -> Path:
    """Where built examples are kept: $HENOSIS_HOME/examples, else ~/.cache/henosis/examples."""
    home = os.environ.get("HENOSIS_HOME")
    base = (
        Path(home)
        if home
        else Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "henosis"
    )
    return base / "examples"


def _ready(dest: Path) -> bool:
    return (dest / PROJECT_FILE).exists()


def _build(slug: str, dest: Path) -> None:
    """Build the example in a temp dir, then publish it with one rename."""
    from henosis.cli.cmd_init import init_command

    build = Path(tempfile.mkdtemp(prefix=f".{slug}-", dir=dest.parent))
    try:
        init_command(
            example=slug,
            destination=build / slug,
            list_examples=False,
            force=False,
            seed=True,
            compile_project=True,
            sync_graph=True,
        )
        try:
            (build / slug).rename(dest)
        except OSError:
            if not _ready(dest):
                raise
    finally:
        shutil.rmtree(build, ignore_errors=True)


def _alive(pid: int) -> bool:
    if os.name == "nt":
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def example_project(slug: str) -> Path:
    """The built example `slug`, building it on first use.

    The build runs detached, so a client that times out the first start doesn't
    restart it from scratch: the build finishes and the next start is instant."""
    example = by_slug(slug)
    if example is None:
        known = ", ".join(e.slug for e in EXAMPLES)
        raise typer.BadParameter(f"unknown example {slug!r}; known examples: {known}")
    # Canonical slug: a former slug must not reuse a build cached under its old name.
    slug = example.slug
    dest = examples_home() / slug
    if _ready(dest):
        return dest

    dest.parent.mkdir(parents=True, exist_ok=True)
    log = dest.parent / f".{slug}.log"
    pidfile = dest.parent / f".{slug}.pid"
    child: subprocess.Popen[bytes] | None = None
    pid = int(pidfile.read_text(encoding="utf-8")) if pidfile.exists() else None
    if pid is not None and _alive(pid):
        typer.echo(f"waiting for the {slug} example to finish building (log: {log})", err=True)
    else:
        with log.open("w", encoding="utf-8") as out:
            child = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
                [sys.executable, "-m", "henosis.cli.project_source", slug, str(dest)],
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        pid = child.pid
        pidfile.write_text(str(pid))
        typer.echo(
            f"building the {slug} example in {dest} (first run only, under a minute; log: {log})",
            err=True,
        )

    def running() -> bool:
        return child.poll() is None if child is not None else _alive(pid)

    while not _ready(dest):
        if not running():
            if _ready(dest):
                break
            tail = log.read_text(encoding="utf-8")[-1500:] if log.exists() else ""
            typer.secho(
                f"building the {slug} example failed:\n{tail}", fg=typer.colors.RED, err=True
            )
            raise typer.Exit(code=1)
        time.sleep(0.5)
    pidfile.unlink(missing_ok=True)
    return dest


def resolve_project(project: Path, example: str | None, command: str) -> Path:
    """The project directory to serve, or a clear exit when there isn't one."""
    if example is not None:
        if project != Path("."):
            raise typer.BadParameter("use --project or --example, not both")
        return example_project(example)
    if (project / PROJECT_FILE).exists():
        return project
    typer.secho(
        f"no henosis project in {project.resolve()} (no {PROJECT_FILE})",
        fg=typer.colors.RED,
        err=True,
    )
    typer.echo(
        f"  try the example:  henosis {command} --example oil-gas\n"
        f"  or create one:    henosis init oil-gas && henosis {command} -p oil-gas",
        err=True,
    )
    raise typer.Exit(code=1)


if __name__ == "__main__":
    _build(sys.argv[1], Path(sys.argv[2]))
