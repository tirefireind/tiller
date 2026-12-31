"""tiller_render rule — render a Tillerfile to YAML with OCI image pinning.

Runs tiller in the Bazel sandbox to produce deterministic rendered YAML.
Accepts oci_image targets for digest pinning — the rendered output has
images pinned to their sha256 digest, ready for kubectl apply.

Example:

    load("@tiller//bazel:defs.bzl", "tiller_library", "tiller_render")

    tiller_library(
        name = "manifests",
        tillerfile = "Tillerfile",
        data = ["zones/example.zone"],
        deps = ["//infra:policy"],
    )

    tiller_render(
        name = "rendered",
        lib = ":manifests",
        images = {
            ":image": "registry.example.com/myapp",
        },
        values = {"some_input": "value"},
    )

Design notes:
  - Secrets are redacted to the literal string "redacted" — Bazel builds never
    see real secret material, and rendered YAML is safe to inspect. This rule
    is for CI-style sanity checks ("does every project render?") and for
    visual inspection. The real deploy path is tiller_deploy, which evaluates
    the Tillerfile at apply time with live secrets.
  - The sandbox reconstructs the workspace file tree so that tiller's
    load("//path", ...) resolution works. We pass --workspace-root to tiller
    to avoid .git dependency.
  - OCI image digests are extracted at action time from the oci_image layout's
    index.json using a Python one-liner (no external tools needed).
"""

load(":providers.bzl", "TillerLibraryInfo", "TillerRenderedInfo")
load(":toolchain.bzl", "TOOLCHAIN_TYPE")

def _tiller_render_impl(ctx):
    lib = ctx.attr.lib[TillerLibraryInfo]
    tiller_info = ctx.toolchains[TOOLCHAIN_TYPE].tiller_info

    if not lib.tillerfile:
        fail("tiller_render requires a tiller_library with a tillerfile. " +
             "%s has no tillerfile — it is a loadable module, not a renderable target." % ctx.attr.lib.label)

    output = ctx.actions.declare_file(ctx.attr.name + ".yaml")

    # Collect all input files
    all_inputs = depset(
        [lib.tillerfile],
        transitive = [lib.transitive_srcs, lib.transitive_data],
    )

    # --- Build tiller command ---
    cmd_parts = [
        tiller_info.tiller.executable.path,
        "render",
        lib.tillerfile.short_path,
        "--workspace-root",
        ".",
    ]

    if ctx.attr.apply_target and ctx.attr.all_targets:
        fail("tiller_render: apply_target and all_targets are mutually exclusive on %s." % ctx.label)
    if ctx.attr.all_targets:
        cmd_parts.append("--all-targets")
    elif ctx.attr.apply_target:
        cmd_parts.extend(["--apply-target", ctx.attr.apply_target])

    # Static image pins (repo=digest)
    for repo, digest in ctx.attr.image_pins.items():
        cmd_parts.extend(["--pin", "%s=%s" % (repo, digest)])

    # Input values
    for key, value in ctx.attr.values.items():
        cmd_parts.extend(["--set", "%s=%s" % (key, value)])

    # Values files
    for f in ctx.files.values_files:
        cmd_parts.extend(["-f", f.path])

    cmd_parts.extend(["--output", output.path])

    # Build the shell command. For OCI image targets, we extract the digest
    # from index.json using python -c (available in the sandbox) and inject
    # --pin flags.
    image_inputs = []
    pin_script_lines = []
    for img_target, repo in ctx.attr.images.items():
        # oci_image produces a tree artifact (directory) with index.json
        img_files = img_target[DefaultInfo].files.to_list()
        if img_files:
            img_dir = img_files[0]
            image_inputs.append(img_dir)
            pin_script_lines.append(
                'DIGEST=$(python3 -c "import json; print(json.load(open(\'%s/index.json\'))[\'manifests\'][0][\'digest\'])")' % img_dir.path,
            )
            pin_script_lines.append(
                'PIN_FLAGS="$PIN_FLAGS --pin %s=$DIGEST"' % repo,
            )

    # Assemble the full shell script
    shell_lines = [
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        'PIN_FLAGS=""',
    ]
    shell_lines.extend(pin_script_lines)
    shell_lines.append(
        " ".join([
            '"%s"' % p
            for p in cmd_parts
        ]) + " $PIN_FLAGS",
    )

    command = "\n".join(shell_lines)

    all_action_inputs = depset(
        ctx.files.values_files + image_inputs,
        transitive = [all_inputs],
    )

    ctx.actions.run_shell(
        mnemonic = "TillerRender",
        command = command,
        inputs = all_action_inputs,
        outputs = [output],
        tools = [tiller_info.tiller],
        progress_message = "Rendering tiller manifests for %s" % ctx.label,
    )

    return [
        TillerRenderedInfo(
            yaml = output,
            release_name = ctx.attr.release_name or ctx.label.name,
            namespace = ctx.attr.namespace,
        ),
        DefaultInfo(
            files = depset([output]),
        ),
    ]

tiller_render = rule(
    implementation = _tiller_render_impl,
    attrs = {
        "lib": attr.label(
            doc = "A tiller_library target providing the Tillerfile and deps.",
            mandatory = True,
            providers = [TillerLibraryInfo],
        ),
        "images": attr.label_keyed_string_dict(
            doc = """OCI image targets to pin. Keys are oci_image labels,
            values are the image repository string to pin.
            Digests are extracted from the OCI layout at build time.""",
            default = {},
        ),
        "image_pins": attr.string_dict(
            doc = """Static image digest pins (repo -> digest).
            Use this when you have pre-computed digests.""",
            default = {},
        ),
        "values": attr.string_dict(
            doc = "Input values passed as --set KEY=VALUE.",
            default = {},
        ),
        "values_files": attr.label_list(
            doc = "TOML values files passed as -f.",
            allow_files = [".toml"],
            default = [],
        ),
        "apply_target": attr.string(
            doc = "Select a specific apply() target by name (for multi-target Tillerfiles).",
            default = "",
        ),
        "all_targets": attr.bool(
            doc = "Render every applyset in the Tillerfile's apply([...]) bundle (including ones " +
                  "composed in via load()), concatenated. Mutually exclusive with apply_target.",
            default = False,
        ),
        "release_name": attr.string(
            doc = "Override the release name. Defaults to the Bazel target name.",
            default = "",
        ),
        "namespace": attr.string(
            doc = "Kubernetes namespace recorded in TillerRenderedInfo. Empty: the Tillerfile's.",
            default = "",
        ),
    },
    toolchains = [TOOLCHAIN_TYPE],
    doc = "Render a Tillerfile to Kubernetes YAML with image digest pinning.",
)
