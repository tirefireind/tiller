"""Core data types for tiller."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class FileRef:
    """Read from disk at render time."""

    path: str  # Absolute path after loader resolution, or relative before


@dataclass(frozen=True)
class ImageRef:
    """Container image reference. Supports --pin digest workflow."""

    repository: str
    tag: str = "latest"
    digest: str | None = None

    def __str__(self) -> str:
        if self.digest:
            return f"{self.repository}@{self.digest}"
        return f"{self.repository}:{self.tag}"

    @property
    def registry(self) -> str:
        """Extract registry from repository."""
        parts = self.repository.split("/")
        if len(parts) >= 2 and ("." in parts[0] or ":" in parts[0]):
            return parts[0]
        return "docker.io"


@dataclass(frozen=True)
class K8sSecretKeyRef:
    """Emits native valueFrom.secretKeyRef in env specs."""

    secret_name: str  # LOCAL name, will be prefixed by release transform
    key: str
    optional: bool = False


@dataclass(frozen=True)
class K8sFieldRef:
    """Emits native valueFrom.fieldRef in env specs.

    Used to expose pod metadata / spec fields to containers. Common paths:
    ``metadata.name``, ``metadata.namespace``, ``metadata.uid``,
    ``metadata.labels['foo']``, ``status.podIP``, ``spec.nodeName``,
    ``spec.serviceAccountName``.
    """

    field_path: str
    api_version: str | None = None  # Defaults to the pod's apiVersion when None


@dataclass
class ReleaseConfig:
    name: str
    namespace: str
    create_namespace: bool = False
    # Names that should NOT be prefixed (external references)
    external_names: set[str] = field(default_factory=set)
    # Lifecycle: "permanent" (default — the standing release) or "ephemeral"
    # (a transient release, e.g. a staging burn-in, that yields to its permanent
    # peers, carries a TTL, and is held out of the delivery set). The lifecycle
    # supplies the directionality a bare resource conflict can't: which release
    # is the default occupant and which is the one that comes up transiently.
    lifecycle: str = "permanent"
    # For ephemeral releases only: how long a `tiller stage` swap may hold a
    # suppressed permanent peer scaled down before the reconcile loop force-
    # restores it (e.g. "2h", "30m"). None means no deadline — the peer is
    # restored only once the ephemeral release is gone.
    ttl: str | None = None


VALID_LIFECYCLES = ("permanent", "ephemeral")
