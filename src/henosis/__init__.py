"""henosis — an open-source asset intelligence context framework."""

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _distribution_version

try:
    __version__ = _distribution_version("henosis-engine")
except PackageNotFoundError:  # pragma: no cover - a source tree with no install
    __version__ = "0+unknown"

__all__ = ["__version__"]
