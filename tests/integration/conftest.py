from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _demo_project import compile_demo, write_demo_project

EXAMPLES_DIR = Path(__file__).parent.parent.parent / "examples"

# Bounds the seed subprocess so a wedged seed fails the run instead of hanging it.
SEED_TIMEOUT_SECONDS = 600


@pytest.fixture
def demo_dir(tmp_path: Path) -> Path:
    """A small, self-contained henosis project with a fixed sqlite dataset —
    the dedicated fixture for milestone integration tests, so they assert
    against stable known values instead of the mutable halcyon_basin example.
    Compiled and ready to open with HenosisEngine / serve. See _demo_project.py.
    """
    project_dir = tmp_path / "demo"
    write_demo_project(project_dir)
    compile_demo(project_dir)
    # Materialize the graph edge index so inbound (graph-backed) relationship
    # tests have deterministic data.
    from henosis.engine.engine import HenosisEngine

    with HenosisEngine(project_dir, read_only=False) as eng:
        eng.sync()
    return project_dir


@pytest.fixture(scope="session")
def _halcyon_basin_master(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Copies examples/halcyon_basin and runs seed_demo.py there ONCE per
    session, so the suite never depends on or mutates the checked-in example
    tree (data/ is gitignored and regenerated here). Seeding takes ~25s —
    `halcyon_basin_dir` hands each test a copy rather than re-running it.
    """
    master = tmp_path_factory.mktemp("halcyon_basin_seed") / "halcyon_basin"
    shutil.copytree(
        EXAMPLES_DIR / "halcyon_basin",
        master,
        ignore=shutil.ignore_patterns("data", "__pycache__"),
    )
    subprocess.run(
        [sys.executable, "seed_demo.py"],
        cwd=master,
        check=True,
        capture_output=True,
        text=True,
        timeout=SEED_TIMEOUT_SECONDS,
    )
    return master


@pytest.fixture
def halcyon_basin_dir(tmp_path: Path, _halcyon_basin_master: Path) -> Path:
    """A per-test copy of the seeded example. Tests compile into the project
    (and actions write component stores), so each gets its own tree.
    """
    dest = tmp_path / "halcyon_basin"
    shutil.copytree(_halcyon_basin_master, dest)
    return dest
