"""ApplySet support for resource pruning.

Implements the ApplySet specification (KEP-3659) so that `kubectl apply --prune
--applyset` can garbage-collect resources removed from a Tillerfile.

The parent object is a Secret in the release namespace. Every managed resource
gets labeled with `applyset.kubernetes.io/part-of: <id>`. The parent carries
`contains-group-kinds` and `additional-namespaces` annotations as hints for
efficient LIST queries.

See: https://github.com/kubernetes/enhancements/blob/master/keps/sig-cli/3659-kubectl-apply-prune/README.md
"""

from __future__ import annotations

import base64
import hashlib

from tiller.model import ManagedResource, ResourceGraph
from tiller.types import ReleaseConfig

# tiller version string for the tooling label
_TOOLING = "tiller-v0.2"


def applyset_id(*, name: str, namespace: str, kind: str = "Secret", group: str = "") -> str:
    """Compute the ApplySet ID for a parent object.

    ID = base64url(sha256("<name>.<namespace>.<kind>.<group>"))
    """
    canonical = f"{name}.{namespace}.{kind}.{group}"
    digest = hashlib.sha256(canonical.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _gk_string(api_version: str, kind: str) -> str:
    """Convert apiVersion + kind to a <resource>.<group> string.

    Examples:
        v1, Secret -> secrets
        apps/v1, Deployment -> deployments.apps
        batch/v1, CronJob -> cronjobs.batch
    """
    # Pluralize kind (simple lowercasing + s; covers all standard k8s kinds)
    resource = _pluralize(kind)
    if "/" in api_version:
        group = api_version.split("/")[0]
        return f"{resource}.{group}"
    return resource


def _pluralize(kind: str) -> str:
    """Naive pluralization for k8s kind names."""
    lower = kind.lower()
    if lower.endswith("s"):
        return lower + "es"
    if lower.endswith("y") and not lower.endswith("ey"):
        return lower[:-1] + "ies"
    return lower + "s"


def make_parent_secret(
    config: ReleaseConfig,
    resources: list[ManagedResource],
) -> ManagedResource:
    """Create the ApplySet parent Secret.

    The parent is a lightweight Secret that indexes the set. It carries:
    - label applyset.kubernetes.io/id: <hash>
    - label applyset.kubernetes.io/tooling: tiller-v0.2
    - annotation applyset.kubernetes.io/contains-group-kinds: <sorted CSV>
    - annotation applyset.kubernetes.io/additional-namespaces: <sorted CSV> (if any)
    """
    parent_name = f"{config.name}-applyset"
    set_id = applyset_id(name=parent_name, namespace=config.namespace)

    # Compute contains-group-kinds from the resource list
    gks = sorted({_gk_string(r.api_version, r.kind) for r in resources})

    # Compute additional namespaces (namespaces beyond the parent's own)
    namespaces = set()
    for r in resources:
        ns = r.manifest.get("metadata", {}).get("namespace")
        if ns and ns != config.namespace:
            namespaces.add(ns)

    annotations = {
        "applyset.kubernetes.io/contains-group-kinds": ",".join(gks),
    }
    if namespaces:
        annotations["applyset.kubernetes.io/additional-namespaces"] = ",".join(sorted(namespaces))

    manifest = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": parent_name,
            "namespace": config.namespace,
            "labels": {
                "applyset.kubernetes.io/id": set_id,
                "applyset.kubernetes.io/tooling": _TOOLING,
            },
            "annotations": annotations,
        },
    }

    return ManagedResource(
        manifest=manifest,
        local_name=parent_name,
        kind="Secret",
        api_version="v1",
        markers={"tiller.tirefireind.us/no-prefix"},
    )


def prepare_applyset(graph: ResourceGraph, config: ReleaseConfig) -> None:
    """Transform: no-op placeholder.

    As of kubectl 1.27+ with KUBECTL_APPLYSET=true, kubectl manages ApplySet
    membership labels and the parent Secret itself when --applyset is passed.
    Tiller must not set applyset.kubernetes.io/part-of on resources or create
    the parent Secret, as kubectl rejects manifests with those labels pre-set.
    """
