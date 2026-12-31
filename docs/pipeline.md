# Pipelines

When Tiller renders a release, it runs a series of transforms over its objects. The
first four always run:

| Transform | What it does |
|-----------|--------------|
| `discover_implicit_refs` | Finds strings that name another object in the release, and records the reference |
| `prefix_names` | Puts the release name in front of each object's name |
| `set_namespace` | Sets the namespace, except on cluster-scoped kinds |
| `set_tiller_labels` | Adds Tiller's labels, and adds the release to [some selectors](#selectors) |

Then come the ones in the release's `pipeline`, in order. After that Tiller checks for
duplicates and missing references, writes the final names into every reference, sorts
the objects, reads each `FileRef` and applies `--pin`.

Objects are sorted so that each comes after everything it refers to. Among the rest,
the order is Namespaces, then configuration, storage and access control, then
Services, workloads, Ingresses and jobs.

## References Tiller finds

- In pods: ConfigMaps, Secrets and claims used by volumes, `env` and `envFrom`, and the
  ServiceAccount.
- In an Ingress: backend Services.
- In a StatefulSet: its Service.
- In role bindings: the role and ServiceAccounts.
- In a HorizontalPodAutoscaler: its target.

It doesn't look inside other kinds, including anything written with `ManagedResource`.

## Labels

Every object gets `tiller.tirefireind.us/release`, `tiller.tirefireind.us/component` and
`tiller.tirefireind.us/managed-by`. Pods get the first two, unless you passed your own
`selector`, which replaces `component`. A Job's pods only get `component`.

### Selectors

Tiller adds the release to the selectors of Deployments, StatefulSets, DaemonSets and
Services, so two releases in one namespace don't pick up each other's pods.

**It doesn't do that for any other kind.** A NetworkPolicy or PodDisruptionBudget that
selects `component: web` applies to the `web` pods of every release in the namespace, and
so does a `podSelector` inside a NetworkPolicy's rules. Name the release yourself:

```python tillerfile
RELEASE = "shop-staging"
WEB = {
    "tiller.tirefireind.us/release": RELEASE,
    "tiller.tirefireind.us/component": "web",
}

web = deployment(name = "web", image = "registry.example.com/web:1")
budget = pod_disruption_budget(name = "web", min_available = 1, selector = WEB)
no_egress = network_policy(name = "web", pod_selector = WEB, policy_types = ["Egress"])

apply([applyset(name = RELEASE, namespace = "shop", resources = [web, budget, no_egress])])
```

## Transforms you can add

The first four are plain transforms. The rest are functions that return one, so call
them:

```python
pipeline = [
    set_recommended_labels,
    enable_reloader,
    inject_pull_secrets({"registry.example.com": "registry-pull-secret"}),
    enable_prometheus_scrape(labels = {"release": "kube-prometheus-stack"}),
]
```

### `set_recommended_labels`

Adds the [recommended labels](https://kubernetes.io/docs/concepts/overview/working-with-objects/common-labels/)
to every object, keeping any you set yourself. `lint_standard_labels` warns about
objects without them.

### `enable_reloader`

Annotates workloads so that [Reloader](https://github.com/stakater/Reloader) restarts
them when a ConfigMap or Secret they use changes. To leave one out, annotate it with
`reloader.stakater.com/match: "false"`.

### `share_process_namespace`

Turns on `shareProcessNamespace` for every workload and CronJob, so that Kubernetes
cleans up orphaned processes. An image whose init system must be process 1, such as
s6-overlay, needs to opt out with the annotation
`tiller.tirefireind.us/share-process-namespace: "false"`.

### `create_namespace`

Adds the release's Namespace, if the applyset sets `create_namespace = True`. See
[The namespace](tillerfile.md#the-namespace).

### `inject_pull_secrets(registries)`

Takes a dict from registry to the name of a pull secret, and adds the secret to every
pod with an image from that registry. The secret has to exist already.

### `ensure_namespace_pull_secret(dockerconfigjson, secret_name)`

Puts a pull secret in every Namespace that's part of the release. It does nothing if
there isn't one. The first argument is
the base64-encoded `.dockerconfigjson`. Put it after `create_namespace`.

### `enable_prometheus_scrape(labels)`

Adds a [ServiceMonitor](https://prometheus-operator.dev/) for every Service. `labels`
go on each one. Set them to what your Prometheus selects on, which for
kube-prometheus-stack is `release` with the name of its Helm release.

A Service can change its settings, or opt out, with the annotation
`tiller.tirefireind.us/prometheus`:

| Value | Effect |
|-------|--------|
| `"false"` | No ServiceMonitor |
| `"scrape,port=metrics,path=/stats,interval=15s"` | Overrides any of the three |

By default it scrapes `/metrics` every 30 seconds, on the port named `metrics`, then
`http`, then the first one.

### `prepare_applyset`

Does nothing. `kubectl` now manages ApplySets itself, and this remains so that old
Tillerfiles still load.

## Writing a transform

A transform is a function that takes the release's objects and its configuration, and
changes the objects in place. It has to be in a `.py` module, because Starlark
functions can't be passed to `pipeline`:

```python
# infra/policy.py
def require_limits(graph, config):
    for resource in graph.resources:
        if resource.kind != "Deployment":
            continue
        for container in resource.manifest["spec"]["template"]["spec"]["containers"]:
            if "limits" not in container.get("resources", {}):
                raise ValueError(resource.local_name + " has no resource limits")


def house_pipeline():
    return [set_recommended_labels, require_limits]
```

Load the function that returns the list, and pass `pipeline = house_pipeline()`.

- `graph.resources` is a list of [`ManagedResource`](builtins.md#managedresource).
  `graph.add(resource)` adds one.
- `config` has the applyset's `name`, `namespace`, `create_namespace`,
  `external_names`, `lifecycle` and `ttl`.
- Your transforms run after the built-in four, so names already have their prefix, and
  an object you add needs its final name, namespace and labels.
- Raise an exception to reject the release.

The `_core_pipeline` argument to `applyset()` replaces the built-in four. You probably
don't want to.
