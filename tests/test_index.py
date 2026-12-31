"""Tests for the in-repo exclusivity index and swap-peer resolution."""

import textwrap

import pytest

from tiller.exclusivity import find_conflicts, permanent_conflicts
from tiller.index import build_index, discover_tillerfiles
from tiller.staging import _permanent_peers, parse_duration


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "WORKSPACE").touch()
    return tmp_path


def _write(workspace, package, content):
    pkg = workspace / package
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "Tillerfile").write_text(textwrap.dedent(content))


_PROD = """\
    deployment(
        name = "server",
        image = "x:latest",
        port = 80,
        annotations = {"tiller.tirefireind.us/exclusive": "gpu-vram:node1"},
    )
    apply([applyset(name = "prod", namespace = "apps", resources = everything())])
"""

_STAGING = """\
    deployment(
        name = "server",
        image = "x:latest",
        port = 80,
        annotations = {"tiller.tirefireind.us/exclusive": "gpu-vram:node1"},
    )
    apply([applyset(
        name = "staging",
        namespace = "apps",
        resources = everything(),
        lifecycle = "ephemeral",
        ttl = "2h",
    )])
"""

_UNRELATED = """\
    deployment(name = "server", image = "y:latest", port = 80)
    apply([applyset(name = "unrelated", namespace = "apps", resources = everything())])
"""


def test_discover_skips_scratch_dirs(workspace):
    _write(workspace, "ops/a", _PROD)
    _write(workspace, ".tmp/b", _PROD)
    _write(workspace, "bazel-out/c", _PROD)
    found = {p.parent.name for p in discover_tillerfiles(workspace)}
    assert found == {"a"}


def test_index_derives_keys_and_lifecycle(workspace):
    _write(workspace, "ops/llama", _PROD)
    _write(workspace, "ops/llama/staging", _STAGING)
    releases, errors = build_index(workspace_root=workspace)
    assert errors == []
    by_name = {r.name: r for r in releases}
    assert by_name["prod"].lifecycle == "permanent"
    assert by_name["prod"].keys == frozenset({"gpu-vram:node1"})
    assert by_name["staging"].lifecycle == "ephemeral"
    assert by_name["staging"].ttl == "2h"


def test_ephemeral_permanent_is_swap_not_error(workspace):
    _write(workspace, "ops/llama", _PROD)
    _write(workspace, "ops/llama/staging", _STAGING)
    releases, _ = build_index(workspace_root=workspace)
    claims = [r.claims for r in releases]
    assert permanent_conflicts(claims) == []
    conflicts = find_conflicts(claims)
    assert len(conflicts) == 1 and conflicts[0].kind == "ephemeral-permanent"


def test_two_permanents_same_key_is_error(workspace):
    _write(workspace, "ops/a", _PROD)
    _write(workspace, "ops/b", _PROD.replace("prod", "prod2"))
    releases, _ = build_index(workspace_root=workspace)
    errs = permanent_conflicts([r.claims for r in releases])
    assert len(errs) == 1
    assert errs[0].key == "gpu-vram:node1"


def test_unevaluatable_target_is_skipped_not_fatal(workspace):
    _write(workspace, "ops/good", _PROD)
    _write(workspace, "ops/bad", "this is not valid starlark ((( ")
    releases, errors = build_index(workspace_root=workspace)
    assert {r.name for r in releases} == {"prod"}
    assert any("bad" in e for e in errors)


def test_permanent_peers_resolution(workspace):
    _write(workspace, "ops/llama", _PROD)
    _write(workspace, "ops/llama/staging", _STAGING)
    _write(workspace, "ops/unrelated", _UNRELATED)
    releases, _ = build_index(workspace_root=workspace)
    staging = next(r for r in releases if r.name == "staging")
    peers = _permanent_peers(staging, releases)
    assert [p.name for p in peers] == ["prod"]


def test_parse_duration():
    assert parse_duration("90s").total_seconds() == 90
    assert parse_duration("30m").total_seconds() == 1800
    assert parse_duration("2h").total_seconds() == 7200
    assert parse_duration("1d").total_seconds() == 86400
    with pytest.raises(ValueError):
        parse_duration("2x")
    with pytest.raises(ValueError):
        parse_duration("")
