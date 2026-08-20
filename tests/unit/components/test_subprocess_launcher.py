"""Tier-1 subprocess launcher + runner.

The launcher's job is process orchestration: job JSON on stdin → result JSON on
stdout, with a failed-result (not a crash) when the runner can't produce one.
We exercise that contract with a stub runner command (a tiny inline script), so
the test needs no compiled ontology — the same boundary the real runner honours.
`run_job` (the runner's core) is tested separately against a stub engine.
"""

from __future__ import annotations

import sys

from henosis.components import ComponentJob, ComponentResult, SubprocessLauncher, component_runner
from henosis.components.contract import ComponentContext
from henosis.components.registry import register_component, unregister_component


def _echo_result_cmd(status: str) -> list[str]:
    # A stand-in runner: read the job on stdin, echo a canned result. Proves the
    # launcher's stdin/stdout/env contract without a real engine.
    script = (
        "import sys,json;"
        "job=json.load(sys.stdin);"
        f"sys.stdout.write(json.dumps({{'run_id':job['run_id'],'status':{status!r},"
        "'output_store':'s','rows_written':3}))"
    )
    return [sys.executable, "-c", script]


def test_subprocess_launcher_round_trips_job_and_result(tmp_path):
    launcher = SubprocessLauncher(
        tmp_path, command_resolver=lambda _c: _echo_result_cmd("completed")
    )
    result = launcher.launch(ComponentJob(run_id="r9", component="alloc"))
    assert isinstance(result, ComponentResult)
    assert result.run_id == "r9"
    assert result.status == "completed"
    assert result.rows_written == 3


def test_subprocess_launcher_reports_failure_when_runner_cannot_emit(tmp_path):
    # A command that exits non-zero with no stdout → a failed result, not a raise.
    launcher = SubprocessLauncher(
        tmp_path,
        command_resolver=lambda _c: [sys.executable, "-c", "import sys;sys.exit(2)"],
    )
    result = launcher.launch(ComponentJob(run_id="r10", component="alloc"))
    assert result.status == "failed"
    assert result.run_id == "r10"


class _StubComponent:
    def run(self, ctx: ComponentContext) -> ComponentResult:
        return ComponentResult(run_id=ctx.job.run_id, status="completed", rows_written=0)


def test_runner_run_job_builds_context_and_runs(tmp_path):
    register_component("stub", _StubComponent)
    try:
        job = ComponentJob(run_id="r11", component="stub")
        # engine=None path: run_job builds the context; the stub never calls
        # open_engine, so no compiled ontology is needed.
        result = component_runner.run_job(job, tmp_path, None)
        assert result.status == "completed"
        assert result.run_id == "r11"
    finally:
        unregister_component("stub")
