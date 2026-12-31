"""Policy every release in this workspace shares.

A .py module can define its own transforms, which a Tillerfile can't. It runs in
a restricted Python: Tiller's names are already in scope, and there is no import.
"""


def _require_limits(graph, config):
    """Refuse to render a workload that doesn't limit its memory."""
    for resource in graph.resources:
        if resource.kind not in ("Deployment", "StatefulSet", "DaemonSet"):
            continue
        for container in resource.manifest["spec"]["template"]["spec"]["containers"]:
            if "memory" not in container.get("resources", {}).get("limits", {}):
                raise ValueError(resource.kind + "/" + resource.local_name + " has no memory limit")


def house_pipeline():
    return [
        set_recommended_labels,
        inject_pull_secrets({"registry.example.com": "registry-pull-secret"}),
        enable_reloader,
        _require_limits,
    ]


def limits(memory, cpu="100m", gpus=0):
    result = {"requests": {"cpu": cpu, "memory": memory}, "limits": {"memory": memory}}
    if gpus:
        result["limits"]["nvidia.com/gpu"] = gpus
    return result
