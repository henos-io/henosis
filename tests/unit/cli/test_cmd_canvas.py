from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from henosis.cli.main import app
from henosis.serving.api.app import SHUTDOWN_GRACE_S

runner = CliRunner()


def test_canvas_fails_without_a_build(monkeypatch) -> None:
    monkeypatch.setattr("henosis.canvas.router.available", lambda: False)
    result = runner.invoke(app, ["canvas"])
    assert result.exit_code == 1
    assert "no Canvas" in result.output


def test_canvas_serves_the_project_with_mcp(monkeypatch, tmp_path: Path) -> None:
    seen: dict[str, object] = {}
    monkeypatch.setattr("henosis.canvas.router.available", lambda: True)
    monkeypatch.setattr(
        "henosis.cli.cmd_canvas.create_app",
        lambda project, with_mcp: seen.update(project=project, with_mcp=with_mcp) or "app",
    )
    monkeypatch.setattr(
        "henosis.cli.cmd_canvas.uvicorn.run",
        lambda app_, host, port, **kw: seen.update(app=app_, host=host, port=port, **kw),
    )
    opened: list[str] = []
    monkeypatch.setattr(
        "henosis.cli.cmd_canvas.threading.Thread", lambda **kw: opened.append(kw["args"][0])
    )

    (tmp_path / "henosis.yaml").write_text("name: x\n")
    result = runner.invoke(app, ["canvas", "-p", str(tmp_path), "--port", "8123", "--no-open"])

    assert result.exit_code == 0, result.output
    assert seen == {
        "project": tmp_path,
        "with_mcp": True,
        "app": "app",
        "host": "127.0.0.1",
        "port": 8123,
        "timeout_graceful_shutdown": SHUTDOWN_GRACE_S,
    }
    assert opened == []
    assert "http://127.0.0.1:8123/" in result.output
