"""The examples `henosis init` can scaffold, and the files each is made of.

Read at run time by `scaffold.templates` and at build time by
`hatch_build.py` — so it must stay stdlib-only. See PROJECT_STRUCTURE.md
§ `scaffold/`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

PROJECT_GITIGNORE = """\
data/
.henosis/
components/*.parquet
__pycache__/
"""


@dataclass(frozen=True)
class Example:
    slug: str
    """CLI name, e.g. `henosis init halcyon-basin`."""

    directory: str
    """Directory name under `examples/` (and `henosis/_examples/` once packaged)."""

    title: str
    summary: str
    """One line, shown by `henosis init --list`."""

    include: tuple[str, ...]
    """Glob patterns, relative to the example directory, naming every template
    file. Patterns rather than a directory copy: the example directories also
    hold generated data that must not be packaged."""

    seed_script: str | None = None
    """Run once after scaffolding, with the current interpreter, cwd = the new
    project."""

    docs: tuple[str, ...] = field(default_factory=tuple)
    """Files to point the user at on completion."""

    aliases: tuple[str, ...] = field(default_factory=tuple)
    """Former slugs still accepted by `by_slug`, so existing scripts and
    deployments keep working. Not listed anywhere."""


HALCYON_BASIN = Example(
    slug="halcyon-basin",
    directory="halcyon_basin",
    title="Halcyon Basin — upstream gas operation",
    summary="17 entity types · wells, pipelines, compressors · deferment + scheduling demo",
    include=(
        "README.md",
        "henosis.yaml",
        "legacy_fixtures.yaml",
        "canvas/*.json",
        "models/*.yaml",
        "components/*.py",
        "seed_demo.py",
        "glb_gen.py",
        "assets/photos/*",
    ),
    seed_script="seed_demo.py",
    docs=("README.md",),
    # Renamed in 0.4.1 when the demo became fully fictional; remove once the
    # hosted demo and docs use the new slug.
    aliases=("cooper-basin",),
)

ENERGY_DISTRIBUTOR = Example(
    slug="energy-distributor",
    directory="energy_distributor",
    title="Energy distributor — electricity distribution network",
    summary="10 entity types · substations, feeders, connection points · constraint + outage demo",
    include=(
        "README.md",
        "henosis.yaml",
        "canvas/*.json",
        "models/*.yaml",
        "components/*.py",
        "seed_demo.py",
        "glb_gen.py",
        "assets/photos/*",
    ),
    seed_script="seed_demo.py",
    docs=("README.md",),
)

AIRCRAFT_FLEET = Example(
    slug="aircraft-fleet",
    directory="aircraft_fleet",
    title="Aircraft fleet — regional turboprop availability",
    summary="11 entity types · aircraft, flights, crew · availability + disruption recovery demo",
    include=(
        "README.md",
        "henosis.yaml",
        "canvas/*.json",
        "models/*.yaml",
        "components/*.py",
        "seed_demo.py",
        "glb_gen.py",
        "glb_jet.py",
    ),
    seed_script="seed_demo.py",
    docs=("README.md",),
)

EXAMPLES: tuple[Example, ...] = (HALCYON_BASIN, ENERGY_DISTRIBUTOR, AIRCRAFT_FLEET)


def by_slug(slug: str) -> Example | None:
    """The example named `slug`, or None. Accepts the snake_case directory
    name and any former slug too."""
    normalized = slug.strip().replace("_", "-").lower()
    for example in EXAMPLES:
        if (
            normalized == example.slug
            or normalized == example.directory.replace("_", "-")
            or normalized in example.aliases
        ):
            return example
    return None
