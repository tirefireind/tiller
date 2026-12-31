# Bazel rules

Tiller is also a Bazel module. Its rules render a Tillerfile in the sandbox, pin
each image to the digest Bazel just built, and give you one command that pushes
the images and applies the manifests.

[`examples/bazel`](../examples/bazel) is a complete workspace that uses them.

## Setup

You need Bazel 8.2 or newer. The module isn't in the Bazel Central Registry, so
point at a commit in your `MODULE.bazel`:

```starlark
bazel_dep(name = "tiller", version = "0.2.0")
git_override(
    module_name = "tiller",
    commit = "<commit>",
    remote = "https://github.com/tirefireind/tiller.git",
)
```

There is no toolchain to register, and the `tiller` CLI brings its own Python.
Two things still come from the machine:

- `python3` on `PATH`, which the build actions and deploy scripts use to read
  image digests.
- `kubectl` on `PATH`, plus `op` if you use `onepassword()`, when you deploy.

## Deploying an app

```starlark
load("@rules_oci//oci:defs.bzl", "oci_image", "oci_push")
load("@tiller//bazel:defs.bzl", "tiller_deploy_pipeline")

oci_image(name = "image", ...)

oci_push(
    name = "push",
    image = ":image",
    repository = "registry.example.com/hello",
)

tiller_deploy_pipeline(
    name = "deploy",
    data = ["motd.txt"],
    images = {":image": "registry.example.com/hello"},
    pushers = [":push"],
    deps = ["//infra:policy"],
)
```

The macro creates these targets:

| Target | What it does |
|--------|--------------|
| `:deploy` | `bazel run` pushes the images, then runs `tiller apply` pinned to their digests. |
| `:deploy_rendered` | `bazel build` writes the manifests, with [secrets](tillerfile.md#secrets) redacted. |
| `:deploy_rendered_test` | Fails if the Tillerfile doesn't render. |
| `:deploy_deliver` | Pushes the images and describes the release without applying it. See [Delivery](#delivery). |
| `:deploy_deliver_test` | Fails if the description doesn't build. |
| `:deploy_lib` | The `tiller_library` behind the others. |

Arguments after `--` go to `tiller apply`:

```sh
bazel run //apps/hello:deploy -- --dry-run
```

This still pushes the images: `--dry-run` only affects the apply.

### Attributes

| Attribute | Meaning |
|-----------|---------|
| `tillerfile` | Defaults to `Tillerfile`. |
| `srcs` | `.py` modules in this package that the Tillerfile loads. |
| `data` | Files the Tillerfile reads with `FileRef()`. |
| `deps` | `tiller_library` targets for the other packages it loads from. |
| `images` | Image target → repository. Pins every use of that repository. |
| `image_pins` | Repository → `sha256:...`, for images you don't build. |
| `pushers` | Targets to run before applying, usually `oci_push`. |
| `values`, `values_files` | Same as `--set` and `-f`. |
| `apply_target`, `all_targets` | Same as `--apply-target` and `--all-targets`. |
| `namespace` | Passed to `kubectl` instead of the Tillerfile's own namespace. Rarely needed. |
| `staging`, `deliver_tags` | See [Delivery](#delivery). |
| `lib_visibility` | Visibility of `:deploy_lib`, for umbrella deploys. |
| `tags`, `visibility` | As usual. `manual` keeps an expensive image out of `bazel test //...`. |

`images` works with anything whose first output is an OCI layout directory. If the
image is a multi-platform index, the pin is the first entry in the layout's
`index.json`.

## Sharing code between packages

`load("//infra:policy", ...)` in a Tillerfile reads `infra/policy.py`. Give that
file a `tiller_library`, and list it in `deps`:

```starlark
load("@tiller//bazel:defs.bzl", "tiller_library")

tiller_library(
    name = "policy",
    srcs = ["policy.py"],
    visibility = ["//visibility:public"],
)
```

A `load()` or `FileRef()` that isn't declared works from the command line, where
Tiller sees your whole checkout, and fails in Bazel's sandbox. That is what
`:deploy_rendered_test` is for.

For an umbrella Tillerfile that loads other packages' applysets, set
`all_targets = True`, add their `:deploy_lib` targets to `deps`, and merge their
`images` and `pushers` into yours.

## Where secrets go

Bazel never sees the ones from Tiller's [secret functions](tillerfile.md#secrets).
`:deploy_rendered` always redacts them, so they're not in its output or the cache.
`:deploy` doesn't use that output: it evaluates the Tillerfile again when you run it,
and resolves the secrets then.

A secret from anywhere else, such as `values` or a file, does end up in the output and
the cache.

## Delivery

If a CD system does your deploys, you want to know what changed, and to push it
without access to the cluster. `:deploy_deliver` does both.

Building it writes `deploy_deliver.descriptor.json`, which records the image
digests and a hash of the Tiller sources. The file changes only when the release
does, so comparing it between two commits tells you whether to deploy.

Running it pushes the images and prints the descriptor with your checkout's commit
added. Set `DELIVERATOR_DESCRIPTOR_OUT` to also write it to a file, and
`DELIVERATOR_GIT_SHA` to override the commit. The CD system can then check out that
commit and deploy exactly those digests, without pushing again:

```sh
bazel run //apps/hello:deploy -- --descriptor /path/to/descriptor.json
```

A descriptor names the Tillerfile if it isn't the one in the target's own package.
It doesn't carry `values`, `values_files` or `apply_target`. Deploying from one
applies every applyset in the Tillerfile with its default inputs, and changing those
attributes doesn't change the descriptor. If you use delivery, put those settings in
the Tillerfile.

Every `_deliver` target is tagged `delivery`, so you can find them all:

```sh
bazel query 'attr(tags, "\bdelivery\b", //...)'
```

`deliver_tags` adds tags of your own. `staging` takes a dict that is copied into the
descriptor for your CD system to interpret; Tiller doesn't use it.

## The separate rules

The macro covers most cases. `tiller_library`, `tiller_render`, `tiller_deploy` and
`tiller_deliver` can also be used on their own, all from `@tiller//bazel:defs.bzl`.

To run a different build of the CLI, define a `tiller_toolchain`, wrap it in a
`toolchain` of type `@tiller//bazel:toolchain_type`, and register that in your
`MODULE.bazel`.
