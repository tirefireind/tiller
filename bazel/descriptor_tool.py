"""Build-action tool: emit a *delivery descriptor* for a Tiller release.

Run by the `tiller_deliver` Bazel rule as a hermetic action. The descriptor records
exactly *what to deploy* — pinned image digests + a content hash over the Tiller
configuration — but never the rendered manifest (which would capture redacted secrets)
and never the git sha (added at delivery run time, not build time).

Two sources of image digests, merged into one `images` map:
  - `--image REPO=path/to/index.json`: a Bazel-built OCI image; its digest is read out
    of the layout's index.json at build time (the normal app case).
  - `--image-pin REPO=DIGEST`: a statically pinned upstream digest (the `image_pins` of
    a `tiller_deploy_pipeline`). Some releases have *only* these — no built images —
    so without folding them into the descriptor, such a release's descriptor would be a
    pure function of its Tillerfile alone and bumping a pinned upstream digest would not
    register as a change. Folding them in makes a pin bump a real change signal AND lets
    the descriptor-driven deploy path (`tiller apply --descriptor`, which pins from
    `descriptor["images"]`) reproduce the pinned upstream digests faithfully.

Because this action is hermetic and content-addressed, the descriptor file's own output
digest is a pure function of (image digests + config hash). A CD orchestrator can diff
that digest across commits via the Build Event Protocol to decide what changed —
so building this target IS the change-detection signal.

Usage:
    descriptor_tool.py --output OUT --target LABEL --release NAME [--namespace NS] \
        [--tillerfile path/to/Other.Tillerfile] \
        --image REPO=path/to/oci/index.json [--image ...] \
        --image-pin REPO=sha256:... [--image-pin ...] \
        --config-src path/to/file [--config-src ...]
"""

from __future__ import annotations

import argparse
import hashlib
import json


def _image_digest(index_json_path: str) -> str:
    with open(index_json_path) as fh:
        index = json.load(fh)
    return index["manifests"][0]["digest"]


def _config_hash(paths: list[str]) -> str:
    """sha256 over the sorted set of per-file content hashes.

    Order- and path-independent, content-sensitive: any change to a Tillerfile,
    policy module, or referenced data file changes the result. Image content is
    covered separately by the pinned digests.
    """
    content_hashes = []
    for p in paths:
        with open(p, "rb") as fh:
            content_hashes.append(hashlib.sha256(fh.read()).hexdigest())
    h = hashlib.sha256()
    for ch in sorted(content_hashes):
        h.update(ch.encode())
        h.update(b"\n")
    return h.hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", required=True)
    ap.add_argument("--target", required=True)
    ap.add_argument("--namespace", default="", help="kubectl --namespace override; omitted when empty")
    ap.add_argument(
        "--tillerfile", default="", help="workspace-relative Tillerfile; omitted when it's the target package's own"
    )
    ap.add_argument("--release", required=True)
    ap.add_argument("--image", action="append", default=[], help="REPO=path/to/index.json")
    ap.add_argument("--image-pin", action="append", default=[], dest="image_pins", help="REPO=sha256:...")
    ap.add_argument("--config-src", action="append", default=[], dest="config_srcs")
    ap.add_argument(
        "--staging-json",
        default="",
        help="JSON staging block embedded as descriptor['staging']; signals the "
        "orchestrator to stage+validate this target before deploying.",
    )
    args = ap.parse_args()

    images = {}
    for spec in args.image:
        repo, _, index_path = spec.partition("=")
        images[repo] = _image_digest(index_path)
    # Static upstream pins share the descriptor's images map: they are deployed exactly
    # like built-image digests. A built image and a pin must never name the same repo.
    for spec in args.image_pins:
        repo, _, digest = spec.partition("=")
        if repo in images:
            raise SystemExit("repo %r is both a built image and an image_pin" % repo)
        images[repo] = digest

    descriptor = {
        "schema": "deliverator.descriptor/v1",
        "target": args.target,
        "release": args.release,
        "images": dict(sorted(images.items())),
        "config_hash": _config_hash(args.config_srcs),
    }
    if args.tillerfile:
        descriptor["tillerfile"] = args.tillerfile
    if args.namespace:
        descriptor["namespace"] = args.namespace
    if args.staging_json:
        # A change to the staging policy is a real change signal (it's part of the
        # build-action inputs), so the descriptor digest moves with it.
        descriptor["staging"] = json.loads(args.staging_json)

    with open(args.output, "w") as fh:
        json.dump(descriptor, fh, indent=2, sort_keys=True)
        fh.write("\n")


if __name__ == "__main__":
    main()
