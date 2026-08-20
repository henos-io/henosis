"""henosis — an open-source asset intelligence context framework."""

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _distribution_version

# Read from the installed distribution rather than restated here, so the number
# a user reports (`henosis --version`, the MCP handshake) is the one they
# actually installed. pyproject.toml's `version` is the only place it is set.
# The distribution is `henosis-engine`; the import package is `henosis`.
try:
    __version__ = _distribution_version("henosis-engine")
except PackageNotFoundError:  # pragma: no cover - a source tree with no install
    __version__ = "0+unknown"

__all__ = ["__version__"]
