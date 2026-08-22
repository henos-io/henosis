"""Logic components — declared Python compute that reads through the engine and
writes a store it owns, which federates back in as an ordinary source.

A component receives a serializable `ComponentJob` plus a locally-built
`ComponentContext` and constructs its engine from that context; it is never
handed a live engine across a process boundary. In-process, subprocess and
container execution are selected by swapping the launcher.
"""

from __future__ import annotations

from henosis.components.contract import (
    ComponentContext,
    ComponentJob,
    ComponentResult,
    LogicComponent,
    OutputWriter,
    ReadOnlyEngine,
)
from henosis.components.launcher import (
    ComponentLauncher,
    InProcessLauncher,
    SubprocessLauncher,
)
from henosis.components.registry import (
    ComponentNotFound,
    discover_components,
    get_component,
    register_component,
    register_project_components,
)

__all__ = [
    "ComponentContext",
    "ComponentJob",
    "ComponentLauncher",
    "ComponentNotFound",
    "ComponentResult",
    "InProcessLauncher",
    "LogicComponent",
    "OutputWriter",
    "ReadOnlyEngine",
    "SubprocessLauncher",
    "discover_components",
    "get_component",
    "register_component",
    "register_project_components",
]
