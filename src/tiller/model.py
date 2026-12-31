"""Resource model: ManagedResource, Ref, ResourceGraph."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterator

# Kind priority for topological sort tiebreaking
_KIND_PRIORITY = {
    "Namespace": 0,
    "CustomResourceDefinition": 1,
    "ServiceAccount": 2,
    "Secret": 3,
    "ConfigMap": 3,
    "PersistentVolumeClaim": 4,
    "Role": 5,
    "ClusterRole": 5,
    "RoleBinding": 6,
    "ClusterRoleBinding": 6,
    "NetworkPolicy": 6,
    "Service": 7,
    "Deployment": 8,
    "StatefulSet": 8,
    "DaemonSet": 8,
    "PodDisruptionBudget": 9,
    "HorizontalPodAutoscaler": 9,
    "Ingress": 10,
    "CronJob": 11,
    "Job": 11,
}


@dataclass
class Ref:
    """A typed reference from one resource to another."""

    _target: ManagedResource

    @property
    def name(self) -> str:
        return self._target.local_name

    @property
    def resource(self) -> ManagedResource:
        return self._target


@dataclass
class ManagedResource:
    """A k8s resource managed by tiller."""

    manifest: dict[str, Any]
    local_name: str
    kind: str
    api_version: str
    refs: dict[str, Ref] = field(default_factory=dict)
    markers: set[str] = field(default_factory=set)
    tiller_meta: dict[str, Any] = field(default_factory=dict)

    @property
    def ref(self) -> Ref:
        return Ref(self)


@dataclass
class ResourceGraph:
    """A collection of ManagedResources with dependency edges."""

    resources: list[ManagedResource] = field(default_factory=list)

    def add(self, r: ManagedResource) -> ManagedResource:
        self.resources.append(r)
        return r

    def edges(self) -> Iterator[tuple[ManagedResource, ManagedResource]]:
        """Yield (source, target) pairs from explicit Ref edges."""
        for r in self.resources:
            for ref in r.refs.values():
                yield (r, ref._target)

    def topo_sort(self) -> list[ManagedResource]:
        """Order resources so each follows everything it references.

        Among the resources ready at any point, the lowest kind priority goes first.
        Ties keep the order they became ready in, and resources that became ready
        together keep declaration order, so a graph always sorts the same way.
        """
        index = {id(r): i for i, r in enumerate(self.resources)}
        deps: dict[int, set[int]] = {i: set() for i in index.values()}
        dependents: dict[int, set[int]] = {i: set() for i in index.values()}
        for src, tgt in self.edges():
            if id(tgt) in index:
                deps[index[id(src)]].add(index[id(tgt)])
                dependents[index[id(tgt)]].add(index[id(src)])

        def priority(i: int) -> int:
            return _KIND_PRIORITY.get(self.resources[i].kind, 10)

        order: list[int] = []
        ready = sorted((i for i in deps if not deps[i]), key=priority)
        while ready:
            i = ready.pop(0)
            order.append(i)
            for d in sorted(dependents[i]):
                deps[d].discard(i)
                if not deps[d]:
                    ready.append(d)
            ready.sort(key=priority)

        # Resources in a reference cycle are never ready; keep them, last.
        reached = set(order)
        order.extend(i for i in deps if i not in reached)
        return [self.resources[i] for i in order]

    def validate(self) -> list[str]:
        """Check for common errors. Returns list of error strings."""
        errors = []
        seen = set()

        for r in self.resources:
            # Check required fields
            if not r.manifest.get("apiVersion"):
                errors.append(f"{r.kind}/{r.local_name}: missing apiVersion")
            if not r.manifest.get("kind"):
                errors.append(f"{r.local_name}: missing kind")
            name = r.manifest.get("metadata", {}).get("name")
            if not name:
                errors.append(f"{r.kind}/{r.local_name}: missing metadata.name")

            # Check duplicate (kind, local_name)
            key = (r.kind, r.local_name)
            if key in seen:
                errors.append(f"Duplicate resource: {r.kind}/{r.local_name}")
            seen.add(key)

        # Check dangling refs
        resource_ids = set(id(r) for r in self.resources)
        for r in self.resources:
            for path, ref in r.refs.items():
                if id(ref._target) not in resource_ids:
                    errors.append(
                        f"{r.kind}/{r.local_name}: dangling ref at {path} "
                        f"-> {ref._target.kind}/{ref._target.local_name}"
                    )

        return errors

    def resolve_refs(self) -> None:
        """Write final (possibly prefixed) names into manifests at ref paths."""
        for r in self.resources:
            for path_str, ref in r.refs.items():
                # path_str is a dot-separated JSON path
                path = _parse_json_path(path_str)
                try:
                    _set_path(r.manifest, path, ref._target.manifest["metadata"]["name"])
                except (KeyError, IndexError, TypeError):
                    pass  # Path may no longer exist after transforms


def _set_path(obj: Any, path: list[str | int], value: Any) -> None:
    for key in path[:-1]:
        obj = obj[key]
    obj[path[-1]] = value


def _parse_json_path(path_str: str) -> list[str | int]:
    """Parse a dot-separated path with bracket indices into a list."""
    parts = []
    for part in path_str.split("."):
        try:
            parts.append(int(part))
        except ValueError:
            parts.append(part)
    return parts
