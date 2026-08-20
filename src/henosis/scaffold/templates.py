"""Finding example templates and copying them into a new project."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from henosis.scaffold.catalog import PROJECT_GITIGNORE, Example

PACKAGED_EXAMPLES_DIR = "_examples"

_PACKAGE_ROOT = Path(__file__).resolve().parent.parent          # …/src/henosis
_REPO_EXAMPLES = _PACKAGE_ROOT.parent.parent / "examples"       # …/<repo>/examples


class TemplateNotFound(FileNotFoundError):
    """The example's template files are not present in this installation."""


@dataclass(frozen=True)
class ScaffoldResult:
    project_dir: Path
    files: tuple[Path, ...]
    """Paths written, relative to `project_dir`."""


def template_root(example: Example) -> Path:
    """The packaged templates if present, else the repo's `examples/` — so an
    installed henosis never reaches outside its own package."""
    packaged = _PACKAGE_ROOT / PACKAGED_EXAMPLES_DIR / example.directory
    if packaged.is_dir():
        return packaged
    checkout = _REPO_EXAMPLES / example.directory
    if checkout.is_dir():
        return checkout
    raise TemplateNotFound(
        f"no template files for example '{example.slug}' — looked in {packaged} "
        f"(packaged) and {checkout} (source checkout)"
    )


def template_files(example: Example) -> list[Path]:
    """Every template file, relative to the template root, in a stable order."""
    root = template_root(example)
    found: list[Path] = []
    for pattern in example.include:
        for path in sorted(root.glob(pattern)):
            if path.is_file() and "__pycache__" not in path.parts:
                found.append(path.relative_to(root))
    return list(dict.fromkeys(found))  # patterns may overlap


def scaffold(example: Example, project_dir: Path, *, force: bool = False) -> ScaffoldResult:
    """Copy `example`'s template into `project_dir`, creating it if needed."""
    if project_dir.exists() and not project_dir.is_dir():
        raise NotADirectoryError(f"{project_dir} exists and is not a directory")
    if project_dir.is_dir() and any(project_dir.iterdir()) and not force:
        raise FileExistsError(
            f"{project_dir} is not empty — pass --force to scaffold into it anyway"
        )

    root = template_root(example)
    written: list[Path] = []
    for relative in template_files(example):
        destination = project_dir / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / relative, destination)
        written.append(relative)

    gitignore = project_dir / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text(PROJECT_GITIGNORE, encoding="utf-8")
        written.append(Path(".gitignore"))

    return ScaffoldResult(project_dir=project_dir, files=tuple(written))
