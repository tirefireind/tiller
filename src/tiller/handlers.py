"""Kind handlers for structural interpretation of well-known k8s resource types.

Each handler knows where image refs, name cross-references, and other
structural fields live within a given resource kind.

Handlers discover implicit refs (registering graph edges) rather than
rewriting names directly. The transform pipeline handles rewriting.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from tiller.model import ManagedResource, Ref


@dataclass
class ImageLocation:
    """Pointer to an image string within a resource."""

    container_path: list[str | int]  # Path to the container dict
    value: str  # Current image string


def _get_path(obj: Any, path: list[str | int]) -> Any:
    for key in path:
        obj = obj[key]
    return obj


class KindHandler(ABC):
    """Knows the internal structure of a k8s resource kind."""

    @property
    @abstractmethod
    def kind(self) -> str: ...

    @abstractmethod
    def discover_refs(
        self,
        resource: ManagedResource,
        name_index: dict[str, ManagedResource],
    ) -> None:
        """Find name strings in manifest that match resources in the graph.
        Register as Ref edges in resource.refs."""
        ...

    @abstractmethod
    def find_image_refs(self, resource: ManagedResource) -> list[ImageLocation]:
        """Find image strings for pull secret injection."""
        ...

    def inject_pull_secret(self, resource: ManagedResource, secret_name: str) -> None:
        """Inject imagePullSecret into pod spec. Override for pod-bearing kinds."""
        pass


# ---------------------------------------------------------------------------
# Pod spec utilities
# ---------------------------------------------------------------------------


def _find_pod_image_refs(pod_spec: dict, base_path: list[str | int]) -> list[ImageLocation]:
    """Find image refs in a pod spec's containers and initContainers."""
    results = []
    for container_key in ("containers", "initContainers"):
        containers = pod_spec.get(container_key, [])
        for i, container in enumerate(containers):
            if "image" in container:
                results.append(
                    ImageLocation(
                        container_path=base_path + [container_key, i],
                        value=container["image"],
                    )
                )
    return results


def _discover_pod_refs(
    pod_spec: dict,
    base_path: list[str | int],
    resource: ManagedResource,
    name_index: dict[str, ManagedResource],
) -> None:
    """Discover implicit refs in a pod spec and register them as Ref edges."""
    # serviceAccountName
    sa_name = pod_spec.get("serviceAccountName")
    if sa_name and sa_name in name_index:
        path = ".".join(str(p) for p in base_path + ["serviceAccountName"])
        resource.refs[path] = Ref(name_index[sa_name])

    # Volumes -> PVC claimNames, ConfigMap, Secret
    for i, vol in enumerate(pod_spec.get("volumes", [])):
        pvc_ref = vol.get("persistentVolumeClaim")
        if pvc_ref and "claimName" in pvc_ref:
            claim = pvc_ref["claimName"]
            if claim in name_index:
                path = ".".join(str(p) for p in base_path + ["volumes", i, "persistentVolumeClaim", "claimName"])
                resource.refs[path] = Ref(name_index[claim])

        cm = vol.get("configMap")
        if cm and "name" in cm:
            cm_name = cm["name"]
            if cm_name in name_index:
                path = ".".join(str(p) for p in base_path + ["volumes", i, "configMap", "name"])
                resource.refs[path] = Ref(name_index[cm_name])

        sec = vol.get("secret")
        if sec and "secretName" in sec:
            sec_name = sec["secretName"]
            if sec_name in name_index:
                path = ".".join(str(p) for p in base_path + ["volumes", i, "secret", "secretName"])
                resource.refs[path] = Ref(name_index[sec_name])

    # Container env -> secretKeyRef / configMapKeyRef
    for container_key in ("containers", "initContainers"):
        for i, container in enumerate(pod_spec.get(container_key, [])):
            for j, env_var in enumerate(container.get("env", [])):
                vf = env_var.get("valueFrom", {})
                skr = vf.get("secretKeyRef")
                if skr and "name" in skr:
                    sname = skr["name"]
                    if sname in name_index:
                        path = ".".join(
                            str(p)
                            for p in base_path + [container_key, i, "env", j, "valueFrom", "secretKeyRef", "name"]
                        )
                        resource.refs[path] = Ref(name_index[sname])
                cmkr = vf.get("configMapKeyRef")
                if cmkr and "name" in cmkr:
                    cname = cmkr["name"]
                    if cname in name_index:
                        path = ".".join(
                            str(p)
                            for p in base_path + [container_key, i, "env", j, "valueFrom", "configMapKeyRef", "name"]
                        )
                        resource.refs[path] = Ref(name_index[cname])

    # Container envFrom
    for container_key in ("containers", "initContainers"):
        for i, container in enumerate(pod_spec.get(container_key, [])):
            for j, env_from in enumerate(container.get("envFrom", [])):
                if "secretRef" in env_from and "name" in env_from["secretRef"]:
                    sname = env_from["secretRef"]["name"]
                    if sname in name_index:
                        path = ".".join(
                            str(p) for p in base_path + [container_key, i, "envFrom", j, "secretRef", "name"]
                        )
                        resource.refs[path] = Ref(name_index[sname])
                if "configMapRef" in env_from and "name" in env_from["configMapRef"]:
                    cname = env_from["configMapRef"]["name"]
                    if cname in name_index:
                        path = ".".join(
                            str(p) for p in base_path + [container_key, i, "envFrom", j, "configMapRef", "name"]
                        )
                        resource.refs[path] = Ref(name_index[cname])


def _inject_pod_pull_secret(pod_spec: dict, secret_name: str) -> None:
    """Add an imagePullSecret to a pod spec if not already present."""
    secrets = pod_spec.setdefault("imagePullSecrets", [])
    if not any(s.get("name") == secret_name for s in secrets):
        secrets.append({"name": secret_name})


# ---------------------------------------------------------------------------
# Pod-bearing handlers (Deployment, StatefulSet, DaemonSet, Job, CronJob)
# ---------------------------------------------------------------------------


class _PodBearingHandler(KindHandler):
    """Base for kinds that contain a pod template."""

    def _pod_spec_path(self) -> list[str]:
        return ["spec", "template", "spec"]

    def _pod_spec(self, resource: ManagedResource) -> dict | None:
        try:
            return _get_path(resource.manifest, self._pod_spec_path())
        except (KeyError, IndexError, TypeError):
            return None

    def discover_refs(
        self,
        resource: ManagedResource,
        name_index: dict[str, ManagedResource],
    ) -> None:
        ps = self._pod_spec(resource)
        if ps:
            _discover_pod_refs(ps, self._pod_spec_path(), resource, name_index)

    def find_image_refs(self, resource: ManagedResource) -> list[ImageLocation]:
        ps = self._pod_spec(resource)
        return _find_pod_image_refs(ps, self._pod_spec_path()) if ps else []

    def inject_pull_secret(self, resource: ManagedResource, secret_name: str) -> None:
        ps = self._pod_spec(resource)
        if ps:
            _inject_pod_pull_secret(ps, secret_name)


class DeploymentHandler(_PodBearingHandler):
    kind = "Deployment"


class StatefulSetHandler(_PodBearingHandler):
    kind = "StatefulSet"

    def discover_refs(
        self,
        resource: ManagedResource,
        name_index: dict[str, ManagedResource],
    ) -> None:
        super().discover_refs(resource, name_index)
        svc_name = resource.manifest.get("spec", {}).get("serviceName")
        if isinstance(svc_name, str) and svc_name in name_index:
            resource.refs["spec.serviceName"] = Ref(name_index[svc_name])


class DaemonSetHandler(_PodBearingHandler):
    kind = "DaemonSet"


class JobHandler(_PodBearingHandler):
    kind = "Job"


class CronJobHandler(_PodBearingHandler):
    kind = "CronJob"

    def _pod_spec_path(self) -> list[str]:
        return ["spec", "jobTemplate", "spec", "template", "spec"]


# ---------------------------------------------------------------------------
# Networking handlers
# ---------------------------------------------------------------------------


class IngressHandler(KindHandler):
    kind = "Ingress"

    def discover_refs(
        self,
        resource: ManagedResource,
        name_index: dict[str, ManagedResource],
    ) -> None:
        rules = resource.manifest.get("spec", {}).get("rules", [])
        for i, rule in enumerate(rules):
            paths = rule.get("http", {}).get("paths", [])
            for j, path_entry in enumerate(paths):
                svc = path_entry.get("backend", {}).get("service", {})
                if "name" in svc:
                    svc_name = svc["name"]
                    if svc_name in name_index:
                        path = f"spec.rules.{i}.http.paths.{j}.backend.service.name"
                        resource.refs[path] = Ref(name_index[svc_name])

    def find_image_refs(self, resource: ManagedResource) -> list[ImageLocation]:
        return []


class ServiceHandler(KindHandler):
    kind = "Service"

    def discover_refs(
        self,
        resource: ManagedResource,
        name_index: dict[str, ManagedResource],
    ) -> None:
        pass  # Services don't reference other resources by name

    def find_image_refs(self, resource: ManagedResource) -> list[ImageLocation]:
        return []


class NetworkPolicyHandler(KindHandler):
    kind = "NetworkPolicy"

    def discover_refs(
        self,
        resource: ManagedResource,
        name_index: dict[str, ManagedResource],
    ) -> None:
        pass  # NetworkPolicy uses label selectors, not name refs

    def find_image_refs(self, resource: ManagedResource) -> list[ImageLocation]:
        return []


# ---------------------------------------------------------------------------
# RBAC handlers
# ---------------------------------------------------------------------------


class _NoOpHandler(KindHandler):
    """Base for kinds with no image refs and no implicit name refs."""

    def discover_refs(
        self,
        resource: ManagedResource,
        name_index: dict[str, ManagedResource],
    ) -> None:
        pass

    def find_image_refs(self, resource: ManagedResource) -> list[ImageLocation]:
        return []


class ServiceAccountHandler(_NoOpHandler):
    kind = "ServiceAccount"


class RoleHandler(_NoOpHandler):
    kind = "Role"


class ClusterRoleHandler(_NoOpHandler):
    kind = "ClusterRole"


class RoleBindingHandler(KindHandler):
    kind = "RoleBinding"

    def discover_refs(
        self,
        resource: ManagedResource,
        name_index: dict[str, ManagedResource],
    ) -> None:
        # roleRef.name -> Role or ClusterRole
        role_name = resource.manifest.get("roleRef", {}).get("name")
        if role_name and role_name in name_index:
            resource.refs["roleRef.name"] = Ref(name_index[role_name])

        # subjects[].name -> ServiceAccount
        for i, subject in enumerate(resource.manifest.get("subjects", [])):
            if subject.get("kind") == "ServiceAccount":
                sa_name = subject.get("name")
                if sa_name and sa_name in name_index:
                    resource.refs[f"subjects.{i}.name"] = Ref(name_index[sa_name])

    def find_image_refs(self, resource: ManagedResource) -> list[ImageLocation]:
        return []


class ClusterRoleBindingHandler(KindHandler):
    kind = "ClusterRoleBinding"

    def discover_refs(
        self,
        resource: ManagedResource,
        name_index: dict[str, ManagedResource],
    ) -> None:
        # roleRef.name -> ClusterRole
        role_name = resource.manifest.get("roleRef", {}).get("name")
        if role_name and role_name in name_index:
            resource.refs["roleRef.name"] = Ref(name_index[role_name])

        # subjects[].name -> ServiceAccount
        for i, subject in enumerate(resource.manifest.get("subjects", [])):
            if subject.get("kind") == "ServiceAccount":
                sa_name = subject.get("name")
                if sa_name and sa_name in name_index:
                    resource.refs[f"subjects.{i}.name"] = Ref(name_index[sa_name])

    def find_image_refs(self, resource: ManagedResource) -> list[ImageLocation]:
        return []


# ---------------------------------------------------------------------------
# Policy/scaling handlers
# ---------------------------------------------------------------------------


class PodDisruptionBudgetHandler(_NoOpHandler):
    """PDB uses label selectors, not name refs."""

    kind = "PodDisruptionBudget"


class HorizontalPodAutoscalerHandler(KindHandler):
    kind = "HorizontalPodAutoscaler"

    def discover_refs(
        self,
        resource: ManagedResource,
        name_index: dict[str, ManagedResource],
    ) -> None:
        target = resource.manifest.get("spec", {}).get("scaleTargetRef", {})
        target_name = target.get("name")
        if target_name and target_name in name_index:
            resource.refs["spec.scaleTargetRef.name"] = Ref(name_index[target_name])

    def find_image_refs(self, resource: ManagedResource) -> list[ImageLocation]:
        return []


# ---------------------------------------------------------------------------
# Leaf kind handlers (no refs, no images)
# ---------------------------------------------------------------------------


class NamespaceHandler(_NoOpHandler):
    kind = "Namespace"


class PersistentVolumeClaimHandler(_NoOpHandler):
    kind = "PersistentVolumeClaim"


class SecretHandler(_NoOpHandler):
    kind = "Secret"


class ConfigMapHandler(_NoOpHandler):
    kind = "ConfigMap"


# ---------------------------------------------------------------------------
# Default handler (fallback for unknown kinds)
# ---------------------------------------------------------------------------


class DefaultHandler(KindHandler):
    """Fallback handler for unknown kinds."""

    def __init__(self, kind_name: str = ""):
        self._kind = kind_name

    @property
    def kind(self) -> str:
        return self._kind

    def discover_refs(
        self,
        resource: ManagedResource,
        name_index: dict[str, ManagedResource],
    ) -> None:
        pass

    def find_image_refs(self, resource: ManagedResource) -> list[ImageLocation]:
        return []


# ---------------------------------------------------------------------------
# Handler registry
# ---------------------------------------------------------------------------

_HANDLERS: dict[str, KindHandler] = {}


def _register(handler_cls: type[KindHandler]) -> None:
    h = handler_cls()
    _HANDLERS[h.kind] = h


# Workloads
_register(DeploymentHandler)
_register(StatefulSetHandler)
_register(DaemonSetHandler)
_register(JobHandler)
_register(CronJobHandler)

# Networking
_register(IngressHandler)
_register(ServiceHandler)
_register(NetworkPolicyHandler)

# RBAC
_register(ServiceAccountHandler)
_register(RoleHandler)
_register(ClusterRoleHandler)
_register(RoleBindingHandler)
_register(ClusterRoleBindingHandler)

# Policy/scaling
_register(PodDisruptionBudgetHandler)
_register(HorizontalPodAutoscalerHandler)

# Leaf kinds
_register(NamespaceHandler)
_register(PersistentVolumeClaimHandler)
_register(SecretHandler)
_register(ConfigMapHandler)


def get_handler(kind: str) -> KindHandler:
    """Get the handler for a given resource kind, falling back to DefaultHandler."""
    return _HANDLERS.get(kind, DefaultHandler(kind))
