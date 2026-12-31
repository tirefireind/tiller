"""Tiller Bazel rule providers."""

TillerLibraryInfo = provider(
    doc = "A collection of Tillerfile sources and data files for tiller rendering.",
    fields = {
        "tillerfile": "The root Tillerfile (File)",
        "srcs": "depset of .py macro files loaded by the Tillerfile",
        "data": "depset of data files referenced via FileRef()",
        "transitive_srcs": "depset of all srcs including transitive deps",
        "transitive_data": "depset of all data including transitive deps",
        "workspace_prefix": "str: path prefix from workspace root to the Tillerfile's parent dir",
    },
)

TillerRenderedInfo = provider(
    doc = "Rendered Kubernetes YAML from a tiller_render target.",
    fields = {
        "yaml": "File: the rendered multi-document YAML",
        "release_name": "str: the apply() release name",
        "namespace": "str: the target Kubernetes namespace",
    },
)

TillerToolchainInfo = provider(
    doc = "Toolchain providing the tiller CLI binary.",
    fields = {
        "tiller": "FilesToRunProvider: the tiller CLI executable",
        "tiller_default_info": "DefaultInfo: the tiller target's DefaultInfo (for runfiles)",
    },
)
