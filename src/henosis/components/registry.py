"""Discovery of logic components. Mirrors the connector registry's entry-point
pattern (`henosis.connectors`): a component is a class registered under the
`henosis.components` entry-point group, matched by name. A manual in-process
registry sits in front for tests and for programmatic registration, so a
component need not be pip-installed to run under the InProcessLauncher.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    from henosis.components.contract import LogicComponent

_ENTRY_POINT_GROUP = "henosis.components"

# Programmatically-registered components (tests, embedding apps). Checked before
# entry points so a manual registration overrides a same-named installed one.
_REGISTRY: dict[str, type[LogicComponent]] = {}


class ComponentNotFound(Exception):
    """No logic component is registered under the requested name."""


def register_component(name: str, cls: type[LogicComponent]) -> None:
    """Register a component class in-process under `name`."""
    _REGISTRY[name] = cls


def unregister_component(name: str) -> None:
    """Remove a programmatic registration (test teardown)."""
    _REGISTRY.pop(name, None)


def discover_components() -> dict[str, type[LogicComponent]]:
    """All known components: entry-point-installed, overlaid by manual ones."""
    found: dict[str, type[LogicComponent]] = {}
    for ep in importlib.metadata.entry_points(group=_ENTRY_POINT_GROUP):
        found[ep.name] = ep.load()
    found.update(_REGISTRY)
    return found


def register_project_components(project_dir: Path) -> dict[str, type[LogicComponent]]:
    """Register the `components:` map declared in a project's henosis.yaml into
    the in-process registry, importing each `module.path:ClassName` with the
    project directory on sys.path. Idempotent (re-registering the same name
    just overwrites). Returns what was registered.

    This is the non-installed sibling of the `henosis.components` entry point:
    an in-repo project (the examples) declares its components in YAML so the
    serving process can dispatch its `python`-form actions live, without being
    pip-installed. henosis holds no domain knowledge — the mapping is data."""
    from henosis.ontology.loader import LoaderError, load_project_manifest

    project_dir = Path(project_dir)
    try:
        manifest = load_project_manifest(project_dir)
    except LoaderError:
        # A pre-compiled store can be served without its source manifest on
        # disk; then there are simply no project-declared components to add.
        return {}
    if manifest.error is not None or manifest.document is None:
        return {}
    specs: dict[str, str] = getattr(manifest.document, "components", {})
    if not specs:
        return {}

    root = str(project_dir.resolve())
    if root not in sys.path:
        sys.path.insert(0, root)

    registered: dict[str, type[LogicComponent]] = {}
    for name, spec in specs.items():
        module_path, _, class_name = spec.partition(":")
        cls = getattr(importlib.import_module(module_path), class_name)
        register_component(name, cls)
        registered[name] = cls
    return registered


def get_component(name: str) -> type[LogicComponent]:
    """Resolve one component class by name, or raise ComponentNotFound."""
    if name in _REGISTRY:
        return _REGISTRY[name]
    for ep in importlib.metadata.entry_points(group=_ENTRY_POINT_GROUP):
        if ep.name == name:
            return ep.load()
    raise ComponentNotFound(
        f"no logic component registered as {name!r} "
        f"(entry-point group {_ENTRY_POINT_GROUP!r} or register_component)"
    )
