"""Resource-level exclusivity: the scarce, non-shareable claims a release holds,
and which releases therefore cannot coexist.

Two releases are *mutually exclusive* iff their exclusive-claim sets intersect.
Exclusion is a derived relation over declared claims — never a release naming
another release by hand. A claim enters a release's set one of two ways:

  1. **Detected** from the rendered manifests — hard conflicts k8s itself
     enforces that are *not* capacity: a same-node ``hostPort``, a ``NodePort``,
     a fixed ``clusterIP``. Computed from the graph, never declared.

  2. **Declared** via ``tiller.tirefireind.us/exclusive: <key>`` on a resource —
     the residue detection can't see. The motivating case is a time-sliced GPU
     whose VRAM the device plugin over-advertises: two pods each request
     ``nvidia.com/gpu: 1``, look schedulable to k8s, then collide in VRAM at
     model-load time. The scheduler is blind to it, so you *declare*
     ``gpu-vram:<node>`` and Tiller treats the holders as mutually exclusive.

Capacity (node memory, real GPU count) is deliberately NOT modeled here — that's
the scheduler's job, and it already does it: an over-large pod simply stays
``Pending`` rather than corrupting anything.

The ``lifecycle`` of a release (see :class:`tiller.types.ReleaseConfig`) supplies
the direction a bare conflict can't: two ``permanent`` releases sharing a key is
an error (reject the bundle); an ``ephemeral`` release sharing a key with a
``permanent`` one is not — it's the signal for a ``tiller stage`` swap.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterator

from tiller.model import ManagedResource

EXCLUSIVE_ANNOTATION = "tiller.tirefireind.us/exclusive"

# Kinds whose spec carries a pod template, and the path to that pod spec.
_POD_SPEC_PATHS: dict[str, tuple[str, ...]] = {
    "Pod": ("spec",),
    "Deployment": ("spec", "template", "spec"),
    "StatefulSet": ("spec", "template", "spec"),
    "DaemonSet": ("spec", "template", "spec"),
    "ReplicaSet": ("spec", "template", "spec"),
    "Job": ("spec", "template", "spec"),
    "CronJob": ("spec", "jobTemplate", "spec", "template", "spec"),
}


@dataclass(frozen=True)
class ReleaseClaims:
    """The exclusive-claim set of one release, with its lifecycle."""

    name: str
    lifecycle: str
    keys: frozenset[str]


@dataclass(frozen=True)
class Conflict:
    """Two or more releases claiming the same exclusive key.

    ``kind`` is one of:
      - ``permanent-permanent`` — an error; two standing releases cannot both
        hold the claim. Reject the bundle.
      - ``ephemeral-permanent`` — the swap signal; ``tiller stage`` brings the
        ephemeral up by suppressing the permanent peer.
      - ``ephemeral-ephemeral`` — two transient releases contend; they cannot
        run at once either, surfaced so an operator notices.
    """

    key: str
    releases: tuple[str, ...]
    kind: str

    @property
    def is_error(self) -> bool:
        return self.kind == "permanent-permanent"


def _get_path(obj: Any, path: tuple[str, ...]) -> Any:
    for part in path:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(part)
    return obj


def _node_pin(pod_spec: dict[str, Any]) -> str | None:
    """The node a pod is pinned to, if any — via nodeName or the hostname
    nodeSelector. hostPort conflicts are node-scoped, so an unpinned hostPort
    is left to the scheduler (it spreads replicas) rather than guessed at."""
    if not isinstance(pod_spec, dict):
        return None
    node = pod_spec.get("nodeName")
    if node:
        return str(node)
    selector = pod_spec.get("nodeSelector")
    if isinstance(selector, dict):
        host = selector.get("kubernetes.io/hostname")
        if host:
            return str(host)
    return None


def _pod_specs(manifest: dict[str, Any]) -> Iterator[dict[str, Any]]:
    path = _POD_SPEC_PATHS.get(manifest.get("kind", ""))
    if path is None:
        return
    spec = _get_path(manifest, path)
    if isinstance(spec, dict):
        yield spec


def _split_keys(value: Any) -> Iterator[str]:
    """An exclusive annotation value is one key or a comma-separated list."""
    if not isinstance(value, str):
        return
    for part in value.split(","):
        part = part.strip()
        if part:
            yield part


def _annotated_keys(obj: Any) -> Iterator[str]:
    """Every tiller.tirefireind.us/exclusive value anywhere in the manifest —
    so the annotation works on metadata.annotations and on pod-template /
    jobTemplate annotations uniformly, wherever the exclusive resource lives."""
    if isinstance(obj, dict):
        ann = obj.get("annotations")
        if isinstance(ann, dict) and EXCLUSIVE_ANNOTATION in ann:
            yield from _split_keys(ann[EXCLUSIVE_ANNOTATION])
        for value in obj.values():
            yield from _annotated_keys(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _annotated_keys(item)


def _intrinsic_keys(manifest: dict[str, Any]) -> Iterator[str]:
    """Hard, non-capacity conflicts k8s enforces, read straight from the graph:
    same-node hostPort, NodePort, fixed clusterIP."""
    kind = manifest.get("kind", "")

    # NodePort + fixed clusterIP: both cluster-globally unique.
    if kind == "Service":
        spec = manifest.get("spec", {})
        if isinstance(spec, dict):
            cluster_ip = spec.get("clusterIP")
            if cluster_ip and cluster_ip != "None":
                yield f"clusterip:{cluster_ip}"
            for port in spec.get("ports", []) or []:
                if isinstance(port, dict) and port.get("nodePort"):
                    yield f"nodeport:{port['nodePort']}"

    # hostPort: node-scoped, so only meaningful when the pod is node-pinned.
    for pod_spec in _pod_specs(manifest):
        node = _node_pin(pod_spec)
        if node is None:
            continue
        containers = (pod_spec.get("containers") or []) + (pod_spec.get("initContainers") or [])
        for container in containers:
            if not isinstance(container, dict):
                continue
            for port in container.get("ports", []) or []:
                if isinstance(port, dict) and port.get("hostPort"):
                    yield f"hostport:{node}:{port['hostPort']}"


def resource_exclusive_keys(resource: ManagedResource) -> set[str]:
    """The exclusive-claim keys a single resource contributes."""
    manifest = resource.manifest
    keys: set[str] = set()
    keys.update(_annotated_keys(manifest))
    keys.update(_intrinsic_keys(manifest))
    return keys


def release_exclusive_keys(resources: list[ManagedResource]) -> set[str]:
    """The union of exclusive-claim keys across a release's rendered resources."""
    keys: set[str] = set()
    for resource in resources:
        keys |= resource_exclusive_keys(resource)
    return keys


def find_conflicts(claims: list[ReleaseClaims]) -> list[Conflict]:
    """All exclusive keys claimed by more than one release, classified.

    Detection is scoped to the releases handed in — i.e. the in-repo rendered
    graphs the caller chose to compare. Live-cluster state is intentionally not
    consulted.
    """
    by_key: dict[str, list[ReleaseClaims]] = {}
    for claim in claims:
        for key in claim.keys:
            by_key.setdefault(key, []).append(claim)

    conflicts: list[Conflict] = []
    for key, holders in sorted(by_key.items()):
        if len(holders) < 2:
            continue
        permanents = [h for h in holders if h.lifecycle == "permanent"]
        if len(permanents) >= 2:
            kind = "permanent-permanent"
        elif len(permanents) == 1:
            kind = "ephemeral-permanent"
        else:
            kind = "ephemeral-ephemeral"
        names = tuple(sorted(h.name for h in holders))
        conflicts.append(Conflict(key=key, releases=names, kind=kind))
    return conflicts


def permanent_conflicts(claims: list[ReleaseClaims]) -> list[Conflict]:
    """Just the hard errors: two permanent releases claiming one key."""
    return [c for c in find_conflicts(claims) if c.is_error]


def swap_peers(ephemeral: ReleaseClaims, candidates: list[ReleaseClaims]) -> list[ReleaseClaims]:
    """The permanent releases an ephemeral release must suppress to come up —
    every permanent candidate whose claims intersect the ephemeral's."""
    return sorted(
        (c for c in candidates if c.lifecycle == "permanent" and c.keys & ephemeral.keys),
        key=lambda c: c.name,
    )
