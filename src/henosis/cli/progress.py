"""Progress reporting for the long-running CLI paths — `henosis init`, the
example seed scripts, and `henosis sync`.

Everything goes to stderr, so redirecting stdout stays clean. On a terminal
the detail line rewrites in place; when redirected it degrades to one line
per phase, so piped output and CI logs stay readable.

Deliberately dependency-free (no rich): rich reaches henosis only as a
transitive dependency of typer, and the seed scripts scaffolded into a
project import this module too.
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager

_CLEAR_LINE = "\r\033[K"


def _live() -> bool:
    """In-place rewriting only makes sense on a real terminal."""
    return sys.stderr.isatty() and os.environ.get("TERM") not in (None, "", "dumb")


def _width() -> int:
    return shutil.get_terminal_size((100, 24)).columns


def _elapsed(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    return f"{int(seconds // 60)}m{int(seconds % 60):02d}s"


class Phase:
    """One named phase of a long-running command. `detail()`/`count()` report
    progress within it; both are no-ops when stderr is not a terminal, where
    the phase's own start/finish lines carry the information instead."""

    def __init__(self, label: str, prefix: str, indent: str, own_output: bool) -> None:
        self.label = label
        self._prefix = prefix
        self._indent = indent
        self._own_output = own_output
        self._started = time.monotonic()

    def _rewrites(self) -> bool:
        """In-place rewriting is only safe while nothing else is printing:
        a body that writes its own output would be half-erased by it."""
        return _live() and not self._own_output

    def detail(self, text: str) -> None:
        if not self._rewrites():
            return
        line = f"{self._indent}{self._prefix}{self.label} — {text}"
        sys.stderr.write(_CLEAR_LINE + line[: _width() - 1])
        sys.stderr.flush()

    def count(self, done: int, total: int, text: str = "") -> None:
        self.detail(f"{done}/{total}{' ' + text if text else ''}")

    def _open(self) -> None:
        if self._rewrites():
            self.detail("…")
        else:
            sys.stderr.write(f"{self._indent}{self._prefix}{self.label} …\n")
            sys.stderr.flush()

    def _close(self, outcome: str) -> None:
        took = _elapsed(time.monotonic() - self._started)
        if self._rewrites():
            sys.stderr.write(_CLEAR_LINE)
        sys.stderr.write(f"{self._indent}{self._prefix}{self.label} {outcome} {took}\n")
        sys.stderr.flush()


@contextmanager
def phase(
    label: str,
    *,
    index: int | None = None,
    total: int | None = None,
    indent: str = "  ",
    own_output: bool = False,
) -> Iterator[Phase]:
    """Report `label` as a phase, timing it and marking how it ended.

    `index`/`total` render a `[2/4]` step counter. Set `own_output` when the
    body prints for itself (a subprocess, or another command's output), which
    turns off the in-place detail line it would otherwise fight with. A phase
    that raises is marked failed and the exception propagates untouched.
    """
    prefix = f"[{index}/{total}] " if index is not None and total is not None else ""
    reporter = Phase(label, prefix, indent, own_output)
    reporter._open()
    try:
        yield reporter
    except BaseException:
        reporter._close("failed after")
        raise
    reporter._close("done in")
