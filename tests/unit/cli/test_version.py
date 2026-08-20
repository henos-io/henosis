"""The version has one source — pyproject's `version`, read back off the
installed distribution — and two consumers: `henosis --version` and the MCP
handshake's `serverInfo.version`, which reported "" until it was wired up.
"""

from __future__ import annotations

from importlib.metadata import version as distribution_version

from typer.testing import CliRunner

import henosis
from henosis.cli.main import app

runner = CliRunner()


def test_package_version_matches_the_installed_distribution() -> None:
    assert henosis.__version__ == distribution_version("henosis-engine")


def test_version_flag_prints_it_without_a_subcommand() -> None:
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0, result.output
    assert henosis.__version__ in result.output


def test_mcp_server_reports_a_non_empty_version() -> None:
    """MCPServer's `version` defaults to "", which is what clients saw."""
    from henosis.serving.mcp import server

    assert server.__version__
    assert server.__version__ == henosis.__version__
