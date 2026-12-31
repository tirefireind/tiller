"""Public API for tiller Bazel rules.

Usage:

    load("@tiller//bazel:defs.bzl",
        "tiller_library",
        "tiller_render",
        "tiller_deploy",
    )
"""

load("@bazel_skylib//rules:build_test.bzl", "build_test")
load("@hashes.bzl", "hashes")
load(":tiller_deliver.bzl", _tiller_deliver = "tiller_deliver")
load(":tiller_deploy.bzl", _tiller_deploy = "tiller_deploy")
load(":tiller_library.bzl", _tiller_library = "tiller_library")
load(":tiller_render.bzl", _tiller_render = "tiller_render")
load(":toolchain.bzl", _tiller_toolchain = "tiller_toolchain")

tiller_library = _tiller_library
tiller_render = _tiller_render
tiller_deploy = _tiller_deploy
tiller_deliver = _tiller_deliver
tiller_toolchain = _tiller_toolchain

def _deploy_release_name(name):
    """Compute a stable, collision-free release name from package path + target name.

    Uses the first 12 hex chars of sha1(package_path + ":" + name) prefixed with
    the last path component for human readability. Renames create new release IDs
    (and thus new applysets), which is correct — the old deploy becomes dangling
    and must be cleaned up manually.
    """
    label = native.package_name() + ":" + name
    digest = hashes.sha1(label)
    short = native.package_name().split("/")[-1]
    return short + "-" + digest[:12]

def tiller_deploy_pipeline(
        name,
        tillerfile = "Tillerfile",
        srcs = [],
        data = [],
        deps = [],
        images = {},
        image_pins = {},
        pushers = [],
        values = {},
        values_files = [],
        apply_target = "",
        all_targets = False,
        namespace = "",
        staging = {},
        visibility = None,
        lib_visibility = None,
        deliver_tags = [],
        tags = []):
    """Convenience macro: tiller_library + tiller_render + tiller_deploy.

    Generates five targets:
      - {name}_lib:           tiller_library (sources + deps)
      - {name}_rendered:      tiller_render (redacted YAML, for CI inspection)
      - {name}_rendered_test: build_test that the Tillerfile renders in-sandbox
                              (catches undeclared FileRef() data)
      - {name}:               tiller_deploy (executable — pushes images, tiller apply)
      - {name}_deliver:       tiller_deliver (executable, tagged `delivery` — pushes
                              images and emits a delivery descriptor, but does NOT
                              apply). Building it produces {name}_deliver.descriptor.json,
                              whose content-addressed digest is a CD change signal.

    `tags` is applied to every generated target. Tag a pipeline `manual` to keep an
    expensive or non-hermetic one (e.g. a buildx image) out of `bazel test //...`;
    a CD orchestrator that discovers `delivery` targets by `bazel query`, which still returns
    `manual` targets, and builds them by explicit label, so delivery is unaffected.

    `namespace` is normally left out: each applyset() names its own. Set it only to
    pass kubectl a different `--namespace` than the Tillerfile's.

    `tiller_deploy` evaluates the Tillerfile at apply time with live secrets,
    so pre-rendered artifacts are only used for inspection. The _rendered
    target is always produced in redacted mode and safe to commit/inspect.

    Example:

        tiller_deploy_pipeline(
            name = "deploy",
            deps = ["//infra:policy"],
            images = {
                ":image": "registry.example.com/myapp",
            },
            pushers = [":image_push"],
        )

    Then: bazel run //apps/myapp:deploy

    Aggregating sub-deployments: set `all_targets = True` and have the umbrella
    Tillerfile `load()` other packages' exported applysets and list them in its
    own `apply([...])` bundle. `tiller apply --all-targets` then applies every
    applyset in the bundle, each under its own ApplySet. Add the composed
    packages' `*_lib` targets to `deps` (so their Tillerfiles resolve in the
    render/apply sandbox for `load()`) and their images/pushers to
    `images`/`pushers`. Expose a sub-component's library to the umbrella with
    `lib_visibility` on the sub-component's own tiller_deploy_pipeline.
    """
    _tiller_library(
        name = name + "_lib",
        tillerfile = tillerfile,
        srcs = srcs,
        data = data,
        deps = deps,
        visibility = lib_visibility or ["//visibility:private"],
        tags = tags,
    )

    _tiller_render(
        name = name + "_rendered",
        lib = ":" + name + "_lib",
        images = images,
        image_pins = image_pins,
        values = values,
        values_files = values_files,
        apply_target = apply_target,
        all_targets = all_targets,
        namespace = namespace,
        release_name = _deploy_release_name(name),
        visibility = ["//visibility:private"],
        tags = tags,
    )

    _tiller_deploy(
        name = name,
        lib = ":" + name + "_lib",
        images = images,
        image_pins = image_pins,
        pushers = pushers,
        values = values,
        values_files = values_files,
        apply_target = apply_target,
        all_targets = all_targets,
        namespace = namespace,
        visibility = visibility,
        tags = tags,
    )

    # Delivery verb: push + describe, no apply. Tagged `delivery` so a CD
    # orchestrator can discover it with `bazel query 'attr(tags, delivery, //...)'`.
    # `deliver_tags` lets a project add extra tags (e.g. "no-deploy") so the
    # orchestrator's selection can exclude it — a project opts itself out of
    # delivery without the central policy hardcoding its name.
    _tiller_deliver(
        name = name + "_deliver",
        lib = ":" + name + "_lib",
        images = images,
        image_pins = image_pins,
        pushers = pushers,
        namespace = namespace,
        # A staging dict opts this target into an orchestrator's stage→validate→
        # deploy gate; it rides into descriptor["staging"]. Empty = deploy direct.
        staging = json.encode(staging) if staging else "",
        release_name = _deploy_release_name(name),
        tags = ["delivery"] + deliver_tags + tags,
        visibility = visibility,
    )

    # Render smoke test: building {name}_rendered actually evaluates the
    # Tillerfile in the sandbox, so an undeclared FileRef() (a data file the
    # author forgot to list, which resolves locally off the source tree but is
    # absent in the sandbox) fails HERE — as an attributable test
    # under `bazel test //<pkg>/...` — instead of silently only in full-//...
    # CI. Catches "passes locally, fails remotely"
    # at the point a developer touches the project.
    build_test(
        name = name + "_rendered_test",
        targets = [":" + name + "_rendered"],
        tags = tags,
    )

    # Delivery descriptor smoke test: building {name}_deliver runs the hermetic
    # descriptor action (reads image digests + hashes the Tiller config), so a broken
    # deliver wiring fails as an attributable test, not only in the full delivery run.
    build_test(
        name = name + "_deliver_test",
        targets = [":" + name + "_deliver"],
        tags = tags,
    )
