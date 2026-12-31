"""tiller_library rule — collects Tillerfile sources and data for rendering.

A tiller_library bundles a Tillerfile with its transitive dependencies:
  - .py macro files referenced via load() in the Tillerfile
  - data files referenced via FileRef() in the Tillerfile
  - other tiller_library deps for cross-package load() resolution

For packages that only export loadable modules (no root Tillerfile), omit
the tillerfile attribute and list the .py files in srcs instead. These can
still be used as deps for downstream tiller_library targets.

Examples:

    # A renderable Tillerfile with dependencies
    tiller_library(
        name = "manifests",
        tillerfile = "Tillerfile",
        data = ["zones/example.zone"],
        deps = ["//infra:policy"],
    )

    # A loadable module (no Tillerfile — just .py files for load())
    tiller_library(
        name = "policy",
        srcs = ["policy.py"],
    )
"""

load(":providers.bzl", "TillerLibraryInfo")

def _tiller_library_impl(ctx):
    tillerfile = ctx.file.tillerfile  # May be None
    srcs = depset(ctx.files.srcs)
    data = depset(ctx.files.data)

    # Collect transitive sources and data from deps
    transitive_srcs_list = [srcs]
    transitive_data_list = [data]
    for dep in ctx.attr.deps:
        info = dep[TillerLibraryInfo]
        transitive_srcs_list.append(info.transitive_srcs)
        transitive_data_list.append(info.transitive_data)
        if info.tillerfile:
            transitive_srcs_list.append(depset([info.tillerfile]))

    transitive_srcs = depset(transitive = transitive_srcs_list)
    transitive_data = depset(transitive = transitive_data_list)

    workspace_prefix = ctx.label.package

    direct_files = [tillerfile] if tillerfile else []
    return [
        TillerLibraryInfo(
            tillerfile = tillerfile,
            srcs = srcs,
            data = data,
            transitive_srcs = transitive_srcs,
            transitive_data = transitive_data,
            workspace_prefix = workspace_prefix,
        ),
        DefaultInfo(
            files = depset(direct_files, transitive = [transitive_srcs, transitive_data]),
        ),
    ]

tiller_library = rule(
    implementation = _tiller_library_impl,
    attrs = {
        "tillerfile": attr.label(
            doc = """The root Tillerfile for this package.
            Optional — omit for packages that only export loadable .py modules.""",
            mandatory = False,
            allow_single_file = True,
        ),
        "srcs": attr.label_list(
            doc = "Python macro files loaded by the Tillerfile (e.g. policy.py).",
            allow_files = [".py"],
            default = [],
        ),
        "data": attr.label_list(
            doc = "Data files referenced via FileRef() in the Tillerfile.",
            allow_files = True,
            default = [],
        ),
        "deps": attr.label_list(
            doc = "Other tiller_library targets needed for cross-package load() resolution.",
            providers = [TillerLibraryInfo],
            default = [],
        ),
    },
    doc = "Collects a Tillerfile with its source and data dependencies for rendering.",
)
