# Builtin reference

Everything here is available in a Tillerfile without a `load()`. Builders take keyword
arguments only, and return a [`ManagedResource`](#managedresource).

Where an argument is a `dict` or a list of them, it's the plain Kubernetes structure
and goes into the manifest as you wrote it.

- [Workloads](#workloads): `deployment`, `statefulset`, `daemonset`, `job`, `cronjob`
- [Networking](#networking): `service`, `ingress`, `network_policy`
- [Configuration and storage](#configuration-and-storage): `configmap`, `secret`, `pvc`,
  `persistent_volume`
- [Access control](#access-control): `service_account`, `role`, `cluster_role`,
  `role_binding`, `cluster_role_binding`
- [Scaling and the rest](#scaling-and-the-rest): `horizontal_pod_autoscaler`,
  `pod_disruption_budget`, `namespace`, `prometheus_adapter_config`
- [Helpers](#helpers): `http_probe`, `pvc_mount`, `configmap_mount`, `secret_mount`,
  `merge_mounts`
- [Types](#types): `ImageRef`, `FileRef`, `K8sSecretKeyRef`, `K8sFieldRef`,
  `ManagedResource`
- [Strings](#strings): `base64`, `hashes`, `json`

The [Tillerfile guide](tillerfile.md) covers `input()`, `load()`, `applyset()`,
`apply()`, `everything()`, `register()`, `onepassword()`, `env_secret()` and
`literal_secret()`. [Pipelines](pipeline.md) covers the transforms.

## Workloads

These arguments mean the same thing on every workload that has them:

| Argument | Meaning |
|----------|---------|
| `image` | A string or an `ImageRef`. |
| `port` | The container's port. It gets the name `http`. |
| `env` | A dict. Values can be strings, numbers, `K8sSecretKeyRef` or `K8sFieldRef`. |
| `env_from` | Whole ConfigMaps or Secrets to use as environment variables. |
| `volumes`, `volume_mounts` | Usually from [`merge_mounts()`](#mounts). |
| `container_name` | Defaults to `name`. |
| `container_security_context`, `pod_security_context` | `securityContext` at each level. |
| `selector` | Labels for the pods, and to select them by. Defaults to a label holding `name`. |
| `extra_containers`, `init_containers` | Lists of complete container specs. |
| `annotations` | On the workload itself, not on its pods. |

### `deployment`

```python
deployment(
    name, image, port = None, env = None, env_from = None, volumes = None,
    volume_mounts = None, replicas = 1, resources = None, liveness_probe = None,
    readiness_probe = None, startup_probe = None, command = None, args = None,
    container_name = None, container_security_context = None, image_pull_policy = None,
    selector = None, pod_labels = None, service_account_name = None,
    extra_containers = None, node_selector = None, affinity = None, annotations = None,
    termination_grace_period_seconds = None, host_network = False,
    runtime_class_name = None, init_containers = None, strategy = None,
    revision_history_limit = None, host_aliases = None, pod_security_context = None,
)
```

`pod_labels` are extra labels on the pods that aren't part of the selector.

Set `replicas = None` if an autoscaler manages this Deployment. Otherwise every apply
sets the count back.

### `statefulset`

```python
statefulset(
    name, image, port = None, env = None, env_from = None, volumes = None,
    volume_mounts = None, replicas = 1, resources = None, liveness_probe = None,
    readiness_probe = None, command = None, args = None, container_name = None,
    container_security_context = None, selector = None, service_account_name = None,
    service_name = None, volume_claim_templates = None, init_containers = None,
    pod_security_context = None, node_selector = None, annotations = None,
    host_aliases = None, extra_containers = None, affinity = None,
    update_strategy = None, pod_management_policy = None,
)
```

`service_name` is the Service that gives the pods their DNS names.

### `daemonset`

```python
daemonset(
    name, image, port = None, env = None, env_from = None, volumes = None,
    volume_mounts = None, resources = None, liveness_probe = None,
    readiness_probe = None, command = None, args = None, container_name = None,
    container_security_context = None, selector = None, service_account_name = None,
    init_containers = None, extra_containers = None, pod_security_context = None,
    node_selector = None, annotations = None, host_aliases = None, affinity = None,
    tolerations = None, update_strategy = None,
)
```

### `job`

```python
job(
    name, image, command = None, args = None, env = None, volumes = None,
    volume_mounts = None, resources = None, active_deadline_seconds = None,
    backoff_limit = 1, restart_policy = "Never", container_name = None,
    service_account_name = None, labels = None,
)
```

`labels` go on the pods. Kubernetes doesn't allow most of a Job to change, so give it a
new `name` when you change its image or command.

### `cronjob`

```python
cronjob(
    name, schedule, image, command = None, args = None, env = None, volumes = None,
    volume_mounts = None, resources = None, active_deadline_seconds = None,
    ttl_seconds_after_finished = None, backoff_limit = 1, concurrency_policy = "Forbid",
    successful_jobs_history_limit = 3, failed_jobs_history_limit = 3,
    restart_policy = "Never", labels = None, container_name = None,
    service_account_name = None, node_selector = None, security_context = None,
    time_zone = None, termination_grace_period_seconds = None,
)
```

`labels` go on the pods, and `security_context` applies to the pod.

## Networking

### `service`

```python
service(
    name, port = 80, target_port = None, type = "ClusterIP", selector = None,
    annotations = None, cluster_ip = None, ports = None,
)
```

`ports` is a list of complete port specs, and replaces `port` and `target_port`. The
single port that they describe gets the name `http`.

`selector` defaults to the workload with the same `name` as the Service.

### `ingress`

```python
ingress(
    name, host = None, hosts = None, service_ref = None, service_name = None,
    service_port = "http", path = "/", path_type = "Prefix", paths = None, tls = True,
    tls_secret = None, cluster_issuer = None, ingress_class = None, annotations = None,
)
```

Give it `host`, or `hosts` for several names that go to the same place. The backend is
`service_ref`, or `service_name` for a Service in another release. `service_port` is a
port's name or number.

For more than one path, pass `paths` as a list of complete path specs. It replaces
`path`, `path_type` and the backend arguments.

TLS is on unless you pass `tls = False`. All hosts share one certificate, in the Secret
`tls_secret`. By default that is named after the first host, such as
`www-example-com-ssl-secret`. `cluster_issuer` asks
[cert-manager](https://cert-manager.io) to create it, using that ClusterIssuer. Without
it, provide the Secret yourself.

Without `ingress_class`, the cluster's default class is used.

### `network_policy`

```python
network_policy(
    name, pod_selector = None, ingress_rules = None, egress_rules = None,
    policy_types = None,
)
```

`pod_selector` is a dict of labels. If you leave it out, the policy applies to every pod
in the namespace.

## Configuration and storage

### `configmap`

```python
configmap(name, data, annotations = None)
```

A value can be a string or a [`FileRef`](#fileref).

### `secret`

```python
secret(name, data, type = "Opaque", annotations = None)
```

Values are plain strings, not base64. See [Secrets](tillerfile.md#secrets).

### `pvc`

```python
pvc(
    name, request = "1Gi", storage_class = None, access_modes = None,
    annotations = None, volume_name = None, volume_name_ref = None,
)
```

`access_modes` defaults to `["ReadWriteOnce"]`. Without `storage_class`, the cluster's
default is used. An empty string means no class, for binding to an existing volume.

To bind to a particular volume, pass `volume_name_ref` for a `persistent_volume()` in
this release, or `volume_name` for any other.

### `persistent_volume`

```python
persistent_volume(
    name, capacity, storage_class = None, access_modes = None, local_path = None,
    node_hostname = None, persistent_volume_reclaim_policy = None, extra_spec = None,
)
```

For a directory on one node, pass `local_path` and `node_hostname`. For any other kind
of volume, put its part of the spec in `extra_spec`:

```python
media = persistent_volume(
    name = "media",
    capacity = "1Ti",
    storage_class = "",
    access_modes = ["ReadWriteMany"],
    extra_spec = {"nfs": {"server": "nas.example.com", "path": "/media"}},
)
```

## Access control

### `service_account`

```python
service_account(name, annotations = None)
```

### `role`

```python
role(name, rules)
```

### `cluster_role`

```python
cluster_role(name, rules)
```

The release name isn't added to a ClusterRole or ClusterRoleBinding, so choose a name
that's unique in the cluster.

### `role_binding`

```python
role_binding(
    name, role_ref = None, role_name = None, subjects = None,
    service_account_ref = None, service_account_name = None,
    service_account_namespace = None,
)
```

Name the role with `role_ref` or `role_name`. `role_name` means a Role, so to bind a
ClusterRole in one namespace, pass a `cluster_role()` as `role_ref`.

Name the subject with `service_account_ref` or `service_account_name`, or pass
`subjects` as a list of complete subject specs.

### `cluster_role_binding`

```python
cluster_role_binding(
    name, role_ref = None, role_name = None, subjects = None,
    service_account_ref = None, service_account_name = None,
    service_account_namespace = None,
)
```

Kubernetes requires `service_account_namespace` here, and Tiller doesn't fill it in.

## Scaling and the rest

### `horizontal_pod_autoscaler`

```python
horizontal_pod_autoscaler(
    name, target_ref = None, target_name = None, target_kind = "Deployment",
    min_replicas = 1, max_replicas = 10, metrics = None, target_cpu_utilization = None,
)
```

Name the workload with `target_ref`, or with `target_name` and `target_kind`. Set
`target_cpu_utilization` to a percentage, or pass `metrics` as a list of complete metric
specs. Give the workload `replicas = None`.

### `pod_disruption_budget`

```python
pod_disruption_budget(
    name, min_available = None, max_unavailable = None, selector = None,
)
```

`selector` defaults to the workload with the same `name`.

### `namespace`

```python
namespace(name, labels = None, annotations = None)
```

The release name isn't added to a Namespace. For the release's own namespace, see
[The namespace](tillerfile.md#the-namespace).

### `prometheus_adapter_config`

```python
prometheus_adapter_config(
    name, rules = None, external_rules = None, resource_rules = None,
    key = "config.yaml",
)
```

A ConfigMap in the format that
[prometheus-adapter](https://github.com/kubernetes-sigs/prometheus-adapter) reads. The
rules go through as you wrote them.

## Helpers

### `http_probe`

```python
http_probe(
    *, path = "/health", port = "http", initial_delay = 5, period = 30, timeout = None,
    failure_threshold = None,
)
```

Returns a probe, for `liveness_probe`, `readiness_probe` or `startup_probe`. `initial_delay`,
`period` and `timeout` are in seconds.

### Mounts

```python
pvc_mount(pvc_ref, mount_path, *, name = None, read_only = False, sub_path = None)
```

```python
configmap_mount(cm_ref, mount_path, *, name = None, keys = None, read_only = True)
```

```python
secret_mount(secret_ref, mount_path, *, name = None, keys = None, read_only = True)
```

```python
merge_mounts(*specs)
```

Each `_mount` function returns a volume and its mounts. `merge_mounts()` combines
several into the two lists that a workload takes:

```python
volumes, mounts = merge_mounts(
    pvc_mount(data, "/var/lib/web"),
    configmap_mount(config, "/etc/web", keys = ["app.toml"]),
)
web = deployment(name = "web", image = IMAGE, volumes = volumes, volume_mounts = mounts)
```

Without `keys`, the whole ConfigMap or Secret is mounted as a directory at `mount_path`.
With `keys`, each key is mounted as a file in it, beside whatever the image has there.
Kubernetes doesn't update files mounted that way, so the pod has to restart to see a
change.

## Types

### `ImageRef`

```python
ImageRef(repository, tag = "latest", digest = None)
```

An image. If it has a `digest`, the `tag` is ignored.

### `FileRef`

```python
FileRef(path)
```

The contents of a file. `path` is relative to the file you write it in.

### `K8sSecretKeyRef`

```python
K8sSecretKeyRef(secret_name, key, optional = False)
```

An environment variable from a key in a Secret. `secret_name` can be the short name of a
Secret in this release.

### `K8sFieldRef`

```python
K8sFieldRef(field_path, api_version = None)
```

An environment variable from a field of the pod, such as `metadata.name` or
`spec.nodeName`.

### `ManagedResource`

```python
ManagedResource(
    manifest, local_name, kind, api_version, refs = None, markers = None,
    tiller_meta = None,
)
```

Any Kubernetes object. Use it for kinds that have no builder, as in
[`examples/raw`](../examples/raw/Tillerfile).

| Argument | Meaning |
|----------|---------|
| `manifest` | The object itself. |
| `local_name` | Its short name. Use the same one as in `manifest`. |
| `kind`, `api_version` | The same as in `manifest`. |
| `markers` | A list. `tiller.tirefireind.us/no-prefix` keeps the release name off. |

You won't normally need `refs` or `tiller_meta`. List the object in the applyset's
`resources` yourself, because `everything()` only includes objects that builders made.

## Strings

| Function | Returns |
|----------|---------|
| `base64.encode(s)`, `base64.decode(s)` | A string |
| `hashes.sha256(s)`, `hashes.sha1(s)`, `hashes.md5(s)` | The hash, in hexadecimal |
| `json.encode(value)` | Compact JSON, with keys in the order you wrote them |
| `json.decode(s)` | Dicts, lists, strings and numbers |
