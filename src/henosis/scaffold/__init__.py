"""Example-project scaffolding — the `henosis init` quickstart path.

`catalog` names the examples and their files (also read at build time by
hatch_build.py); `templates` finds those files and copies them into a new
project directory.
"""

from henosis.scaffold.catalog import EXAMPLES, Example, by_slug
from henosis.scaffold.templates import (
    ScaffoldResult,
    TemplateNotFound,
    scaffold,
    template_files,
    template_root,
)

__all__ = [
    "EXAMPLES",
    "Example",
    "ScaffoldResult",
    "TemplateNotFound",
    "by_slug",
    "scaffold",
    "template_files",
    "template_root",
]
