import json
import os
import tempfile

from tiller.cli import _apply_args_from_descriptor
from tiller.render import resolve_target_path


def _write(descriptor):
    fd, path = tempfile.mkstemp(suffix=".json")
    os.write(fd, json.dumps(descriptor).encode())
    os.close(fd)
    return path


def test_maps_label_to_tillerfile_pins_and_namespace():
    path = _write(
        {
            "schema": "deliverator.descriptor/v1",
            "target": "@@//apps/web:deploy_deliver",
            "namespace": "web",
            "images": {"registry.example.com/web": "sha256:abc"},
            "config_hash": "deadbeef",
        }
    )
    tillerfile, pins, namespace, git_sha = _apply_args_from_descriptor(path)
    assert tillerfile == "apps/web/Tillerfile"
    assert pins == {"registry.example.com/web": "sha256:abc"}
    assert namespace == "web"
    assert git_sha is None  # absent in this descriptor


def test_handles_subcomponent_label():
    path = _write(
        {
            "target": "//apps/api/server:deploy_deliver",
            "namespace": "web",
            "images": {},
        }
    )
    tillerfile, _, _, _ = _apply_args_from_descriptor(path)
    assert tillerfile == "apps/api/server/Tillerfile"


def test_a_named_tillerfile_wins_over_the_packages_own():
    path = _write({"target": "//apps/web:deploy_deliver", "tillerfile": "apps/web/Canary.Tillerfile"})
    assert _apply_args_from_descriptor(path)[0] == "apps/web/Canary.Tillerfile"


def test_a_root_package_target_resolves_inside_the_workspace(tmp_path):
    (tmp_path / "Tillerfile").touch()
    (tmp_path / "canary.star").touch()
    for descriptor, name in (
        ({"target": "@@//:deploy_deliver"}, "Tillerfile"),
        ({"target": "//:deploy_deliver", "tillerfile": "canary.star"}, "canary.star"),
    ):
        target = _apply_args_from_descriptor(_write(descriptor))[0]
        assert resolve_target_path(target, workspace_root=tmp_path) == tmp_path / name


def test_surfaces_git_sha():
    path = _write(
        {
            "target": "//apps/api/server:deploy_deliver",
            "images": {},
            "git_sha": "abc123",
        }
    )
    _, _, _, git_sha = _apply_args_from_descriptor(path)
    assert git_sha == "abc123"
