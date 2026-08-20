"""Ships the scaffoldable example templates in the wheel as
`henosis/_examples/<directory>/`, from the catalogue in
`src/henosis/scaffold/catalog.py`. See PROJECT_STRUCTURE.md § `scaffold/`.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

CATALOG_PATH = Path("src/henosis/scaffold/catalog.py")
EXAMPLES_DIR = Path("examples")
PACKAGED_PREFIX = "henosis/_examples"


def _load_catalog(root: Path) -> Any:
    """By path, not `import henosis.scaffold.catalog`: the build env has none
    of henosis's dependencies installed."""
    path = root / CATALOG_PATH
    spec = importlib.util.spec_from_file_location("_henosis_scaffold_catalog", path)
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise RuntimeError(f"cannot load the example catalogue from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # @dataclass looks its own module up here
    spec.loader.exec_module(module)
    return module


class CustomBuildHook(BuildHookInterface):
    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        root = Path(self.root)
        catalog = _load_catalog(root)

        force_include: dict[str, str] = build_data.setdefault("force_include", {})
        for example in catalog.EXAMPLES:
            source_dir = root / EXAMPLES_DIR / example.directory
            if not source_dir.is_dir():  # pragma: no cover - defensive
                raise RuntimeError(f"example '{example.slug}' has no directory {source_dir}")
            for pattern in example.include:
                matched = sorted(source_dir.glob(pattern))
                if not matched:
                    raise RuntimeError(
                        f"example '{example.slug}' include pattern '{pattern}' matched nothing "
                        f"under {source_dir} — the wheel would ship an incomplete project"
                    )
                for path in matched:
                    if not path.is_file() or "__pycache__" in path.parts:
                        continue
                    relative = path.relative_to(source_dir)
                    force_include[str(path)] = (
                        f"{PACKAGED_PREFIX}/{example.directory}/{relative.as_posix()}"
                    )
