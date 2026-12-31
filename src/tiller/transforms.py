"""Transform pipeline: middleware functions that operate on ResourceGraph + ReleaseConfig."""

import warnings
from typing import Callable

from tiller.handlers import get_handler
from tiller.model import ManagedResource, ResourceGraph
from tiller.types import ImageRef, ReleaseConfig

# Type alias for transforms
Transform = Callable[[ResourceGraph, ReleaseConfig], None]

# Cluster-scoped kinds that don't get a namespace
CLUSTER_SCOPED_KINDS = frozenset(
    {
        "Namespace",
        "ClusterRole",
        "ClusterRoleBinding",
        "CustomResourceDefinition",
        "PersistentVolume",
        "StorageClass",
        "IngressClass",
        "PriorityClass",
        "ValidatingWebhookConfiguration",
        "MutatingWebhookConfiguration",
        "ClusterIssuer",
    }
)


def _parse_registry(image: str | ImageRef) -> str:
    """Extract registry from an image value.

    Accepts either a raw string (the common case, from most
    Tillerfiles) or an `ImageRef` dataclass (when the image value
    was composed from the Starlark `ImageRef(...)` type in a raw
    dict position — see `tiller.render._imageref_representer`).
    """
    image_str = str(image)
    repo = image_str.split("@")[0].split(":")[0]
    parts = repo.split("/")
    if len(parts) >= 2 and ("." in parts[0] or ":" in parts[0]):
        return parts[0]
    return "docker.io"


def discover_implicit_refs(graph: ResourceGraph, config: ReleaseConfig) -> None:
    """Kind handlers scan manifests for name strings -> register Ref edges."""
    name_index = {r.local_name: r for r in graph.resources}
    for resource in graph.resources:
        handler = get_handler(resource.kind)
        handler.discover_refs(resource, name_index)


def prefix_names(graph: ResourceGraph, config: ReleaseConfig) -> None:
    """Prefix local_name and manifest metadata.name.

    Only touches the resource identity (local_name + metadata.name).
    Does NOT touch selectors or pod template labels — those use the logical
    component name and get cross-release uniqueness from tiller.tirefireind.us/release
    (injected by set_tiller_labels).
    """
    for resource in graph.resources:
        if "tiller.tirefireind.us/no-prefix" in resource.markers:
            continue
        if resource.local_name in config.external_names:
            continue
        new_name = f"{config.name}-{resource.local_name}"
        resource.local_name = new_name
        resource.manifest["metadata"]["name"] = new_name


def set_namespace(graph: ResourceGraph, config: ReleaseConfig) -> None:
    """Set metadata.namespace on non-cluster-scoped resources."""
    for resource in graph.resources:
        if resource.kind not in CLUSTER_SCOPED_KINDS:
            resource.manifest.setdefault("metadata", {})["namespace"] = config.namespace


def set_tiller_labels(graph: ResourceGraph, config: ReleaseConfig) -> None:
    """Set tiller.dev labels on metadata, selectors, and pod templates.

    - metadata.labels: tiller.tirefireind.us/release, tiller.tirefireind.us/managed-by, tiller.tirefireind.us/component
    - selectors + pod template labels: tiller.tirefireind.us/release (for cross-release uniqueness)

    tiller.tirefireind.us/component is the unprefixed logical name (from tiller_meta["component"]).
    Combined with tiller.tirefireind.us/release in selectors, this is unique across releases.
    """
    for resource in graph.resources:
        component = resource.tiller_meta.get("component", resource.local_name)

        # Metadata labels
        meta = resource.manifest.setdefault("metadata", {})
        labels = meta.setdefault("labels", {})
        labels["tiller.tirefireind.us/release"] = config.name
        labels["tiller.tirefireind.us/managed-by"] = "tiller"
        labels["tiller.tirefireind.us/component"] = component

        # Inject tiller.tirefireind.us/release into selectors and pod template labels
        _inject_release_into_selectors(resource, config.name)


def _inject_release_into_selectors(resource: ManagedResource, release_name: str) -> None:
    """Add tiller.tirefireind.us/release to selectors and pod template labels for uniqueness."""
    kind = resource.kind

    if kind in ("Deployment", "StatefulSet", "DaemonSet"):
        spec = resource.manifest.get("spec", {})
        ml = spec.get("selector", {}).get("matchLabels", {})
        ml["tiller.tirefireind.us/release"] = release_name
        tl = spec.get("template", {}).get("metadata", {}).get("labels", {})
        tl["tiller.tirefireind.us/release"] = release_name

    elif kind == "CronJob":
        tmpl = (
            resource.manifest.get("spec", {})
            .get("jobTemplate", {})
            .get("spec", {})
            .get("template", {})
            .get("metadata", {})
        )
        tl = tmpl.get("labels", {})
        tl["tiller.tirefireind.us/release"] = release_name

    elif kind == "Service":
        sel = resource.manifest.get("spec", {}).get("selector", {})
        sel["tiller.tirefireind.us/release"] = release_name


def set_recommended_labels(graph: ResourceGraph, config: ReleaseConfig) -> None:
    """Set app.kubernetes.io/* recommended labels on all resources.

    Only sets labels that are not already present, so user-supplied values win.

    Per the Kubernetes recommended-labels spec, `name` identifies the
    application (e.g. "home-assistant"), `instance` identifies a unique
    deployment of that application, and `component` identifies the sub-thing
    within the application (e.g. "config-root", "secret"). Earlier versions
    wired `name` to the builder component, which made queries like
    `kubectl get all -l app.kubernetes.io/name=home-assistant` miss most
    of the release. `name` is now the release name; component carries the
    sub-thing.

    Labels set:
      - app.kubernetes.io/name        ← release name (the application)
      - app.kubernetes.io/instance    ← release name (this deploy of it)
      - app.kubernetes.io/component   ← builder name (tiller_meta["component"])
      - app.kubernetes.io/part-of     ← release name
      - app.kubernetes.io/managed-by  ← "tiller"
    """
    for resource in graph.resources:
        component = resource.tiller_meta.get("component", resource.local_name)
        labels = resource.manifest.setdefault("metadata", {}).setdefault("labels", {})
        labels.setdefault("app.kubernetes.io/name", config.name)
        labels.setdefault("app.kubernetes.io/instance", config.name)
        labels.setdefault("app.kubernetes.io/component", component)
        labels.setdefault("app.kubernetes.io/part-of", config.name)
        labels.setdefault("app.kubernetes.io/managed-by", "tiller")


def lint_standard_labels(graph: ResourceGraph, config: ReleaseConfig) -> None:
    """Warn if app.kubernetes.io/* labels are missing."""
    for resource in graph.resources:
        labels = resource.manifest.get("metadata", {}).get("labels", {})
        has_standard = any(k.startswith("app.kubernetes.io/") for k in labels)
        if not has_standard:
            warnings.warn(
                f"{resource.kind}/{resource.local_name}: missing app.kubernetes.io/* labels",
                stacklevel=1,
            )


def inject_pull_secrets(registry_map: dict[str, str]) -> Transform:
    """Factory: returns transform that injects imagePullSecrets by registry match."""

    def _transform(graph: ResourceGraph, config: ReleaseConfig) -> None:
        for resource in graph.resources:
            handler = get_handler(resource.kind)
            for image_loc in handler.find_image_refs(resource):
                registry = _parse_registry(image_loc.value)
                if registry in registry_map:
                    handler.inject_pull_secret(resource, registry_map[registry])

    return _transform


def ensure_namespace_pull_secret(dockerconfigjson_b64: str, secret_name: str) -> Transform:
    """Factory: emit the registry pull secret into every Namespace the release creates.

    A Namespace that Tiller creates is brand-new and has NO image-pull secret, so
    the first workload pulling from the private registry ImagePullBackOffs until
    someone hand-bootstraps one into it. This makes
    namespace creation self-provisioning: for each ``Namespace`` resource in the
    graph, a ``kubernetes.io/dockerconfigjson`` Secret named ``secret_name`` rides
    along in the same applyset — unless the release already declares one for that
    namespace.

    The secret is emitted no-prefix (the name is a fixed contract that
    ``inject_pull_secrets`` references verbatim) and only for namespaces the
    release actually creates — releases that deploy into a pre-existing namespace
    (the common case) emit nothing, so their pre-existing hand-managed secret is
    left untouched.
    """

    def _transform(graph: ResourceGraph, config: ReleaseConfig) -> None:
        ns_names = [r.manifest["metadata"]["name"] for r in graph.resources if r.kind == "Namespace"]
        for ns in ns_names:
            already_declared = False
            for r in graph.resources:
                if r.kind == "Secret" and r.local_name == secret_name:
                    if r.manifest.get("metadata", {}).get("namespace") == ns:
                        already_declared = True
                        break
            if already_declared:
                continue
            graph.add(
                ManagedResource(
                    manifest={
                        "apiVersion": "v1",
                        "kind": "Secret",
                        "type": "kubernetes.io/dockerconfigjson",
                        "metadata": {"name": secret_name, "namespace": ns},
                        "data": {".dockerconfigjson": dockerconfigjson_b64},
                    },
                    local_name=secret_name,
                    kind="Secret",
                    api_version="v1",
                    markers={"tiller.tirefireind.us/no-prefix"},
                )
            )

    return _transform


_POD_BEARING_KINDS = frozenset({"Deployment", "StatefulSet", "DaemonSet"})

_RELOADER_KINDS = _POD_BEARING_KINDS


def enable_reloader(graph: ResourceGraph, config: ReleaseConfig) -> None:
    """Annotate pod-bearing resources for Stakater Reloader.

    Emits explicit watch lists only — does NOT set
    ``reloader.stakater.com/auto: "true"``. Auto mode watches every
    configmap/secret mounted by the deployment and ignores per-resource
    opt-outs (``match: "false"`` only works in reloader's match-mode).
    Explicit lists give us per-resource control: ConfigMaps annotated
    with ``reloader.stakater.com/match: "false"`` are dropped from the
    list, which is the right knob for resources that are runtime-
    reconciled by the consumer (e.g. a config file it rewrites itself).

    Must run after ``discover_implicit_refs`` and ``prefix_names`` so
    refs carry their final names.
    """
    for resource in graph.resources:
        if resource.kind not in _RELOADER_KINDS:
            continue

        secrets = set()
        configmaps = set()
        for ref in resource.refs.values():
            target = ref._target
            target_annotations = (target.manifest.get("metadata") or {}).get("annotations") or {}
            if target_annotations.get("reloader.stakater.com/match") == "false":
                continue
            if target.kind == "Secret":
                secrets.add(target.local_name)
            elif target.kind == "ConfigMap":
                configmaps.add(target.local_name)

        annotations = resource.manifest.setdefault("metadata", {}).setdefault("annotations", {})
        if secrets:
            annotations["secret.reloader.stakater.com/reload"] = ",".join(sorted(secrets))
        if configmaps:
            annotations["configmap.reloader.stakater.com/reload"] = ",".join(sorted(configmaps))


SHARE_PROCESS_NAMESPACE_ANNOTATION = "tiller.tirefireind.us/share-process-namespace"


def share_process_namespace(graph: ResourceGraph, config: ReleaseConfig) -> None:
    """Set shareProcessNamespace on all pod-bearing resources by default.

    Enables the Kubernetes pause process as PID 1, which reaps zombie
    children. Prevents process leaks from tools that spawn subprocesses
    (e.g. Playwright browsers).

    Workloads whose container expects to BE PID 1 (s6-overlay, tini-as-init,
    other process supervisors) must opt out by annotating the workload:

        annotations = {
            "tiller.tirefireind.us/share-process-namespace": "false",
        }

    Symptom of forgetting: `s6-overlay-suexec: fatal: can only run as pid 1`
    in the container log on every restart.
    """
    for resource in graph.resources:
        annotations = resource.manifest.get("metadata", {}).get("annotations") or {}
        opt_out = annotations.pop(SHARE_PROCESS_NAMESPACE_ANNOTATION, None) == "false"
        if opt_out:
            continue
        if resource.kind in _POD_BEARING_KINDS:
            pod_spec = resource.manifest.get("spec", {}).get("template", {}).get("spec", {})
            pod_spec["shareProcessNamespace"] = True
        elif resource.kind == "CronJob":
            pod_spec = (
                resource.manifest.get("spec", {})
                .get("jobTemplate", {})
                .get("spec", {})
                .get("template", {})
                .get("spec", {})
            )
            pod_spec["shareProcessNamespace"] = True


PROMETHEUS_ANNOTATION = "tiller.tirefireind.us/prometheus"


# Marker values that opt a Service OUT of ServiceMonitor generation.
PROMETHEUS_OPT_OUT = {"false", "disabled", "off", "none", "no", "skip"}


def enable_prometheus_scrape(labels: dict[str, str] | None = None) -> Transform:
    """Factory: returns a transform that generates a ``ServiceMonitor`` per Service.

    The Prometheus Operator discovers targets via ``ServiceMonitor`` CRDs — it
    does NOT honor the legacy ``prometheus.io/scrape`` pod/service annotations.
    So we emit a real ServiceMonitor per Service instead of annotating.

    ``labels`` go on every generated ServiceMonitor. Pass whatever your
    Prometheus' ``serviceMonitorSelector`` matches: kube-prometheus-stack selects
    ``release: <its helm release name>`` by default, and ignores the rest.

    Default-on: every Service is scraped at ``/metrics`` on its metrics port
    unless it opts out with::

        annotations={"tiller.tirefireind.us/prometheus": "false"}

    The marker value also carries overrides as comma-separated key=value pairs,
    e.g. ``"scrape,port=metrics,path=/q/metrics,interval=15s"``. ``port`` names a
    Service port (falls back to a port named ``metrics``/``http``, else the first
    port); ``path`` defaults to ``/metrics``; ``interval`` defaults to ``30s``.

    The generated ServiceMonitor selects the Service by its
    ``tiller.tirefireind.us/release``+``component`` labels and lives in the
    release namespace, so it's part of the release's ApplySet (opting a Service
    out later prunes its ServiceMonitor on the next apply).
    """
    extra_labels = dict(labels or {})

    def _transform(graph: ResourceGraph, config: ReleaseConfig) -> None:
        generated: list[ManagedResource] = []
        for resource in graph.resources:
            if resource.kind != "Service":
                continue
            meta = resource.manifest.setdefault("metadata", {})
            annotations = meta.setdefault("annotations", {})
            # Consume the marker (empty/default => scrape). Explicit opt-out skips.
            marker = annotations.pop(PROMETHEUS_ANNOTATION, "scrape") or "scrape"
            tokens = [p.strip() for p in marker.split(",")]
            if tokens[0].lower() in PROMETHEUS_OPT_OUT:
                continue

            opts: dict[str, str] = {}
            for part in tokens[1:]:
                if "=" in part:
                    k, v = part.split("=", 1)
                    opts[k.strip()] = v.strip()

            ports = resource.manifest.get("spec", {}).get("ports", []) or []
            if not ports:
                continue  # nothing to scrape

            endpoint: dict = {"path": opts.get("path", "/metrics"), "interval": opts.get("interval", "30s")}
            if port_override := opts.get("port"):
                endpoint["port"] = port_override
            else:
                named = {p.get("name"): p for p in ports if p.get("name")}
                if "metrics" in named:
                    endpoint["port"] = "metrics"
                elif "http" in named:
                    endpoint["port"] = "http"
                elif named:
                    endpoint["port"] = next(iter(named))
                else:
                    # No named ports — target the first port number directly.
                    endpoint["targetPort"] = ports[0].get("port")

            svc_labels = meta.get("labels", {})
            selector_labels = {
                k: svc_labels[k]
                for k in ("tiller.tirefireind.us/release", "tiller.tirefireind.us/component")
                if k in svc_labels
            }
            if not selector_labels:
                selector_labels = {"app.kubernetes.io/name": svc_labels.get("app.kubernetes.io/name", config.name)}

            component = resource.tiller_meta.get("component", resource.local_name)
            sm = ManagedResource(
                manifest={
                    "apiVersion": "monitoring.coreos.com/v1",
                    "kind": "ServiceMonitor",
                    "metadata": {
                        "name": f"{meta['name']}-metrics",
                        "namespace": config.namespace,
                        "labels": {
                            **extra_labels,
                            "tiller.tirefireind.us/release": config.name,
                            "tiller.tirefireind.us/managed-by": "tiller",
                            "tiller.tirefireind.us/component": component,
                            "app.kubernetes.io/name": config.name,
                            "app.kubernetes.io/instance": config.name,
                            "app.kubernetes.io/part-of": config.name,
                            "app.kubernetes.io/managed-by": "tiller",
                        },
                    },
                    "spec": {
                        "selector": {"matchLabels": selector_labels},
                        "namespaceSelector": {"matchNames": [config.namespace]},
                        "endpoints": [endpoint],
                    },
                },
                local_name=f"{resource.local_name}-metrics",
                kind="ServiceMonitor",
                api_version="monitoring.coreos.com/v1",
                markers={"tiller.tirefireind.us/no-prefix"},
                tiller_meta={"component": component},
            )
            generated.append(sm)

        for sm in generated:
            graph.add(sm)

    return _transform


def create_namespace(graph: ResourceGraph, config: ReleaseConfig) -> None:
    """Prepend Namespace resource if create_namespace is set."""
    if not config.create_namespace:
        return
    ns = ManagedResource(
        manifest={
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": {"name": config.namespace},
        },
        local_name=config.namespace,
        kind="Namespace",
        api_version="v1",
        markers={"tiller.tirefireind.us/no-prefix"},
    )
    graph.resources.insert(0, ns)


CORE_PIPELINE: list[Transform] = [
    discover_implicit_refs,
    prefix_names,
    set_namespace,
    set_tiller_labels,
]

DEFAULT_PIPELINE: list[Transform] = [
    *CORE_PIPELINE,
    lint_standard_labels,
]
