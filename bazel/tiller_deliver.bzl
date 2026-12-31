"""tiller_deliver rule — deliver (push + describe) a Tiller release WITHOUT applying.

Delivery is the phase between build and deployment: it produces a durable, deployable
artifact and a descriptor of it, but does NOT touch any cluster. Splitting this out from
`tiller_deploy` makes "delivered" a first-class state distinct from "deployed".

Two outputs, two uses:

  1. A build-time **delivery descriptor** (`{name}.descriptor.json`), produced by a
     hermetic action that reads each image's pinned digest + hashes the Tiller config.
     Its output digest is content-addressed, so a CD orchestrator can diff it
     across commits to decide what changed. Building this target IS detection.

  2. An executable **deliver script** (`bazel run`): pushes the images to the registry,
     then emits the *runtime* descriptor — the build-time descriptor plus the git sha and
     delivery timestamp — to stdout (and to $DELIVERATOR_DESCRIPTOR_OUT if set). It never
     applies; deployment is a separate, secret-bearing step that re-renders at the
     delivered sha pinned to these digests.

The descriptor deliberately omits rendered YAML: render redacts 1Password secrets, and
only the deployer has secret access. The descriptor says *what* to deploy, not the final
manifest.
"""

load(":providers.bzl", "TillerLibraryInfo")
load(":toolchain.bzl", "TOOLCHAIN_TYPE")

def _tiller_deliver_impl(ctx):
    lib = ctx.attr.lib[TillerLibraryInfo]
    tiller_info = ctx.toolchains[TOOLCHAIN_TYPE].tiller_info

    if not lib.tillerfile:
        fail("tiller_deliver requires a tiller_library with a tillerfile. " +
             "%s has no tillerfile — it is a loadable module, not a deliverable target." % ctx.attr.lib.label)

    release_name = ctx.attr.release_name or ctx.label.name

    # --- Build-time descriptor action ---
    descriptor = ctx.actions.declare_file(ctx.attr.name + ".descriptor.json")

    config_srcs = depset(
        [lib.tillerfile],
        transitive = [lib.transitive_srcs, lib.transitive_data],
    )

    # One Args object: [tool, --output, ..., --config-src f1, ...]. run_shell maps it
    # onto $1.. and the command runs `python3 "$@"`.
    args = ctx.actions.args()
    args.add(ctx.file._descriptor_tool.path)
    args.add("--output", descriptor.path)
    args.add("--target", str(ctx.label))
    if ctx.attr.namespace:
        args.add("--namespace", ctx.attr.namespace)
    args.add("--release", release_name)

    # A reader assumes the package's own Tillerfile, so name only another one. That
    # also keeps every other release's descriptor, and its digest, as it was.
    if lib.tillerfile.short_path != "/".join([p for p in [ctx.label.package, "Tillerfile"] if p]):
        args.add("--tillerfile", lib.tillerfile.short_path)
    if ctx.attr.staging:
        args.add("--staging-json", ctx.attr.staging)

    image_inputs = []
    for img_target, repo in ctx.attr.images.items():
        img_files = img_target[DefaultInfo].files.to_list()
        if not img_files:
            continue
        img_dir = img_files[0]
        image_inputs.append(img_dir)
        args.add("--image", "%s=%s/index.json" % (repo, img_dir.path))

    # Static upstream pins (no built artifact). Folding them into the descriptor makes a
    # pin bump a real change signal — the only one a release with no built images
    # gets besides its Tillerfile — and lets the descriptor-driven deploy pin
    # the upstream digests faithfully. They are part of the action command line, so the
    # descriptor re-builds (and its content changes) whenever a pin changes.
    for repo, digest in ctx.attr.image_pins.items():
        args.add("--image-pin", "%s=%s" % (repo, digest))

    args.add_all(config_srcs, before_each = "--config-src")

    action_inputs = depset(
        [ctx.file._descriptor_tool] + image_inputs,
        transitive = [config_srcs],
    )

    ctx.actions.run_shell(
        mnemonic = "TillerDeliverDescriptor",
        command = 'python3 "$@"',
        arguments = [args],
        inputs = action_inputs,
        outputs = [descriptor],
        progress_message = "Building delivery descriptor for %s" % ctx.label,
    )

    # --- Executable deliver script (push + emit runtime descriptor) ---
    all_runfiles = [ctx.runfiles(files = [descriptor])]

    push_lines = []
    for pusher in ctx.attr.pushers:
        push_executable = pusher[DefaultInfo].files_to_run.executable
        push_lines.append('echo >&2 "Pushing %s..."' % pusher.label)
        push_lines.append('"$RUNFILES_MAIN/%s"' % push_executable.short_path)
        all_runfiles.append(pusher[DefaultInfo].default_runfiles)
    push_block = "\n".join(push_lines) if push_lines else "# No images to push."

    script = ctx.actions.declare_file(ctx.attr.name + ".sh")
    ctx.actions.write(
        output = script,
        content = _DELIVER_SCRIPT_TEMPLATE.format(
            workspace_name = ctx.workspace_name,
            descriptor_short_path = descriptor.short_path,
            push_block = push_block,
        ),
        is_executable = True,
    )

    runfiles = all_runfiles[0]
    for rf in all_runfiles[1:]:
        runfiles = runfiles.merge(rf)

    return [
        DefaultInfo(
            executable = script,
            files = depset([descriptor]),
            runfiles = runfiles,
        ),
    ]

_DELIVER_SCRIPT_TEMPLATE = """\
#!/usr/bin/env bash
set -euo pipefail

# Generated by the tiller_deliver Bazel rule. Pushes images, then emits the runtime
# delivery descriptor (build-time descriptor + git sha + timestamp). Does NOT apply.

if [[ -d "$0.runfiles" ]]; then
    export RUNFILES_DIR="$0.runfiles"
elif [[ -z "${{RUNFILES_DIR:-}}" ]]; then
    echo >&2 "ERROR: Cannot locate runfiles directory"
    exit 1
fi

RUNFILES_MAIN="$RUNFILES_DIR/{workspace_name}"
DESCRIPTOR="$RUNFILES_MAIN/{descriptor_short_path}"

# --- Push images to the registry (delivery, not deployment) ---
{push_block}

# --- Emit the runtime descriptor ---
# `bazel run` starts this in the runfiles tree; the commit is the checkout's.
GIT_SHA="${{DELIVERATOR_GIT_SHA:-$(git -C "${{BUILD_WORKSPACE_DIRECTORY:-$PWD}}" rev-parse HEAD 2>/dev/null || echo unknown)}}"
python3 - "$DESCRIPTOR" "$GIT_SHA" <<'PYEOF'
import json, sys
descriptor = json.load(open(sys.argv[1]))
descriptor["git_sha"] = sys.argv[2]
out = json.dumps(descriptor, indent=2, sort_keys=True)
print(out)
dest = __import__("os").environ.get("DELIVERATOR_DESCRIPTOR_OUT")
if dest:
    open(dest, "w").write(out + "\\n")
PYEOF
"""

tiller_deliver = rule(
    implementation = _tiller_deliver_impl,
    attrs = {
        "lib": attr.label(
            doc = "A tiller_library target providing the Tillerfile and deps.",
            mandatory = True,
            providers = [TillerLibraryInfo],
        ),
        "images": attr.label_keyed_string_dict(
            doc = "OCI image targets to pin (keys) -> repository string (values).",
            default = {},
        ),
        "image_pins": attr.string_dict(
            doc = "Statically pinned upstream digests: repository -> sha256:... . " +
                  "Folded into the descriptor's images map alongside built images so " +
                  "a pin bump is a delivery change signal.",
            default = {},
        ),
        "pushers": attr.label_list(
            doc = "Executable targets (typically oci_push) to run during delivery.",
            default = [],
        ),
        "release_name": attr.string(
            doc = "Override the release name. Defaults to the Bazel target name.",
            default = "",
        ),
        "namespace": attr.string(
            doc = "kubectl --namespace override recorded in the descriptor. Empty: none " +
                  "recorded, and the deploy uses each applyset's own namespace.",
            default = "",
        ),
        "staging": attr.string(
            doc = "JSON staging block embedded as descriptor['staging'] — signals " +
                  "the orchestrator to stage+validate this target before deploying. " +
                  "Empty (default) = deploy directly.",
            default = "",
        ),
        "_descriptor_tool": attr.label(
            default = Label(":descriptor_tool.py"),
            allow_single_file = True,
        ),
    },
    toolchains = [TOOLCHAIN_TYPE],
    executable = True,
    doc = "Push images and emit a delivery descriptor — delivery without deployment.",
)
