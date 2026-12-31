"""Builder functions for common Kubernetes resource types.

Rule authors use LOCAL names -- no prefixes, no namespace.
Builders return ManagedResource instances with tiller.dev selectors.

All builder parameters are keyword-only (Bazel style).
"""

from typing import Any

import yaml

from tiller.model import ManagedResource
from tiller.types import ImageRef, K8sFieldRef, K8sSecretKeyRef


def _env_list(env: dict[str, Any] | None) -> list[dict]:
    """Convert a dict of env vars to a k8s env list.

    Values can be:
    - str: plain value
    - K8sSecretKeyRef: valueFrom.secretKeyRef
    - K8sFieldRef: valueFrom.fieldRef (pod metadata / spec)
    """
    if not env:
        return []
    result = []
    for name, value in env.items():
        if isinstance(value, K8sSecretKeyRef):
            result.append(
                {
                    "name": name,
                    "valueFrom": {
                        "secretKeyRef": {
                            "name": value.secret_name,
                            "key": value.key,
                            "optional": value.optional,
                        }
                    },
                }
            )
        elif isinstance(value, K8sFieldRef):
            field_ref: dict[str, Any] = {"fieldPath": value.field_path}
            if value.api_version is not None:
                field_ref["apiVersion"] = value.api_version
            result.append(
                {
                    "name": name,
                    "valueFrom": {"fieldRef": field_ref},
                }
            )
        else:
            result.append({"name": name, "value": str(value)})
    return result


def _build_container(
    *,
    name: str,
    image: ImageRef | str,
    port: int | None = None,
    env: dict[str, Any] | None = None,
    env_from: list[dict] | None = None,
    volume_mounts: list[dict] | None = None,
    resources: dict | None = None,
    liveness_probe: dict | None = None,
    readiness_probe: dict | None = None,
    startup_probe: dict | None = None,
    command: list[str] | None = None,
    args: list[str] | None = None,
    image_pull_policy: str | None = None,
    security_context: dict | None = None,
) -> dict[str, Any]:
    """Build a container spec dict."""
    container: dict[str, Any] = {
        "name": name,
        "image": image if isinstance(image, str) else str(image),
    }
    if image_pull_policy:
        container["imagePullPolicy"] = image_pull_policy
    if command:
        container["command"] = command
    if args:
        container["args"] = args
    if env:
        container["env"] = _env_list(env)
    if env_from:
        container["envFrom"] = env_from
    if port:
        container["ports"] = [{"containerPort": port, "name": "http"}]
    if volume_mounts:
        container["volumeMounts"] = volume_mounts
    if resources:
        container["resources"] = resources
    if security_context:
        container["securityContext"] = security_context
    if liveness_probe:
        container["livenessProbe"] = liveness_probe
    if readiness_probe:
        container["readinessProbe"] = readiness_probe
    if startup_probe:
        container["startupProbe"] = startup_probe
    return container


def _build_pod_spec(
    container: dict[str, Any],
    *,
    volumes: list[dict] | None = None,
    service_account_name: str | None = None,
    restart_policy: str | None = None,
    security_context: dict | None = None,
    termination_grace_period_seconds: int | None = None,
    host_network: bool = False,
    runtime_class_name: str | None = None,
    init_containers: list[dict] | None = None,
    host_aliases: list[dict] | None = None,
) -> dict[str, Any]:
    """Build a pod spec dict."""
    pod_spec: dict[str, Any] = {"containers": [container]}
    if init_containers:
        pod_spec["initContainers"] = list(init_containers)
    if host_network:
        pod_spec["hostNetwork"] = True
    if runtime_class_name:
        pod_spec["runtimeClassName"] = runtime_class_name
    if volumes:
        pod_spec["volumes"] = volumes
    if service_account_name:
        pod_spec["serviceAccountName"] = service_account_name
    if restart_policy:
        pod_spec["restartPolicy"] = restart_policy
    if security_context:
        pod_spec["securityContext"] = security_context
    if termination_grace_period_seconds is not None:
        pod_spec["terminationGracePeriodSeconds"] = termination_grace_period_seconds
    if host_aliases:
        pod_spec["hostAliases"] = list(host_aliases)
    return pod_spec


# ---------------------------------------------------------------------------
# Cluster-level builders
# ---------------------------------------------------------------------------


def namespace(
    *,
    name: str,
    labels: dict[str, str] | None = None,
    annotations: dict[str, str] | None = None,
) -> ManagedResource:
    metadata: dict[str, Any] = {"name": name}
    if labels:
        metadata["labels"] = labels
    if annotations:
        metadata["annotations"] = annotations

    manifest = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": metadata,
    }

    return ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="Namespace",
        api_version="v1",
        markers={"tiller.tirefireind.us/no-prefix"},
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def http_probe(
    *,
    path: str = "/health",
    port: str = "http",
    initial_delay: int = 5,
    period: int = 30,
    timeout: int | None = None,
    failure_threshold: int | None = None,
) -> dict:
    out = {
        "httpGet": {"path": path, "port": port},
        "initialDelaySeconds": initial_delay,
        "periodSeconds": period,
    }
    if timeout is not None:
        out["timeoutSeconds"] = timeout
    if failure_threshold is not None:
        out["failureThreshold"] = failure_threshold
    return out


# ---------------------------------------------------------------------------
# Volume mount helpers
# ---------------------------------------------------------------------------


def pvc_mount(
    pvc_ref: ManagedResource,
    mount_path: str,
    *,
    name: str | None = None,
    read_only: bool = False,
    sub_path: str | None = None,
) -> tuple[dict, dict]:
    """Create a volume + mount pair for a PVC.

    Returns (volume_dict, mount_dict) for use in volumes= and volume_mounts=.
    """
    vol_name = name or pvc_ref.local_name
    volume = {"name": vol_name, "persistentVolumeClaim": {"claimName": pvc_ref.local_name}}
    mount: dict[str, Any] = {"name": vol_name, "mountPath": mount_path}
    if read_only:
        mount["readOnly"] = True
    if sub_path:
        mount["subPath"] = sub_path
    return volume, mount


def configmap_mount(
    cm_ref: ManagedResource,
    mount_path: str,
    *,
    name: str | None = None,
    keys: list[str] | None = None,
    read_only: bool = True,
) -> tuple[dict, list[dict]]:
    """Create a volume + mount(s) for a ConfigMap.

    If keys is None, mounts the entire ConfigMap at mount_path.
    If keys is a list, creates a subPath mount for each key under mount_path.

    Returns (volume_dict, list_of_mount_dicts).
    """
    vol_name = name or cm_ref.local_name
    volume = {"name": vol_name, "configMap": {"name": cm_ref.local_name}}

    if keys is None:
        mount: dict[str, Any] = {"name": vol_name, "mountPath": mount_path}
        if read_only:
            mount["readOnly"] = True
        return volume, [mount]

    mounts = []
    for key in keys:
        m: dict[str, Any] = {
            "name": vol_name,
            "mountPath": f"{mount_path.rstrip('/')}/{key}",
            "subPath": key,
        }
        if read_only:
            m["readOnly"] = True
        mounts.append(m)
    return volume, mounts


def secret_mount(
    secret_ref: ManagedResource,
    mount_path: str,
    *,
    name: str | None = None,
    keys: list[str] | None = None,
    read_only: bool = True,
) -> tuple[dict, list[dict]]:
    """Create a volume + mount(s) for a Secret. Same interface as configmap_mount."""
    vol_name = name or secret_ref.local_name
    volume = {"name": vol_name, "secret": {"secretName": secret_ref.local_name}}

    if keys is None:
        mount: dict[str, Any] = {"name": vol_name, "mountPath": mount_path}
        if read_only:
            mount["readOnly"] = True
        return volume, [mount]

    mounts = []
    for key in keys:
        m: dict[str, Any] = {
            "name": vol_name,
            "mountPath": f"{mount_path.rstrip('/')}/{key}",
            "subPath": key,
        }
        if read_only:
            m["readOnly"] = True
        mounts.append(m)
    return volume, mounts


def merge_mounts(
    *specs: tuple[dict, dict | list[dict]],
) -> tuple[list[dict], list[dict]]:
    """Merge multiple (volume, mount_or_mounts) tuples into volumes and volume_mounts lists.

    Each spec is either:
    - (volume_dict, mount_dict) from pvc_mount()
    - (volume_dict, [mount_dict, ...]) from configmap_mount()/secret_mount()
    """
    volumes: list[dict] = []
    mounts: list[dict] = []
    for volume, mount_or_mounts in specs:
        volumes.append(volume)
        if isinstance(mount_or_mounts, list):
            mounts.extend(mount_or_mounts)
        else:
            mounts.append(mount_or_mounts)
    return volumes, mounts


# ---------------------------------------------------------------------------
# Workload builders
# ---------------------------------------------------------------------------


def deployment(
    *,
    name: str,
    image: ImageRef | str,
    port: int | None = None,
    env: dict[str, Any] | None = None,
    env_from: list[dict] | None = None,
    volumes: list[dict] | None = None,
    volume_mounts: list[dict] | None = None,
    replicas: int | None = 1,
    resources: dict | None = None,
    liveness_probe: dict | None = None,
    readiness_probe: dict | None = None,
    startup_probe: dict | None = None,
    command: list[str] | None = None,
    args: list[str] | None = None,
    container_name: str | None = None,
    container_security_context: dict | None = None,
    image_pull_policy: str | None = None,
    selector: dict[str, str] | None = None,
    pod_labels: dict[str, str] | None = None,
    service_account_name: str | None = None,
    extra_containers: list[dict] | None = None,
    node_selector: dict[str, str] | None = None,
    affinity: dict | None = None,
    annotations: dict[str, str] | None = None,
    termination_grace_period_seconds: int | None = None,
    host_network: bool = False,
    runtime_class_name: str | None = None,
    init_containers: list[dict] | None = None,
    strategy: dict | None = None,
    revision_history_limit: int | None = None,
    host_aliases: list[dict] | None = None,
    pod_security_context: dict | None = None,
) -> ManagedResource:
    container = _build_container(
        name=container_name or name,
        image=image,
        port=port,
        env=env,
        env_from=env_from,
        volume_mounts=volume_mounts,
        resources=resources,
        liveness_probe=liveness_probe,
        readiness_probe=readiness_probe,
        startup_probe=startup_probe,
        command=command,
        args=args,
        image_pull_policy=image_pull_policy,
        security_context=container_security_context,
    )
    pod_spec = _build_pod_spec(
        container,
        volumes=volumes,
        service_account_name=service_account_name,
        termination_grace_period_seconds=termination_grace_period_seconds,
        host_network=host_network,
        runtime_class_name=runtime_class_name,
        init_containers=init_containers,
        host_aliases=host_aliases,
        security_context=pod_security_context,
    )
    if extra_containers:
        pod_spec["containers"].extend(extra_containers)
    if affinity:
        pod_spec["affinity"] = affinity
    if node_selector:
        pod_spec["nodeSelector"] = node_selector
    labels = selector or {"tiller.tirefireind.us/component": name}

    # Pod-template-only labels: merged into the template metadata but NOT the
    # selector. A Deployment's selector is immutable after creation, so extra
    # attribution labels (app.kubernetes.io/*, etc.) must go on the template
    # alone — the selector stays a stable subset, which Kubernetes requires.
    template_labels = dict(labels)
    if pod_labels:
        template_labels.update(pod_labels)

    metadata: dict[str, Any] = {"name": name}
    if annotations:
        metadata["annotations"] = annotations

    # Omit spec.replicas when None so a HorizontalPodAutoscaler that
    # targets this Deployment can own the replica count without being
    # overwritten on every `kubectl apply`.
    spec: dict[str, Any] = {
        "selector": {"matchLabels": dict(labels)},
        "template": {
            "metadata": {"labels": template_labels},
            "spec": pod_spec,
        },
    }
    if replicas is not None:
        spec["replicas"] = replicas
    if strategy:
        spec["strategy"] = strategy
    if revision_history_limit is not None:
        spec["revisionHistoryLimit"] = revision_history_limit

    manifest = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": metadata,
        "spec": spec,
    }

    return ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="Deployment",
        api_version="apps/v1",
    )


def statefulset(
    *,
    name: str,
    image: ImageRef | str,
    port: int | None = None,
    env: dict[str, Any] | None = None,
    env_from: list[dict] | None = None,
    volumes: list[dict] | None = None,
    volume_mounts: list[dict] | None = None,
    replicas: int | None = 1,
    resources: dict | None = None,
    liveness_probe: dict | None = None,
    readiness_probe: dict | None = None,
    command: list[str] | None = None,
    args: list[str] | None = None,
    container_name: str | None = None,
    container_security_context: dict | None = None,
    selector: dict[str, str] | None = None,
    service_account_name: str | None = None,
    service_name: str | None = None,
    volume_claim_templates: list[dict] | None = None,
    init_containers: list[dict] | None = None,
    pod_security_context: dict | None = None,
    node_selector: dict[str, str] | None = None,
    annotations: dict[str, str] | None = None,
    host_aliases: list[dict] | None = None,
    extra_containers: list[dict] | None = None,
    affinity: dict | None = None,
    update_strategy: dict | None = None,
    pod_management_policy: str | None = None,
) -> ManagedResource:
    container = _build_container(
        name=container_name or name,
        image=image,
        port=port,
        env=env,
        env_from=env_from,
        volume_mounts=volume_mounts,
        resources=resources,
        liveness_probe=liveness_probe,
        readiness_probe=readiness_probe,
        command=command,
        args=args,
        security_context=container_security_context,
    )
    pod_spec = _build_pod_spec(
        container,
        volumes=volumes,
        service_account_name=service_account_name,
        security_context=pod_security_context,
        init_containers=init_containers,
        host_aliases=host_aliases,
    )
    if extra_containers:
        pod_spec["containers"].extend(extra_containers)
    if affinity:
        pod_spec["affinity"] = affinity
    if node_selector:
        pod_spec["nodeSelector"] = node_selector
    labels = selector or {"tiller.tirefireind.us/component": name}

    metadata: dict[str, Any] = {"name": name}
    if annotations:
        metadata["annotations"] = annotations

    spec: dict[str, Any] = {
        "selector": {"matchLabels": dict(labels)},
        "template": {
            "metadata": {"labels": dict(labels)},
            "spec": pod_spec,
        },
    }
    if replicas is not None:
        spec["replicas"] = replicas
    if service_name:
        spec["serviceName"] = service_name
    if volume_claim_templates:
        spec["volumeClaimTemplates"] = volume_claim_templates
    if update_strategy:
        spec["updateStrategy"] = update_strategy
    if pod_management_policy:
        spec["podManagementPolicy"] = pod_management_policy

    manifest = {
        "apiVersion": "apps/v1",
        "kind": "StatefulSet",
        "metadata": metadata,
        "spec": spec,
    }

    return ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="StatefulSet",
        api_version="apps/v1",
    )


def daemonset(
    *,
    name: str,
    image: ImageRef | str,
    port: int | None = None,
    env: dict[str, Any] | None = None,
    env_from: list[dict] | None = None,
    volumes: list[dict] | None = None,
    volume_mounts: list[dict] | None = None,
    resources: dict | None = None,
    liveness_probe: dict | None = None,
    readiness_probe: dict | None = None,
    command: list[str] | None = None,
    args: list[str] | None = None,
    container_name: str | None = None,
    container_security_context: dict | None = None,
    selector: dict[str, str] | None = None,
    service_account_name: str | None = None,
    init_containers: list[dict] | None = None,
    extra_containers: list[dict] | None = None,
    pod_security_context: dict | None = None,
    node_selector: dict[str, str] | None = None,
    annotations: dict[str, str] | None = None,
    host_aliases: list[dict] | None = None,
    affinity: dict | None = None,
    tolerations: list[dict] | None = None,
    update_strategy: dict | None = None,
) -> ManagedResource:
    container = _build_container(
        name=container_name or name,
        image=image,
        port=port,
        env=env,
        env_from=env_from,
        volume_mounts=volume_mounts,
        resources=resources,
        liveness_probe=liveness_probe,
        readiness_probe=readiness_probe,
        command=command,
        args=args,
        security_context=container_security_context,
    )
    pod_spec = _build_pod_spec(
        container,
        volumes=volumes,
        service_account_name=service_account_name,
        security_context=pod_security_context,
        init_containers=init_containers,
        host_aliases=host_aliases,
    )
    if extra_containers:
        pod_spec["containers"].extend(extra_containers)
    if affinity:
        pod_spec["affinity"] = affinity
    # A DaemonSet is not exempt from taints -- it bypasses the scheduler's
    # spreading, not its admission -- and carries no implicit toleration for a
    # custom taint. A node tainted to keep general workloads off it therefore
    # also refuses the DaemonSet that motivated adding the node, silently, by
    # leaving the pod Pending.
    if tolerations:
        pod_spec["tolerations"] = tolerations
    if node_selector:
        pod_spec["nodeSelector"] = node_selector
    labels = selector or {"tiller.tirefireind.us/component": name}

    metadata: dict[str, Any] = {"name": name}
    if annotations:
        metadata["annotations"] = annotations

    spec: dict[str, Any] = {
        "selector": {"matchLabels": dict(labels)},
        "template": {
            "metadata": {"labels": dict(labels)},
            "spec": pod_spec,
        },
    }
    if update_strategy:
        spec["updateStrategy"] = update_strategy

    manifest = {
        "apiVersion": "apps/v1",
        "kind": "DaemonSet",
        "metadata": metadata,
        "spec": spec,
    }

    return ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="DaemonSet",
        api_version="apps/v1",
    )


def job(
    *,
    name: str,
    image: ImageRef | str,
    command: list[str] | None = None,
    args: list[str] | None = None,
    env: dict[str, Any] | None = None,
    volumes: list[dict] | None = None,
    volume_mounts: list[dict] | None = None,
    resources: dict | None = None,
    active_deadline_seconds: int | None = None,
    backoff_limit: int = 1,
    restart_policy: str = "Never",
    container_name: str | None = None,
    service_account_name: str | None = None,
    labels: dict[str, str] | None = None,
) -> ManagedResource:
    container = _build_container(
        name=container_name or name,
        image=image,
        env=env,
        volume_mounts=volume_mounts,
        resources=resources,
        command=command,
        args=args,
    )
    pod_spec = _build_pod_spec(
        container,
        volumes=volumes,
        service_account_name=service_account_name,
        restart_policy=restart_policy,
    )

    pod_labels = {"tiller.tirefireind.us/component": name}
    if labels:
        pod_labels.update(labels)

    job_spec: dict[str, Any] = {
        "backoffLimit": backoff_limit,
        "template": {
            "metadata": {"labels": pod_labels},
            "spec": pod_spec,
        },
    }
    if active_deadline_seconds:
        job_spec["activeDeadlineSeconds"] = active_deadline_seconds

    manifest = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name},
        "spec": job_spec,
    }

    return ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="Job",
        api_version="batch/v1",
    )


def cronjob(
    *,
    name: str,
    schedule: str,
    image: ImageRef | str,
    command: list[str] | None = None,
    args: list[str] | None = None,
    env: dict[str, Any] | None = None,
    volumes: list[dict] | None = None,
    volume_mounts: list[dict] | None = None,
    resources: dict | None = None,
    active_deadline_seconds: int | None = None,
    ttl_seconds_after_finished: int | None = None,
    backoff_limit: int = 1,
    concurrency_policy: str = "Forbid",
    successful_jobs_history_limit: int = 3,
    failed_jobs_history_limit: int = 3,
    restart_policy: str = "Never",
    labels: dict[str, str] | None = None,
    container_name: str | None = None,
    service_account_name: str | None = None,
    node_selector: dict[str, str] | None = None,
    security_context: dict | None = None,
    time_zone: str | None = None,
    termination_grace_period_seconds: int | None = None,
) -> ManagedResource:
    container = _build_container(
        name=container_name or name,
        image=image,
        env=env,
        volume_mounts=volume_mounts,
        resources=resources,
        command=command,
        args=args,
    )
    pod_spec = _build_pod_spec(
        container,
        volumes=volumes,
        service_account_name=service_account_name,
        restart_policy=restart_policy,
        security_context=security_context,
        termination_grace_period_seconds=termination_grace_period_seconds,
    )
    if node_selector:
        pod_spec["nodeSelector"] = node_selector

    pod_labels = {"tiller.tirefireind.us/component": name}
    if labels:
        pod_labels.update(labels)

    job_spec: dict[str, Any] = {
        "backoffLimit": backoff_limit,
        "template": {
            "metadata": {"labels": pod_labels},
            "spec": pod_spec,
        },
    }
    if active_deadline_seconds:
        job_spec["activeDeadlineSeconds"] = active_deadline_seconds
    if ttl_seconds_after_finished is not None:
        job_spec["ttlSecondsAfterFinished"] = ttl_seconds_after_finished

    cron_spec: dict[str, Any] = {
        "schedule": schedule,
        "concurrencyPolicy": concurrency_policy,
        "successfulJobsHistoryLimit": successful_jobs_history_limit,
        "failedJobsHistoryLimit": failed_jobs_history_limit,
        "jobTemplate": {"spec": job_spec},
    }
    if time_zone:
        cron_spec["timeZone"] = time_zone

    manifest = {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {"name": name},
        "spec": cron_spec,
    }

    return ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="CronJob",
        api_version="batch/v1",
    )


# ---------------------------------------------------------------------------
# Networking builders
# ---------------------------------------------------------------------------


def service(
    *,
    name: str,
    port: int = 80,
    target_port: int | str | None = None,
    type: str = "ClusterIP",
    selector: dict[str, str] | None = None,
    annotations: dict[str, str] | None = None,
    cluster_ip: str | None = None,
    ports: list[dict] | None = None,
) -> ManagedResource:
    """Build a Service.

    For the common single-port case use `port=`/`target_port=`. For a
    multi-port Service (e.g. one pod exposing several named gRPC/HTTP ports
    under one DNS name) pass `ports=` with a list of raw port dicts; it
    overrides `port`/`target_port`.
    """
    if ports is not None:
        port_specs = ports
    else:
        port_spec: dict[str, Any] = {
            "port": port,
            "protocol": "TCP",
            "name": "http",
        }
        if target_port is not None:
            port_spec["targetPort"] = target_port
        port_specs = [port_spec]

    sel = selector or {"tiller.tirefireind.us/component": name}

    metadata: dict[str, Any] = {"name": name}
    if annotations:
        metadata["annotations"] = dict(annotations)

    spec: dict[str, Any] = {
        "type": type,
        "ports": port_specs,
        "selector": dict(sel),
    }
    if cluster_ip is not None:
        spec["clusterIP"] = cluster_ip

    manifest = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": metadata,
        "spec": spec,
    }

    return ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="Service",
        api_version="v1",
    )


def ingress(
    *,
    name: str,
    host: str | None = None,
    hosts: list[str] | None = None,
    service_ref: ManagedResource | None = None,
    service_name: str | None = None,
    service_port: str | int = "http",
    path: str = "/",
    path_type: str = "Prefix",
    paths: list[dict] | None = None,
    tls: bool = True,
    tls_secret: str | None = None,
    cluster_issuer: str | None = None,
    ingress_class: str | None = None,
    annotations: dict[str, str] | None = None,
) -> ManagedResource:
    """Build an Ingress resource.

    For simple single-path ingresses, use `path=` and `service_ref=` or `service_name=`.
    For multi-path ingresses, use `paths=` with a list of raw path dicts.

    Pass a single `host=` for one hostname, or `hosts=[...]` to route several
    hostnames (e.g. an apex + its ``www`` alias) to the same backend under one
    ingress. Every host gets an identical rule and they share a single TLS
    certificate. `tls_secret=` overrides the derived secret name (default:
    ``<first-host with dots→dashes>-ssl-secret``), which matters when several
    hosts must live in one cert whose name is keyed off the apex.

    `ingress_class` omitted leaves ``spec.ingressClassName`` unset, so the
    cluster's default IngressClass serves it. `cluster_issuer` names the
    cert-manager ClusterIssuer to annotate; omitted, no annotation is written. A
    site that wants its own defaults for either fills them in from a transform.
    """
    if hosts is not None and host is not None:
        raise ValueError("ingress(): pass either host= or hosts=, not both")
    all_hosts = list(hosts) if hosts is not None else ([host] if host is not None else [])
    if not all_hosts:
        raise ValueError("ingress(): one of host= or hosts= is required")

    backend_service = service_name or (service_ref.local_name if service_ref else name)
    ann = {}
    if cluster_issuer:
        ann["cert-manager.io/cluster-issuer"] = cluster_issuer
    if annotations:
        ann.update(annotations)

    if paths is not None:
        ingress_paths = paths
    else:
        ingress_paths = [
            {
                "path": path,
                "pathType": path_type,
                "backend": {
                    "service": {
                        "name": backend_service,
                        "port": {"name": service_port} if isinstance(service_port, str) else {"number": service_port},
                    }
                },
            }
        ]

    spec: dict[str, Any] = {}
    if ingress_class:
        spec["ingressClassName"] = ingress_class
    spec["rules"] = [{"host": it, "http": {"paths": ingress_paths}} for it in all_hosts]
    if tls:
        secret_name = tls_secret or (all_hosts[0].replace(".", "-") + "-ssl-secret")
        spec["tls"] = [{"hosts": all_hosts, "secretName": secret_name}]

    result_manifest: dict[str, Any] = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "Ingress",
        "metadata": {"name": name},
        "spec": spec,
    }
    if ann:
        result_manifest["metadata"]["annotations"] = ann

    mr = ManagedResource(
        manifest=result_manifest,
        local_name=name,
        kind="Ingress",
        api_version="networking.k8s.io/v1",
    )

    if service_ref is not None and paths is None:
        # Every host's rule points at the same backend; rewrite each on the
        # rename pass so the prefixed service name resolves in all of them.
        for i in range(len(all_hosts)):
            mr.refs[f"spec.rules.{i}.http.paths.0.backend.service.name"] = service_ref.ref

    return mr


def network_policy(
    *,
    name: str,
    pod_selector: dict[str, str] | None = None,
    ingress_rules: list[dict] | None = None,
    egress_rules: list[dict] | None = None,
    policy_types: list[str] | None = None,
) -> ManagedResource:
    spec: dict[str, Any] = {
        "podSelector": {"matchLabels": pod_selector or {}},
    }
    if ingress_rules is not None:
        spec["ingress"] = ingress_rules
    if egress_rules is not None:
        spec["egress"] = egress_rules
    if policy_types:
        spec["policyTypes"] = policy_types

    manifest = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": name},
        "spec": spec,
    }

    return ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="NetworkPolicy",
        api_version="networking.k8s.io/v1",
    )


# ---------------------------------------------------------------------------
# Storage builders
# ---------------------------------------------------------------------------


def persistent_volume(
    *,
    name: str,
    capacity: str,
    storage_class: str | None = None,
    access_modes: list[str] | None = None,
    local_path: str | None = None,
    node_hostname: str | None = None,
    persistent_volume_reclaim_policy: str | None = None,
    extra_spec: dict | None = None,
) -> ManagedResource:
    """Build a PersistentVolume.

    The common case is a manual local PV pinned to a single node: pass
    `local_path` (the host directory) and `node_hostname` (the node it
    lives on). Other volume sources go via `extra_spec`, which is merged
    over the constructed spec.

    PVs are cluster-scoped; the namespace transform skips them automatically.
    """
    spec: dict[str, Any] = {
        "capacity": {"storage": capacity},
        "accessModes": access_modes or ["ReadWriteOnce"],
    }
    # `is not None`, not truthiness: an explicit "" must render storageClassName: ""
    # (which disables the default-StorageClass admission injection and pins the
    # volume to STATIC binding). Truthiness would drop "" and let k8s inject the
    # cluster default. Pass None (the default) to omit the field entirely.
    if storage_class is not None:
        spec["storageClassName"] = storage_class
    if persistent_volume_reclaim_policy:
        spec["persistentVolumeReclaimPolicy"] = persistent_volume_reclaim_policy
    if local_path:
        spec["local"] = {"path": local_path}
    if node_hostname:
        spec["nodeAffinity"] = {
            "required": {
                "nodeSelectorTerms": [
                    {
                        "matchExpressions": [
                            {
                                "key": "kubernetes.io/hostname",
                                "operator": "In",
                                "values": [node_hostname],
                            }
                        ],
                    }
                ],
            },
        }
    if extra_spec:
        spec.update(extra_spec)

    manifest = {
        "apiVersion": "v1",
        "kind": "PersistentVolume",
        "metadata": {"name": name},
        "spec": spec,
    }

    return ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="PersistentVolume",
        api_version="v1",
    )


def pvc(
    *,
    name: str,
    request: str = "1Gi",
    storage_class: str | None = None,
    access_modes: list[str] | None = None,
    annotations: dict[str, str] | None = None,
    volume_name: str | None = None,
    volume_name_ref: ManagedResource | None = None,
) -> ManagedResource:
    spec: dict[str, Any] = {
        "accessModes": access_modes or ["ReadWriteOnce"],
        "resources": {"requests": {"storage": request}},
    }
    # `is not None`, not truthiness: an explicit "" must render storageClassName: ""
    # so a PVC binds STATICALLY to a pre-provisioned PV instead of the default
    # StorageClass admission controller injecting the cluster default (which
    # dynamic-provisions a fresh volume and leaves the PVC Pending against the PV
    # it was meant to claim). Pass None (the default) to omit and use the default.
    if storage_class is not None:
        spec["storageClassName"] = storage_class
    if volume_name_ref is not None:
        # Local name today; the resolve_refs pass rewrites it to the
        # prefixed name after the rename transform runs.
        spec["volumeName"] = volume_name_ref.local_name
    elif volume_name:
        spec["volumeName"] = volume_name

    result_manifest: dict[str, Any] = {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {"name": name},
        "spec": spec,
    }
    if annotations:
        result_manifest["metadata"]["annotations"] = annotations

    mr = ManagedResource(
        manifest=result_manifest,
        local_name=name,
        kind="PersistentVolumeClaim",
        api_version="v1",
    )

    if volume_name_ref is not None:
        mr.refs["spec.volumeName"] = volume_name_ref.ref

    return mr


# ---------------------------------------------------------------------------
# Config/Secret builders
# ---------------------------------------------------------------------------


def secret(
    *,
    name: str,
    data: dict[str, str],
    type: str = "Opaque",
    annotations: dict[str, str] | None = None,
) -> ManagedResource:
    metadata: dict[str, Any] = {"name": name}
    if annotations:
        metadata["annotations"] = annotations
    manifest: dict[str, Any] = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": metadata,
        "type": type,
    }
    if data:
        manifest["stringData"] = dict(data)

    return ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="Secret",
        api_version="v1",
    )


def configmap(
    *,
    name: str,
    data: dict[str, str],
    annotations: dict[str, str] | None = None,
) -> ManagedResource:
    metadata: dict[str, Any] = {"name": name}
    if annotations:
        metadata["annotations"] = annotations
    manifest = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": metadata,
        "data": data,
    }

    return ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="ConfigMap",
        api_version="v1",
    )


# ---------------------------------------------------------------------------
# RBAC builders
# ---------------------------------------------------------------------------


def service_account(
    *,
    name: str,
    annotations: dict[str, str] | None = None,
) -> ManagedResource:
    manifest: dict[str, Any] = {
        "apiVersion": "v1",
        "kind": "ServiceAccount",
        "metadata": {"name": name},
    }
    if annotations:
        manifest["metadata"]["annotations"] = annotations

    return ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="ServiceAccount",
        api_version="v1",
    )


def role(
    *,
    name: str,
    rules: list[dict],
) -> ManagedResource:
    manifest = {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "Role",
        "metadata": {"name": name},
        "rules": rules,
    }

    return ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="Role",
        api_version="rbac.authorization.k8s.io/v1",
    )


def cluster_role(
    *,
    name: str,
    rules: list[dict],
) -> ManagedResource:
    manifest = {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "ClusterRole",
        "metadata": {"name": name},
        "rules": rules,
    }

    return ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="ClusterRole",
        api_version="rbac.authorization.k8s.io/v1",
        markers={"tiller.tirefireind.us/no-prefix"},
    )


def role_binding(
    *,
    name: str,
    role_ref: ManagedResource | None = None,
    role_name: str | None = None,
    subjects: list[dict] | None = None,
    service_account_ref: ManagedResource | None = None,
    service_account_name: str | None = None,
    service_account_namespace: str | None = None,
) -> ManagedResource:
    ref_name = role_name or (role_ref.local_name if role_ref else name)
    ref_kind = "Role"
    if role_ref and role_ref.kind == "ClusterRole":
        ref_kind = "ClusterRole"

    subj = list(subjects or [])
    if service_account_ref or service_account_name:
        sa_name = service_account_name or (service_account_ref.local_name if service_account_ref else None)
        if sa_name:
            sa_entry: dict[str, str] = {
                "kind": "ServiceAccount",
                "name": sa_name,
            }
            if service_account_namespace:
                sa_entry["namespace"] = service_account_namespace
            subj.append(sa_entry)

    manifest = {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "RoleBinding",
        "metadata": {"name": name},
        "roleRef": {
            "apiGroup": "rbac.authorization.k8s.io",
            "kind": ref_kind,
            "name": ref_name,
        },
        "subjects": subj,
    }

    mr = ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="RoleBinding",
        api_version="rbac.authorization.k8s.io/v1",
    )

    if role_ref is not None:
        mr.refs["roleRef.name"] = role_ref.ref
    if service_account_ref is not None:
        idx = len(subj) - 1
        mr.refs[f"subjects.{idx}.name"] = service_account_ref.ref

    return mr


def cluster_role_binding(
    *,
    name: str,
    role_ref: ManagedResource | None = None,
    role_name: str | None = None,
    subjects: list[dict] | None = None,
    service_account_ref: ManagedResource | None = None,
    service_account_name: str | None = None,
    service_account_namespace: str | None = None,
) -> ManagedResource:
    ref_name = role_name or (role_ref.local_name if role_ref else name)

    subj = list(subjects or [])
    if service_account_ref or service_account_name:
        sa_name = service_account_name or (service_account_ref.local_name if service_account_ref else None)
        if sa_name:
            sa_entry: dict[str, str] = {
                "kind": "ServiceAccount",
                "name": sa_name,
            }
            if service_account_namespace:
                sa_entry["namespace"] = service_account_namespace
            subj.append(sa_entry)

    manifest = {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "ClusterRoleBinding",
        "metadata": {"name": name},
        "roleRef": {
            "apiGroup": "rbac.authorization.k8s.io",
            "kind": "ClusterRole",
            "name": ref_name,
        },
        "subjects": subj,
    }

    mr = ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="ClusterRoleBinding",
        api_version="rbac.authorization.k8s.io/v1",
        markers={"tiller.tirefireind.us/no-prefix"},
    )

    if role_ref is not None:
        mr.refs["roleRef.name"] = role_ref.ref
    if service_account_ref is not None:
        idx = len(subj) - 1
        mr.refs[f"subjects.{idx}.name"] = service_account_ref.ref

    return mr


# ---------------------------------------------------------------------------
# Policy/scaling builders
# ---------------------------------------------------------------------------


def pod_disruption_budget(
    *,
    name: str,
    min_available: int | str | None = None,
    max_unavailable: int | str | None = None,
    selector: dict[str, str] | None = None,
) -> ManagedResource:
    spec: dict[str, Any] = {
        "selector": {"matchLabels": selector or {"tiller.tirefireind.us/component": name}},
    }
    if min_available is not None:
        spec["minAvailable"] = min_available
    if max_unavailable is not None:
        spec["maxUnavailable"] = max_unavailable

    manifest = {
        "apiVersion": "policy/v1",
        "kind": "PodDisruptionBudget",
        "metadata": {"name": name},
        "spec": spec,
    }

    return ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="PodDisruptionBudget",
        api_version="policy/v1",
    )


def horizontal_pod_autoscaler(
    *,
    name: str,
    target_ref: ManagedResource | None = None,
    target_name: str | None = None,
    target_kind: str = "Deployment",
    min_replicas: int = 1,
    max_replicas: int = 10,
    metrics: list[dict] | None = None,
    target_cpu_utilization: int | None = None,
) -> ManagedResource:
    scale_name = target_name or (target_ref.local_name if target_ref else name)
    scale_kind = target_kind
    if target_ref:
        scale_kind = target_ref.kind
    scale_api = "apps/v1"

    spec: dict[str, Any] = {
        "scaleTargetRef": {
            "apiVersion": scale_api,
            "kind": scale_kind,
            "name": scale_name,
        },
        "minReplicas": min_replicas,
        "maxReplicas": max_replicas,
    }

    if metrics:
        spec["metrics"] = metrics
    elif target_cpu_utilization is not None:
        spec["metrics"] = [
            {
                "type": "Resource",
                "resource": {
                    "name": "cpu",
                    "target": {
                        "type": "Utilization",
                        "averageUtilization": target_cpu_utilization,
                    },
                },
            }
        ]

    manifest = {
        "apiVersion": "autoscaling/v2",
        "kind": "HorizontalPodAutoscaler",
        "metadata": {"name": name},
        "spec": spec,
    }

    mr = ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="HorizontalPodAutoscaler",
        api_version="autoscaling/v2",
    )

    if target_ref is not None:
        mr.refs["spec.scaleTargetRef.name"] = target_ref.ref

    return mr


def prometheus_adapter_config(
    *,
    name: str,
    rules: list[dict] | None = None,
    external_rules: list[dict] | None = None,
    resource_rules: dict | None = None,
    key: str = "config.yaml",
) -> ManagedResource:
    """Build a ConfigMap in the prometheus-adapter rule schema.

    prometheus-adapter reads its discovery rules from a ConfigMap key
    (typically `config.yaml`) mounted into the adapter pod. The file is
    a YAML document whose top-level keys are `rules` (custom metrics),
    `externalRules` (external metrics), and `resourceRules` (cpu /
    memory overrides). This helper serializes the provided dicts into
    that shape and wraps them in a `ConfigMap`.

    Each rule dict follows the adapter's own schema -- see
    https://github.com/kubernetes-sigs/prometheus-adapter/blob/master/docs/config.md
    -- and is passed through verbatim. The helper's only job is
    serialization and ConfigMap wrapping.

    The returned ConfigMap has to land in the namespace where the
    adapter is deployed (typically `monitoring`), and the adapter must
    either mount it directly or have its existing config merged with
    these rules. Cluster operators usually do one of:

    - Point the adapter at this ConfigMap via `--config=/etc/.../<key>`.
    - Concatenate it with the baseline rules in a wrapper ConfigMap.

    Example:

        rules=[
            {
                "seriesQuery": 'my_metric_total{namespace!="",pod!=""}',
                "resources": {
                    "overrides": {
                        "namespace": {"resource": "namespace"},
                        "pod": {"resource": "pod"},
                    },
                },
                "name": {"matches": "^(.*)_total$", "as": "${1}_per_second"},
                "metricsQuery": (
                    "sum by (<<.GroupBy>>) "
                    "(rate(<<.Series>>{<<.LabelMatchers>>}[1m]))"
                ),
            },
        ]
    """
    config: dict[str, Any] = {}
    if rules:
        config["rules"] = list(rules)
    if external_rules:
        config["externalRules"] = list(external_rules)
    if resource_rules is not None:
        config["resourceRules"] = resource_rules

    serialized = yaml.safe_dump(config, default_flow_style=False, sort_keys=False)

    manifest = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": name},
        "data": {key: serialized},
    }

    return ManagedResource(
        manifest=manifest,
        local_name=name,
        kind="ConfigMap",
        api_version="v1",
    )
