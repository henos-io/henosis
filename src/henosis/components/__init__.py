"""Logic components — declared Python compute that reads through the engine
and writes a store it *owns*, which then federates back in as an ordinary
source.

The contract here is deliberately shaped so the *same* handler code runs
unchanged across three deployment tiers — in-process (tier 0), a subprocess
in its own uv venv (tier 1), and a container run by a remote data-plane agent
(tier 2). The invariant that buys that: a component receives a *serializable*
`ComponentJob` plus a locally-built `ComponentContext` and constructs its
engine from the context — it is never handed a live engine across a process
boundary. So the dispatch surface (`ComponentJob` JSON in → `ComponentResult`
JSON out) is already the shape a remote control-plane tunnel needs; adding a
tier is a *launcher* swap, not a contract change.

henosis stores no instances: a component writes to a connection it owns, never
into henosis itself; the result federates back through the ordinary read path.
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
