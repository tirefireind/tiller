"""Tiller toolchain definition.

The tiller module registers its own toolchain, so a workspace that depends on it
has nothing to set up. To run a different tiller, define a `tiller_toolchain` and
a `toolchain` of type `@tiller//bazel:toolchain_type`, and register it in your
MODULE.bazel.
"""

load(":providers.bzl", "TillerToolchainInfo")

# A Label, so the rules resolve it wherever this package lives.
TOOLCHAIN_TYPE = Label(":toolchain_type")

def _tiller_toolchain_impl(ctx):
    toolchain_info = platform_common.ToolchainInfo(
        tiller_info = TillerToolchainInfo(
            tiller = ctx.attr.tiller[DefaultInfo].files_to_run,
            tiller_default_info = ctx.attr.tiller[DefaultInfo],
        ),
    )
    return [toolchain_info]

tiller_toolchain = rule(
    implementation = _tiller_toolchain_impl,
    attrs = {
        "tiller": attr.label(
            doc = "The tiller py_binary target.",
            mandatory = True,
            executable = True,
            cfg = "exec",
        ),
    },
    doc = "Defines a tiller toolchain backed by a py_binary.",
)
