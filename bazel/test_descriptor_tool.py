"""Tests for the delivery descriptor build tool's image/pin folding.

The behavior under test: a `tiller_deploy_pipeline`'s static `image_pins` (passed as
`--image-pin REPO=DIGEST`) land in the descriptor's `images` map alongside Bazel-built
image digests. This is what lets a release with *only* pinned upstream images produce a
content-changing descriptor when a pin is bumped, so a CD orchestrator sees it as
impacted and the descriptor-driven deploy pins the right digests.
"""

import json
import sys

import descriptor_tool


def _run(tmp_path, *extra):
    out = tmp_path / "descriptor.json"
    cfg = tmp_path / "Tillerfile"
    cfg.write_text("# tillerfile\n")
    argv = [
        "descriptor_tool.py",
        "--output",
        str(out),
        "--target",
        "//apps/web:deploy_deliver",
        "--release",
        "web-abc123",
        "--config-src",
        str(cfg),
        *extra,
    ]
    old = sys.argv
    sys.argv = argv
    try:
        descriptor_tool.main()
    finally:
        sys.argv = old
    return json.loads(out.read_text())


def test_image_pins_fold_into_images(tmp_path):
    d = _run(tmp_path, "--image-pin", "ghcr.io/example/app=sha256:dead")
    assert d["images"] == {"ghcr.io/example/app": "sha256:dead"}


def test_pin_change_changes_descriptor(tmp_path):
    a = _run(tmp_path, "--image-pin", "ghcr.io/example/app=sha256:aaaa")
    b = _run(tmp_path, "--image-pin", "ghcr.io/example/app=sha256:bbbb")
    # The whole point: a bumped pin yields a different descriptor body -> different
    # output digest -> the orchestrator sees the target as impacted.
    assert a["images"] != b["images"]
    assert a["config_hash"] == b["config_hash"]


def test_no_images_is_empty(tmp_path):
    d = _run(tmp_path)
    assert d["images"] == {}


def test_built_image_and_pin_collision_is_an_error(tmp_path):
    # A repo can't be both a built image and a static pin — that would be ambiguous.
    import pytest

    index = tmp_path / "index.json"
    index.write_text(json.dumps({"manifests": [{"digest": "sha256:built"}]}))
    with pytest.raises(SystemExit):
        _run(
            tmp_path,
            "--image",
            "registry.example.com/x=%s" % index,
            "--image-pin",
            "registry.example.com/x=sha256:pinned",
        )


def test_staging_json_embedded(tmp_path):
    # A --staging-json block rides into descriptor["staging"], signalling the
    # orchestrator to stage+validate this target before deploying.
    d = _run(
        tmp_path,
        "--staging-json",
        json.dumps({"target": "//x/staging:deploy", "namespace": "stg", "teardown": True}),
    )
    assert d["staging"] == {"target": "//x/staging:deploy", "namespace": "stg", "teardown": True}


def test_no_staging_json_omits_key(tmp_path):
    # Default (no staging) → no "staging" key, so the descriptor deploys directly.
    d = _run(tmp_path)
    assert "staging" not in d


def test_namespace_only_when_overridden(tmp_path):
    # Absent, `tiller apply --descriptor` uses each applyset's own namespace.
    assert "namespace" not in _run(tmp_path)
    assert _run(tmp_path, "--namespace", "elsewhere")["namespace"] == "elsewhere"
