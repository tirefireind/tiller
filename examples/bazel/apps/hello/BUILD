load("@bazel_skylib//rules:build_test.bzl", "build_test")
load("@rules_oci//oci:defs.bzl", "oci_image", "oci_push")
load("@rules_pkg//pkg:tar.bzl", "pkg_tar")
load("@tiller//bazel:defs.bzl", "tiller_deploy_pipeline")

REPOSITORY = "registry.example.com/hello"

pkg_tar(
    name = "layer",
    srcs = ["index.html"],
    package_dir = "/srv",
)

# A real app would build on a base image. This one only needs a digest to pin.
oci_image(
    name = "image",
    architecture = "amd64",
    os = "linux",
    tars = [":layer"],
)

oci_push(
    name = "push",
    image = ":image",
    repository = REPOSITORY,
)

# bazel run :deploy    push the image, then `tiller apply` pinned to its digest
# bazel build :deploy_rendered    the manifests, with secrets redacted
tiller_deploy_pipeline(
    name = "deploy",
    data = ["motd.txt"],
    images = {":image": REPOSITORY},
    pushers = [":push"],
    deps = ["//infra:policy"],
)

# The deploy script itself, which `bazel test` wouldn't otherwise build.
build_test(
    name = "deploy_builds_test",
    targets = [":deploy"],
)
