"""Tests for the staging swap's pure decision logic (no live cluster)."""

import pytest

from tiller import staging
from tiller.staging import (
    REPLICAS_ANNOTATION,
    Workload,
    restore_workload,
)


def _wl(*, replicas, annotations=None):
    return Workload(
        namespace="ns",
        kind="Deployment",
        name="server",
        replicas=replicas,
        labels={},
        annotations=annotations or {},
    )


def _restore_count(w):
    captured = []
    restore_workload(w, dry_run=True, log=captured.append)
    # log line: "  restore ns/deployment/server -> N replica(s)"
    return int(captured[0].split("-> ")[1].split(" ")[0])


def test_restore_prefers_recorded_annotation():
    # reconcile path: live workload scaled to 0, recorded count in annotation
    w = _wl(replicas=0, annotations={REPLICAS_ANNOTATION: "5"})
    assert _restore_count(w) == 5


def test_restore_falls_back_to_captured_spec_replicas():
    # stage path: pre-suppression object, annotation not on the local copy
    w = _wl(replicas=3)
    assert _restore_count(w) == 3


def test_restore_defaults_to_one_when_unknown():
    w = _wl(replicas=0)
    assert _restore_count(w) == 1


EPHEMERAL = """
apply([applyset(
    name = "llm-staging",
    namespace = "llm",
    lifecycle = "ephemeral",
    resources = [deployment(name = "server", image = "example.com/llm")],
)])
"""


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """A repo with one ephemeral release, and a kubectl that finds nothing."""
    tillerfile = tmp_path / "apps" / "llm" / "Tillerfile"
    tillerfile.parent.mkdir(parents=True)
    tillerfile.write_text(EPHEMERAL)
    monkeypatch.setattr(staging, "_get_items", lambda args: [])
    monkeypatch.setattr(staging, "apply_release", lambda *args, **kwargs: None)
    return tmp_path


def test_stage_takes_a_directory(workspace):
    assert staging.stage("apps/llm", workspace_root=workspace, dry_run=True, log=lambda m: None) == 0


def test_stage_dry_run_does_not_run_the_command(workspace):
    ran = workspace / "ran"
    logged = []
    rc = staging.stage(
        "apps/llm/Tillerfile",
        workspace_root=workspace,
        dry_run=True,
        command=["touch", str(ran)],
        log=logged.append,
    )
    assert rc == 0
    assert not ran.exists()
    assert f"would run: touch {ran}" in logged


BY_NODE = """
node = input("node", default = "gpu-1")
apply([applyset(
    name = "llm-staging",
    namespace = "llm",
    lifecycle = "ephemeral",
    resources = [deployment(
        name = "server",
        image = "example.com/llm",
        annotations = {"tiller.tirefireind.us/exclusive": "gpu-vram:" + node},
    )],
)])
"""

PERMANENT = """
apply([applyset(
    name = "%s",
    namespace = "llm",
    resources = [deployment(
        name = "server",
        image = "example.com/llm",
        annotations = {"tiller.tirefireind.us/exclusive": "gpu-vram:%s"},
    )],
)])
"""


def test_stage_picks_the_peer_with_the_inputs_it_deploys_with(workspace):
    (workspace / "apps" / "llm" / "Tillerfile").write_text(BY_NODE)
    for name, node in (("one", "gpu-1"), ("two", "gpu-2")):
        path = workspace / "apps" / name / "Tillerfile"
        path.parent.mkdir()
        path.write_text(PERMANENT % (name, node))

    logged = []
    rc = staging.stage("apps/llm", workspace_root=workspace, dry_run=True, inputs={"node": "gpu-2"}, log=logged.append)
    assert rc == 0
    assert any("suppressing: ['two']" in line for line in logged), logged
